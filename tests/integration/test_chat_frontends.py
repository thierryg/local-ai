"""Open WebUI and LibreChat in disposable containers (pinned images), against a fake upstream.

Run with ``pytest -m integration tests/integration/test_chat_frontends.py``.

What is proven, per front end, with the real pinned image and the command line of the real
systemd unit template (``ExecStart`` rendered, then run detached under a test name):

* Open WebUI: the trusted e-mail header signs a user in and creates it with role ``user``
  (the service admin from ``WEBUI_ADMIN_EMAIL`` is the first account); no header, no access;
  sign-up and the login form are disabled; a chat completion reaches the fake upstream with
  the gateway token and ``X-OpenWebUI-User-Email``; ``sync_user`` mirrors name, disable,
  groups and deletion through the admin API.
* LibreChat: e-mail login and registration are refused; ``/oauth/openid`` sends the browser
  to our OpenID provider (:mod:`local_ai_infra.webchat.oidc`, served over TLS by this test),
  which asks for a login without a session and issues a code with one; LibreChat creates the
  account with role ``USER``; a chat completion reaches the fake upstream with the gateway
  token and ``X-Local-AI-User: <username>``.

Networking: the containers use the host network namespace, exactly as the units do in
production (the API front and the chat service listen on loopback only), so the fake
upstream and the OpenID provider simply listen on 127.0.0.1 ephemeral ports.

Hygiene: every container and volume is named ``localai-chat-test-*`` and removed in a
``finally``/fixture teardown; nothing is pruned; an image is removed at the end only when this
test session pulled it.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import shlex
import shutil
import socket
import ssl
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from local_ai_infra.core.console import Console, Verbosity
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.paths import Paths
from local_ai_infra.webchat import oidc
from local_ai_infra.webchat.frontends import containers as c
from local_ai_infra.webchat.frontends import librechat as lc
from local_ai_infra.webchat.frontends import openwebui as ow
from local_ai_infra.webchat.users import ChatUserStore
from tests.conftest import FakeRunner

pytestmark = pytest.mark.integration

PREFIX = "localai-chat-test-"
FAKE_MODEL = "fake-model"
ANSWER = "Hello from the fake upstream"
ISSUER_HOST = "chat.localai-test.invalid"
BROWSER_UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


# -- engine and images ---------------------------------------------------------------------------
def _engine() -> str | None:
    for name in ("podman", "docker"):
        path = shutil.which(name)
        if (
            path
            and subprocess.run([path, "info"], capture_output=True, check=False).returncode == 0
        ):
            return path
    return None


@pytest.fixture(scope="module")
def engine() -> str:
    path = _engine()
    if path is None:
        pytest.skip("no usable container engine (podman or docker)")
    return path


@pytest.fixture(scope="module")
def images(engine: str) -> Iterator[dict[str, str]]:
    """Pinned refs; pulled when absent, and then (only then) removed at the end."""
    specs = c.load_images()
    pulled: list[str] = []
    for spec in specs.values():
        present = subprocess.run(
            [engine, "image", "inspect", spec.ref], capture_output=True, check=False
        )
        if present.returncode != 0:
            subprocess.run([engine, "pull", spec.ref], check=True, timeout=3600)
            pulled.append(spec.ref)
    try:
        yield {key: spec.ref for key, spec in specs.items()}
    finally:
        for ref in pulled:
            subprocess.run([engine, "rmi", ref], capture_output=True, check=False)


@dataclass
class Resources:
    """Containers and volumes of one test, removed whatever happens."""

    engine: str
    containers: list[str] = field(default_factory=list)
    volumes: list[str] = field(default_factory=list)
    token: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def name(self, what: str) -> str:
        value = f"{PREFIX}{what}-{self.token}"
        assert value.startswith(PREFIX)
        return value

    def volume(self, what: str) -> str:
        name = self.name(what)
        subprocess.run([self.engine, "volume", "create", name], capture_output=True, check=True)
        self.volumes.append(name)
        return name

    def run(self, argv: list[str], name: str) -> None:
        assert name.startswith(PREFIX)
        self.containers.append(name)
        subprocess.run(argv, capture_output=True, check=True, text=True, timeout=120)

    def logs(self, name: str, lines: int = 80) -> str:
        out = subprocess.run(
            [self.engine, "logs", "--tail", str(lines), name],
            capture_output=True,
            text=True,
            check=False,
        )
        return out.stdout + out.stderr

    def cleanup(self) -> None:
        for name in reversed(self.containers):
            if name.startswith(PREFIX):
                subprocess.run([self.engine, "rm", "-f", name], capture_output=True, check=False)
        for name in self.volumes:
            if name.startswith(PREFIX):
                subprocess.run(
                    [self.engine, "volume", "rm", "-f", name], capture_output=True, check=False
                )


@pytest.fixture
def res(engine: str) -> Iterator[Resources]:
    resources = Resources(engine)
    try:
        yield resources
    finally:
        resources.cleanup()


def unit_argv(unit_text: str, test_name: str, unit_container: str) -> list[str]:
    """The unit's ExecStart, run detached under a test name (``--rm`` dropped to keep logs)."""
    line = next(x for x in unit_text.splitlines() if x.startswith("ExecStart="))
    argv = shlex.split(line.removeprefix("ExecStart="))
    assert argv[1] == "run"
    argv = [a for a in argv if a != "--rm"]
    argv[argv.index("--name") + 1] = test_name
    assert unit_container not in argv
    argv.insert(2, "--detach")
    return argv


# -- local servers ------------------------------------------------------------------------------
def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class ServerThread:
    def __init__(self, app: Any, port: int, **ssl: str) -> None:
        config = uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="warning", lifespan="off", **ssl
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> ServerThread:
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("local test server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)


@dataclass
class Upstream:
    token: str
    calls: list[dict[str, Any]] = field(default_factory=list)

    def completions(self) -> list[dict[str, Any]]:
        return [x for x in self.calls if x["path"].endswith("/chat/completions")]


def upstream_app(upstream: Upstream) -> FastAPI:
    """A tiny OpenAI-compatible server that records every request it receives."""
    app = FastAPI()

    def record(request: Request, body: Any = None) -> bool:
        upstream.calls.append(
            {"path": request.url.path, "headers": dict(request.headers), "body": body}
        )
        return request.headers.get("authorization") == f"Bearer {upstream.token}"

    @app.get("/v1/models")
    async def models(request: Request) -> Response:
        if not record(request):
            return JSONResponse({"error": "bad token"}, status_code=401)
        return JSONResponse(
            {"object": "list", "data": [{"id": FAKE_MODEL, "object": "model", "owned_by": "t"}]}
        )

    @app.post("/v1/chat/completions")
    async def completions(request: Request) -> Response:
        body = await request.json()
        if not record(request, body):
            return JSONResponse({"error": "bad token"}, status_code=401)
        created = int(time.time())
        if not body.get("stream"):
            return JSONResponse(
                {
                    "id": "chatcmpl-test",
                    "object": "chat.completion",
                    "created": created,
                    "model": body.get("model", FAKE_MODEL),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": ANSWER},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 5, "total_tokens": 8},
                }
            )

        def chunk(delta: dict[str, Any], finish: str | None) -> str:
            payload = {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": created,
                "model": body.get("model", FAKE_MODEL),
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            return f"data: {json.dumps(payload)}\n\n"

        def stream() -> Iterator[str]:
            yield chunk({"role": "assistant", "content": ""}, None)
            yield chunk({"content": ANSWER}, None)
            yield chunk({}, "stop")
            yield "data: [DONE]\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream")

    return app


def wait_http(
    url: str, res: Resources, container: str, *, timeout: float = 300, ok: int = 200
) -> None:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        with contextlib.suppress(httpx.HTTPError):
            response = httpx.get(url, timeout=3)
            last = f"HTTP {response.status_code}"
            if response.status_code == ok:
                return
        state = subprocess.run(
            [res.engine, "inspect", "--format", "{{.State.Status}}", container],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if state in ("exited", "dead"):
            break
        time.sleep(2)
    pytest.fail(f"{url} not ready ({last or 'no answer'}); logs:\n{res.logs(container)}")


def wait_for(predicate: Any, timeout: float, what: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(1)
    pytest.fail(f"timed out waiting for {what}")


def make_ctx(root: Path, config: str) -> AppContext:
    (root / "etc" / "local-ai").mkdir(parents=True, exist_ok=True)
    (root / "etc" / "local-ai" / "config.yaml").write_text(config, encoding="utf-8")
    console = Console(verbosity=Verbosity.NORMAL, stream=io.StringIO(), out=io.StringIO())
    return AppContext(
        console=console, paths=Paths(root), runner=FakeRunner(console), interactive=False
    )


def add_user(ctx: AppContext, username: str, email: str, groups: tuple[str, ...] = ()) -> None:
    store = ChatUserStore(ctx.paths)
    with ctx.transaction("test") as tx:
        for group in groups:
            if group not in store.load_groups():
                store.create_group(tx, group)
        store.create(
            tx,
            username,
            "Correct-horse-battery-9",
            email=email,
            first_name=username.capitalize(),
            last_name="Tester",
            actor="test",
            groups=groups,
            must_change_password=False,
        )


# -- Open WebUI ----------------------------------------------------------------------------------
def test_openwebui_trusted_header_login_and_gateway(  # noqa: PLR0915 - one scenario
    res: Resources, images: dict[str, str], tmp_path: Path
) -> None:
    port, up_port = free_port(), free_port()
    upstream = Upstream(token="gw-" + uuid.uuid4().hex)
    admin_email = f"admin-{uuid.uuid4().hex[:16]}@{ow.ADMIN_DOMAIN}"
    env = ow.openwebui_env(
        bind="127.0.0.1",
        port=port,
        public_url=f"http://127.0.0.1:{port}",
        api_base_url=f"http://127.0.0.1:{up_port}/v1",
        gateway_token=upstream.token,
        secret_key=uuid.uuid4().hex + uuid.uuid4().hex,
        admin_email=admin_email,
        admin_password=uuid.uuid4().hex,
    )
    env_file = tmp_path / "openwebui.env"
    env_file.write_text(c.render_env_file(env))
    env_file.chmod(0o600)
    name, volume = res.name("openwebui"), res.volume("openwebui-data")
    unit = c.render_unit(
        ow.UNIT,
        {
            "VERSION": "test",
            "ENGINE": res.engine,
            "IMAGE": images["openwebui"],
            "ENV_FILE": str(env_file),
            "DATA_DIR": volume,
            "BIND": "127.0.0.1",
            "PORT": str(port),
        },
    )
    argv = unit_argv(unit, name, ow.CONTAINER)
    assert upstream.token not in " ".join(argv)  # secrets only in the env file
    base = f"http://127.0.0.1:{port}"
    with ServerThread(upstream_app(upstream), up_port):
        res.run(argv, name)
        wait_http(f"{base}/health", res, name)
        http = httpx.Client(base_url=base, timeout=60)

        features = http.get("/api/config").json()["features"]
        assert features["auth_trusted_header"] is True
        assert features["enable_signup"] is False
        assert features.get("enable_login_form") is False

        # No identity header: no sign-in, no API access, no password sign-up.
        assert http.post("/api/v1/auths/signin", json={"email": "", "password": ""}).is_error
        assert http.get("/api/models").status_code in (401, 403)
        signup = http.post(
            "/api/v1/auths/signup",
            json={"name": "Eve", "email": "eve@example.com", "password": "Eve-password-123"},
        )
        assert signup.is_error, signup.text

        # Trusted headers (as Caddy forwards them from local-ai-chat): user created, role user.
        alice = {"X-Local-AI-Email": "alice@example.com", "X-Local-AI-Name": "Alice Tester"}
        signin = http.post(
            "/api/v1/auths/signin", headers=alice, json={"email": "", "password": ""}
        )
        assert signin.status_code == 200, signin.text
        user = signin.json()
        assert user["email"] == "alice@example.com"
        assert user["role"] == "user"
        assert user["name"] == "Alice Tester"
        auth = {"Authorization": f"Bearer {user['token']}", **alice}

        # Session bound to the header: another identity with alice's token is refused.
        mismatch = http.get(
            "/api/models",
            headers={"Authorization": auth["Authorization"], "X-Local-AI-Email": "bob@x.org"},
        )
        assert mismatch.status_code == 401

        models = http.get("/api/models", headers=auth)
        assert models.status_code == 200, models.text
        assert FAKE_MODEL in [m["id"] for m in models.json()["data"]]
        model_calls = [x for x in upstream.calls if x["path"] == "/v1/models"]
        # The API front refuses a gateway call without the identity, /v1/models included.
        assert model_calls
        assert all(
            x["headers"].get(ow.FORWARD_EMAIL_HEADER.lower()) == "alice@example.com"
            for x in model_calls
        )

        answer = http.post(
            "/api/chat/completions",
            headers=auth,
            json={
                "model": FAKE_MODEL,
                "stream": False,
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert answer.status_code == 200, answer.text
        assert ANSWER in json.dumps(answer.json())
        call = upstream.completions()[-1]
        assert call["headers"]["authorization"] == f"Bearer {upstream.token}"
        assert call["headers"][ow.FORWARD_EMAIL_HEADER.lower()] == "alice@example.com"

        # The service admin, not a chat user, is the first (admin) account.
        admin = http.post(
            "/api/v1/auths/signin",
            headers={"X-Local-AI-Email": admin_email},
            json={"email": "", "password": ""},
        ).json()
        assert admin["role"] == "admin"

        # sync_user through the real admin API.
        ctx = make_ctx(
            tmp_path / "root", f"chat:\n  frontend: openwebui\n  frontend_port: {port}\n"
        )
        etc = ctx.paths.host(ow.ETC_DIR)
        etc.mkdir(parents=True)
        (etc / "admin-email").write_text(admin_email + "\n")
        ctx.paths.systemd_units.mkdir(parents=True)
        (ctx.paths.systemd_units / ow.UNIT).write_text("[Unit]\n")
        add_user(ctx, "alice", "alice@example.com", groups=("research",))
        store = ChatUserStore(ctx.paths)
        frontend = ow.OpenWebUIFrontend()
        with ctx.transaction("test") as tx:
            store.update(tx, "alice", first_name="Alicia", disabled=True)
        frontend.sync_user(ctx, "alice", store.get("alice"))
        listing = http.get(
            "/api/v1/users/all", headers={"Authorization": f"Bearer {admin['token']}"}
        )
        mirrored = {u["email"]: u for u in listing.json()["users"]}["alice@example.com"]
        assert mirrored["role"] == "pending"
        assert mirrored["name"] == "Alicia Tester"
        groups = http.get("/api/v1/groups/", headers={"Authorization": f"Bearer {admin['token']}"})
        research = next(g for g in groups.json() if g["name"] == "research")
        assert research["description"] == ow.GROUP_MARK
        assert research.get("member_count") == 1

        with ctx.transaction("test") as tx:
            store.delete(tx, "alice")
        frontend.sync_user(ctx, "alice", None)
        listing = http.get(
            "/api/v1/users/all", headers={"Authorization": f"Bearer {admin['token']}"}
        )
        assert "alice@example.com" not in {u["email"] for u in listing.json()["users"]}


# -- LibreChat -----------------------------------------------------------------------------------
def make_tls(directory: Path) -> tuple[Path, Path, Path]:
    """A throw-away CA and a server certificate for ISSUER_HOST and 127.0.0.1."""
    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localai-chat-test CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    import ipaddress  # noqa: PLC0415

    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, ISSUER_HOST)]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(ISSUER_HOST), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    ca_file, cert_file, key_file = (
        directory / "ca.pem",
        directory / "cert.pem",
        directory / "key.pem",
    )
    ca_file.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_file.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_file, cert_file, key_file


def provider_app(provider: oidc.OidcProvider) -> FastAPI:
    """The OIDC router as the chat service includes it; the "session" is a test cookie."""

    async def session_user(request: Request) -> str | None:
        return request.cookies.get("test_session")

    app = FastAPI()
    app.include_router(oidc.build_oidc_router(provider, session_user=session_user))
    return app


def test_librechat_openid_login_and_gateway(  # noqa: PLR0915 - one scenario
    res: Resources, images: dict[str, str], tmp_path: Path
) -> None:
    port, mongo_port, up_port, idp_port = free_port(), free_port(), free_port(), free_port()
    public_url = f"http://127.0.0.1:{port}"
    issuer = f"https://{ISSUER_HOST}:{idp_port}/_auth/oidc"
    upstream = Upstream(token="gw-" + uuid.uuid4().hex)

    # Provider files through the real install helpers (FakeRunner: chown recorded only).
    ctx = make_ctx(tmp_path / "root", "chat:\n  frontend: librechat\n")
    client_secret = uuid.uuid4().hex
    with ctx.transaction("test") as tx:
        oidc.ensure_signing_key(ctx, tx)
        oidc.register_client(
            ctx,
            tx,
            issuer=issuer,
            client_id=lc.OIDC_CLIENT_ID,
            client_secret=client_secret,
            redirect_uris=(public_url + lc.OIDC_CALLBACK,),
        )
    add_user(ctx, "alice", "alice@example.com")
    provider = oidc.OidcProvider(ctx.paths)

    tls_dir = tmp_path / "tls"
    tls_dir.mkdir()
    ca_file, cert_file, key_file = make_tls(tls_dir)
    data = tmp_path / "data"
    for sub in (*lc.WRITABLE_DIRS, "ca"):
        (data / sub).mkdir(parents=True)
        (data / sub).chmod(0o777)  # the image's uid 1000 must write there
    shutil.copy(ca_file, data / "ca" / "ca.pem")
    (data / "ca" / "ca.pem").chmod(0o644)
    tmp_path.chmod(0o755)
    data.chmod(0o755)

    mongo_password = uuid.uuid4().hex
    env = lc.librechat_env(
        bind="127.0.0.1",
        port=port,
        public_url=public_url,
        issuer=issuer,
        mongo_uri=lc.mongo_uri("127.0.0.1", mongo_port, mongo_password),
        jwt_secret=uuid.uuid4().hex,
        jwt_refresh_secret=uuid.uuid4().hex,
        creds_key=uuid.uuid4().hex + uuid.uuid4().hex,
        creds_iv=uuid.uuid4().hex,
        openid_client_secret=client_secret,
        openid_session_secret=uuid.uuid4().hex,
        gateway_token=upstream.token,
        refresh_token_ms=3600 * 1000,
        ca_file=lc.CONTAINER_CA,
    )
    env_file, mongo_env = tmp_path / "librechat.env", tmp_path / "mongodb.env"
    env_file.write_text(c.render_env_file(env))
    mongo_env.write_text(c.render_env_file(lc.mongodb_env(mongo_password)))
    for path in (env_file, mongo_env):
        path.chmod(0o600)
    config = tmp_path / "librechat.yaml"
    config.write_text(
        lc.librechat_yaml(api_base_url=f"http://127.0.0.1:{up_port}/v1", default_models=[])
    )
    config.chmod(0o644)

    common = {"ENGINE": res.engine, "BIND": "127.0.0.1", "MONGO_PORT": str(mongo_port)}
    mongo_name, app_name = res.name("mongodb"), res.name("librechat")
    mongo_argv = unit_argv(
        c.render_unit(
            lc.MONGO_UNIT,
            common
            | {
                "VERSION": "test",
                "IMAGE": images["mongodb"],
                "ENV_FILE": str(mongo_env),
                "DATA_DIR": res.volume("mongodb-data"),
            },
        ),
        mongo_name,
        lc.MONGO_CONTAINER,
    )
    app_argv = unit_argv(
        c.render_unit(
            lc.UNIT,
            common
            | {
                "VERSION": "test",
                "IMAGE": images["librechat"],
                "ENV_FILE": str(env_file),
                "CONFIG_FILE": str(config),
                "DATA_DIR": str(data),
                "PORT": str(port),
                "ISSUER_HOST": ISSUER_HOST,
                "ADD_HOST": lc.add_host_option(ISSUER_HOST),
            },
        ),
        app_name,
        lc.CONTAINER,
    )
    for argv in (mongo_argv, app_argv):
        joined = " ".join(argv)
        assert mongo_password not in joined
        assert upstream.token not in joined
        assert client_secret not in joined

    tls = {"ssl_certfile": str(cert_file), "ssl_keyfile": str(key_file)}
    with (
        ServerThread(upstream_app(upstream), up_port),
        ServerThread(provider_app(provider), idp_port, **tls),
    ):
        res.run(mongo_argv, mongo_name)
        res.run(app_argv, app_name)
        wait_http(f"{public_url}/health", res, app_name)
        # LibreChat refuses chat requests from non-browser User-Agents (uaParser middleware).
        browser = httpx.Client(
            base_url=public_url,
            timeout=60,
            follow_redirects=False,
            headers={"User-Agent": BROWSER_UA},
        )

        config_api = browser.get("/api/config").json()
        assert config_api["emailLoginEnabled"] is False
        assert config_api["registrationEnabled"] is False
        assert config_api["openidLoginEnabled"] is True
        assert config_api["openidAutoRedirect"] is True
        login = browser.post(
            "/api/auth/login", json={"email": "alice@example.com", "password": "x" * 12}
        )
        assert login.is_error, login.text
        register = browser.post(
            "/api/auth/register",
            json={
                "name": "Eve",
                "username": "eve",
                "email": "eve@example.com",
                "password": "Eve-password-123",
                "confirm_password": "Eve-password-123",
            },
        )
        assert register.is_error, register.text

        # LibreChat sends the browser to our provider (discovery over TLS must have worked).
        def openid_ready() -> bool:
            response = browser.get("/oauth/openid")
            return response.status_code in (302, 303) and "/_auth/oidc/authorize" in (
                response.headers.get("location", "")
            )

        try:
            wait_for(openid_ready, 120, "LibreChat's OpenID strategy")
        except pytest.fail.Exception:
            pytest.fail(f"no OpenID redirect; logs:\n{res.logs(app_name, 120)}")
        start = browser.get("/oauth/openid")
        authorize = urlsplit(start.headers["location"])
        assert authorize.hostname == ISSUER_HOST
        idp = httpx.Client(
            base_url=f"https://127.0.0.1:{idp_port}",
            verify=ssl.create_default_context(cafile=str(ca_file)),
            timeout=30,
        )
        path = f"{authorize.path}?{authorize.query}"
        ext = {"sni_hostname": ISSUER_HOST}

        # Without a chat session: sent to the chat login page, no code.
        anonymous = idp.get(path, extensions=ext)
        assert anonymous.status_code == 303
        assert anonymous.headers["location"].startswith("/_auth/login?next=")

        # With a session: code for LibreChat's callback.
        idp.cookies.set("test_session", "alice")
        granted = idp.get(path, extensions=ext)
        assert granted.status_code == 303, granted.text
        callback = urlsplit(granted.headers["location"])
        assert f"{callback.scheme}://{callback.netloc}" == public_url
        assert "code" in parse_qs(callback.query)
        finish = browser.get(f"{callback.path}?{callback.query}")
        assert finish.status_code in (302, 303), (finish.text, res.logs(app_name, 60))
        assert "error" not in finish.headers.get("location", ""), res.logs(app_name, 60)

        refresh = browser.post("/api/auth/refresh")
        assert refresh.status_code == 200, (refresh.text, res.logs(app_name, 60))
        session = refresh.json()
        assert session["user"]["email"] == "alice@example.com"
        assert session["user"]["username"] == "alice"
        assert session["user"]["role"] == "USER"
        auth = {"Authorization": f"Bearer {session['token']}"}

        models = browser.get("/api/models", headers=auth)
        assert models.status_code == 200, models.text
        assert FAKE_MODEL in models.json().get("local-ai", []), models.text
        model_calls = [x for x in upstream.calls if x["path"] == "/v1/models"]
        assert model_calls
        assert all(x["headers"].get(lc.IDENTITY_HEADER.lower()) == "alice" for x in model_calls)

        def send() -> httpx.Response:
            return browser.post(
                "/api/agents/chat/local-ai",
                headers=auth,
                json={
                    "text": "hi",
                    "sender": "User",
                    "isCreatedByUser": True,
                    "parentMessageId": "00000000-0000-0000-0000-000000000000",
                    "conversationId": None,
                    "messageId": str(uuid.uuid4()),
                    "endpoint": "local-ai",
                    "endpointType": "custom",
                    "model": FAKE_MODEL,
                },
            )

        sent = send()
        deadline = time.monotonic() + 120
        while sent.status_code == 503 and time.monotonic() < deadline:  # "SERVER_NOT_READY"
            time.sleep(2)
            sent = send()
        assert sent.status_code < 400, (sent.text, res.logs(app_name, 60))
        try:
            wait_for(lambda: bool(upstream.completions()), 60, "a chat completion upstream")
        except pytest.fail.Exception:
            pytest.fail(f"no completion upstream: {sent.text}\n{res.logs(app_name, 80)}")
        call = upstream.completions()[0]
        assert call["headers"]["authorization"] == f"Bearer {upstream.token}"
        assert call["headers"][lc.IDENTITY_HEADER.lower()] == "alice"
        assert call["body"]["model"] == FAKE_MODEL

        # The end-session endpoint only ever redirects to the sign-out confirmation page.
        bye = idp.get(
            "/_auth/oidc/logout?post_logout_redirect_uri=https://evil.example/", extensions=ext
        )
        assert bye.headers["location"] == "/_auth/logout"
