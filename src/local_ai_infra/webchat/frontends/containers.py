"""Container plumbing shared by the third-party chat front ends (Open WebUI, LibreChat).

Decision C-6 (``docs/architecture/web-chat.md``): official images pinned by digest
(``config/chat-frontends.toml``), run by systemd units through podman or docker, bound to
loopback, persistent data under ``/var/lib/local-ai/chat/<frontend>``.

* Engine detection follows ``chat.container_engine`` (``auto``: podman, then docker), as for
  the monitoring containers.
* Images are pulled by digest inside the transaction (rollback removes what was pulled) and
  recorded in ``/var/lib/local-ai/chat/<frontend>.images.json``; ``uninstall`` removes only
  the images recorded there, never an image that was already on the host.
* Secrets are generated once (``secrets.token_hex``), stored in 0600 files under
  ``/etc/local-ai/chat/<frontend>/`` and handed to the container through a 0600
  ``--env-file``: never on a command line, never logged.
* Unit templates live in ``systemd/`` and are rendered with the monitoring stack's
  ``@NAME@`` substitution (:func:`~local_ai_infra.monitoring.stack.catalog.render_template`).
"""

from __future__ import annotations

import contextlib
import json
import secrets
import shutil
import ssl
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from local_ai_infra.core.errors import ConfigError, PrecheckError
from local_ai_infra.monitoring.stack.catalog import asset_path, read_asset, render_template
from local_ai_infra.settings.web import load_web_settings
from local_ai_infra.webadmin.caddy import CaddyLayout
from local_ai_infra.webchat.frontends.base import ChatCheck

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

CHAT_STATE = "/var/lib/local-ai/chat"
"""Production path of the front ends' persistent data (``<CHAT_STATE>/<frontend>``)."""
CHAT_ETC = "/etc/local-ai/chat"
"""Production path of the front ends' configuration and secrets (``<CHAT_ETC>/<frontend>``)."""
ENGINES = ("podman", "docker")
PULL_TIMEOUT = 1800.0
SECRET_MODE = 0o600
SECRET_DIR_MODE = 0o700
_ENV_KEY_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")


# -- pinned images ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ImageSpec:
    key: str
    name: str
    image: str
    tag: str
    version: str
    digest: str
    license: str
    source: str
    verified: str

    @property
    def ref(self) -> str:
        """``image@sha256:...``: what units run and what is pulled."""
        return f"{self.image}@{self.digest}"


def images_file() -> Path:
    return asset_path("config/chat-frontends.toml")


def load_images(path: Path | None = None) -> dict[str, ImageSpec]:
    source = path or images_file()
    try:
        data: dict[str, Any] = tomllib.loads(source.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{source}: cannot read the chat front-end images: {exc}") from exc
    out: dict[str, ImageSpec] = {}
    for key, raw in data.get("images", {}).items():
        try:
            spec = ImageSpec(key=key, **raw)
        except TypeError as exc:
            raise ConfigError(f"{source}: image {key}: {exc}") from exc
        if not spec.digest.startswith("sha256:") or len(spec.digest) != 71:
            raise ConfigError(
                f"{source}: image {key} is not pinned by a sha256 digest",
                hint="every chat front-end image must be pinned by digest (decision C-6)",
            )
        out[key] = spec
    if path is None:  # pins written by a component update (components.pins of config.yaml)
        from local_ai_infra.components.pins import overlay_chat_images  # noqa: PLC0415

        out = overlay_chat_images(out)
    return out


def image_spec(key: str, path: Path | None = None) -> ImageSpec:
    images = load_images(path)
    if key not in images:
        raise ConfigError(f"no pinned image {key!r} in {path or images_file()}")
    return images[key]


# -- engine ----------------------------------------------------------------------------------
def detect_engine(ctx: AppContext) -> str:
    """Absolute path of the container engine (``chat.container_engine``)."""
    choice = ctx.settings.chat.container_engine
    candidates = ENGINES if choice == "auto" else (choice,)
    for name in candidates:
        path = ctx.cmd.which(name)
        if path:
            return path
    wanted = "podman or docker" if choice == "auto" else choice
    raise PrecheckError(
        f"no container engine found ({wanted}): the {ctx.settings.chat.frontend} chat front "
        "end runs in a container",
        hint="install podman (preferred) or docker from the distribution packages, or choose "
        "the built-in chat front end (--chat builtin)",
    )


def engine_name(engine: str) -> str:
    """``podman`` or ``docker`` from an engine path."""
    return Path(engine).name


def image_present(ctx: AppContext, engine: str, ref: str) -> bool:
    result = ctx.cmd.run([engine, "image", "inspect", ref], mutating=False, check=False)
    return result.ok and not result.dry_run


def container_status(ctx: AppContext, engine: str, name: str) -> str | None:
    """``running``, ``exited``... or ``None`` when there is no such container."""
    result = ctx.cmd.run(
        [engine, "container", "inspect", "--format", "{{.State.Status}}", name],
        mutating=False,
        check=False,
    )
    if not result.ok or result.dry_run:
        return None
    return result.stdout.strip() or None


# -- images we pulled ------------------------------------------------------------------------
def pulled_file(ctx: AppContext, frontend: str) -> Path:
    return ctx.paths.host(CHAT_STATE) / f"{frontend}.images.json"


def pulled_images(ctx: AppContext, frontend: str) -> list[str]:
    path = pulled_file(ctx, frontend)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    refs = data.get("pulled") if isinstance(data, dict) else None
    return [str(r) for r in refs] if isinstance(refs, list) else []


def _record_pulled(ctx: AppContext, tx: Transaction, frontend: str, refs: Sequence[str]) -> None:
    path = pulled_file(ctx, frontend)
    if not refs:
        tx.remove_file(path)
        return
    tx.mkdir(path.parent, mode=0o750)
    body = {"frontend": frontend, "pulled": sorted(set(refs))}
    tx.write_file(path, (json.dumps(body, indent=2) + "\n").encode(), mode=0o640)


def pull_images(
    ctx: AppContext, tx: Transaction, engine: str, frontend: str, refs: Iterable[str]
) -> list[str]:
    """Pull every missing ``image@digest``; return the refs pulled now.

    An image already on the host is used as is and NOT recorded (uninstall leaves it).
    """
    recorded = pulled_images(ctx, frontend)
    pulled: list[str] = []
    for ref in refs:
        if image_present(ctx, engine, ref):
            ctx.console.verbose(f"image already present: {ref}")
            continue
        tx.run(
            [engine, "pull", ref],
            undo=[engine, "rmi", ref],
            description=f"pull {ref}",
            timeout=PULL_TIMEOUT,
            hint="check registry access (proxy: HTTPS_PROXY in the engine's environment)",
        )
        pulled.append(ref)
    if pulled and not tx.dry_run:
        _record_pulled(ctx, tx, frontend, [*recorded, *pulled])
    return pulled


def remove_pulled_images(ctx: AppContext, tx: Transaction, engine: str, frontend: str) -> None:
    """Remove the images this tool pulled for ``frontend`` (and nothing else)."""
    for ref in pulled_images(ctx, frontend):
        if not image_present(ctx, engine, ref):
            continue
        tx.run(
            [engine, "rmi", ref],
            undo=[engine, "pull", ref],
            description=f"remove image {ref}",
            timeout=PULL_TIMEOUT,
        )
    _record_pulled(ctx, tx, frontend, [])


# -- secrets and env files ---------------------------------------------------------------------
def ensure_secret(
    ctx: AppContext,
    tx: Transaction,
    path: Path,
    *,
    nbytes: int = 32,
    generate: Callable[[int], str] = secrets.token_hex,
) -> str:
    """The secret stored in ``path`` (0600), generated on first use. Never printed."""
    if path.is_file():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = generate(nbytes)
    tx.mkdir(path.parent, mode=SECRET_DIR_MODE)
    tx.write_file(path, (value + "\n").encode(), mode=SECRET_MODE)
    ctx.console.verbose(f"secret generated in {path} (not displayed)")
    return value


def render_env_file(values: Mapping[str, str], *, header: str = "") -> str:
    """``KEY=value`` lines for ``podman|docker run --env-file`` (values are taken literally:
    no quotes, no expansion), so a value may not contain a newline or NUL."""
    lines = [f"# {line}".rstrip() for line in header.splitlines()]
    for key, value in values.items():
        if not key or not set(key) <= _ENV_KEY_CHARS or key[0].isdigit():
            raise ConfigError(f"invalid environment variable name {key!r}")
        if "\n" in value or "\r" in value or "\0" in value:
            raise ConfigError(f"environment value of {key} contains a newline or NUL")
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def write_secret_file(tx: Transaction, path: Path, content: str) -> bool:
    """Write a file holding secrets: parent 0700, file 0600 (root)."""
    tx.mkdir(path.parent, mode=SECRET_DIR_MODE)
    return tx.write_file(path, content.encode("utf-8"), mode=SECRET_MODE)


def ensure_dir(
    ctx: AppContext, tx: Transaction, path: Path, *, mode: int = 0o750, owner: str | None = None
) -> bool:
    """Create ``path``; ``owner`` (``uid:gid``) is applied when the directory is new."""
    created = tx.mkdir(path, mode=mode)
    if created and owner:
        tx.run(["chown", owner, str(path)], description=f"{path} owned by {owner}")
    return created


# -- units -----------------------------------------------------------------------------------
def render_unit(template: str, values: Mapping[str, str]) -> str:
    """Render ``systemd/<template>`` (``@NAME@`` placeholders, all required)."""
    return render_template(read_asset(f"systemd/{template}"), values)


def write_unit(ctx: AppContext, tx: Transaction, unit: str, content: str) -> bool:
    tx.mkdir(ctx.paths.systemd_units, mode=0o755)
    return tx.write_file(ctx.paths.systemd_units / unit, content.encode(), mode=0o644)


def _unit_state(ctx: AppContext, verb: str, unit: str) -> bool:
    result = ctx.cmd.run(["systemctl", verb, "--quiet", unit], mutating=False, check=False)
    return result.ok and not result.dry_run


def enable_units(ctx: AppContext, tx: Transaction, units: Sequence[str], *, changed: bool) -> None:
    """``daemon-reload``, then ``enable --now`` each unit in order; restart a unit that was
    already running when one of its files changed."""
    tx.run(["systemctl", "daemon-reload"], description="reload systemd units")
    for unit in units:
        was_enabled = _unit_state(ctx, "is-enabled", unit)
        was_active = _unit_state(ctx, "is-active", unit)
        tx.run(
            ["systemctl", "enable", "--now", unit],
            undo=None if was_enabled else ["systemctl", "disable", "--now", unit],
            description=f"enable and start {unit}",
        )
        if was_active and changed:
            tx.run(["systemctl", "restart", unit], description=f"restart {unit}")


def remove_units(ctx: AppContext, tx: Transaction, units: Sequence[str]) -> None:
    """Stop, disable and delete the unit files (reverse order of ``units``)."""
    for unit in reversed(units):
        path = ctx.paths.systemd_units / unit
        if not path.exists():
            continue
        was_enabled = _unit_state(ctx, "is-enabled", unit)
        tx.run(
            ["systemctl", "disable", "--now", unit],
            undo=["systemctl", "enable", "--now", unit] if was_enabled else None,
            description=f"stop and disable {unit}",
            check=False,
        )
        tx.remove_file(path)
    tx.run(["systemctl", "daemon-reload"], description="reload systemd units")


def remove_container(ctx: AppContext, tx: Transaction, engine: str, name: str) -> None:
    """Remove a leftover container (units run ``--rm``; this covers a crashed engine)."""
    if container_status(ctx, engine, name) is None:
        return
    tx.run([engine, "rm", "-f", name], description=f"remove container {name}", check=False)


def remove_tree(ctx: AppContext, tx: Transaction, directory: Path) -> None:
    """Delete ``directory`` recursively. Irreversible: only the last step of an uninstall
    without ``--keep-data`` (every reversible step ran before)."""
    if not directory.exists():
        return
    if tx.dry_run:
        ctx.console.dry(f"would delete {directory} and everything in it")
        return
    shutil.rmtree(directory)
    ctx.console.ok(f"deleted {directory}")


# -- checks ----------------------------------------------------------------------------------
def check_container(ctx: AppContext, engine: str, name: str) -> ChatCheck:
    status = container_status(ctx, engine, name)
    return ChatCheck(
        f"container {name}",
        status == "running",
        f"{engine_name(engine)}: {status or 'not found'}",
    )


def check_http(
    client: httpx.Client,
    name: str,
    url: str,
    *,
    accept: Callable[[httpx.Response], bool],
    describe: str,
    headers: Mapping[str, str] | None = None,
    warning: bool = False,
) -> ChatCheck:
    """GET ``url`` and judge the answer with ``accept`` (never follows redirects)."""
    try:
        response = client.get(url, headers=dict(headers or {}), follow_redirects=False)
    except httpx.HTTPError as exc:
        return ChatCheck(name, False, f"{url}: {exc.__class__.__name__}: {exc}", warning=warning)
    ok = accept(response)
    detail = f"{url}: HTTP {response.status_code}" + ("" if ok else f" (expected {describe})")
    return ChatCheck(name, ok, detail, warning=warning and not ok)


def redirects_to_login(response: httpx.Response) -> bool:
    """The chat site answered a session-less request with a redirect to our login page."""
    location = response.headers.get("location", "")
    return response.status_code in (302, 303, 307) and "/_auth/login" in location


def loopback_host(bind: str) -> str:
    return f"[{bind}]" if ":" in bind else bind


# -- chat site (Caddy) -----------------------------------------------------------------------
def chat_server_name(ctx: AppContext) -> str:
    """First TLS name of the chat site (the chat uses the console's names and TLS mode)."""
    web = load_web_settings(ctx.paths.etc, ctx.settings.web.model_dump())
    return web.server_names()[0]


def chat_public_url(ctx: AppContext) -> str:
    """``https://<name>[:port]`` (no trailing slash) as browsers reach the chat."""
    return ctx.settings.chat.public_url(_url_host(chat_server_name(ctx))).rstrip("/")


def _url_host(name: str) -> str:
    try:
        return f"[{name}]" if ip_address(name).version == 6 else name
    except ValueError:
        return name


def _tls_context(ctx: AppContext) -> ssl.SSLContext:
    """System trust store plus Caddy's ``tls internal`` root when present."""
    context = ssl.create_default_context()
    root = CaddyLayout.from_ctx(ctx).local_ca_root()
    if root.is_file():
        with contextlib.suppress(OSError, ssl.SSLError):
            context.load_verify_locations(cafile=str(root))
    return context


def check_login_gate(
    ctx: AppContext, *, transport: httpx.BaseTransport | None = None, timeout: float = 5.0
) -> ChatCheck:
    """A session-less request to the chat site (Caddy on loopback, SNI = the chat name) must
    be redirected to ``/_auth/login`` by the forward-auth check, never reach the front end."""
    name = chat_server_name(ctx)
    port = ctx.settings.chat.public_port
    url = f"https://127.0.0.1:{port}/"
    try:
        client = httpx.Client(transport=transport, timeout=timeout, verify=_tls_context(ctx))
    except (OSError, ssl.SSLError) as exc:  # pragma: no cover - broken system trust store
        return ChatCheck("login gate", False, f"TLS setup: {exc}", warning=True)
    with client:
        try:
            response = client.get(
                url,
                headers={"Host": name if port == 443 else f"{_url_host(name)}:{port}"},
                extensions={"sni_hostname": name},
                follow_redirects=False,
            )
        except httpx.ConnectError as exc:
            # A certificate the host does not trust (provided mode with a private CA) is a
            # probe limitation, not a gate failure.
            warn = "CERTIFICATE_VERIFY_FAILED" in str(exc)
            return ChatCheck("login gate", False, f"{url} (SNI {name}): {exc}", warning=warn)
        except httpx.HTTPError as exc:
            return ChatCheck("login gate", False, f"{url} (SNI {name}): {exc}")
    ok = redirects_to_login(response)
    detail = f"{url} (SNI {name}): HTTP {response.status_code}"
    if not ok:
        detail += " (expected a redirect to /_auth/login: is the chat site using forward_auth?)"
    return ChatCheck("login gate", ok, detail)


def check_gateway_models(
    ctx: AppContext,
    *,
    token: str | None,
    user_header: str,
    user_value: str | None,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 5.0,
) -> ChatCheck:
    """``GET /v1/models`` on the API front with the front end's gateway token and identity
    header, exactly as the front end will call it."""
    name = "model list through the chat gateway"
    if not token:
        return ChatCheck(name, False, "gateway token file missing")
    if user_value is None:
        return ChatCheck(
            name, True, "no enabled chat user yet: create one, then re-run verify", warning=True
        )
    front = ctx.settings.api_front
    url = f"http://{loopback_host(front.bind)}:{front.internal_port}/v1/models"
    with httpx.Client(transport=transport, timeout=timeout) as client:
        check = check_http(
            client,
            name,
            url,
            accept=lambda r: r.status_code == 200 and _has_models(r),
            describe="200 with a model list",
            headers={"Authorization": f"Bearer {token}", user_header: user_value},
        )
    return check


def _has_models(response: httpx.Response) -> bool:
    try:
        data = response.json()
    except ValueError:
        return False
    return isinstance(data, dict) and isinstance(data.get("data"), list)


__all__ = [
    "CHAT_ETC",
    "CHAT_STATE",
    "ImageSpec",
    "check_container",
    "check_http",
    "container_status",
    "detect_engine",
    "enable_units",
    "engine_name",
    "ensure_dir",
    "ensure_secret",
    "image_present",
    "image_spec",
    "load_images",
    "loopback_host",
    "pull_images",
    "pulled_images",
    "redirects_to_login",
    "remove_container",
    "remove_pulled_images",
    "remove_tree",
    "remove_units",
    "render_env_file",
    "render_unit",
    "write_secret_file",
    "write_unit",
]
