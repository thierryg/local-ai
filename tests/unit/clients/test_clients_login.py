"""`local-ai clients login/logout/status`: profile files, hidden prompt, TOFU CA, error mapping.

No network: the fake backend (``clients_fakes.FakeBackend``) answers through an
``httpx.MockTransport``; TLS failures are simulated by raising the errors httpx raises.
"""

from __future__ import annotations

import io
import json
import ssl
import stat
from pathlib import Path
from typing import Any

import httpx
import pytest
from clients_fakes import MODEL, SECRET, TEST_CA_PEM, FakeBackend
from typer.testing import CliRunner

from local_ai_infra.cli import clients_user
from local_ai_infra.cli.main import app
from local_ai_infra.clients import login as login_mod
from local_ai_infra.clients.login import (
    LoginRequest,
    LoginService,
    chat_url_for,
    http_error,
    list_models,
    normalize_server,
)
from local_ai_infra.clients.profile import (
    ClientProfile,
    ProfilePaths,
    combined_bundle,
    fingerprint,
    load_profile,
    normalize_fingerprint,
    pem_certificates,
)
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    AbortedError,
    ExitCode,
    IntegrityError,
    NetworkError,
    PermissionDeniedError,
    UsageError,
)

PEM = TEST_CA_PEM
DER = ssl.PEM_cert_to_DER_cert(PEM.decode())
FP = fingerprint(DER)
SERVER = "https://ai.example.org:8443"


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class Backend(FakeBackend):
    """Fake API front + chat site serving ``/_auth/ca.pem``."""

    ca: bytes | None = PEM

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/_auth/ca.pem":
            self.requests.append(request)
            if self.ca is None:
                return httpx.Response(404)
            return httpx.Response(200, content=self.ca)
        return super().handle(request)


@pytest.fixture
def backend() -> Backend:
    return Backend()


def ctx_for(app_ctx: AppContext, *, interactive: bool) -> AppContext:
    return AppContext(
        console=app_ctx.console, paths=app_ctx.paths, runner=app_ctx.cmd, interactive=interactive
    )


def service(ctx: AppContext, home: Path, backend: FakeBackend) -> LoginService:
    return LoginService(ctx, home=home, environ={}, transport=backend.transport())


# -- pure helpers ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("ai.example.org", "https://ai.example.org:8443"),
        ("https://ai.example.org/", "https://ai.example.org:8443"),
        ("https://ai.example.org:9443/v1", "https://ai.example.org:9443"),
        ("10.0.0.5", "https://10.0.0.5:8443"),
        ("https://[fd00::1]", "https://[fd00::1]:8443"),
        ("http://127.0.0.1:8081", "http://127.0.0.1:8081"),
    ],
)
def test_normalize_server(given: str, expected: str) -> None:
    assert normalize_server(given) == expected


def test_normalize_server_rejects_garbage() -> None:
    for bad in ("", "ftp://host", "https://"):
        with pytest.raises(UsageError):
            normalize_server(bad)
    assert chat_url_for("https://ai.example.org:8443") == "https://ai.example.org"


def test_pem_and_fingerprint_rules() -> None:
    assert pem_certificates(PEM) == [DER]
    assert normalize_fingerprint(FP.replace(":", "").lower()) == FP
    assert normalize_fingerprint("sha256:" + FP) == FP
    with pytest.raises(IntegrityError):
        normalize_fingerprint("abcd")
    with pytest.raises(IntegrityError, match="no PEM"):
        pem_certificates(b"hello")
    with pytest.raises(IntegrityError, match="not a usable"):
        pem_certificates(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
    with pytest.raises(IntegrityError, match="private key"):
        pem_certificates(PEM + b"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")


def test_combined_bundle_keeps_system_roots(tmp_path: Path) -> None:
    roots = tmp_path / "roots.pem"
    roots.write_bytes(b"SYSTEM-ROOTS")
    bundle, source = combined_bundle(PEM, {"SSL_CERT_FILE": str(roots)})
    assert source == roots
    assert bundle.startswith(b"SYSTEM-ROOTS\n")
    assert bundle.rstrip().endswith(PEM.rstrip())


def test_profile_roundtrip_has_no_secret() -> None:
    profile = ClientProfile(
        server=SERVER,
        token_file="/h/.config/local-ai/token",  # noqa: S106 - a path
        ca_file='a"b',
    )
    text = profile.to_toml()
    assert ClientProfile.from_toml(text) == profile
    assert SECRET not in text


# -- error mapping ----------------------------------------------------------------------------
def response(status: int, **headers: str) -> httpx.Response:
    return httpx.Response(
        status, headers=headers, request=httpx.Request("GET", f"{SERVER}/v1/models")
    )


def test_http_errors_are_actionable() -> None:
    err = http_error(response(401), "token check")
    assert isinstance(err, PermissionDeniedError)
    assert "expired or revoked" in err.message
    assert "My account" in (err.hint or "")
    forbidden = http_error(response(403), "x")
    assert isinstance(forbidden, PermissionDeniedError)
    assert "disabled" in forbidden.message
    limited = http_error(response(429, **{"Retry-After": "30"}), "x")
    assert isinstance(limited, NetworkError)
    assert "retry after 30s" in limited.message


def raising(exc: Exception) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return httpx.MockTransport(handler)


def test_tls_errors_get_tls_hints() -> None:
    verify = httpx.ConnectError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate"
    )
    with pytest.raises(NetworkError) as caught:
        list_models(SERVER, SECRET, ca_file=None, transport=raising(verify))
    assert "TLS verification failed" in caught.value.message
    assert "--fetch-ca" in (caught.value.hint or "")
    with pytest.raises(NetworkError) as stored:
        list_models(SERVER, SECRET, ca_file=None, transport=raising(verify), timeout=1)
    assert stored.value.hint
    mismatch = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] Hostname mismatch")
    with pytest.raises(NetworkError) as name:
        list_models(SERVER, SECRET, ca_file=None, transport=raising(mismatch))
    assert "host name" in (name.value.hint or "")
    wrapped = httpx.ConnectError("handshake")
    wrapped.__cause__ = ssl.SSLCertVerificationError("certificate verify failed")
    with pytest.raises(NetworkError, match="TLS"):
        list_models(SERVER, SECRET, ca_file=None, transport=raising(wrapped))
    with pytest.raises(NetworkError, match="timeout"):
        list_models(SERVER, SECRET, ca_file=None, transport=raising(httpx.ReadTimeout("t")))
    with pytest.raises(NetworkError, match="cannot connect"):
        list_models(SERVER, SECRET, ca_file=None, transport=raising(httpx.ConnectError("refused")))


# -- login --------------------------------------------------------------------------------------
def test_login_prompt_is_hidden_and_files_are_private(
    app_ctx: AppContext,
    home: Path,
    backend: Backend,
    monkeypatch: pytest.MonkeyPatch,
    console_stream: io.StringIO,
) -> None:
    prompts: list[str] = []

    def fake_getpass(prompt: str) -> str:
        prompts.append(prompt)
        return SECRET + "\n"

    monkeypatch.setattr(login_mod, "PROMPT_SECRET", fake_getpass)
    ctx = ctx_for(app_ctx, interactive=True)
    result = service(ctx, home, backend).login(LoginRequest(server="ai.example.org"), None)
    assert prompts == ["API token: "]
    assert result.models == [MODEL]
    paths = ProfilePaths(home)
    assert paths.token.read_text() == SECRET + "\n"
    assert mode(paths.token) == 0o600
    assert mode(paths.profile) == 0o600
    assert mode(paths.directory) == 0o700
    profile = load_profile(paths)
    assert profile is not None
    assert profile.server == SERVER
    assert profile.token_file == str(paths.token)
    assert profile.ca_file is None
    assert SECRET not in paths.profile.read_text()
    assert SECRET not in console_stream.getvalue()
    assert backend.requests[-1].headers["authorization"] == f"Bearer {SECRET}"


def test_login_with_token_file_keeps_it_in_place(
    app_ctx: AppContext, home: Path, backend: Backend, tmp_path: Path
) -> None:
    token = tmp_path / "my-token"
    token.write_text(SECRET)
    token.chmod(0o644)
    result = service(app_ctx, home, backend).login(
        LoginRequest(server=SERVER, token_file=token), None
    )
    assert result.stored_token is False
    assert not ProfilePaths(home).token.exists()
    assert result.profile.token_file == str(token.resolve())
    assert any("chmod 600" in w for w in result.warnings)


def test_rejected_token_writes_nothing(app_ctx: AppContext, home: Path, backend: Backend) -> None:
    with pytest.raises(PermissionDeniedError, match="401"):
        service(app_ctx, home, backend).login(
            LoginRequest(server=SERVER, token_stdin="lai_wrong-token"),  # noqa: S106 - fake
            None,
        )
    assert not ProfilePaths(home).directory.exists() or not ProfilePaths(home).token.exists()
    assert not ProfilePaths(home).profile.exists()


def test_non_interactive_login_needs_a_token_source(
    app_ctx: AppContext, home: Path, backend: Backend
) -> None:
    with pytest.raises(UsageError, match="no token"):
        service(app_ctx, home, backend).login(LoginRequest(server=SERVER), None)


def test_plain_http_to_a_remote_host_is_refused(
    app_ctx: AppContext, home: Path, backend: Backend
) -> None:
    with pytest.raises(UsageError, match="plain http"):
        service(app_ctx, home, backend).login(
            LoginRequest(server="http://ai.example.org:8443", token_stdin=SECRET), None
        )


# -- fetch-ca (trust on first use) ------------------------------------------------------------
def test_fetch_ca_with_matching_fingerprint(
    app_ctx: AppContext, home: Path, backend: Backend
) -> None:
    result = service(app_ctx, home, backend).login(
        LoginRequest(server=SERVER, token_stdin=SECRET, fetch_ca=True, ca_fingerprint=FP), None
    )
    paths = ProfilePaths(home)
    assert paths.ca.read_bytes() == PEM
    assert mode(paths.ca) == 0o600
    assert PEM.strip() in paths.bundle.read_bytes()
    assert result.profile.ca_fingerprint == FP
    assert result.profile.ca_bundle == str(paths.bundle)
    ca_request = next(r for r in backend.requests if r.url.path == "/_auth/ca.pem")
    assert str(ca_request.url) == "https://ai.example.org/_auth/ca.pem"
    assert "authorization" not in ca_request.headers  # the token never goes to the CA route


def test_fetch_ca_mismatch_is_refused(app_ctx: AppContext, home: Path, backend: Backend) -> None:
    other = "AA:" * 31 + "AA"
    with pytest.raises(IntegrityError, match="does not match"):
        service(app_ctx, home, backend).login(
            LoginRequest(server=SERVER, token_stdin=SECRET, fetch_ca=True, ca_fingerprint=other),
            None,
        )
    assert not ProfilePaths(home).ca.exists()


def test_fetch_ca_needs_a_human_or_a_fingerprint(
    app_ctx: AppContext, home: Path, backend: Backend
) -> None:
    yes_ctx = AppContext(
        console=app_ctx.console,
        paths=app_ctx.paths,
        runner=app_ctx.cmd,
        interactive=False,
        assume_yes=True,
    )
    with pytest.raises(AbortedError, match="not confirmed"):
        service(yes_ctx, home, backend).login(
            LoginRequest(server=SERVER, token_stdin=SECRET, fetch_ca=True), None
        )


@pytest.mark.parametrize(("answer", "trusted"), [("yes\n", True), ("no\n", False)])
def test_fetch_ca_interactive_confirmation(  # noqa: PLR0917 - pytest fixtures
    app_ctx: AppContext,
    home: Path,
    backend: Backend,
    monkeypatch: pytest.MonkeyPatch,
    console_stream: io.StringIO,
    answer: str,
    trusted: bool,
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    ctx = ctx_for(app_ctx, interactive=True)
    request = LoginRequest(server=SERVER, token_stdin=SECRET, fetch_ca=True)
    if trusted:
        service(ctx, home, backend).login(request, None)
        assert ProfilePaths(home).ca.exists()
    else:
        with pytest.raises(AbortedError):
            service(ctx, home, backend).login(request, None)
        assert not ProfilePaths(home).ca.exists()
    assert FP in console_stream.getvalue()


def test_fetch_ca_404_explains(app_ctx: AppContext, home: Path, backend: Backend) -> None:
    backend.ca = None
    with pytest.raises(NetworkError, match="no CA published"):
        service(app_ctx, home, backend).login(
            LoginRequest(server=SERVER, token_stdin=SECRET, fetch_ca=True, ca_fingerprint=FP),
            None,
        )


def test_relogin_keeps_ca_and_model(app_ctx: AppContext, home: Path, backend: Backend) -> None:
    svc = service(app_ctx, home, backend)
    first = svc.login(
        LoginRequest(server=SERVER, token_stdin=SECRET, fetch_ca=True, ca_fingerprint=FP), None
    )
    first.profile.default_model = MODEL
    again = svc.login(LoginRequest(server=SERVER, token_stdin=SECRET), first.profile)
    assert again.profile.ca_file == first.profile.ca_file
    assert again.profile.default_model == MODEL


# -- logout -------------------------------------------------------------------------------------
def test_logout_removes_token_then_everything(
    app_ctx: AppContext, home: Path, backend: Backend
) -> None:
    svc = service(app_ctx, home, backend)
    svc.login(
        LoginRequest(server=SERVER, token_stdin=SECRET, fetch_ca=True, ca_fingerprint=FP), None
    )
    paths = ProfilePaths(home)
    done = svc.logout(forget=False)
    assert done == [f"removed {paths.token}"]
    assert paths.profile.exists()
    svc.logout(forget=True)
    assert not any(p.exists() for p in (paths.profile, paths.ca, paths.bundle, paths.token))


# -- CLI ------------------------------------------------------------------------------------------
@pytest.fixture
def cli(home: Path, fake_root: Path, backend: Backend, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(clients_user, "TRANSPORT_OVERRIDE", backend.transport())
    env = {"HOME": str(home), "LOCAL_AI_ROOT": str(fake_root), "NO_COLOR": "1"}

    def run(*args: str, stdin: str | None = None) -> Any:
        return CliRunner().invoke(app, list(args), env=env, input=stdin)

    return run


def test_cli_login_status_configure_logout(cli: Any, home: Path) -> None:
    result = cli(
        "--json",
        "clients",
        "login",
        "--server",
        "ai.example.org",
        "--token-stdin",
        "--fetch-ca",
        "--ca-fingerprint",
        FP.replace(":", ""),
        stdin=SECRET + "\n",
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["models"] == [MODEL]
    assert payload["ca_fingerprint"] == FP
    assert SECRET not in result.output

    status = cli("--json", "clients", "status")
    assert status.exit_code == 0, status.output
    assert json.loads(status.stdout)["models"] == [MODEL]

    # configure uses the stored server, token file and CA by default
    shown = cli("clients", "configure", "opencode", "--model", MODEL, "--print")
    assert shown.exit_code == 0, shown.output
    assert "https://ai.example.org:8443/v1" in shown.output
    assert f"NODE_EXTRA_CA_CERTS={ProfilePaths(home).ca}" in shown.output
    aider = cli("clients", "env", "aider", "--model", MODEL)
    assert f"SSL_CERT_FILE={ProfilePaths(home).bundle}" in aider.output
    assert "OPENAI_API_BASE=https://ai.example.org:8443/v1" in aider.output

    out = cli("clients", "logout", "--forget")
    assert out.exit_code == 0, out.output
    assert "stays VALID" in out.output
    assert not ProfilePaths(home).profile.exists()
    after = cli("clients", "status")
    assert after.exit_code == ExitCode.PRECHECK


def test_cli_login_bad_token_exit_code(cli: Any, home: Path) -> None:
    result = cli("clients", "login", "-s", SERVER, "--token-stdin", stdin="lai_nope\n")
    assert result.exit_code == ExitCode.PERMISSION
    assert "My account" in result.output
    assert not ProfilePaths(home).profile.exists()
