"""LibreChat front end (``chat.frontend: librechat``), ``docs/architecture/web-chat.md`` §7.3.

Authentication (decision C-2): LibreChat has **no** trusted-header / reverse-proxy login
(documented methods: e-mail, LDAP, OAuth2 social logins, OpenID Connect, SAML, passkeys;
``docs/research/chat-frontends.md``). The documented option that keeps our login the only
one is **OpenID Connect against ``local-ai-chat.service``** (:mod:`local_ai_infra.webchat.oidc`):

* LibreChat: ``ALLOW_EMAIL_LOGIN=false``, ``ALLOW_REGISTRATION=false``,
  ``ALLOW_PASSWORD_RESET=false``, ``OPENID_AUTO_REDIRECT=true`` (the login page goes straight
  to the provider), ``OPENID_USE_END_SESSION_ENDPOINT=true`` (logout ends our session too).
* Provider: the chat service, issuer ``https://<chat name>[:port]/_auth/oidc``. Its
  ``/authorize`` requires a chat session, so the browser only ever sees our login page.
  LibreChat's server-side calls (discovery, token, userinfo, JWKS) go through Caddy on
  loopback: the container maps the chat name to 127.0.0.1 (``--add-host``) and trusts Caddy's
  ``tls internal`` root (``NODE_EXTRA_CA_CERTS``), because LibreChat's OpenID client refuses
  plain-HTTP issuers.
* Caddy's ``forward_auth`` still guards every LibreChat request (C-2, C-5): a LibreChat
  session cookie alone is useless without a valid chat session.

Models: one ``endpoints.custom`` entry pointing at the API front with this front end's
gateway token (client ``chat-gateway-librechat``, environment variable, never in the YAML)
and ``X-Local-AI-User: {{LIBRECHAT_USER_USERNAME}}`` (the username comes from our
``preferred_username`` claim). The API front re-checks the user and applies the model policy.

MongoDB runs in its own container (own network namespace, published on loopback only,
authentication on). Meilisearch and the RAG API are not installed (``SEARCH=false``, no
``RAG_API_URL``): conversation search and file search are off.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import yaml

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.webchat.frontends import containers as c
from local_ai_infra.webchat.frontends.base import (
    USER_HEADER,
    ChatCheck,
    ChatPlan,
    PlannedChatStep,
)
from local_ai_infra.webchat.gateway import (
    ensure_gateway_token,
    gateway_token_file,
    revoke_gateway_token,
)
from local_ai_infra.webchat.users import ChatUserStore

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.webchat.users import ChatUser

NAME = "librechat"
UNIT = "local-ai-librechat.service"
MONGO_UNIT = "local-ai-librechat-mongodb.service"
CONTAINER = "local-ai-librechat"
MONGO_CONTAINER = "local-ai-librechat-mongodb"
IMAGE_KEY = "librechat"
MONGO_IMAGE_KEY = "mongodb"
GATEWAY_CLIENT = "chat-gateway-librechat"
IDENTITY_HEADER = USER_HEADER
IDENTITY_VALUE = "{{LIBRECHAT_USER_USERNAME}}"
OIDC_CLIENT_ID = "librechat"
OIDC_CALLBACK = "/oauth/openid/callback"
ACCOUNT_PATH = "/_auth/account"
GUIDE_PATH = "/_auth/guide"
DATA_DIR = f"{c.CHAT_STATE}/{NAME}"
ETC_DIR = f"{c.CHAT_ETC}/{NAME}"
ENV_FILE = f"{ETC_DIR}/{NAME}.env"
MONGO_ENV_FILE = f"{ETC_DIR}/mongodb.env"
CONFIG_FILE = f"{ETC_DIR}/librechat.yaml"
EXTRA_CA_FILE = f"{ETC_DIR}/extra-ca.pem"
"""Operator-supplied CA bundle (``provided`` TLS mode with a private CA)."""
CONTAINER_CA = "/app/local-ai-ca/ca.pem"
NODE_UID = "1000:1000"
"""The image's ``node`` user (``USER node`` in LibreChat's Dockerfile, node:alpine uid 1000)."""
MONGO_USER = "localai"
MONGO_DB = "LibreChat"
WRITABLE_DIRS = ("uploads", "images", "logs")
CONFIG_VERSION = "1.3.19"
"""``version`` of ``librechat.example.yaml`` at v0.8.9."""
DRY_RUN_TOKEN = "<generated-at-install>"  # noqa: S105 - placeholder shown in dry-run only


def mongo_port(ctx: AppContext) -> int:
    """MongoDB's loopback port: ``chat.frontend_port + 1`` (checked for collisions)."""
    port = ctx.settings.chat.frontend_port + 1
    s = ctx.settings
    taken = {
        s.chat.internal_port: "chat.internal_port",
        s.chat.public_port: "chat.public_port",
        s.api_front.internal_port: "api_front.internal_port",
        s.server.api_port: "server.api_port",
        s.web.internal_port: "web.internal_port",
        s.web.public_port: "web.public_port",
        s.web.http_port: "web.http_port",
    }
    if port > 65535 or port in taken:
        raise ConfigError(
            f"LibreChat's MongoDB port {port} (chat.frontend_port + 1) collides with "
            f"{taken.get(port, 'the port range')}",
            hint="choose another chat.frontend_port",
        )
    return port


def issuer_url(public_url: str) -> str:
    return f"{public_url.rstrip('/')}/_auth/oidc"


def librechat_env(
    *,
    bind: str,
    port: int,
    public_url: str,
    issuer: str,
    mongo_uri: str,
    jwt_secret: str,
    jwt_refresh_secret: str,
    creds_key: str,
    creds_iv: str,
    openid_client_secret: str,
    openid_session_secret: str,
    gateway_token: str,
    refresh_token_ms: int,
    ca_file: str | None,
) -> dict[str, str]:
    """Environment of the LibreChat container (pure). Names verified against LibreChat
    v0.8.9 ``.env.example``, ``api/strategies/openidStrategy.js`` and
    ``api/server/routes/config.js`` (docs/research/chat-frontends.md)."""
    env = {
        "HOST": bind,
        "PORT": str(port),
        "NODE_ENV": "production",
        "DOMAIN_CLIENT": public_url,
        "DOMAIN_SERVER": public_url,
        "TRUST_PROXY": "1",
        "NO_INDEX": "true",
        "CONFIG_PATH": "/app/librechat.yaml",
        "MONGO_URI": mongo_uri,
        # No Meilisearch, no RAG API, only our custom endpoint
        "SEARCH": "false",
        "MEILI_NO_ANALYTICS": "true",
        "ENDPOINTS": "custom",
        # One LibreChat process, in-memory job store: lets the scheduler arm (else schedule
        # writes are refused) and is true for this deployment
        "SCHEDULES_SINGLE_PROCESS": "true",
        # Login owned by local-ai-chat.service (C-2): OpenID Connect only
        "ALLOW_EMAIL_LOGIN": "false",
        "ALLOW_REGISTRATION": "false",
        "ALLOW_SOCIAL_LOGIN": "true",
        "ALLOW_SOCIAL_REGISTRATION": "true",
        "ALLOW_PASSWORD_RESET": "false",
        "ALLOW_ACCOUNT_DELETION": "false",
        "ALLOW_EMAIL_CHANGE": "false",
        "ALLOW_PASSKEY_LOGIN": "false",
        "ALLOW_SHARED_LINKS_PUBLIC": "false",
        "OPENID_ISSUER": issuer,
        "OPENID_CLIENT_ID": OIDC_CLIENT_ID,
        "OPENID_CLIENT_SECRET": openid_client_secret,
        "OPENID_SESSION_SECRET": openid_session_secret,
        "OPENID_SCOPE": "openid profile email",
        "OPENID_CALLBACK_URL": OIDC_CALLBACK,
        "OPENID_AUTO_REDIRECT": "true",
        "OPENID_USE_PKCE": "true",
        "OPENID_USE_END_SESSION_ENDPOINT": "true",
        "OPENID_USERNAME_CLAIM": "preferred_username",
        "OPENID_NAME_CLAIM": "name",
        "OPENID_EMAIL_CLAIM": "email",
        "OPENID_BUTTON_LABEL": "Sign in",
        # Links to the chat service's account page (password, 2FA, tokens) and user guide
        "CUSTOM_FOOTER": f"[My account]({ACCOUNT_PATH}) · [User guide]({GUIDE_PATH})",
        # LibreChat's own tokens (its session lives no longer than ours)
        "JWT_SECRET": jwt_secret,
        "JWT_REFRESH_SECRET": jwt_refresh_secret,
        "REFRESH_TOKEN_EXPIRY": str(refresh_token_ms),
        "CREDS_KEY": creds_key,
        "CREDS_IV": creds_iv,
        # Read by librechat.yaml (${LOCAL_AI_GATEWAY_TOKEN}); the YAML holds no secret
        "LOCAL_AI_GATEWAY_TOKEN": gateway_token,
    }
    if ca_file:
        env["NODE_EXTRA_CA_CERTS"] = ca_file
    return env


def mongodb_env(password: str) -> dict[str, str]:
    return {
        "MONGO_INITDB_ROOT_USERNAME": MONGO_USER,
        "MONGO_INITDB_ROOT_PASSWORD": password,
    }


def mongo_uri(bind: str, port: int, password: str) -> str:
    return (
        f"mongodb://{MONGO_USER}:{password}@{c.loopback_host(bind)}:{port}/{MONGO_DB}"
        "?authSource=admin"
    )


def librechat_yaml(*, api_base_url: str, default_models: list[str]) -> str:
    """``librechat.yaml``: one custom endpoint (the API front), OpenID as the only login."""
    config: dict[str, Any] = {
        "version": CONFIG_VERSION,
        "cache": True,
        "registration": {"socialLogins": ["openid"]},
        "balance": {"enabled": False},
        "endpoints": {
            "custom": [
                {
                    "name": "local-ai",
                    "apiKey": "${LOCAL_AI_GATEWAY_TOKEN}",
                    "baseURL": api_base_url,
                    "models": {"default": default_models or ["default"], "fetch": True},
                    "titleConvo": True,
                    "titleModel": "current_model",
                    "modelDisplayLabel": "local-ai",
                    "headers": {IDENTITY_HEADER: IDENTITY_VALUE},
                }
            ]
        },
    }
    header = (
        "# Managed by local-ai-infra (`local-ai chat setup`): edits are overwritten.\n"
        "# No secret here: the gateway token comes from the 0600 environment file.\n"
    )
    return header + yaml.safe_dump(config, sort_keys=False)


class LibreChatFrontend:
    name = NAME
    title = "LibreChat"

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport

    @staticmethod
    def _etc(ctx: AppContext) -> Path:
        return ctx.paths.host(ETC_DIR)

    @staticmethod
    def _data(ctx: AppContext) -> Path:
        return ctx.paths.host(DATA_DIR)

    # -- plan --------------------------------------------------------------------------------
    def plan(self, ctx: AppContext) -> ChatPlan:
        app, mongo = c.image_spec(IMAGE_KEY), c.image_spec(MONGO_IMAGE_KEY)
        engine = c.detect_engine(ctx)
        chat = ctx.settings.chat
        port = mongo_port(ctx)
        issuer = issuer_url(c.chat_public_url(ctx))
        steps = []
        for spec in (app, mongo):
            present = c.image_present(ctx, engine, spec.ref)
            steps.append(
                PlannedChatStep(
                    f"{'use' if present else 'pull'} {spec.name} {spec.version} image",
                    f"{spec.ref} via {c.engine_name(engine)}",
                )
            )
        steps += [
            PlannedChatStep(
                "chat gateway token for LibreChat",
                f"client {GATEWAY_CLIENT}, identity header {IDENTITY_HEADER}",
            ),
            PlannedChatStep(
                "register LibreChat with the chat service's OpenID provider",
                f"issuer {issuer}, client {OIDC_CLIENT_ID}",
            ),
            PlannedChatStep(
                "generate secrets, librechat.yaml and the container environments",
                f"{ENV_FILE}, {MONGO_ENV_FILE} (0600), {CONFIG_FILE}",
            ),
            PlannedChatStep(
                "create the data directories", f"{DATA_DIR}/{{mongodb,uploads,images,logs,ca}}"
            ),
            PlannedChatStep(
                f"install and start {MONGO_UNIT} and {UNIT}",
                f"MongoDB on {chat.bind}:{port}; LibreChat on {chat.bind}:{chat.frontend_port}, "
                "login by OpenID Connect against local-ai-chat.service",
            ),
        ]
        return ChatPlan(
            frontend=NAME,
            steps=steps,
            units=[MONGO_UNIT, UNIT],
            images=[app.ref, mongo.ref],
            data_dirs=[DATA_DIR],
        )

    # -- install -----------------------------------------------------------------------------
    def install(self, ctx: AppContext, tx: Transaction, plan: ChatPlan) -> None:
        from local_ai_infra.webchat import oidc  # noqa: PLC0415 - needs the web extra

        ctx.require_root("installing the LibreChat chat front end")
        app, mongo = c.image_spec(IMAGE_KEY), c.image_spec(MONGO_IMAGE_KEY)
        engine = c.detect_engine(ctx)
        chat, front, server = ctx.settings.chat, ctx.settings.api_front, ctx.settings.server
        port = mongo_port(ctx)
        public_url = c.chat_public_url(ctx)
        issuer = issuer_url(public_url)
        c.pull_images(ctx, tx, engine, NAME, [app.ref, mongo.ref])
        token = _read(
            ensure_gateway_token(ctx, tx, client=GATEWAY_CLIENT, user_header=IDENTITY_HEADER)
        )
        etc, data = self._etc(ctx), self._data(ctx)
        changed = c.ensure_dir(ctx, tx, etc, mode=0o750, owner=f"root:{server.service_group}")
        s = etc / "secrets"
        secret = {
            "jwt": c.ensure_secret(ctx, tx, s / "jwt-secret"),
            "jwt_refresh": c.ensure_secret(ctx, tx, s / "jwt-refresh-secret"),
            "creds_key": c.ensure_secret(ctx, tx, s / "creds-key", nbytes=32),
            "creds_iv": c.ensure_secret(ctx, tx, s / "creds-iv", nbytes=16),
            "mongo": c.ensure_secret(ctx, tx, s / "mongodb-password", nbytes=24),
            "oidc_client": c.ensure_secret(ctx, tx, s / "openid-client-secret"),
            "oidc_session": c.ensure_secret(ctx, tx, s / "openid-session-secret"),
        }
        changed |= oidc.ensure_signing_key(ctx, tx)
        changed |= oidc.register_client(
            ctx,
            tx,
            issuer=issuer,
            client_id=OIDC_CLIENT_ID,
            client_secret=secret["oidc_client"],
            redirect_uris=(public_url + OIDC_CALLBACK,),
        )
        changed |= c.ensure_dir(ctx, tx, data, mode=0o750)
        changed |= c.ensure_dir(ctx, tx, data / "mongodb", mode=0o700)
        for sub in WRITABLE_DIRS:
            changed |= c.ensure_dir(ctx, tx, data / sub, mode=0o700, owner=NODE_UID)
        changed |= c.ensure_dir(ctx, tx, data / "ca", mode=0o755)
        ca_changed, has_ca = self._install_ca(ctx, tx)
        changed |= ca_changed
        env = librechat_env(
            bind=chat.bind,
            port=chat.frontend_port,
            public_url=public_url,
            issuer=issuer,
            mongo_uri=mongo_uri(chat.bind, port, secret["mongo"]),
            jwt_secret=secret["jwt"],
            jwt_refresh_secret=secret["jwt_refresh"],
            creds_key=secret["creds_key"],
            creds_iv=secret["creds_iv"],
            openid_client_secret=secret["oidc_client"],
            openid_session_secret=secret["oidc_session"],
            gateway_token=token or DRY_RUN_TOKEN,
            refresh_token_ms=chat.session_absolute_hours * 3600 * 1000,
            ca_file=CONTAINER_CA if has_ca else None,
        )
        header = "Managed by local-ai-infra: edits are overwritten. Contains secrets (0600)."
        changed |= c.write_secret_file(
            tx, ctx.paths.host(ENV_FILE), c.render_env_file(env, header=header)
        )
        changed |= c.write_secret_file(
            tx,
            ctx.paths.host(MONGO_ENV_FILE),
            c.render_env_file(mongodb_env(secret["mongo"]), header=header),
        )
        models = [m.alias or m.id for m in ctx.settings.models.selected]
        api_base = f"http://{c.loopback_host(front.bind)}:{front.internal_port}/v1"
        changed |= tx.write_file(
            ctx.paths.host(CONFIG_FILE),
            librechat_yaml(api_base_url=api_base, default_models=models).encode(),
            mode=0o644,
        )
        name = c.chat_server_name(ctx)
        common = {"ENGINE": engine, "BIND": chat.bind, "MONGO_PORT": str(port)}
        changed |= c.write_unit(
            ctx,
            tx,
            MONGO_UNIT,
            c.render_unit(
                MONGO_UNIT,
                common
                | {
                    "VERSION": mongo.version,
                    "IMAGE": mongo.ref,
                    "ENV_FILE": MONGO_ENV_FILE,
                    "DATA_DIR": f"{DATA_DIR}/mongodb",
                },
            ),
        )
        changed |= c.write_unit(
            ctx,
            tx,
            UNIT,
            c.render_unit(
                UNIT,
                common
                | {
                    "VERSION": app.version,
                    "IMAGE": app.ref,
                    "ENV_FILE": ENV_FILE,
                    "CONFIG_FILE": CONFIG_FILE,
                    "DATA_DIR": DATA_DIR,
                    "PORT": str(chat.frontend_port),
                    "ISSUER_HOST": name,
                    "ADD_HOST": add_host_option(name),
                },
            ),
        )
        c.enable_units(ctx, tx, [MONGO_UNIT, UNIT], changed=changed)

    def _install_ca(self, ctx: AppContext, tx: Transaction) -> tuple[bool, bool]:
        """Copy the CA LibreChat must trust to reach the issuer through Caddy: Caddy's
        ``tls internal`` root, or an operator-supplied bundle. ``(changed, present)``."""
        from local_ai_infra.settings.web import load_web_settings  # noqa: PLC0415
        from local_ai_infra.webadmin.caddy import CaddyLayout  # noqa: PLC0415

        web = load_web_settings(ctx.paths.etc, ctx.settings.web.model_dump())
        extra = ctx.paths.host(EXTRA_CA_FILE)
        source: Path | None = None
        if extra.is_file():
            source = extra
        elif web.tls_mode == "internal":
            source = CaddyLayout.from_ctx(ctx).local_ca_root()
        target = self._data(ctx) / "ca" / "ca.pem"
        if source is None:
            return tx.remove_file(target), False
        if not source.is_file():
            ctx.console.warn(
                f"LibreChat: {source} not found yet (Caddy not started?): LibreChat cannot reach "
                "the OpenID provider until `local-ai chat setup` runs again after Caddy"
            )
            return False, target.is_file()
        return tx.write_file(target, source.read_bytes(), mode=0o644), True

    # -- verify ------------------------------------------------------------------------------
    def verify(self, ctx: AppContext, plan: ChatPlan) -> list[ChatCheck]:
        checks: list[ChatCheck] = []
        try:
            engine = c.detect_engine(ctx)
        except Exception as exc:  # noqa: BLE001 - reported as a failed check
            checks.append(ChatCheck("container engine", False, str(exc)))
        else:
            checks.append(c.check_container(ctx, engine, MONGO_CONTAINER))
            checks.append(c.check_container(ctx, engine, CONTAINER))
        chat = ctx.settings.chat
        host = c.loopback_host(chat.bind)
        base = f"http://{host}:{chat.frontend_port}"
        issuer = issuer_url(c.chat_public_url(ctx))
        with httpx.Client(transport=self.transport, timeout=5.0) as client:
            checks.append(
                c.check_http(
                    client,
                    "LibreChat health (loopback)",
                    f"{base}/health",
                    accept=lambda r: r.status_code == 200,
                    describe="200 OK",
                )
            )
            checks.append(_check_login_config(client, base))
            checks.append(
                c.check_http(
                    client,
                    "OpenID provider of local-ai-chat",
                    f"http://{host}:{chat.internal_port}/_auth/oidc/.well-known/openid-configuration",
                    accept=lambda r: r.status_code == 200 and _issuer_of(r) == issuer,
                    describe=f"200 with issuer {issuer} (is the OIDC router included?)",
                )
            )
        checks.append(c.check_login_gate(ctx, transport=self.transport))
        checks.append(
            c.check_gateway_models(
                ctx,
                token=_read(gateway_token_file(ctx.paths, GATEWAY_CLIENT)),
                user_header=IDENTITY_HEADER,
                user_value=_first_enabled_username(ctx),
                transport=self.transport,
            )
        )
        return checks

    # -- uninstall --------------------------------------------------------------------------
    def uninstall(self, ctx: AppContext, tx: Transaction, *, keep_data: bool) -> None:
        from local_ai_infra.webchat import oidc  # noqa: PLC0415 - needs the web extra

        ctx.require_root("removing the LibreChat chat front end")
        c.remove_units(ctx, tx, [MONGO_UNIT, UNIT])
        try:
            engine: str | None = c.detect_engine(ctx)
        except Exception as exc:  # noqa: BLE001 - nothing to remove without an engine
            ctx.console.warn(f"LibreChat: {exc}; containers and images left as they are")
            engine = None
        if engine:
            c.remove_container(ctx, tx, engine, CONTAINER)
            c.remove_container(ctx, tx, engine, MONGO_CONTAINER)
            c.remove_pulled_images(ctx, tx, engine, NAME)
        revoke_gateway_token(ctx, tx, GATEWAY_CLIENT)
        oidc.unregister_client(ctx, tx, OIDC_CLIENT_ID)
        for path in (ENV_FILE, MONGO_ENV_FILE, CONFIG_FILE):
            tx.remove_file(ctx.paths.host(path))
        if keep_data:
            ctx.console.info(f"kept {DATA_DIR} and the secrets in {ETC_DIR} (--keep-data)")
            return
        for directory in (self._etc(ctx), self._data(ctx)):
            c.remove_tree(ctx, tx, directory)

    # -- account mirror ----------------------------------------------------------------------
    def sync_user(self, ctx: AppContext, username: str, user: ChatUser | None) -> None:
        """Nothing is pushed to LibreChat (documented in
        ``docs/administration/chat-frontends.md``):

        * disable: LibreChat's only tool (``npm run ban-user``) cannot be undone; the user is
          refused anyway by forward_auth, the OpenID provider and the API front;
        * display name: refreshed from our ``name`` claim at the next login;
        * delete: ``npm run delete-user`` requires every LibreChat process to be stopped
          (without Redis), so it is an operator step. Until then the account is unreachable
          (no chat session, no OpenID code), and a recreated username gets a new OpenID
          subject that LibreChat refuses to merge with the old account.
        """
        if not (ctx.paths.systemd_units / UNIT).exists():
            return
        if user is None:
            ctx.console.info(
                f"LibreChat: {username!r} can no longer sign in; to purge its LibreChat data: "
                f"systemctl stop {UNIT} && <engine> run --rm ... npm run delete-user "
                "(docs/administration/chat-frontends.md)"
            )
        else:
            ctx.console.verbose(f"LibreChat: {username!r} is refreshed at its next sign-in")


def add_host_option(name: str) -> str:
    """``--add-host <name>:127.0.0.1`` for a DNS name (an IP address needs no mapping)."""
    from ipaddress import ip_address  # noqa: PLC0415

    try:
        ip_address(name)
    except ValueError:
        return f"--add-host {name}:127.0.0.1"
    return ""


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _issuer_of(response: httpx.Response) -> str | None:
    try:
        value = response.json().get("issuer")
    except (ValueError, AttributeError):
        return None
    return str(value) if value else None


def _check_login_config(client: httpx.Client, base: str) -> ChatCheck:
    """``/api/config``: OpenID only (auto redirect), no e-mail login, no registration."""
    name = "LibreChat e-mail login and registration disabled"
    try:
        data = client.get(f"{base}/api/config").json()
    except (httpx.HTTPError, ValueError) as exc:
        return ChatCheck(name, False, f"{base}/api/config: {exc}")
    wanted = {
        "emailLoginEnabled": False,
        "registrationEnabled": False,
        "openidLoginEnabled": True,
        "openidAutoRedirect": True,
    }
    wrong = {k: data.get(k) for k, v in wanted.items() if data.get(k) is not v}
    if wrong:
        return ChatCheck(name, False, f"unexpected settings: {wrong}")
    return ChatCheck(name, True, "OpenID Connect against local-ai-chat only")


def _first_enabled_username(ctx: AppContext) -> str | None:
    try:
        users = ChatUserStore(ctx.paths).all()
    except Exception:  # noqa: BLE001 - an unreadable store only skips the probe
        return None
    return next((u.username for u in users if not u.disabled), None)


FRONTEND = LibreChatFrontend()

__all__ = [
    "FRONTEND",
    "LibreChatFrontend",
    "add_host_option",
    "librechat_env",
    "librechat_yaml",
    "mongo_uri",
    "mongodb_env",
]
