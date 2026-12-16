"""Web chat ("prompt web") settings (``chat:`` section).

Three interchangeable front ends, chosen in the installer (``--chat``):

* ``builtin``: the project's own chat UI, served by ``local-ai-chat.service``.
* ``openwebui``: Open WebUI in a digest-pinned container on loopback.
* ``librechat``: LibreChat (+ MongoDB) in digest-pinned containers on loopback.

In every mode the accounts are the *chat users* managed from the admin console
(``/etc/local-ai/chat/users.json``) and ``local-ai-chat.service`` owns the login: Caddy
publishes ``public_port`` with TLS and asks the chat service (``forward_auth``) before any
request reaches a third-party front end. See ``docs/architecture/web-chat.md``.
"""

from __future__ import annotations

import re
from ipaddress import ip_address
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator

from local_ai_infra.i18n.languages import AVAILABLE_LANGUAGES, DEFAULT_LANGUAGE, check_language
from local_ai_infra.settings.base import StrictModel

ChatFrontend = Literal["builtin", "openwebui", "librechat"]
CHAT_FRONTENDS: tuple[str, ...] = ("builtin", "openwebui", "librechat")

# Same rules as ``webchat/users.py`` (USERNAME_RE, GROUP_RE, EMAIL_RE); duplicated so the
# settings package does not import the web extra. A unit test keeps them equal.
SSO_USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_.-]{0,31}$")
SSO_GROUP_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
SSO_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$"
)
CLAIM_RE = re.compile(r"^[A-Za-z0-9_.:/#@+-]{1,256}$")
"""A claim name, or a dotted path into nested objects (``realm_access.roles``)."""
SCOPE_RE = re.compile(r"^[\x21\x23-\x5b\x5d-\x7e]{1,128}$")
"""RFC 6749 §3.3 ``scope-token``."""
CLIENT_ID_RE = re.compile(r"^[\x21-\x7e]{1,255}$")
ACR_RE = re.compile(r"^[\x21-\x7e]{1,255}$")
SSO_ALGS: tuple[str, ...] = (
    "RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512",
)  # fmt: skip
"""Asymmetric JWS algorithms the relying party can verify. ``none`` and HS* never are."""
DEFAULT_CLIENT_SECRET_FILE = "/etc/local-ai/secrets/chat-sso-client-secret"  # noqa: S105 - path
DEFAULT_SYNC_SECRET_FILE = "/etc/local-ai/secrets/chat-sso-sync-secret"  # noqa: S105 - path
SsoMfaMode = Literal["idp", "local", "idp-or-local"]


def _is_loopback_host(host: str | None) -> bool:
    name = (host or "").strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ip_address(name).is_loopback
    except ValueError:
        return False


def check_url(value: str, what: str, *, allow_loopback_http: bool, path_ok: bool = True) -> str:
    """An absolute ``https`` URL (``http`` only towards a loopback host with the dev flag)."""
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError(f"{what} must be an absolute https:// URL")
    if parts.scheme == "http" and not (allow_loopback_http and _is_loopback_host(parts.hostname)):
        raise ValueError(
            f"{what} must use https (http is accepted only for a loopback host with "
            "allow_insecure_loopback: true, for development)"
        )
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError(f"{what} must not contain a query, a fragment or credentials")
    if not path_ok and parts.path not in ("", "/"):
        raise ValueError(f"{what} must not contain a path")
    if any(ord(c) < 33 for c in value):
        raise ValueError(f"{what} must not contain spaces or control characters")
    return value


class SsoLogoutSettings(StrictModel):
    rp_initiated: bool = True
    """Sign out from the IdP too (OpenID Connect RP-Initiated Logout 1.0) when the IdP
    publishes an ``end_session_endpoint``. The ID token is then kept server-side for the
    ``id_token_hint`` (never in the cookie)."""
    backchannel: bool = True
    """Accept OpenID Connect Back-Channel Logout 1.0 at ``/_auth/sso/backchannel-logout``."""


class SsoSyncSettings(StrictModel):
    """Pull synchronization with the IdP's admin API (``provisioning: jit+pull``)."""

    adapter: Literal["none", "keycloak"] = "none"
    client_id: str = ""
    """Service-account client (client credentials grant) allowed to read users."""
    client_secret_file: str = DEFAULT_SYNC_SECRET_FILE
    admin_url: str = ""
    """Keycloak: ``https://<host>/admin/realms/<realm>``; empty = derived from the issuer."""
    realm: str = ""
    """Keycloak realm; empty = derived from the issuer (``.../realms/<realm>``)."""
    interval_minutes: int = Field(default=15, ge=5, le=1440)
    max_disable_ratio: float = Field(default=0.5, gt=0.0, le=1.0)
    """Safety net: a run that would disable more than this share of the SSO users (and more
    than 5) changes nothing and reports an error (wrong realm, broken admin API...)."""

    @field_validator("client_id")
    @classmethod
    def _client_id(cls, value: str) -> str:
        if value and not CLIENT_ID_RE.match(value):
            raise ValueError("client_id: printable ASCII without spaces, at most 255")
        return value

    @field_validator("realm")
    @classmethod
    def _realm(cls, value: str) -> str:
        if value and not re.match(r"^[A-Za-z0-9_.-]{1,255}$", value):
            raise ValueError("realm: letters, digits, '_', '.', '-'")
        return value


class SsoSettings(StrictModel):
    """Single sign-on of the chat users with an OpenID Connect IdP (Keycloak, ...).

    Off by default: the local accounts (C-1) stay the only way in until an administrator
    configures and enables an IdP, and even then local login stays available unless
    ``allow_local_login`` is turned off (``break_glass_users`` keep it). Effective values:
    ``chat.sso`` of ``config.yaml`` overridden by ``/etc/local-ai/chat/sso.yaml`` (written by
    the console, the CLI and Ansible). See ``docs/administration/sso.md``."""

    enabled: bool = False
    issuer: str = ""
    """Exact ``iss`` of the IdP; discovery at ``<issuer>/.well-known/openid-configuration``."""
    client_id: str = ""
    client_secret_file: str = DEFAULT_CLIENT_SECRET_FILE
    """0600 file with the client secret (write-only from the console; Ansible Vault)."""
    client_auth: Literal["client_secret_basic", "client_secret_post", "none"] = (
        "client_secret_basic"
    )
    """Token endpoint authentication (``none``: public client, PKCE only)."""
    scopes: tuple[str, ...] = ("openid", "email", "profile")
    display_name: str = "SSO"
    """Label of the login button: "Sign in with <display_name>"."""
    base_url: str = ""
    """Public chat URL used to build the redirect URIs; empty = ``https://<first TLS name>:
    <chat.public_port>/``. Must match the redirect URI registered at the IdP."""
    username_claim: str = "preferred_username"
    email_claim: str = "email"
    given_name_claim: str = "given_name"
    family_name_claim: str = "family_name"
    groups_claim: str = "groups"
    roles_claim: str = ""
    """Dotted path to a role list, e.g. ``realm_access.roles`` (Keycloak realm roles) or
    ``resource_access.<client>.roles`` (client roles). Mapped as ``role:<name>``."""
    require_email_verified: bool = True
    group_mapping: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    """IdP group (leading ``/`` ignored) or ``role:<name>`` -> local chat groups."""
    default_groups: tuple[str, ...] = ()
    """Local groups of every SSO user (managed like mapped groups)."""
    allow_unmapped: bool = False
    """``False``: a user whose claims map to no local group is refused."""
    link_existing_by_email: bool = False
    """First SSO login of an existing *local* account with the same verified e-mail:
    ``True`` links it automatically, ``False`` refuses (the admin links it from the console)."""
    allow_local_login: bool = True
    """Local user name + password login (the default: local management is kept)."""
    break_glass_users: tuple[str, ...] = ()
    """Local accounts (user names or e-mails) still allowed to log in with a password when
    ``allow_local_login`` is ``False``."""
    mfa: SsoMfaMode = "idp-or-local"
    """``idp-or-local``: skip the local TOTP when the IdP asserts MFA (``required_acr`` /
    ``mfa_amr``), else apply the local policy. ``idp``: never ask a local TOTP; when
    ``required_acr``/``mfa_amr`` are set the IdP *must* assert them (else refused).
    ``local``: always apply the local TOTP policy."""
    required_acr: tuple[str, ...] = ()
    """``acr`` values that mean "MFA done" (IdP-specific, e.g. a Keycloak LoA name)."""
    mfa_amr: tuple[str, ...] = ("mfa", "otp", "hwk")
    """``amr`` values (RFC 8176) that mean "MFA done"."""
    request_acr_values: bool = False
    """Send ``acr_values`` = ``required_acr`` in the authorization request (voluntary)."""
    provisioning: Literal["jit", "jit+pull"] = "jit"
    sync: SsoSyncSettings = SsoSyncSettings()
    logout: SsoLogoutSettings = SsoLogoutSettings()
    userinfo: bool = False
    """Also call the userinfo endpoint; its claims fill the ones the ID token lacks."""
    clock_skew_seconds: int = Field(default=60, ge=0, le=600)
    ca_file: str | None = None
    """Extra CA bundle (PEM) for an IdP behind a private PKI."""
    http_timeout_seconds: float = Field(default=10.0, ge=1.0, le=120.0)
    allowed_algs: tuple[str, ...] = SSO_ALGS
    reauth_max_age_seconds: int = Field(default=600, ge=60, le=86400)
    """SSO users have no local password: sensitive account actions require an IdP sign-in
    younger than this (else "sign in again" with ``prompt=login``)."""
    login_timeout_seconds: int = Field(default=600, ge=60, le=3600)
    """Lifetime of a pending sign-in (``state``, ``nonce``, PKCE verifier)."""
    allow_insecure_loopback: bool = False
    """Development only: accept ``http://`` for a loopback issuer (tests, local IdP)."""

    @field_validator("client_id")
    @classmethod
    def _client_id(cls, value: str) -> str:
        if value and not CLIENT_ID_RE.match(value):
            raise ValueError("client_id: printable ASCII without spaces, at most 255")
        return value

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(dict.fromkeys(s.strip() for s in value if s.strip()))
        for scope in cleaned:
            if not SCOPE_RE.match(scope):
                raise ValueError(f"invalid scope: {scope!r}")
        if "openid" not in cleaned:
            raise ValueError("scopes must include 'openid'")
        return cleaned

    @field_validator("display_name")
    @classmethod
    def _display_name(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 64 or any(ord(c) < 32 for c in value):
            raise ValueError("display_name: 1 to 64 printable characters")
        return value

    @field_validator(
        "username_claim", "email_claim", "given_name_claim", "family_name_claim", "groups_claim"
    )
    @classmethod
    def _claim(cls, value: str) -> str:
        if not CLAIM_RE.match(value):
            raise ValueError(f"invalid claim name: {value!r}")
        return value

    @field_validator("roles_claim")
    @classmethod
    def _roles_claim(cls, value: str) -> str:
        if value and not CLAIM_RE.match(value):
            raise ValueError(f"invalid claim path: {value!r}")
        return value

    @field_validator("group_mapping")
    @classmethod
    def _mapping(cls, value: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
        cleaned: dict[str, tuple[str, ...]] = {}
        for key, targets in value.items():
            name = key.strip()
            if not name or len(name) > 256 or any(ord(c) < 32 for c in name):
                raise ValueError(f"group_mapping: invalid IdP group or role {key!r}")
            for target in targets:
                if not SSO_GROUP_RE.match(target):
                    raise ValueError(
                        f"group_mapping[{name!r}]: {target!r} is not a valid local group name"
                    )
            cleaned[name] = tuple(dict.fromkeys(targets))
        return cleaned

    @field_validator("default_groups")
    @classmethod
    def _defaults(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for target in value:
            if not SSO_GROUP_RE.match(target):
                raise ValueError(f"default_groups: {target!r} is not a valid local group name")
        return tuple(dict.fromkeys(value))

    @field_validator("break_glass_users")
    @classmethod
    def _break_glass(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(dict.fromkeys(v.strip().lower() for v in value if v.strip()))
        for item in cleaned:
            if not (SSO_USERNAME_RE.match(item) or SSO_EMAIL_RE.match(item)):
                raise ValueError(f"break_glass_users: {item!r} is not a user name or e-mail")
        return cleaned

    @field_validator("required_acr", "mfa_amr")
    @classmethod
    def _acr(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(dict.fromkeys(v.strip() for v in value if v.strip()))
        for item in cleaned:
            if not ACR_RE.match(item):
                raise ValueError(f"invalid acr/amr value: {item!r}")
        return cleaned

    @field_validator("allowed_algs")
    @classmethod
    def _algs(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(dict.fromkeys(v.strip() for v in value if v.strip()))
        bad = [a for a in cleaned if a not in SSO_ALGS]
        if bad:
            raise ValueError(
                f"allowed_algs: unsupported {', '.join(bad)} (only {', '.join(SSO_ALGS)}; "
                "'none' and HS* are never accepted)"
            )
        if not cleaned:
            raise ValueError("allowed_algs must not be empty")
        return cleaned

    @field_validator("client_secret_file")
    @classmethod
    def _secret_path(cls, value: str) -> str:
        value = value.strip()
        if value and not value.startswith("/"):
            raise ValueError("client_secret_file must be an absolute path")
        return value

    @field_validator("ca_file")
    @classmethod
    def _ca_path(cls, value: str | None) -> str | None:
        value = (value or "").strip() or None
        if value is not None and not value.startswith("/"):
            raise ValueError("ca_file must be an absolute path")
        return value

    @model_validator(mode="after")
    def _coherent(self) -> SsoSettings:
        loop = self.allow_insecure_loopback
        if self.issuer:
            check_url(self.issuer, "issuer", allow_loopback_http=loop)
        if self.base_url:
            check_url(self.base_url, "base_url", allow_loopback_http=loop, path_ok=False)
        if self.sync.admin_url:
            check_url(self.sync.admin_url, "sync.admin_url", allow_loopback_http=loop)
        if self.sync.client_secret_file and not self.sync.client_secret_file.startswith("/"):
            raise ValueError("sync.client_secret_file must be absolute")
        if not self.enabled:
            return self
        if not self.issuer:
            raise ValueError("an enabled SSO configuration needs issuer")
        if not self.client_id:
            raise ValueError("an enabled SSO configuration needs client_id")
        if self.client_auth != "none" and not self.client_secret_file:
            raise ValueError("client_secret_file is required unless client_auth is 'none'")
        if not self.allow_local_login and not self.break_glass_users:
            raise ValueError(
                "allow_local_login: false needs at least one break_glass_users entry (a local "
                "account that can still log in when the IdP is down)"
            )
        if self.provisioning == "jit+pull":
            if self.sync.adapter == "none":
                raise ValueError("provisioning 'jit+pull' needs sync.adapter (e.g. keycloak)")
            if not self.sync.client_id:
                raise ValueError("provisioning 'jit+pull' needs sync.client_id")
            if (
                self.sync.adapter == "keycloak"
                and not self.sync.admin_url
                and "/realms/" not in self.issuer
            ):
                raise ValueError(
                    "sync: cannot derive the Keycloak admin URL from the issuer; set sync.admin_url"
                )
        return self


class ChatSettings(StrictModel):
    enabled: bool = False
    """Off until the installer (or ``local-ai chat setup``) enables it."""
    frontend: ChatFrontend = "builtin"
    bind: str = "127.0.0.1"
    """Address of ``local-ai-chat.service`` (and of the front-end container). Loopback only."""
    internal_port: int = Field(default=8091, ge=1024, le=65535)
    """``local-ai-chat.service``: login, sessions, forward-auth check, built-in UI."""
    frontend_port: int = Field(default=8092, ge=1024, le=65535)
    """Loopback port of the Open WebUI or LibreChat container (unused by ``builtin``)."""
    public_port: int = Field(default=443, ge=1, le=65535)
    """HTTPS port Caddy serves the chat on (same TLS names and mode as the console)."""
    session_idle_minutes: int = Field(default=60, ge=5, le=1440)
    session_absolute_hours: int = Field(default=12, ge=1, le=168)
    login_max_failures: int = Field(default=5, ge=3, le=20)
    lockout_base_seconds: int = Field(default=30, ge=5, le=3600)
    lockout_max_seconds: int = Field(default=900, ge=60, le=86400)
    history: bool = True
    """Keep conversations server-side (built-in UI). Third-party front ends keep their own."""
    history_retention_days: int = Field(default=90, ge=0, le=3650)
    """Delete conversations older than this (0 = keep forever)."""
    default_models: tuple[str, ...] = ()
    """Models a new user may use (names or fnmatch patterns; empty = every served model)."""
    mfa: Literal["off", "optional", "required"] = "optional"
    """Second factor (TOTP) policy for chat users: ``optional`` lets users enroll and lets
    admins require it per user or per group; ``required`` forces enrollment at next login."""
    link_ttl_hours: int = Field(default=48, ge=1, le=336)
    """Validity of invitation and password-reset links sent by e-mail."""
    personal_tokens: bool = True
    """Chat users may create personal API tokens (CLI/IDE clients) bound to their account."""
    personal_token_max_per_user: int = Field(default=5, ge=1, le=50)
    personal_token_max_days: int = Field(default=90, ge=1, le=730)
    """Longest validity a personal token may have; every personal token expires."""
    container_engine: Literal["auto", "podman", "docker"] = "auto"
    """Engine for ``openwebui``/``librechat`` (``auto``: podman, then docker)."""
    default_language: str = DEFAULT_LANGUAGE
    """UI and e-mail language of chat users without a preference of their own, when the browser
    asks for no available language (one of ``i18n.AVAILABLE_LANGUAGES``; installer choice)."""
    sso: SsoSettings = SsoSettings()
    """Single sign-on with an OpenID Connect IdP (off by default; local accounts kept).
    ``/etc/local-ai/chat/sso.yaml`` overrides these values (``webchat/sso_config.py``)."""

    @field_validator("default_language")
    @classmethod
    def _known_language(cls, value: str) -> str:
        code = check_language(value)
        if code is None:
            raise ValueError(f"a language is required (one of {', '.join(AVAILABLE_LANGUAGES)})")
        return code

    @field_validator("bind")
    @classmethod
    def _loopback_only(cls, value: str) -> str:
        if not ip_address(value).is_loopback:
            raise ValueError("the chat service binds loopback only; Caddy publishes it (D-02)")
        return value

    @model_validator(mode="after")
    def _coherent(self) -> ChatSettings:
        if self.internal_port == self.frontend_port:
            raise ValueError("chat.internal_port and chat.frontend_port must differ")
        if self.public_port in (self.internal_port, self.frontend_port):
            raise ValueError("chat.public_port must differ from the loopback ports")
        return self

    def public_url(self, host: str) -> str:
        port = "" if self.public_port == 443 else f":{self.public_port}"
        return f"https://{host}{port}/"
