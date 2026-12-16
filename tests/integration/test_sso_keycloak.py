"""Live single sign-on against a real Keycloak (integration).

* Keycloak: official image ``quay.io/keycloak/keycloak`` pinned by digest (below), dev mode
  (``start-dev``, HTTP on loopback, host networking) with a realm imported at start: a
  confidential client for the chat (PKCE S256, back-channel logout URL, groups and realm-role
  mappers in the ID token), a service-account client for the pull synchronization
  (``view-users``, ``view-clients``, default client scope ``kc-admin-api``, required since
  Keycloak 26.8.2 for Admin API tokens), a test-driver client (``manage-users``), a user in the
  ``staff`` group with the ``power`` realm role.
* The real chat service (``webchat.server.build_state`` + uvicorn on loopback); the browser
  is driven with httpx (Keycloak login form posted like a browser would).
* Asserted: JIT provisioning, group mapping (group and role), ``/_auth/verify`` headers,
  RP-initiated logout, back-channel logout (Keycloak calls the chat service), pull sync
  disabling a user disabled in Keycloak, and that sync errors change nothing.

Containers are named ``localai-sso-test-*`` and always removed (also on failure); nothing else
is pruned. Needs docker or podman and network access to pull the image (once).

Run: ``pytest -m integration tests/integration/test_sso_keycloak.py``.
"""

from __future__ import annotations

import contextlib
import html
import json
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")
pytest.importorskip("uvicorn")
pytest.importorskip("cryptography")

import httpx
import uvicorn

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import ChatSettings, SsoSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webchat.app import create_app
from local_ai_infra.webchat.server import build_state
from local_ai_infra.webchat.sso_sync import run_sync
from local_ai_infra.webchat.users import ChatUserStore

pytestmark = pytest.mark.integration

# Keycloak 26.8.3, multi-arch index digest of quay.io/keycloak/keycloak:26.8.3 (also "26.8" and
# "latest" at the time), recorded 2026-12-15 from the quay.io tag API.
KEYCLOAK_VERSION = "26.8.3"
KEYCLOAK_IMAGE = (
    "quay.io/keycloak/keycloak@sha256:"
    "d4b6ba7b426d96b94d4b47d631d6eaa435c86a4857785491522aec92c51bc222"
)
CONTAINER_PREFIX = "localai-sso-test-"
REALM = "localai"
CHAT_SECRET = "chat-client-secret-0123456789abcdef"  # noqa: S105 - test fixture
SYNC_SECRET = "sync-client-secret-0123456789abcdef"  # noqa: S105 - test fixture
DRIVER_SECRET = "driver-secret-0123456789abcdef"  # noqa: S105 - test fixture
USER_PASSWORD = "ada-keycloak-passphrase-42"  # noqa: S105 - test fixture
REFRESH_RE = re.compile(r'http-equiv="refresh" content="0;url=([^"]+)"')
FORM_RE = re.compile(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', re.S)
CSRF_RE = re.compile(r'name="csrf-token" content="([^"]+)"|name="csrf_token" value="([^"]+)"')


def engine() -> str | None:
    for name in ("podman", "docker"):
        path = shutil.which(name)
        if (
            path
            and subprocess.run([path, "info"], capture_output=True, check=False).returncode == 0
        ):
            return path
    return None


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def realm(chat_port: int) -> dict[str, Any]:
    chat = f"http://127.0.0.1:{chat_port}"
    id_token = {
        "id.token.claim": "true",
        "access.token.claim": "true",
        "userinfo.token.claim": "true",
    }
    return {
        "realm": REALM,
        "enabled": True,
        "sslRequired": "none",
        "groups": [{"name": "staff"}, {"name": "visitors"}],
        "roles": {"realm": [{"name": "power"}]},
        "clients": [
            {
                "clientId": "local-ai-chat",
                "enabled": True,
                "protocol": "openid-connect",
                "publicClient": False,
                "secret": CHAT_SECRET,
                "clientAuthenticatorType": "client-secret",
                "standardFlowEnabled": True,
                "directAccessGrantsEnabled": False,
                "redirectUris": [f"{chat}/_auth/sso/callback"],
                "webOrigins": [],
                "frontchannelLogout": False,
                "attributes": {
                    "pkce.code.challenge.method": "S256",
                    "backchannel.logout.url": f"{chat}/_auth/sso/backchannel-logout",
                    "backchannel.logout.session.required": "true",
                    "post.logout.redirect.uris": f"{chat}/_auth/login",
                },
                "protocolMappers": [
                    {
                        "name": "groups",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-group-membership-mapper",
                        "config": {"full.path": "true", "claim.name": "groups", **id_token},
                    },
                    {
                        "name": "realm roles in ID token",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-usermodel-realm-role-mapper",
                        "config": {
                            "multivalued": "true",
                            "claim.name": "realm_access.roles",
                            "jsonType.label": "String",
                            **id_token,
                        },
                    },
                ],
            },
            {
                "clientId": "local-ai-sync",
                "enabled": True,
                "publicClient": False,
                "secret": SYNC_SECRET,
                "standardFlowEnabled": False,
                "directAccessGrantsEnabled": False,
                "serviceAccountsEnabled": True,
                # Keycloak >= 26.8.2: Admin API tokens need the kc-admin-api audience.
                "defaultClientScopes": ["basic", "roles", "kc-admin-api"],
            },
            {
                "clientId": "test-driver",
                "enabled": True,
                "publicClient": False,
                "secret": DRIVER_SECRET,
                "standardFlowEnabled": False,
                "directAccessGrantsEnabled": False,
                "serviceAccountsEnabled": True,
                # Keycloak >= 26.8.2: Admin API tokens need the kc-admin-api audience.
                "defaultClientScopes": ["basic", "roles", "kc-admin-api"],
            },
        ],
        "users": [
            {
                "username": "ada",
                "enabled": True,
                "email": "ada@example.org",
                "emailVerified": True,
                "firstName": "Ada",
                "lastName": "Lovelace",
                "credentials": [{"type": "password", "value": USER_PASSWORD, "temporary": False}],
                "groups": ["/staff"],
                "realmRoles": ["power", f"default-roles-{REALM}"],
            },
            {
                "username": "service-account-local-ai-sync",
                "enabled": True,
                "serviceAccountClientId": "local-ai-sync",
                "clientRoles": {"realm-management": ["view-users", "view-clients"]},
            },
            {
                "username": "service-account-test-driver",
                "enabled": True,
                "serviceAccountClientId": "test-driver",
                "clientRoles": {"realm-management": ["manage-users", "view-users"]},
            },
        ],
    }


@contextlib.contextmanager
def keycloak(chat_port: int) -> Iterator[str]:
    """Run Keycloak; yield its base URL; always remove the container."""
    tool = engine()
    if tool is None:
        pytest.skip("no working podman or docker")
    port = free_port()
    mgmt = free_port()
    name = f"{CONTAINER_PREFIX}{uuid.uuid4().hex[:10]}"
    with tempfile.TemporaryDirectory(prefix="localai-sso-test-") as tmp:
        import_dir = Path(tmp) / "import"
        import_dir.mkdir()
        import_dir.chmod(0o755)
        realm_file = import_dir / f"{REALM}-realm.json"
        realm_file.write_text(json.dumps(realm(chat_port)), encoding="utf-8")
        realm_file.chmod(0o644)
        create = [
            tool,
            "create",
            "--name",
            name,
            "--network",
            "host",
            "-e",
            "KC_BOOTSTRAP_ADMIN_USERNAME=admin",
            "-e",
            "KC_BOOTSTRAP_ADMIN_PASSWORD=" + uuid.uuid4().hex,
            KEYCLOAK_IMAGE,
            "start-dev",
            "--import-realm",
            f"--http-port={port}",
            "--http-host=127.0.0.1",
            f"--http-management-port={mgmt}",
            "--hostname-strict=false",
        ]
        try:
            subprocess.run(create, check=True, capture_output=True, timeout=600)
            # The import directory does not exist in the image: copy the whole directory.
            subprocess.run(
                [tool, "cp", str(import_dir), f"{name}:/opt/keycloak/data/import"],
                check=True,
                capture_output=True,
                timeout=60,
            )
            subprocess.run([tool, "start", name], check=True, capture_output=True, timeout=60)
            base = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 240
            while True:
                with contextlib.suppress(httpx.HTTPError):
                    probe = httpx.get(
                        f"{base}/realms/{REALM}/.well-known/openid-configuration", timeout=5
                    )
                    if probe.status_code == 200:
                        break
                if time.monotonic() > deadline:
                    logs = subprocess.run(
                        [tool, "logs", "--tail", "60", name],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    raise RuntimeError("Keycloak did not start:\n" + logs.stdout + logs.stderr)
                time.sleep(1)
            yield base
        finally:
            subprocess.run([tool, "rm", "-f", name], capture_output=True, check=False, timeout=120)


class Server:
    """uvicorn in a thread (stopped on exit)."""

    def __init__(self, app: Any, port: int) -> None:
        config = uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> Server:
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=15)


class Browser:
    """Two cookie jars: the chat service's (httpx) and Keycloak's (kept by hand, because
    Keycloak marks its cookies ``Secure`` on loopback, which a browser accepts over
    ``http://127.0.0.1`` as a secure context but ``http.cookiejar`` does not)."""

    def __init__(self, chat: str) -> None:
        self.chat = httpx.Client(base_url=chat, timeout=30)
        self.idp = httpx.Client(timeout=30)
        self.idp_cookies: dict[str, str] = {}

    def idp_request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        cookie = "; ".join(f"{k}={v}" for k, v in self.idp_cookies.items())
        response = self.idp.request(method, url, headers={"Cookie": cookie}, **kwargs)
        for header in response.headers.get_list("set-cookie"):
            parsed: SimpleCookie = SimpleCookie()
            parsed.load(header)
            for key, morsel in parsed.items():
                if morsel["max-age"] == "0" or not morsel.value:
                    self.idp_cookies.pop(key, None)
                else:
                    self.idp_cookies[key] = morsel.value
        return response

    def sso_login(self, password: str = USER_PASSWORD, next_path: str = "/") -> httpx.Response:
        start = self.chat.get("/_auth/sso/start", params={"next": next_path})
        assert start.status_code == 303, start.text
        page = self.idp_request("GET", start.headers["location"])
        if page.status_code == 200:  # login form (no IdP session yet)
            match = FORM_RE.search(page.text)
            assert match, page.text[:2000]
            page = self.idp_request(
                "POST",
                html.unescape(match.group(1)),
                data={"username": "ada", "password": password, "credentialId": ""},
            )
        assert page.status_code == 302, page.text[:2000]
        callback = page.headers["location"]
        assert callback.startswith(str(self.chat.base_url).rstrip("/") + "/_auth/sso/callback")
        return self.chat.get(callback)

    def close(self) -> None:
        self.chat.close()
        self.idp.close()


def driver_token(base: str) -> str:
    response = httpx.post(
        f"{base}/realms/{REALM}/protocol/openid-connect/token",
        data={"grant_type": "client_credentials"},
        auth=("test-driver", DRIVER_SECRET),
        timeout=30,
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


def admin(base: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
    headers = {"Authorization": f"Bearer {driver_token(base)}"}
    response = httpx.request(
        method, f"{base}/admin/realms/{REALM}{path}", headers=headers, timeout=30, **kwargs
    )
    assert response.status_code < 300, response.text
    return response


def wait_until(check: Any, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.3)
    return False


def csrf_of(text: str) -> str:
    match = CSRF_RE.search(text)
    assert match, text[:500]
    return match.group(1) or match.group(2)


def test_keycloak_end_to_end(app_ctx: AppContext) -> None:  # noqa: PLR0915 - one scenario
    paths = app_ctx.paths
    store = ChatUserStore(paths)
    with app_ctx.transaction("t") as tx:
        store.create_group(tx, "chat-users")
        store.create_group(tx, "power")
    secrets = paths.etc / "secrets"
    secrets.mkdir(parents=True, exist_ok=True)
    (secrets / "chat-sso-client-secret").write_text(CHAT_SECRET + "\n")
    (secrets / "chat-sso-sync-secret").write_text(SYNC_SECRET + "\n")
    chat_port = free_port()
    chat_base = f"http://127.0.0.1:{chat_port}"

    with keycloak(chat_port) as kc:
        issuer = f"{kc}/realms/{REALM}"
        sso = SsoSettings(
            enabled=True,
            issuer=issuer,
            client_id="local-ai-chat",
            display_name="Keycloak",
            base_url=chat_base,
            allow_insecure_loopback=True,
            roles_claim="realm_access.roles",
            group_mapping={"staff": ("chat-users",), "role:power": ("power",)},
            provisioning="jit+pull",
            sync={"adapter": "keycloak", "client_id": "local-ai-sync"},  # type: ignore[arg-type]
        )
        chat = ChatSettings(
            enabled=True, internal_port=chat_port, frontend_port=free_port(), sso=sso
        )
        state = build_state(
            app_ctx,
            chat=chat,
            web=WebSettings(),
            api_url="http://127.0.0.1:9",
            session_key=b"sso-live-session-key-0123456789ab",
            dev=True,
        )
        with Server(create_app(state), chat_port):
            browser = Browser(chat_base)
            try:
                # -- login page and PKCE authorization request
                assert "Sign in with Keycloak" in browser.chat.get("/_auth/login").text
                start = browser.chat.get("/_auth/sso/start")
                query = parse_qs(urlsplit(start.headers["location"]).query)
                assert query["code_challenge_method"] == ["S256"]
                assert start.headers["location"].startswith(
                    issuer + "/protocol/openid-connect/auth"
                )

                # -- full browser flow, JIT provisioning, group mapping, verify headers
                done = browser.sso_login(next_path="/c/0123456789abcdef01234567")
                assert done.status_code == 200, done.text[:2000]
                target = REFRESH_RE.search(done.text)
                assert target is not None
                assert target.group(1) == "/c/0123456789abcdef01234567"
                verify = browser.chat.get("/_auth/verify", headers={"X-Local-AI-User": "mallory"})
                assert verify.status_code == 200
                assert verify.headers["x-local-ai-user"] == "ada"
                assert verify.headers["x-local-ai-email"] == "ada@example.org"
                user = store.get("ada")
                assert user is not None
                assert user.is_sso
                assert user.groups == ["chat-users", "power"]
                assert user.external_id is not None
                kc_user = admin(kc, "GET", "/users", params={"username": "ada", "exact": "true"})
                kc_id = kc_user.json()[0]["id"]
                assert user.external_id == f"{issuer}#{kc_id}"  # sub is the Keycloak user id
                audit = (paths.logs / "chat-audit.log").read_text()
                assert '"provisioning": "created"' in audit
                assert CHAT_SECRET not in audit
                assert "eyJ" not in audit

                # -- RP-initiated logout: chat session ended, then the Keycloak session
                account = browser.chat.get("/_auth/account")
                out = browser.chat.post("/_auth/logout", data={"csrf_token": csrf_of(account.text)})
                assert out.status_code == 200
                assert browser.chat.get("/_auth/verify").status_code == 401
                handle = REFRESH_RE.search(out.text)
                assert handle is not None
                to_idp = browser.chat.get(html.unescape(handle.group(1)))
                assert to_idp.status_code == 303
                assert to_idp.headers["location"].startswith(issuer)
                back = browser.idp_request("GET", to_idp.headers["location"])
                assert back.status_code == 302, back.text[:2000]
                assert back.headers["location"] == f"{chat_base}/_auth/login"
                # The IdP session is gone: a new sign-in shows the login form again.
                start = browser.chat.get("/_auth/sso/start")
                assert browser.idp_request("GET", start.headers["location"]).status_code == 200

                # -- back-channel logout: Keycloak calls the chat service
                assert browser.sso_login().status_code == 200
                assert browser.chat.get("/_auth/verify").status_code == 200
                admin(kc, "POST", f"/users/{kc_id}/logout")
                assert wait_until(lambda: browser.chat.get("/_auth/verify").status_code == 401)
                audit = (paths.logs / "chat-audit.log").read_text()
                assert '"chat.sso.backchannel_logout"' in audit

                # -- pull sync: errors change nothing, then a user disabled in Keycloak
                bad = sso.model_copy(
                    update={"sync": sso.sync.model_copy(update={"client_id": "nope"})}
                )
                report = run_sync(app_ctx, bad)
                assert not report["ok"]
                after = store.get("ada")
                assert after is not None
                assert not after.disabled
                assert browser.sso_login().status_code == 200
                admin(kc, "PUT", f"/users/{kc_id}", json={"enabled": False})
                report = run_sync(app_ctx, sso, trigger="cli")
                assert report["ok"], report
                assert [(c["user"], c["change"]) for c in report["changes"]] == [
                    ("ada", "disabled")
                ]
                after = store.get("ada")
                assert after is not None
                assert after.disabled
                assert after.idp_disabled
                assert browser.chat.get("/_auth/verify").status_code == 401
                # Re-enabled in Keycloak: the next sync lifts the IdP's own decision.
                admin(kc, "PUT", f"/users/{kc_id}", json={"enabled": True})
                report = run_sync(app_ctx, sso, trigger="cli")
                assert report["changes"][0]["change"] == "reenabled"
                assert browser.sso_login().status_code == 200
            finally:
                browser.close()
