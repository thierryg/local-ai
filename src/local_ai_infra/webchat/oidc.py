"""Minimal OpenID Connect provider served by ``local-ai-chat.service`` (LibreChat login).

Why: LibreChat has no trusted-header / reverse-proxy authentication (its documented methods
are e-mail, LDAP, OAuth2 social logins, OpenID Connect, SAML and passkeys;
``docs/research/chat-frontends.md``). Decision C-2 says the chat service owns the login, so
LibreChat is configured as an OpenID Connect *client* of the chat service, with its own
e-mail login and registration disabled and ``OPENID_AUTO_REDIRECT=true``. The browser only
ever sees the chat service's login page; no password reaches LibreChat.

Scope, deliberately small (Authorization Code flow only):

* ``GET  <issuer>/.well-known/openid-configuration`` and ``GET <issuer>/jwks``
* ``GET  <issuer>/authorize``: needs a valid chat session (else redirect to the login page
  with ``next`` = this request); PKCE ``S256`` supported, ``plain`` refused.
* ``POST <issuer>/token``: ``client_secret_basic`` or ``client_secret_post``; codes are
  single use, live 60 s and are bound to client, redirect URI, PKCE challenge and nonce.
* ``GET|POST <issuer>/userinfo``: Bearer access token (5 min, opaque, in memory).
* ``GET  <issuer>/logout``: end-session endpoint; always redirects to ``/_auth/logout``
  (the chat service's sign-out confirmation page, whose form POSTs with the session's CSRF
  token), never to a caller-supplied URL.

ID tokens are RS256 JWTs signed with ``/etc/local-ai/chat/oidc/signing-key.pem``. ``sub`` is
derived from the username **and** the account creation time, so a deleted then recreated
username is a different subject (LibreChat then refuses the e-mail fallback instead of
handing over the old account's history). Every authorize, token and userinfo call re-reads
the chat user store: a disabled or deleted user is refused (C-8).

Codes and access tokens are kept in memory: the chat service must run one worker process.

Wiring (owner of the chat service app)::

    from local_ai_infra.webchat.oidc import OidcProvider, build_oidc_router
    provider = OidcProvider(ctx.paths)
    app.include_router(build_oidc_router(provider, session_user=current_session_username))

``session_user(request)`` returns the username of a *fully* authenticated, still valid chat
session (not a session restricted to the forced password change), or ``None``. Caddy must
route ``/_auth/*`` (hence ``/_auth/oidc/*``) to the chat service without forward_auth, like
the login page. The router answers 404 everywhere until LibreChat registered its client
(``provider.json`` written by the LibreChat front-end install).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, unquote_plus, urlencode

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.webchat.users import ChatUser, ChatUserStore, chat_dir

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.paths import Paths
    from local_ai_infra.core.transaction import Transaction

OIDC_PREFIX = "/_auth/oidc"
LOGIN_PATH = "/_auth/login"
ACCOUNT_PATH = "/_auth/account"
LOGOUT_PATH = "/_auth/logout"
"""Target of the end-session endpoint: ``GET /_auth/logout`` is the chat service's sign-out
confirmation page (the sign-out itself is a POST with the session's CSRF token)."""
CODE_TTL = 60
ACCESS_TOKEN_TTL = 300
ID_TOKEN_TTL = 300
PROVIDER_FILE_MODE = 0o640
KEY_FILE_MODE = 0o600
SCOPES = ("openid", "profile", "email")

SessionUser = Callable[[Request], Awaitable[str | None]]


def oidc_dir(paths: Paths) -> Path:
    return chat_dir(paths) / "oidc"


def provider_file(paths: Paths) -> Path:
    return oidc_dir(paths) / "provider.json"


def signing_key_file(paths: Paths) -> Path:
    return oidc_dir(paths) / "signing-key.pem"


def subject_of(user: ChatUser) -> str:
    """Stable per account, different for a recreated account with the same username."""
    seed = f"{user.username}\n{user.created}".encode()
    return "u-" + hashlib.sha256(seed).hexdigest()[:32]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# -- configuration (written at install by the LibreChat front end) ---------------------------
@dataclass(frozen=True)
class OidcClient:
    client_id: str
    secret_sha256: str
    redirect_uris: tuple[str, ...]


@dataclass(frozen=True)
class ProviderConfig:
    issuer: str
    clients: Mapping[str, OidcClient]


def parse_provider(data: Any) -> ProviderConfig:
    try:
        issuer = str(data["issuer"]).rstrip("/")
        clients = {
            str(item["client_id"]): OidcClient(
                str(item["client_id"]),
                str(item["secret_sha256"]),
                tuple(str(u) for u in item["redirect_uris"]),
            )
            for item in data.get("clients", [])
        }
    except (KeyError, TypeError, AttributeError) as exc:
        raise ConfigError(f"invalid OpenID provider configuration: {exc}") from exc
    if not issuer.startswith("https://"):
        raise ConfigError(f"OpenID issuer must be an https URL: {issuer!r}")
    return ProviderConfig(issuer, clients)


def ensure_signing_key(ctx: AppContext, tx: Transaction) -> bool:
    """Generate the RS256 signing key once (0600, owned by the service user)."""
    path = signing_key_file(ctx.paths)
    if path.is_file():
        return False
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    _ensure_oidc_dir(ctx, tx)
    tx.write_file(path, pem, mode=KEY_FILE_MODE)
    server = ctx.settings.server
    tx.run(
        ["chown", f"{server.service_user}:{server.service_group}", str(path)],
        description="OpenID signing key owned by the chat service user",
    )
    ctx.console.ok(f"OpenID signing key generated in {path} (not displayed)")
    return True


def _ensure_oidc_dir(ctx: AppContext, tx: Transaction) -> None:
    directory = oidc_dir(ctx.paths)
    tx.mkdir(directory.parent, mode=0o750)
    if tx.mkdir(directory, mode=0o750):
        tx.run(
            ["chown", f"root:{ctx.settings.server.service_group}", str(directory)],
            description="OpenID provider directory readable by the chat service",
        )


def _read_provider_json(paths: Paths) -> dict[str, Any]:
    path = provider_file(paths)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    return data if isinstance(data, dict) else {}


def register_client(
    ctx: AppContext,
    tx: Transaction,
    *,
    issuer: str,
    client_id: str,
    client_secret: str,
    redirect_uris: tuple[str, ...],
) -> bool:
    """Add or update one client in ``provider.json`` (only the secret's SHA-256 is stored)."""
    data = _read_provider_json(ctx.paths)
    clients = [c for c in data.get("clients", []) if c.get("client_id") != client_id]
    clients.append(
        {
            "client_id": client_id,
            "secret_sha256": _sha256_hex(client_secret),
            "redirect_uris": list(redirect_uris),
        }
    )
    body = {"issuer": issuer.rstrip("/"), "clients": sorted(clients, key=lambda c: c["client_id"])}
    parse_provider(body)  # validate before writing
    _ensure_oidc_dir(ctx, tx)
    path = provider_file(ctx.paths)
    changed = tx.write_file(
        path, (json.dumps(body, indent=2) + "\n").encode(), mode=PROVIDER_FILE_MODE
    )
    if changed:
        tx.run(
            ["chown", f"root:{ctx.settings.server.service_group}", str(path)],
            description="OpenID provider configuration readable by the chat service",
        )
    return changed


def unregister_client(ctx: AppContext, tx: Transaction, client_id: str) -> None:
    """Remove ``client_id``; the last client removes the provider files (OIDC off)."""
    data = _read_provider_json(ctx.paths)
    clients = [c for c in data.get("clients", []) if c.get("client_id") != client_id]
    if clients:
        body = {"issuer": data.get("issuer", ""), "clients": clients}
        tx.write_file(
            provider_file(ctx.paths),
            (json.dumps(body, indent=2) + "\n").encode(),
            mode=PROVIDER_FILE_MODE,
        )
        return
    tx.remove_file(provider_file(ctx.paths))
    tx.remove_file(signing_key_file(ctx.paths))


# -- runtime ---------------------------------------------------------------------------------
class OidcError(Exception):
    """An OAuth error answer (RFC 6749 §5.2 / OIDC Core §3.1.2.6)."""

    def __init__(self, error: str, description: str, status: int = 400) -> None:
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status

    def body(self) -> dict[str, str]:
        return {"error": self.error, "error_description": self.description}


@dataclass(frozen=True)
class _Grant:
    client_id: str
    redirect_uri: str
    username: str
    scope: str
    nonce: str | None
    challenge: str | None
    auth_time: int
    expires: float


@dataclass(frozen=True)
class _Access:
    username: str
    subject: str
    scope: str
    expires: float


@dataclass(frozen=True)
class AuthorizeResult:
    """Where :meth:`OidcProvider.authorize` sends the browser."""

    location: str
    login_required: bool = False


class OidcProvider:
    """Provider state: configuration and key (reloaded when the files change), one-shot
    codes and access tokens (memory, expiring), chat user store (re-read on change)."""

    def __init__(self, paths: Paths, *, clock: Callable[[], float] = time.time) -> None:
        self.paths = paths
        self.clock = clock
        self.users = ChatUserStore(paths)
        self._lock = threading.Lock()
        self._codes: dict[str, _Grant] = {}
        self._tokens: dict[str, _Access] = {}
        self._config: tuple[tuple[float, int], ProviderConfig] | None = None
        self._key: tuple[tuple[float, int], rsa.RSAPrivateKey] | None = None

    # -- files -------------------------------------------------------------------------
    def config(self) -> ProviderConfig | None:
        path = provider_file(self.paths)
        try:
            stat = path.stat()
        except OSError:
            return None
        stamp = (stat.st_mtime, stat.st_size)
        if self._config is None or self._config[0] != stamp:
            self._config = (stamp, parse_provider(_read_provider_json(self.paths)))
        return self._config[1]

    def key(self) -> rsa.RSAPrivateKey:
        path = signing_key_file(self.paths)
        stat = path.stat()
        stamp = (stat.st_mtime, stat.st_size)
        if self._key is None or self._key[0] != stamp:
            loaded = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if not isinstance(loaded, rsa.RSAPrivateKey):
                raise ConfigError(f"{path}: not an RSA private key")
            self._key = (stamp, loaded)
        return self._key[1]

    def kid(self) -> str:
        der = (
            self.key()
            .public_key()
            .public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
        return hashlib.sha256(der).hexdigest()[:16]

    def _require_config(self) -> ProviderConfig:
        config = self.config()
        if config is None:
            raise OidcError("not_found", "OpenID provider not configured", 404)
        return config

    # -- metadata ------------------------------------------------------------------------
    def discovery(self) -> dict[str, Any]:
        issuer = self._require_config().issuer
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "userinfo_endpoint": f"{issuer}/userinfo",
            "jwks_uri": f"{issuer}/jwks",
            "end_session_endpoint": f"{issuer}/logout",
            "response_types_supported": ["code"],
            "response_modes_supported": ["query"],
            "grant_types_supported": ["authorization_code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "scopes_supported": list(SCOPES),
            "token_endpoint_auth_methods_supported": [
                "client_secret_basic",
                "client_secret_post",
            ],
            "code_challenge_methods_supported": ["S256"],
            "claims_supported": [
                "sub",
                "iss",
                "aud",
                "exp",
                "iat",
                "auth_time",
                "nonce",
                "name",
                "preferred_username",
                "email",
                "email_verified",
            ],
            "authorization_response_iss_parameter_supported": True,
        }

    def jwks(self) -> dict[str, Any]:
        self._require_config()
        numbers = self.key().public_key().public_numbers()

        def raw(value: int) -> bytes:
            return value.to_bytes((value.bit_length() + 7) // 8, "big")

        return {
            "keys": [
                {
                    "kty": "RSA",
                    "use": "sig",
                    "alg": "RS256",
                    "kid": self.kid(),
                    "n": _b64(raw(numbers.n)),
                    "e": _b64(raw(numbers.e)),
                }
            ]
        }

    # -- helpers -------------------------------------------------------------------------
    def _active_user(self, username: str) -> ChatUser | None:
        try:
            user = self.users.get(username)
        except (ConfigError, OSError):
            return None  # fail closed
        return user if user is not None and not user.disabled else None

    def _prune(self, now: float) -> None:
        for store in (self._codes, self._tokens):
            for key in [k for k, v in store.items() if v.expires <= now]:
                del store[key]

    def claims(self, user: ChatUser, scope: str) -> dict[str, Any]:
        claims: dict[str, Any] = {"sub": subject_of(user)}
        scopes = set(scope.split())
        if "profile" in scopes:
            claims["name"] = user.display_name or user.username
            claims["preferred_username"] = user.username
        if "email" in scopes:
            claims["email"] = user.email
            claims["email_verified"] = True
        return claims

    def sign(self, claims: Mapping[str, Any]) -> str:
        header = {"alg": "RS256", "typ": "JWT", "kid": self.kid()}
        signing_input = (
            _b64(json.dumps(header, separators=(",", ":")).encode())
            + "."
            + _b64(json.dumps(dict(claims), separators=(",", ":")).encode())
        )
        signature = self.key().sign(signing_input.encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{signing_input}.{_b64(signature)}"

    # -- endpoints -----------------------------------------------------------------------
    def authorize(
        self, params: Mapping[str, str], username: str | None, request_path: str
    ) -> AuthorizeResult:
        """Validate an authorization request and issue a code (or ask for a login).

        Raises :class:`OidcError` when the client or redirect URI is invalid: those errors
        are shown, never redirected (no open redirect)."""
        config = self._require_config()
        client = config.clients.get(params.get("client_id", ""))
        redirect_uri = params.get("redirect_uri", "")
        if client is None:
            raise OidcError("invalid_client", "unknown client_id")
        if redirect_uri not in client.redirect_uris:
            raise OidcError("invalid_request", "redirect_uri is not registered for this client")
        state = params.get("state")

        def fail(error: str, description: str) -> AuthorizeResult:
            query = {"error": error, "error_description": description, "iss": config.issuer}
            if state is not None:
                query["state"] = state
            return AuthorizeResult(_with_query(redirect_uri, query))

        if params.get("response_type") != "code":
            return fail("unsupported_response_type", "only the authorization code flow")
        scope = params.get("scope", "")
        if "openid" not in scope.split():
            return fail("invalid_scope", "the openid scope is required")
        challenge = params.get("code_challenge")
        if challenge is not None and params.get("code_challenge_method", "plain") != "S256":
            return fail("invalid_request", "only the S256 code challenge method is supported")
        if username is None:
            return AuthorizeResult(
                f"{LOGIN_PATH}?next={quote(request_path, safe='')}", login_required=True
            )
        if self._active_user(username) is None:
            return fail("access_denied", "account unknown or disabled")
        code = secrets.token_urlsafe(32)
        now = self.clock()
        granted = " ".join(s for s in scope.split() if s in SCOPES)
        with self._lock:
            self._prune(now)
            self._codes[_sha256_hex(code)] = _Grant(
                client.client_id,
                redirect_uri,
                username,
                granted,
                params.get("nonce"),
                challenge,
                int(now),
                now + CODE_TTL,
            )
        query = {"code": code, "iss": config.issuer}
        if state is not None:
            query["state"] = state
        return AuthorizeResult(_with_query(redirect_uri, query))

    def _client(
        self, config: ProviderConfig, form: Mapping[str, str], authorization: str | None
    ) -> OidcClient:
        client_id, secret = form.get("client_id"), form.get("client_secret")
        if authorization and authorization.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(authorization[6:].strip(), validate=True).decode()
                raw_id, _, raw_secret = decoded.partition(":")
            except (ValueError, UnicodeDecodeError) as exc:
                raise OidcError("invalid_client", "malformed Basic credentials", 401) from exc
            client_id, secret = unquote_plus(raw_id), unquote_plus(raw_secret)
        client = config.clients.get(client_id or "")
        digest = _sha256_hex(secret or "")
        expected = client.secret_sha256 if client else _sha256_hex(secrets.token_hex(16))
        if client is None or not secret or not hmac.compare_digest(digest, expected):
            raise OidcError("invalid_client", "client authentication failed", 401)
        return client

    def token(self, form: Mapping[str, str], authorization: str | None) -> dict[str, Any]:
        config = self._require_config()
        client = self._client(config, form, authorization)
        if form.get("grant_type") != "authorization_code":
            raise OidcError("unsupported_grant_type", "only authorization_code")
        now = self.clock()
        with self._lock:
            self._prune(now)
            grant = self._codes.pop(_sha256_hex(form.get("code", "")), None)
        if grant is None or grant.client_id != client.client_id:
            raise OidcError("invalid_grant", "unknown, used or expired code")
        if form.get("redirect_uri") != grant.redirect_uri:
            raise OidcError("invalid_grant", "redirect_uri does not match the authorization")
        if grant.challenge is not None:
            verifier = form.get("code_verifier", "")
            computed = _b64(hashlib.sha256(verifier.encode("ascii", "replace")).digest())
            if not verifier or not hmac.compare_digest(computed, grant.challenge):
                raise OidcError("invalid_grant", "PKCE verification failed")
        user = self._active_user(grant.username)
        if user is None:
            raise OidcError("invalid_grant", "account unknown or disabled")
        access = secrets.token_urlsafe(32)
        with self._lock:
            self._tokens[_sha256_hex(access)] = _Access(
                user.username, subject_of(user), grant.scope, now + ACCESS_TOKEN_TTL
            )
        claims: dict[str, Any] = {
            "iss": config.issuer,
            "aud": client.client_id,
            "iat": int(now),
            "exp": int(now) + ID_TOKEN_TTL,
            "auth_time": grant.auth_time,
            **self.claims(user, grant.scope),
        }
        if grant.nonce is not None:
            claims["nonce"] = grant.nonce
        return {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_TTL,
            "scope": grant.scope,
            "id_token": self.sign(claims),
        }

    def userinfo(self, authorization: str | None) -> dict[str, Any]:
        self._require_config()
        if not authorization or not authorization.lower().startswith("bearer "):
            raise OidcError("invalid_token", "bearer access token required", 401)
        now = self.clock()
        with self._lock:
            self._prune(now)
            access = self._tokens.get(_sha256_hex(authorization[7:].strip()))
        if access is None:
            raise OidcError("invalid_token", "unknown or expired access token", 401)
        user = self._active_user(access.username)
        if user is None or subject_of(user) != access.subject:
            raise OidcError("invalid_token", "account unknown or disabled", 401)
        return self.claims(user, access.scope)


def _with_query(url: str, query: Mapping[str, str]) -> str:
    return url + ("&" if "?" in url else "?") + urlencode(query)


# -- FastAPI router ----------------------------------------------------------------------------
def build_oidc_router(
    provider: OidcProvider, *, session_user: SessionUser, prefix: str = OIDC_PREFIX
) -> APIRouter:
    """Routes of the provider, to be included in the chat service's FastAPI app."""

    router = APIRouter(prefix=prefix)
    no_store = {"Cache-Control": "no-store", "Pragma": "no-cache"}

    def error(exc: OidcError) -> Response:
        headers = dict(no_store)
        if exc.status == 401:
            scheme = "Bearer" if exc.error == "invalid_token" else "Basic"
            headers["WWW-Authenticate"] = f'{scheme} realm="local-ai-chat", error="{exc.error}"'
        return JSONResponse(exc.body(), status_code=exc.status, headers=headers)

    @router.get("/.well-known/openid-configuration", include_in_schema=False)
    async def discovery() -> Response:
        try:
            return JSONResponse(provider.discovery())
        except OidcError as exc:
            return error(exc)

    @router.get("/jwks", include_in_schema=False)
    async def jwks() -> Response:
        try:
            return JSONResponse(provider.jwks())
        except OidcError as exc:
            return error(exc)

    @router.get("/authorize", include_in_schema=False)
    async def authorize(request: Request) -> Response:
        params = {k: v for k, v in request.query_params.items()}
        path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        try:
            result = provider.authorize(params, await session_user(request), path)
        except OidcError as exc:
            return error(exc)
        return RedirectResponse(result.location, status_code=303, headers=no_store)

    @router.post("/token", include_in_schema=False)
    async def token(request: Request) -> Response:
        form = await request.form()
        fields = {k: v for k, v in form.items() if isinstance(v, str)}
        try:
            body = provider.token(fields, request.headers.get("authorization"))
        except OidcError as exc:
            return error(exc)
        return JSONResponse(body, headers=no_store)

    @router.api_route("/userinfo", methods=["GET", "POST"], include_in_schema=False)
    async def userinfo(request: Request) -> Response:
        try:
            body = provider.userinfo(request.headers.get("authorization"))
        except OidcError as exc:
            return error(exc)
        return JSONResponse(body, headers=no_store)

    @router.api_route("/logout", methods=["GET", "POST"], include_in_schema=False)
    async def logout() -> Response:
        return RedirectResponse(LOGOUT_PATH, status_code=303, headers=no_store)

    return router


__all__ = [
    "OIDC_PREFIX",
    "AuthorizeResult",
    "OidcClient",
    "OidcError",
    "OidcProvider",
    "ProviderConfig",
    "build_oidc_router",
    "ensure_signing_key",
    "oidc_dir",
    "parse_provider",
    "provider_file",
    "register_client",
    "signing_key_file",
    "subject_of",
    "unregister_client",
]
