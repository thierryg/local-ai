"""OpenID Connect relying party of the chat service (single sign-on, decision C-18).

The chat service authenticates users against an external IdP (Keycloak, or any OpenID
Connect provider) with the **authorization code flow + PKCE** (RFC 7636, ``S256``), then
provisions or updates the local account (:meth:`ChatUserStore.sso_upsert`) and opens an
ordinary chat session. Everything downstream (forward-auth, the API front, personal tokens,
LibreChat's OIDC provider in :mod:`local_ai_infra.webchat.oidc`) keeps using the local store:
the IdP *feeds* it. Local login stays available by default (``chat.sso.allow_local_login``).

This module is framework-free (the routes are in :mod:`local_ai_infra.webchat.sso_routes`):

* :class:`RelyingParty`: discovery (cached), JWKS (cached, refreshed once on an unknown
  ``kid``, rate-limited), authorization URL, code exchange, ID token and logout token
  validation (:mod:`local_ai_infra.webchat.jose`), userinfo, end-session URL. HTTP goes
  through ``httpx`` with timeouts, TLS verification (optional private CA) and no redirects.
* :func:`map_identity`: claims -> :class:`MappedIdentity` (user name sanitized, e-mail,
  names, local groups via ``group_mapping``, MFA asserted by the IdP?), or a refusal reason.
* :class:`PendingLogins`: ``state`` -> (``nonce``, PKCE verifier, ``next``), single use,
  short-lived, bound to the browser by a pre-login cookie.
* :class:`SsoService`: what the chat service keeps in memory (settings reloaded when
  ``sso.yaml`` changes, the relying party, pending logins, logout-token ``jti`` replay
  cache, one-time RP-initiated logout handles).

Nothing here logs or returns a token, a code or a secret: errors carry a short ``reason``
safe for the audit log.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import ssl
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeGuard
from urllib.parse import urlencode, urlsplit

import httpx

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.chat import SsoSettings, check_url
from local_ai_infra.webchat import jose
from local_ai_infra.webchat.sso_config import (
    file_stamp,
    host_path,
    load_sso_settings,
    read_secret,
    sso_settings_file,
)
from local_ai_infra.webchat.users import USERNAME_RE, ExternalProfile, normalize_email

if TYPE_CHECKING:
    from local_ai_infra.core.paths import Paths

log = logging.getLogger("local_ai.webchat.sso")

SSO_PREFIX = "/_auth/sso"
CALLBACK_PATH = f"{SSO_PREFIX}/callback"
BACKCHANNEL_PATH = f"{SSO_PREFIX}/backchannel-logout"
LOGIN_PATH = "/_auth/login"
DISCOVERY_TTL = 3600.0
JWKS_TTL = 3600.0
JWKS_MIN_REFRESH = 60.0
"""At most one JWKS refresh per minute on an unknown ``kid`` (no amplification)."""
MAX_RESPONSE_BYTES = 1 << 20
MAX_ID_TOKEN_AGE = 600
"""An ID token issued longer ago than this (plus skew) is refused (replay window)."""
MAX_PENDING = 5000
LOGOUT_HANDLE_TTL = 120.0
BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"
_NAME_CLEAN = re.compile(r"[\x00-\x1f\x7f]")
_REASON_CLEAN = re.compile(r"[^a-z0-9_.-]")


class SsoError(Exception):
    """A failed SSO step. ``reason``: short, audit-safe; ``message``: shown to the user."""

    def __init__(self, reason: str, message: str = "Single sign-on failed.") -> None:
        super().__init__(reason)
        self.reason = reason
        self.message = message


def safe_reason(text: str, limit: int = 60) -> str:
    return _REASON_CLEAN.sub("_", text.lower())[:limit] or "unknown"


def b64_digest(value: str) -> str:
    return jose.b64url(hashlib.sha256(value.encode("ascii")).digest())


# -- HTTP ----------------------------------------------------------------------------------------
def http_client(
    settings: SsoSettings, paths: Paths | None = None, transport: httpx.BaseTransport | None = None
) -> httpx.Client:
    """``httpx`` client: timeouts, TLS verification (custom CA), no redirects, no env proxy
    credentials leaking (``trust_env`` keeps the system proxy settings only)."""
    verify: ssl.SSLContext | bool = True
    if settings.ca_file:
        cafile = host_path(paths, settings.ca_file) if paths is not None else settings.ca_file
        try:
            verify = ssl.create_default_context(cafile=str(cafile))
        except (OSError, ssl.SSLError) as exc:
            raise SsoError("ca-file", "The identity provider CA file is unreadable.") from exc
    return httpx.Client(
        timeout=settings.http_timeout_seconds,
        verify=verify,
        follow_redirects=False,
        transport=transport,
        headers={"User-Agent": "local-ai-chat-sso/1", "Accept": "application/json"},
    )


def _json(response: httpx.Response, what: str) -> Any:
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise SsoError(f"{what}-too-large", "The identity provider answered unexpectedly.")
    try:
        return response.json()
    except ValueError as exc:
        raise SsoError(f"{what}-not-json", "The identity provider answered unexpectedly.") from exc


# -- discovery -----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Discovery:
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    userinfo_endpoint: str | None = None
    end_session_endpoint: str | None = None
    signing_algs: tuple[str, ...] = ()
    pkce_methods: tuple[str, ...] = ()
    backchannel_logout_supported: bool | None = None

    def public(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": self.authorization_endpoint,
            "token_endpoint": self.token_endpoint,
            "jwks_uri": self.jwks_uri,
            "userinfo_endpoint": self.userinfo_endpoint,
            "end_session_endpoint": self.end_session_endpoint,
            "id_token_signing_alg_values_supported": list(self.signing_algs),
            "code_challenge_methods_supported": list(self.pkce_methods),
            "backchannel_logout_supported": self.backchannel_logout_supported,
        }


def discovery_url(issuer: str) -> str:
    return issuer.rstrip("/") + "/.well-known/openid-configuration"


def parse_discovery(data: Any, settings: SsoSettings) -> Discovery:
    if not isinstance(data, dict):
        raise SsoError("discovery-invalid", "The identity provider configuration is invalid.")
    if data.get("issuer") != settings.issuer:
        # OpenID Connect Discovery 1.0 §4.3: must be identical, or the IdP is not the one
        # configured (or it is misconfigured behind a proxy).
        raise SsoError(
            "discovery-issuer-mismatch",
            "The identity provider configuration does not match its issuer.",
        )
    loop = settings.allow_insecure_loopback

    def url(name: str, *, required: bool) -> str | None:
        value = data.get(name)
        if value is None and not required:
            return None
        if not isinstance(value, str):
            raise SsoError(
                f"discovery-missing-{name}"[:60],
                "The identity provider configuration is incomplete.",
            )
        try:
            return check_url(value, name, allow_loopback_http=loop)
        except ValueError as exc:
            raise SsoError(
                f"discovery-bad-{name}"[:60], "The identity provider configuration is invalid."
            ) from exc

    def strings(name: str) -> tuple[str, ...]:
        value = data.get(name)
        return tuple(v for v in value if isinstance(v, str)) if isinstance(value, list) else ()

    pkce = strings("code_challenge_methods_supported")
    if pkce and "S256" not in pkce:
        raise SsoError("discovery-no-pkce-s256", "The identity provider does not support PKCE.")
    backchannel = data.get("backchannel_logout_supported")
    return Discovery(
        issuer=settings.issuer,
        authorization_endpoint=str(url("authorization_endpoint", required=True)),
        token_endpoint=str(url("token_endpoint", required=True)),
        jwks_uri=str(url("jwks_uri", required=True)),
        userinfo_endpoint=url("userinfo_endpoint", required=False),
        end_session_endpoint=url("end_session_endpoint", required=False),
        signing_algs=strings("id_token_signing_alg_values_supported"),
        pkce_methods=pkce,
        backchannel_logout_supported=backchannel if isinstance(backchannel, bool) else None,
    )


@dataclass(frozen=True)
class TokenResponse:
    id_token: str
    access_token: str | None
    token_type: str | None


# -- relying party -------------------------------------------------------------------------------
class RelyingParty:
    """Stateless protocol operations plus the discovery and JWKS caches (thread-safe)."""

    def __init__(
        self,
        settings: SsoSettings,
        paths: Paths | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings = settings
        self.paths = paths
        self.transport = transport
        self._clock = clock
        self._lock = threading.Lock()
        self._discovery: tuple[float, Discovery] | None = None
        self._jwks: tuple[float, dict[str, Any]] | None = None
        self._last_jwks_fetch = float("-inf")

    def now(self) -> float:
        return float(self._clock())

    def _client(self) -> httpx.Client:
        return http_client(self.settings, self.paths, self.transport)

    def _get(self, url: str, what: str, **kwargs: Any) -> Any:
        try:
            with self._client() as client:
                response = client.get(url, **kwargs)
        except httpx.HTTPError as exc:
            log.warning("SSO %s request failed: %s", what, type(exc).__name__)
            raise SsoError(
                f"{what}-unreachable", "The identity provider is unreachable. Try again later."
            ) from exc
        if response.status_code != 200:
            raise SsoError(
                f"{what}-http-{response.status_code}",
                "The identity provider answered with an error.",
            )
        return _json(response, what)

    # -- discovery and keys ------------------------------------------------------------------
    def discovery(self, *, force: bool = False) -> Discovery:
        with self._lock:
            cached = self._discovery
        if cached and not force and self.now() - cached[0] < DISCOVERY_TTL:
            return cached[1]
        doc = parse_discovery(
            self._get(discovery_url(self.settings.issuer), "discovery"), self.settings
        )
        with self._lock:
            self._discovery = (self.now(), doc)
        return doc

    def cached_discovery(self) -> Discovery | None:
        with self._lock:
            return self._discovery[1] if self._discovery else None

    def jwks(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            cached = self._jwks
        if cached and not force and self.now() - cached[0] < JWKS_TTL:
            return cached[1]
        data = self._get(self.discovery().jwks_uri, "jwks")
        if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
            raise SsoError("jwks-invalid", "The identity provider keys are invalid.")
        with self._lock:
            self._jwks = (self.now(), data)
            self._last_jwks_fetch = self.now()
        return data

    def _refresh_allowed(self) -> bool:
        with self._lock:
            return self.now() - self._last_jwks_fetch >= JWKS_MIN_REFRESH

    def algorithms(self) -> tuple[str, ...]:
        """Allowed algorithms: the settings' list, narrowed to what the IdP announces."""
        allowed = self.settings.allowed_algs
        announced = self.discovery().signing_algs
        narrowed = tuple(a for a in allowed if a in announced) if announced else allowed
        return narrowed or allowed

    def verify_jws(self, token: str) -> jose.Jws:
        """Signature check with the JWKS; one rate-limited refresh on an unknown key."""
        algs = self.algorithms()
        try:
            return jose.verify(token, self.jwks(), algs)
        except jose.UnknownKeyError as exc:
            if not self._refresh_allowed():
                raise SsoError("unknown-signing-key") from exc
            try:
                return jose.verify(token, self.jwks(force=True), algs)
            except jose.JoseError as again:
                raise SsoError(safe_reason(again.reason)) from again
        except jose.JoseError as exc:
            raise SsoError(safe_reason(exc.reason)) from exc

    # -- authorization request ---------------------------------------------------------------
    def authorization_url(
        self,
        *,
        redirect_uri: str,
        state: str,
        nonce: str,
        verifier: str,
        reauth: bool = False,
    ) -> str:
        settings = self.settings
        params = {
            "response_type": "code",
            "client_id": settings.client_id,
            "redirect_uri": redirect_uri,
            "scope": " ".join(settings.scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": b64_digest(verifier),
            "code_challenge_method": "S256",
        }
        if reauth:
            params["prompt"] = "login"
            params["max_age"] = "0"
        if settings.request_acr_values and settings.required_acr and settings.mfa != "local":
            params["acr_values"] = " ".join(settings.required_acr)
        endpoint = self.discovery().authorization_endpoint
        joiner = "&" if urlsplit(endpoint).query else "?"
        return endpoint + joiner + urlencode(params)

    # -- token endpoint ----------------------------------------------------------------------
    def client_secret(self) -> str | None:
        if self.settings.client_auth == "none":
            return None
        path = self.settings.client_secret_file
        secret = read_secret(host_path(self.paths, path) if self.paths else _path(path))
        if not secret:
            raise SsoError(
                "client-secret-missing", "Single sign-on is not fully configured (client secret)."
            )
        return secret

    def exchange_code(self, code: str, *, redirect_uri: str, verifier: str) -> TokenResponse:
        settings = self.settings
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        secret = self.client_secret()
        auth: httpx.BasicAuth | None = None
        if settings.client_auth == "client_secret_basic" and secret is not None:
            # RFC 6749 §2.3.1: form-urlencode both parts before the Basic encoding.
            auth = httpx.BasicAuth(_form_encode(settings.client_id), _form_encode(secret))
        else:
            form["client_id"] = settings.client_id
            if secret is not None:
                form["client_secret"] = secret
        data = self._post(self.discovery().token_endpoint, form, auth, "token")
        id_token = data.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise SsoError("token-no-id-token")
        access = data.get("access_token")
        token_type = data.get("token_type")
        return TokenResponse(
            id_token,
            access if isinstance(access, str) else None,
            token_type if isinstance(token_type, str) else None,
        )

    def _post(
        self, url: str, form: Mapping[str, str], auth: httpx.BasicAuth | None, what: str
    ) -> dict[str, Any]:
        try:
            with self._client() as client:
                if auth is None:
                    response = client.post(url, data=dict(form))
                else:
                    response = client.post(url, data=dict(form), auth=auth)
        except httpx.HTTPError as exc:
            log.warning("SSO %s request failed: %s", what, type(exc).__name__)
            raise SsoError(
                f"{what}-unreachable", "The identity provider is unreachable. Try again later."
            ) from exc
        data = _json(response, what)
        if response.status_code != 200 or not isinstance(data, dict):
            error = data.get("error") if isinstance(data, dict) else None
            code = safe_reason(str(error), 30) if isinstance(error, str) else "error"
            raise SsoError(f"{what}-{response.status_code}-{code}")
        return data

    def client_credentials_token(self, client_id: str, secret: str) -> str:
        """Access token of a service account (pull synchronization)."""
        auth = httpx.BasicAuth(_form_encode(client_id), _form_encode(secret))
        data = self._post(
            self.discovery().token_endpoint,
            {"grant_type": "client_credentials"},
            auth,
            "sync-token",
        )
        token = data.get("access_token")
        if not isinstance(token, str) or not token:
            raise SsoError("sync-token-missing")
        return token

    # -- ID token ----------------------------------------------------------------------------
    def _check_common(
        self, claims: Mapping[str, Any], *, max_age: float, require_exp: bool = True
    ) -> float:
        """``iss``, ``aud``, ``azp``, ``exp``, ``iat``, ``nbf``; returns ``iat``."""
        settings = self.settings
        skew = settings.clock_skew_seconds
        now = self.now()
        if claims.get("iss") != settings.issuer:
            raise SsoError("wrong-issuer")
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        if settings.client_id not in audiences:
            raise SsoError("wrong-audience")
        azp = claims.get("azp")
        if (len(audiences) > 1 or azp is not None) and azp != settings.client_id:
            raise SsoError("wrong-azp")
        iat = claims.get("iat")
        if not _number(iat):
            raise SsoError("missing-iat")
        if float(iat) > now + skew:
            raise SsoError("iat-in-future")
        if float(iat) < now - max_age - skew:
            raise SsoError("token-too-old")
        exp = claims.get("exp")
        if exp is not None or require_exp:
            if not _number(exp):
                raise SsoError("missing-exp")
            if float(exp) <= now - skew:
                raise SsoError("expired")
        nbf = claims.get("nbf")
        if nbf is not None and (not _number(nbf) or float(nbf) > now + skew):
            raise SsoError("not-yet-valid")
        return float(iat)

    def validate_id_token(
        self,
        token: str,
        *,
        nonce: str,
        access_token: str | None = None,
        auth_after: float | None = None,
    ) -> dict[str, Any]:
        """Validated claims of an ID token (OpenID Connect Core 1.0 §3.1.3.7)."""
        jws = self.verify_jws(token)
        claims = jws.claims
        self._check_common(claims, max_age=MAX_ID_TOKEN_AGE)
        sent = claims.get("nonce")
        if not isinstance(sent, str) or not hmac.compare_digest(sent.encode(), nonce.encode()):
            raise SsoError("nonce-mismatch")
        _check_subject(claims)
        at_hash = claims.get("at_hash")
        if at_hash is not None and access_token is not None:
            expected = jose.left_half_hash(access_token, jws.alg)
            if not isinstance(at_hash, str) or not hmac.compare_digest(at_hash, expected):
                raise SsoError("at-hash-mismatch")
        if auth_after is not None:
            auth_time = claims.get("auth_time")
            skew = self.settings.clock_skew_seconds
            if not _number(auth_time) or float(auth_time) < auth_after - skew:
                raise SsoError("reauth-not-fresh", "Please sign in again at the identity provider.")
        return dict(claims)

    def userinfo(self, access_token: str, subject: str) -> dict[str, Any]:
        endpoint = self.discovery().userinfo_endpoint
        if not endpoint:
            return {}
        data = self._get(endpoint, "userinfo", headers={"Authorization": f"Bearer {access_token}"})
        if not isinstance(data, dict) or data.get("sub") != subject:
            # OpenID Connect Core §5.3.2: the userinfo sub MUST match the ID token's.
            raise SsoError("userinfo-sub-mismatch")
        return data

    # -- logout ------------------------------------------------------------------------------
    def validate_logout_token(self, token: str) -> dict[str, Any]:
        """OpenID Connect Back-Channel Logout 1.0 §2.6."""
        jws = self.verify_jws(token)
        claims = jws.claims
        # exp is checked when present (required by the final 1.0 text, absent in older IdPs).
        self._check_common(claims, max_age=MAX_ID_TOKEN_AGE, require_exp=False)
        events = claims.get("events")
        if not isinstance(events, dict) or not isinstance(events.get(BACKCHANNEL_EVENT), dict):
            raise SsoError("logout-no-event")
        if "nonce" in claims:
            raise SsoError("logout-has-nonce")
        sid, sub = claims.get("sid"), claims.get("sub")
        if not isinstance(sid, str) and not isinstance(sub, str):
            raise SsoError("logout-no-sid-sub")
        if sub is not None:
            _check_subject(claims)
        jti = claims.get("jti")
        if not isinstance(jti, str) or not jti or len(jti) > 256:
            raise SsoError("logout-no-jti")
        return dict(claims)

    def end_session_url(
        self, id_token_hint: str | None, post_logout_redirect_uri: str
    ) -> str | None:
        doc = self.cached_discovery()
        if doc is None:
            try:
                doc = self.discovery()
            except SsoError:
                return None
        if not doc.end_session_endpoint:
            return None
        params = {
            "client_id": self.settings.client_id,
            "post_logout_redirect_uri": post_logout_redirect_uri,
        }
        if id_token_hint:
            params["id_token_hint"] = id_token_hint
        joiner = "&" if urlsplit(doc.end_session_endpoint).query else "?"
        return doc.end_session_endpoint + joiner + urlencode(params)

    # -- console "Test discovery" ------------------------------------------------------------
    def test(self) -> dict[str, Any]:
        """Fetch discovery and JWKS now; a report with no secret (keys: kid/kty/alg only)."""
        doc = self.discovery(force=True)
        keys = self.jwks(force=True).get("keys", [])
        return {
            "ok": True,
            "discovery_url": discovery_url(self.settings.issuer),
            **doc.public(),
            "keys": [
                {
                    "kid": k.get("kid"),
                    "kty": k.get("kty"),
                    "alg": k.get("alg"),
                    "use": k.get("use"),
                    "crv": k.get("crv"),
                }
                for k in keys
                if isinstance(k, dict)
            ],
            "algorithms_used": list(self.algorithms()),
            "client_secret_set": self.settings.client_auth == "none" or _secret_ok(self),
        }


def _secret_ok(rp: RelyingParty) -> bool:
    try:
        return bool(rp.client_secret())
    except SsoError:
        return False


def _path(value: str) -> Any:
    from pathlib import Path  # noqa: PLC0415 - only for callers without Paths

    return Path(value)


def _form_encode(value: str) -> str:
    from urllib.parse import quote_plus  # noqa: PLC0415

    return quote_plus(value)


def _number(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _check_subject(claims: Mapping[str, Any]) -> None:
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub or len(sub) > 255 or any(ord(c) < 32 for c in sub):
        raise SsoError("bad-subject")


# -- claims mapping ------------------------------------------------------------------------------
def claim_path(claims: Mapping[str, Any], path: str) -> Any:
    """Value at a dotted path; a key that itself contains dots (a Keycloak client id such
    as ``my.client``) is found by trying the longest prefix first."""
    if path in claims:
        return claims[path]
    parts = path.split(".")
    for cut in range(len(parts) - 1, 0, -1):
        head = ".".join(parts[:cut])
        value = claims.get(head)
        if isinstance(value, Mapping):
            found = claim_path(value, ".".join(parts[cut:]))
            if found is not None:
                return found
    return None


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def normalize_external_group(name: str) -> str:
    """IdP groups compare without a leading ``/`` (Keycloak "full group path")."""
    return name.strip().lstrip("/")


def sanitize_username(raw: str, external_id: str) -> str:
    """The IdP's user name made valid locally (deterministic fallback ``sso_<hash>``)."""
    text = unicodedata.normalize("NFKD", raw or "").encode("ascii", "ignore").decode().lower()
    text = text.split("@", 1)[0]
    text = re.sub(r"[^a-z0-9_.-]+", "_", text).strip("._-")
    text = re.sub(r"^[^a-z_]+", "", text)[:32].rstrip(".-")
    if USERNAME_RE.match(text):
        return text
    return "sso_" + hashlib.sha256(external_id.encode()).hexdigest()[:12]


def _clean_name(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return _NAME_CLEAN.sub("", value).strip()[:64]


@dataclass
class MappedIdentity:
    issuer: str
    subject: str
    username: str
    email: str
    email_verified: bool
    first_name: str
    last_name: str
    external_groups: list[str]
    """IdP groups (normalized) and ``role:<name>`` entries found in the claims."""
    mapped_groups: list[str]
    groups: list[str]
    """Mapped groups plus default groups."""
    managed: list[str]
    mfa_asserted: bool
    acr: str | None = None
    amr: list[str] = field(default_factory=list)
    sid: str | None = None
    auth_time: float | None = None
    refused: str | None = None
    """Refusal reason (audit-safe), ``None`` when the user may sign in."""
    message: str = ""
    """What the user is told when refused."""

    def profile(self) -> ExternalProfile:
        return ExternalProfile(
            issuer=self.issuer,
            subject=self.subject,
            username=self.username,
            email=self.email,
            first_name=self.first_name,
            last_name=self.last_name,
            groups=tuple(self.groups),
            managed=tuple(self.managed),
        )

    def public(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "username": self.username,
            "email": self.email,
            "email_verified": self.email_verified,
            "first_name": self.first_name,
            "last_name": self.last_name,
            "external_groups": self.external_groups,
            "mapped_groups": self.mapped_groups,
            "groups": self.groups,
            "mfa_asserted": self.mfa_asserted,
            "acr": self.acr,
            "amr": self.amr,
            "refused": self.refused,
            "message": self.message or None,
        }


def managed_groups(settings: SsoSettings) -> list[str]:
    targets = {g for groups in settings.group_mapping.values() for g in groups}
    return sorted(targets | set(settings.default_groups))


def external_names(settings: SsoSettings, claims: Mapping[str, Any]) -> list[str]:
    names = [
        normalize_external_group(g) for g in _strings(claim_path(claims, settings.groups_claim))
    ]
    if settings.roles_claim:
        names += [f"role:{r}" for r in _strings(claim_path(claims, settings.roles_claim))]
    return sorted({n for n in names if n})


def map_groups(settings: SsoSettings, names: list[str]) -> list[str]:
    mapping = {normalize_external_group(k): v for k, v in settings.group_mapping.items()}
    mapped: set[str] = set()
    for name in names:
        mapped.update(mapping.get(name, ()))
    return sorted(mapped)


def mfa_asserted(settings: SsoSettings, claims: Mapping[str, Any]) -> bool:
    acr = claims.get("acr")
    if isinstance(acr, str) and acr in settings.required_acr:
        return True
    amr = set(_strings(claims.get("amr")))
    return bool(amr & set(settings.mfa_amr))


def map_identity(settings: SsoSettings, claims: Mapping[str, Any]) -> MappedIdentity:
    """Claims -> local identity, with the refusal reason when the user may not sign in."""
    issuer = settings.issuer
    subject = str(claims.get("sub", ""))
    external = f"{issuer}#{subject}"
    raw_email = claims.get(settings.email_claim)
    verified = claims.get("email_verified") is True
    names = external_names(settings, claims)
    mapped = map_groups(settings, names)
    acr = claims.get("acr")
    sid = claims.get("sid")
    auth_time = claims.get("auth_time")
    identity = MappedIdentity(
        issuer=issuer,
        subject=subject,
        username=sanitize_username(
            str(claim_path(claims, settings.username_claim) or ""), external
        ),
        email="",
        email_verified=verified,
        first_name=_clean_name(claim_path(claims, settings.given_name_claim)),
        last_name=_clean_name(claim_path(claims, settings.family_name_claim)),
        external_groups=names,
        mapped_groups=mapped,
        groups=sorted(set(mapped) | set(settings.default_groups)),
        managed=managed_groups(settings),
        mfa_asserted=mfa_asserted(settings, claims),
        acr=acr if isinstance(acr, str) else None,
        amr=_strings(claims.get("amr")),
        sid=sid if isinstance(sid, str) and sid else None,
        auth_time=float(auth_time) if _number(auth_time) else None,
    )

    def refuse(reason: str, message: str) -> MappedIdentity:
        identity.refused, identity.message = reason, message
        return identity

    if not isinstance(raw_email, str) or not raw_email:
        return refuse("no-email", "Your identity provider account has no e-mail address.")
    try:
        identity.email = normalize_email(raw_email)
    except Exception:  # noqa: BLE001 - UsageError; the reason is what matters
        return refuse("invalid-email", "Your e-mail address is not accepted here.")
    if settings.require_email_verified and not verified:
        return refuse(
            "email-not-verified", "Your e-mail address is not verified at the identity provider."
        )
    if not mapped and not settings.allow_unmapped:
        return refuse(
            "unmapped",
            "Your account is not allowed to use this chat. Ask your administrator for access.",
        )
    if settings.mfa == "idp" and settings.required_acr and not identity.mfa_asserted:
        return refuse("mfa-not-asserted", "Your identity provider did not confirm a second factor.")
    return identity


def skip_local_mfa(settings: SsoSettings, identity: MappedIdentity) -> bool:
    """``True`` when the local TOTP must not be asked (the IdP did it, or is trusted to)."""
    if settings.mfa == "local":
        return False
    if settings.mfa == "idp":
        return True
    return identity.mfa_asserted


# -- in-memory state of the chat service ---------------------------------------------------------
@dataclass
class PendingLogin:
    state: str
    nonce: str
    verifier: str
    binding: str
    """SHA-256 of the pre-login cookie value: the callback must come from the same browser."""
    next: str
    created: float
    reauth: bool = False


class PendingLogins:
    """``state`` -> pending login. Single use, expiring, bounded (oldest evicted)."""

    def __init__(self, ttl: float = 600.0, clock: Callable[[], float] = time.time) -> None:
        self.ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._items: OrderedDict[str, PendingLogin] = OrderedDict()

    def start(self, binding_cookie: str, next_path: str, *, reauth: bool = False) -> PendingLogin:
        now = float(self._clock())
        pending = PendingLogin(
            state=secrets.token_urlsafe(32),
            nonce=secrets.token_urlsafe(32),
            verifier=secrets.token_urlsafe(48),
            binding=_sha(binding_cookie),
            next=next_path,
            created=now,
            reauth=reauth,
        )
        with self._lock:
            for key in [k for k, v in self._items.items() if now - v.created > self.ttl]:
                del self._items[key]
            while len(self._items) >= MAX_PENDING:
                self._items.popitem(last=False)
            self._items[pending.state] = pending
        return pending

    def take(self, state: str, binding_cookie: str | None) -> PendingLogin | None:
        """The pending login of ``state`` (removed: single use) when the cookie matches."""
        if not state or len(state) > 128:
            return None
        with self._lock:
            pending = self._items.pop(state, None)
        if pending is None or not binding_cookie:
            return None
        if float(self._clock()) - pending.created > self.ttl:
            return None
        if not hmac.compare_digest(pending.binding, _sha(binding_cookie)):
            return None
        return pending

    def __len__(self) -> int:
        return len(self._items)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


class ReplayCache:
    """Seen ``jti`` values of logout tokens until they expire (bounded)."""

    def __init__(self, clock: Callable[[], float] = time.time, max_items: int = 10000) -> None:
        self._clock = clock
        self._max = max_items
        self._lock = threading.Lock()
        self._seen: OrderedDict[str, float] = OrderedDict()

    def first_use(self, key: str, until: float) -> bool:
        now = float(self._clock())
        with self._lock:
            for item in [k for k, v in self._seen.items() if v < now]:
                del self._seen[item]
            if key in self._seen:
                return False
            self._seen[key] = until
            while len(self._seen) > self._max:
                self._seen.popitem(last=False)
        return True


class LogoutHandles:
    """One-time handles for the RP-initiated logout redirect: the ID token hint stays
    server-side, the page only carries an opaque handle (CSP ``form-action 'self'`` forbids
    a form POST that redirects to the IdP, so the redirect is a separate GET)."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._items: dict[str, tuple[float, str | None]] = {}

    def put(self, id_token: str | None) -> str:
        handle = secrets.token_urlsafe(24)
        now = float(self._clock())
        with self._lock:
            for key in [k for k, v in self._items.items() if now - v[0] > LOGOUT_HANDLE_TTL]:
                del self._items[key]
            if len(self._items) > MAX_PENDING:
                self._items.clear()
            self._items[handle] = (now, id_token)
        return handle

    def take(self, handle: str) -> tuple[bool, str | None]:
        with self._lock:
            item = self._items.pop(handle, None) if len(handle) <= 64 else None
        if item is None or float(self._clock()) - item[0] > LOGOUT_HANDLE_TTL:
            return False, None
        return True, item[1]


class SsoService:
    """SSO state of the chat service. Settings are re-read when ``sso.yaml`` changes; an
    invalid file disables SSO (fail closed for SSO, local login unaffected) and is reported."""

    def __init__(
        self,
        paths: Paths,
        base: SsoSettings | None = None,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.paths = paths
        self.base = base or SsoSettings()
        self.transport = transport
        self.clock = clock
        self.error: str | None = None
        self._lock = threading.Lock()
        self._stamp: tuple[int, int, int] | bool | None = False
        self._settings = SsoSettings()
        self._rp: RelyingParty | None = None
        self.pending = PendingLogins(clock=clock)
        self.replay = ReplayCache(clock=clock)
        self.logout_handles = LogoutHandles(clock=clock)
        self.last_sync: float = float("-inf")

    def settings(self) -> SsoSettings:
        stamp = file_stamp(sso_settings_file(self.paths))
        with self._lock:
            if stamp == self._stamp:
                return self._settings
            try:
                settings = load_sso_settings(self.paths, self.base)
                self.error = None
            except ConfigError as exc:
                log.warning("SSO disabled: %s", exc.message)
                settings, self.error = SsoSettings(), exc.message
            if settings != self._settings or self._rp is None:
                self._rp = RelyingParty(
                    settings, self.paths, transport=self.transport, clock=self.clock
                )
            self._settings, self._stamp = settings, stamp
            self.pending.ttl = settings.login_timeout_seconds
            return settings

    @property
    def enabled(self) -> bool:
        return self.settings().enabled

    def rp(self) -> RelyingParty:
        self.settings()
        with self._lock:
            if self._rp is None:  # pragma: no cover - settings() always builds one
                raise SsoError("not-configured")
            return self._rp

    def local_login_allowed(self, *identifiers: str) -> bool:
        """Local password login allowed for this login name (or account)?"""
        settings = self.settings()
        if not settings.enabled or settings.allow_local_login:
            return True
        wanted = {i.strip().lower() for i in identifiers if i}
        return bool(wanted & set(settings.break_glass_users))
