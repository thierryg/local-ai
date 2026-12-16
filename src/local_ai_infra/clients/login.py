"""``local-ai clients login`` / ``logout``: connect a workstation to the local AI server.

The credential is a **personal API token** created by the user on the chat "My account"
page (``/_auth/account``). The API front (``https://<host>:<server.api_port>/v1``) checks it
on every request: token active and not expired, owner enabled, owner's allowed models.

Login steps (nothing is written before the server accepted the token):

1. normalize the server URL (``https://`` and port 8443 by default, ``/v1`` stripped);
2. trust: system roots, ``--ca-file`` or ``--fetch-ca`` (trust on first use: the downloaded
   CA is accepted only after the user confirmed its SHA-256 fingerprint);
3. token: ``--token-file``, ``--token-stdin`` or a hidden prompt (no echo, never in argv
   or shell history);
4. ``GET /v1/models`` with the token: lists the models the account may use; 401, 403, 429,
   TLS and network failures are reported with an actionable hint;
5. write ``~/.config/local-ai/{client.toml,token,ca.pem,ca-bundle.pem}`` (0600, dir 0700).
"""

from __future__ import annotations

import getpass
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

from local_ai_infra.clients.profile import (
    ClientProfile,
    ProfilePaths,
    combined_bundle,
    fingerprint,
    loose_permissions,
    normalize_fingerprint,
    pem_certificates,
    tls_context,
    write_private,
)
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    AbortedError,
    IntegrityError,
    NetworkError,
    PermissionDeniedError,
    PrecheckError,
    UsageError,
)

DEFAULT_API_PORT = 8443
CA_PATH = "/_auth/ca.pem"
MAX_TOKEN_BYTES = 4096
TOKEN_PREFIX = "lai_"  # noqa: S105 - the public prefix of personal tokens, not a secret

#: Test hook and seam for the hidden prompt (``getpass`` reads /dev/tty, never echoes).
PROMPT_SECRET: Callable[[str], str] = getpass.getpass


def _host_port(netloc: str) -> tuple[str, int | None]:
    parts = urlsplit(f"//{netloc}")
    return parts.hostname or "", parts.port


def normalize_server(url: str, default_port: int = DEFAULT_API_PORT) -> str:
    """``host`` -> ``https://host:8443``; keeps an explicit scheme/port; strips ``/v1``."""
    text = url.strip()
    if not text:
        raise UsageError("empty server address", hint="example: --server https://ai.example.org")
    if "://" not in text:
        text = f"https://{text}"
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UsageError(f"not an http(s) server address: {url!r}")
    try:
        port = parts.port
    except ValueError as exc:
        raise UsageError(f"invalid port in {url!r}") from exc
    host = parts.hostname
    try:
        if ip_address(host).version == 6:
            host = f"[{host}]"
    except ValueError:
        pass
    netloc = f"{host}:{port or default_port}"
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[: -len("/v1")]
    return urlunsplit((parts.scheme, netloc, path, "", ""))


def chat_url_for(server: str) -> str:
    """Default chat site of a server: same host, port 443 (``chat.public_port`` default)."""
    host = urlsplit(server).netloc.rsplit(":", 1)[0]
    return f"https://{host}"


def is_loopback(server: str) -> bool:
    host = (urlsplit(server).hostname or "").strip("[]")
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


# -- errors -------------------------------------------------------------------------------
def _tls_problem(exc: BaseException) -> str | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        text = str(current)
        if isinstance(current, ssl.SSLCertVerificationError) or "CERTIFICATE_VERIFY_FAILED" in (
            text
        ):
            return text
        if isinstance(current, ssl.SSLError) or ("SSL" in text and "handshake" in text.lower()):
            return text
        current = current.__cause__ or current.__context__
    return None


def tls_hint(detail: str, *, ca_known: bool) -> str:
    lowered = detail.lower()
    if "hostname mismatch" in lowered or "doesn't match" in lowered or "not valid for" in lowered:
        return (
            "the certificate does not cover this host name: use exactly the server name shown on "
            "the chat 'My account' page (or given by your administrator)"
        )
    if "expired" in lowered:
        return "the server certificate has expired: tell your administrator"
    if ca_known:
        return (
            "the stored CA does not match the server certificate (CA rotated, or wrong server): "
            "run `local-ai clients login --fetch-ca` again and check the fingerprint with your "
            "administrator"
        )
    return (
        "the server uses a certificate your system does not trust (TLS mode 'internal'): "
        "re-run with --fetch-ca (you will confirm the CA fingerprint shown on 'My account') or "
        "--ca-file FILE"
    )


def http_error(response: httpx.Response, what: str) -> Exception:
    """Map an API front refusal to an error with an actionable hint."""
    status = response.status_code
    if status == 401:
        return PermissionDeniedError(
            f"{what}: the server rejected the token (401: unknown, expired or revoked)",
            hint="create a new personal token on the chat 'My account' page, then run "
            "`local-ai clients login` again",
        )
    if status == 403:
        return PermissionDeniedError(
            f"{what}: access refused (403: account disabled, or no model allowed for it)",
            hint="ask your administrator to enable your account or allow a model",
        )
    if status == 429:
        retry = response.headers.get("retry-after")
        return NetworkError(
            f"{what}: rate limited (429)" + (f", retry after {retry}s" if retry else ""),
            hint="wait and retry; ask your administrator if the limit is too low",
        )
    if status == 404:
        return NetworkError(
            f"{what}: {response.request.url} not found (404)",
            hint="check the server address and API port (default 8443): this is the API "
            "front, not the chat page",
        )
    return NetworkError(f"{what}: HTTP {status}", hint="retry later or contact your administrator")


def network_error(exc: httpx.HTTPError, what: str, *, ca_known: bool) -> Exception:
    tls = _tls_problem(exc)
    if tls is not None:
        return NetworkError(
            f"{what}: TLS verification failed ({tls})", hint=tls_hint(tls, ca_known=ca_known)
        )
    if isinstance(exc, httpx.TimeoutException):
        return NetworkError(
            f"{what}: timeout",
            hint="check the address, the API port (default 8443) and any firewall or proxy "
            "(HTTPS_PROXY / NO_PROXY)",
        )
    return NetworkError(
        f"{what}: cannot connect ({exc})",
        hint="check the address and port, your VPN/LAN access, and HTTPS_PROXY / NO_PROXY",
    )


# -- network ------------------------------------------------------------------------------
def _client(
    verify: ssl.SSLContext | bool, transport: httpx.BaseTransport | None, timeout: float
) -> httpx.Client:
    return httpx.Client(
        verify=verify, transport=transport, timeout=timeout, follow_redirects=False, trust_env=True
    )


def list_models(
    server: str,
    token: str,
    *,
    ca_file: Path | None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 20.0,
) -> list[str]:
    """``GET /v1/models`` with the token; the IDs the account may use."""
    url = f"{server}/v1/models"
    try:
        with _client(tls_context(ca_file), transport, timeout) as client:
            response = client.get(url, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise network_error(exc, "token check", ca_known=ca_file is not None) from exc
    if response.status_code != 200:
        raise http_error(response, "token check")
    try:
        data = response.json().get("data", [])
        return sorted({str(item["id"]) for item in data if isinstance(item, dict)})
    except (ValueError, AttributeError, KeyError) as exc:
        raise NetworkError(
            "token check: the answer of /v1/models is not an OpenAI model list",
            hint="check the address: it must be the API front (default port 8443)",
        ) from exc


def download_ca(
    url: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 20.0
) -> bytes:
    """Fetch the CA certificate WITHOUT verifying TLS (it is what we are bootstrapping).

    Safe only because the caller makes the user confirm the fingerprint out of band."""
    try:
        with _client(False, transport, timeout) as client:
            response = client.get(url)
    except httpx.HTTPError as exc:
        raise network_error(exc, f"CA download from {url}", ca_known=False) from exc
    if response.status_code == 404:
        raise NetworkError(
            f"{url}: no CA published (404)",
            hint="the server is not in TLS mode 'internal' (no --fetch-ca needed), or the CA "
            "route is not enabled: ask your administrator for the CA file (--ca-file)",
        )
    if response.status_code != 200:
        raise http_error(response, "CA download")
    return response.content


# -- login --------------------------------------------------------------------------------
@dataclass
class LoginRequest:
    server: str
    token_file: Path | None = None
    token_stdin: str | None = None
    ca_file: Path | None = None
    fetch_ca: bool = False
    chat_url: str | None = None
    ca_fingerprint: str | None = None
    verify: bool = True


@dataclass
class LoginResult:
    profile: ClientProfile
    models: list[str] = field(default_factory=list)
    stored_token: bool = False
    written: list[Path] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def validate_token(text: str) -> str:
    token = text.strip()
    if not token:
        raise UsageError("empty token")
    if len(token.encode()) > MAX_TOKEN_BYTES or any(c.isspace() for c in token):
        raise UsageError("this does not look like an API token (spaces or too long)")
    return token


class LoginService:
    def __init__(
        self,
        ctx: AppContext,
        *,
        home: Path,
        environ: Mapping[str, str],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.ctx = ctx
        self.paths = ProfilePaths(home)
        self.environ = environ
        self.transport = transport

    # -- trust ----------------------------------------------------------------------------
    def obtain_ca(self, request: LoginRequest, server: str) -> bytes | None:
        """CA PEM bytes to trust (``None``: system roots only)."""
        if request.ca_file is not None and request.fetch_ca:
            raise UsageError("use either --ca-file or --fetch-ca, not both")
        if request.ca_file is not None:
            try:
                data = request.ca_file.read_bytes()
            except OSError as exc:
                raise PrecheckError(f"cannot read {request.ca_file}: {exc.strerror}") from exc
            pem_certificates(data)
            return data
        if not request.fetch_ca:
            return None
        url = (request.chat_url or chat_url_for(server)).rstrip("/") + CA_PATH
        console = self.ctx.console
        console.step(f"downloading the server CA from {url} (not verified yet)")
        data = download_ca(url, transport=self.transport)
        ders = pem_certificates(data)
        prints = [fingerprint(der) for der in ders]
        self.confirm_fingerprint(prints, request.ca_fingerprint)
        return data

    def confirm_fingerprint(self, prints: list[str], expected: str | None) -> None:
        """Trust on first use: the user must match the fingerprint against a trusted source.

        ``--yes`` is NOT enough: either ``--ca-fingerprint`` matches, or an interactive user
        answers ``yes`` after comparing."""
        console = self.ctx.console
        console.heading("Certificate authority of the server (trust on first use)")
        for value in prints:
            console.info(f"SHA-256 fingerprint: {value}")
        if expected is not None:
            wanted = normalize_fingerprint(expected)
            if wanted not in prints:
                raise IntegrityError(
                    "the downloaded CA does not match --ca-fingerprint: NOT trusted",
                    hint="someone may be intercepting the connection, or the CA changed: "
                    "contact your administrator before going further",
                )
            console.ok("fingerprint matches --ca-fingerprint")
            return
        console.info(
            "Compare it with the fingerprint shown on the chat 'My account' page (only if your "
            "browser already trusts the server) or given by your administrator (invitation "
            "e-mail, phone, ticket)."
        )
        if self.ctx.dry_run:
            console.dry("would ask to confirm the fingerprint")
            return
        if not self.ctx.interactive:
            raise AbortedError(
                "CA fingerprint not confirmed (non-interactive)",
                hint="pass --ca-fingerprint SHA256 (from your administrator), or --ca-file FILE",
            )
        console.rich.print("[warn]?[/warn] Does it match exactly? Type 'yes' to trust it: ", end="")
        import sys  # noqa: PLC0415 - stdin read only on this interactive path

        if sys.stdin.readline().strip().lower() not in ("yes", "y"):
            raise AbortedError("CA not trusted: fingerprint not confirmed")

    # -- token ----------------------------------------------------------------------------
    def read_token(self, request: LoginRequest) -> tuple[str, Path | None]:
        """``(token, user file or None)``; ``None`` means the token is stored by us."""
        if request.token_file is not None:
            try:
                text = request.token_file.read_text(encoding="utf-8")
            except OSError as exc:
                raise PrecheckError(f"cannot read {request.token_file}: {exc.strerror}") from exc
            return validate_token(text), request.token_file.expanduser().resolve()
        if request.token_stdin is not None:
            return validate_token(request.token_stdin), None
        if not self.ctx.interactive:
            raise UsageError(
                "no token given in non-interactive mode",
                hint="use --token-file FILE (mode 0600) or --token-stdin",
            )
        self.ctx.console.info(
            "Paste your personal API token (created on the chat 'My account' page). "
            "Input is hidden."
        )
        return validate_token(PROMPT_SECRET("API token: ")), None

    # -- main -----------------------------------------------------------------------------
    def login(self, request: LoginRequest, previous: ClientProfile | None) -> LoginResult:
        console = self.ctx.console
        server = normalize_server(request.server)
        result = LoginResult(ClientProfile(server=server))
        if server.startswith("http://") and not is_loopback(server):
            raise UsageError(
                f"{server}: refusing to send a token over plain http to a remote host",
                hint="use https://host:8443 (the API front always serves TLS)",
            )
        ca_pem = self.obtain_ca(request, server)
        token, user_file = self.read_token(request)
        if not token.startswith(TOKEN_PREFIX):
            result.warnings.append(
                f"the token does not start with '{TOKEN_PREFIX}' (personal tokens do): "
                "is it the right value?"
            )
        if user_file is not None and loose_permissions(user_file):
            result.warnings.append(
                f"{user_file} is readable by other users: run `chmod 600 {user_file}`"
            )
        # Verify with a temporary CA file: nothing is stored before the server said yes.
        ca_check: Path | None = None
        if ca_pem is not None:
            ca_check = self.paths.directory / ".ca-check.pem"
            if not self.ctx.dry_run:
                write_private(ca_check, ca_pem)
        try:
            if request.verify and not self.ctx.dry_run:
                console.step(f"checking the token against {server}/v1/models")
                result.models = list_models(
                    server, token, ca_file=ca_check, transport=self.transport
                )
                console.ok(
                    f"token accepted: {len(result.models)} model(s) available to your account"
                )
            elif not request.verify:
                result.warnings.append("token NOT verified (--no-verify)")
        finally:
            if ca_check is not None:
                ca_check.unlink(missing_ok=True)
        self._store(result, token, user_file, ca_pem, previous)
        return result

    def _store(
        self,
        result: LoginResult,
        token: str,
        user_file: Path | None,
        ca_pem: bytes | None,
        previous: ClientProfile | None,
    ) -> None:
        profile = result.profile
        paths = self.paths
        profile.default_model = previous.default_model if previous else None
        if previous is not None and previous.server != profile.server:
            profile.default_model = None
        writes: list[tuple[Path, bytes]] = []
        if user_file is None:
            writes.append((paths.token, (token + "\n").encode()))
            profile.token_file = str(paths.token)
            result.stored_token = True
        else:
            profile.token_file = str(user_file)
        if ca_pem is not None:
            bundle, source = combined_bundle(ca_pem, self.environ)
            writes += [(paths.ca, ca_pem), (paths.bundle, bundle)]
            profile.ca_file = str(paths.ca)
            profile.ca_bundle = str(paths.bundle)
            profile.ca_fingerprint = fingerprint(pem_certificates(ca_pem)[0])
            if source is None:
                result.warnings.append("no system CA bundle found: ca-bundle.pem holds the CA only")
        elif previous is not None and previous.server == profile.server and previous.ca_file:
            # Re-login to the same server without CA options keeps the trusted CA.
            profile.ca_file = previous.ca_file
            profile.ca_bundle = previous.ca_bundle
            profile.ca_fingerprint = previous.ca_fingerprint
        profile.updated = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        writes.append((paths.profile, profile.to_toml().encode()))
        for path, data in writes:
            if self.ctx.dry_run:
                self.ctx.console.dry(f"would write {path} (mode 0600)")
                continue
            write_private(path, data)
            result.written.append(path)

    def logout(self, *, forget: bool) -> list[str]:
        """Remove the stored token; ``forget`` also removes client.toml and the CA files."""
        from local_ai_infra.clients.profile import load_profile  # noqa: PLC0415

        paths = self.paths
        done: list[str] = []
        profile = load_profile(paths)
        targets = [paths.token]
        if forget:
            targets += [paths.profile, paths.ca, paths.bundle]
        for path in targets:
            if not path.exists():
                continue
            if self.ctx.dry_run:
                self.ctx.console.dry(f"would remove {path}")
            else:
                path.unlink()
            done.append(f"removed {path}")
        if profile is not None and profile.token_file and profile.token_file != str(paths.token):
            done.append(f"kept {profile.token_file} (your own file: delete it yourself if needed)")
        return done
