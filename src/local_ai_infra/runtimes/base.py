"""Runtime strategy interface and shared probes.

One :class:`Runtime` subclass per inference engine (Strategy pattern); the registry in
:mod:`local_ai_infra.runtimes.registry` selects them by name (Factory). The installer only
talks to this interface, so adding SGLang or OVMS later means adding one class.

Lifecycle used by ``local-ai install``::

    detect -> plan -> install(tx) -> configure(tx, models) -> start -> health

``install``/``configure`` mutate the host only through the transaction ``tx``; ``start``,
``stop`` and ``restart`` are operational commands used by ``local-ai runtime``.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol

import httpx
import psutil

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.runtimes import systemd
from local_ai_infra.runtimes.versions import RuntimeVersions, load_versions, resolve_override
from local_ai_infra.settings import Settings
from local_ai_infra.settings.runtimes import RuntimeSettings

# --------------------------------------------------------------------------------------------
# Data types
# --------------------------------------------------------------------------------------------


class InstalledModelLike(Protocol):
    """What runtimes need from ``local_ai_infra.models.install_model`` results."""

    id: str
    paths: Sequence[Path]


@dataclass(frozen=True)
class ServedModel:
    """A model to be served: the installed files and the name exposed by the API."""

    alias: str
    paths: tuple[Path, ...]
    context_length: int | None = None

    @classmethod
    def from_installed(
        cls, installed: InstalledModelLike, alias: str | None = None, context: int | None = None
    ) -> ServedModel:
        name = alias or installed.id.rsplit("/", 1)[-1]
        safe = "".join(c if c.isalnum() or c in "._-" else "-" for c in name).strip("-.")
        return cls(safe[:64] or "model", tuple(Path(p) for p in installed.paths), context)


@dataclass(frozen=True)
class RuntimeStatus:
    name: str
    installed: bool
    version: str | None = None
    running: bool = False
    port: int | None = None
    listening: bool = False
    units: tuple[str, ...] = ()
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PlannedStep:
    """One row of the installation plan."""

    category: str
    item: str
    action: str
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class HealthResult:
    ok: bool
    url: str
    status: int | None = None
    detail: str = ""
    retryable: bool = True


@dataclass(frozen=True)
class Endpoint:
    """An HTTP endpoint served by a runtime unit."""

    unit: str
    host: str
    port: int
    health_path: str
    models_path: str = "/v1/models"
    token_file: Path | None = None
    model: str | None = None

    @property
    def base_url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self.port}"


# --------------------------------------------------------------------------------------------
# Probes (module-level functions so tests can monkeypatch them)
# --------------------------------------------------------------------------------------------


def http_client(timeout: float = 5.0) -> httpx.Client:
    """HTTP client used by health checks. Tests replace it with a MockTransport client."""
    return httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False)


def http_get(url: str, *, token: str | None = None, timeout: float = 5.0) -> HealthResult:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        with http_client(timeout) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return HealthResult(False, url, None, f"{type(exc).__name__}: {exc}")
    ok = 200 <= response.status_code < 300
    detail = "ok" if ok else response.text[:200].replace("\n", " ")
    # 401/403 will not fix themselves; 503 (llama.cpp while loading) and 5xx may.
    retryable = response.status_code not in (400, 401, 403, 404)
    return HealthResult(ok, url, response.status_code, detail, retryable)


def listening_addresses(ctx: AppContext, port: int) -> list[str]:
    """Local addresses with a TCP socket in LISTEN state on ``port``.

    Uses psutil (``/proc/net/tcp*``, no root needed for addresses); falls back to
    ``ss -Hltn`` when psutil is denied.
    """
    try:
        return sorted(
            {
                c.laddr.ip
                for c in psutil.net_connections(kind="tcp")
                if c.status == psutil.CONN_LISTEN and c.laddr and c.laddr.port == port
            }
        )
    except (psutil.AccessDenied, PermissionError, OSError):
        result = ctx.cmd.run(["ss", "-Hltn", "sport", "=", f":{port}"], mutating=False, check=False)
        addresses: list[str] = []
        for line in result.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 4:
                addresses.append(parts[3].rsplit(":", 1)[0].strip("[]"))
        return sorted(set(addresses))


def is_loopback(address: str) -> bool:
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(address.split("%", 1)[0]).is_loopback
    return address == "localhost"


def read_token(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


# --------------------------------------------------------------------------------------------
# Strategy
# --------------------------------------------------------------------------------------------


class Runtime(ABC):
    """Abstract inference runtime managed by local-ai."""

    name: ClassVar[str]
    """Public name (``llama.cpp``, ``vllm``, ``ollama``)."""
    settings_key: ClassVar[str]
    """Attribute of :class:`RuntimesSettings` holding this runtime's settings."""
    description: ClassVar[str] = ""

    def __init__(self, versions: RuntimeVersions | None = None) -> None:
        self._versions = versions
        self.profile_args: list[str] = []
        self.profile_env: dict[str, str] = {}
        self.profile_notes: list[str] = []

    def apply_profile(self, profile: Any) -> None:
        """Use a tuning profile (``local_ai_infra.tuning.RuntimeProfile``: ``.args``, ``.env``,
        ``.notes``) instead of built-in defaults. Values are validated: a profile can never
        change the binding, the authentication or enable remote code."""
        args = [str(a) for a in getattr(profile, "args", []) or []]
        env = {str(k): str(v) for k, v in (getattr(profile, "env", {}) or {}).items()}
        check_profile(self.name, args, env)
        self.profile_args = args
        self.profile_env = env
        self.profile_notes = [str(n) for n in getattr(profile, "notes", []) or []]

    # -- configuration -------------------------------------------------------------------
    @property
    def versions(self) -> RuntimeVersions:
        if self._versions is None:
            self._versions = load_versions()
        return self._versions

    def config(self, settings: Settings) -> RuntimeSettings:
        value: RuntimeSettings = getattr(settings.runtimes, self.settings_key)
        return value

    def apply_version_override(
        self,
        settings: Settings,
        *,
        allow_unverified: bool = False,
        warn: Callable[[str], None] | None = None,
    ) -> None:
        """Honor ``runtimes.<name>.version`` (I-2): see :func:`versions.resolve_override`.

        Raises :class:`ConfigError` when the requested version has no integrity data in
        ``config/runtime-versions.toml`` and ``allow_unverified`` is false.
        """
        self._versions = resolve_override(
            self.versions,
            self.settings_key,
            self.config(settings).version,
            allow_unverified=allow_unverified,
            warn=warn,
        )

    @property
    @abstractmethod
    def min_version(self) -> str:
        """Lowest upstream version accepted (security floor, ai-security.md §7.4)."""

    @property
    @abstractmethod
    def pinned_version(self) -> str:
        """Version installed by local-ai (or recommended, for detect-only runtimes)."""

    def token_file(self, ctx: AppContext) -> Path:
        """API token protecting the runtime (shared with clients through the front)."""
        return ctx.paths.etc / "tokens" / "api.token"

    @abstractmethod
    def units(self, ctx: AppContext) -> list[str]:
        """systemd units of this runtime currently managed (or expected)."""

    @abstractmethod
    def endpoints(self, ctx: AppContext) -> list[Endpoint]:
        """HTTP endpoints to verify after start."""

    def required_packages(self, ctx: AppContext) -> list[str]:
        """Logical package names (see ``distributions.packages.PACKAGE_MAP``)."""
        return []

    # -- lifecycle ------------------------------------------------------------------------
    @abstractmethod
    def detect(self, ctx: AppContext) -> RuntimeStatus: ...

    @abstractmethod
    def plan(
        self, ctx: AppContext, settings: Settings, inventory: dict[str, Any] | None
    ) -> list[PlannedStep]: ...

    @abstractmethod
    def install(self, ctx: AppContext, tx: Transaction) -> None: ...

    @abstractmethod
    def configure(
        self,
        ctx: AppContext,
        tx: Transaction,
        models: Sequence[ServedModel],
        *,
        hooks: systemd.UnitRollback | None = None,
    ) -> None:
        """Write configuration and units, then enable/start (or restart) them."""

    @abstractmethod
    def uninstall(self, ctx: AppContext, tx: Transaction) -> None: ...

    def start(self, ctx: AppContext) -> None:
        systemd.control(ctx, "start", self.units(ctx))

    def stop(self, ctx: AppContext) -> None:
        systemd.control(ctx, "stop", self.units(ctx))

    def restart(self, ctx: AppContext) -> None:
        systemd.control(ctx, "restart", self.units(ctx))

    def status(self, ctx: AppContext) -> RuntimeStatus:
        return self.detect(ctx)

    def health(self, ctx: AppContext) -> list[HealthResult]:
        """One GET per endpoint on its health path (no retries; see installer)."""
        return [http_get(ep.base_url + ep.health_path) for ep in self.endpoints(ctx)]

    # -- helpers ---------------------------------------------------------------------------
    def _listening(self, ctx: AppContext, port: int) -> bool:
        try:
            return bool(listening_addresses(ctx, port))
        except (OSError, RuntimeError):
            return False

    @staticmethod
    def _units_running(ctx: AppContext, units: Sequence[str]) -> bool:
        if not units or ctx.cmd.which("systemctl") is None:
            return False
        return all(systemd.is_active(ctx, u) for u in units)


# Flags and variables a tuning profile or extra_args may never set (D-02, D-09).
FORBIDDEN_FLAGS = frozenset(
    {
        "--host", "--port", "--api-key", "--api-key-file", "--rpc", "--webui", "--props",
        "--trust-remote-code", "--allowed-local-media-path", "--allowed-media-domains",
        "--ssl-keyfile", "--ssl-certfile", "--uvicorn-log-level",
        "--disable-access-log-for-endpoints",
        "--hf-token", "--download-dir", "--models-dir", "--models-preset", "--metrics",
    }
)  # fmt: skip
FORBIDDEN_ENV = frozenset(
    {"OLLAMA_HOST", "OLLAMA_ORIGINS", "OLLAMA_NO_CLOUD", "VLLM_API_KEY", "LLAMA_API_KEY",
     "LLAMA_ARG_HOST", "LLAMA_ARG_PORT", "LLAMA_ARG_API_KEY", "LLAMA_ARG_API_KEY_FILE",
     "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_TOKEN", "LD_PRELOAD", "LD_LIBRARY_PATH"}
)  # fmt: skip
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")
_ENV_VALUE = re.compile(r"^[A-Za-z0-9_@%+=:,./-]*$")


def check_profile(runtime: str, args: Sequence[str], env: dict[str, str]) -> None:
    for arg in args:
        if arg.split("=", 1)[0] in FORBIDDEN_FLAGS:
            raise ConfigError(f"{runtime}: tuning profile may not set {arg.split('=', 1)[0]}")
        systemd.safe_token(arg, f"{runtime} profile argument")
    for key, value in env.items():
        if not _ENV_NAME.match(key) or key in FORBIDDEN_ENV:
            raise ConfigError(f"{runtime}: tuning profile may not set environment {key!r}")
        if not _ENV_VALUE.match(value):
            raise ConfigError(f"{runtime}: unsafe value for environment {key}")


RuntimeFactory = Callable[[RuntimeVersions | None], Runtime]


@dataclass
class RuntimeRegistry:
    """Name -> strategy class (Factory)."""

    classes: dict[str, type[Runtime]] = field(default_factory=dict)

    def register(self, cls: type[Runtime]) -> type[Runtime]:
        self.classes[cls.name] = cls
        return cls

    def names(self) -> list[str]:
        return list(self.classes)

    def create(self, name: str, versions: RuntimeVersions | None = None) -> Runtime:
        key = name.strip().lower()
        aliases = {"llamacpp": "llama.cpp", "llama-cpp": "llama.cpp", "llama": "llama.cpp"}
        key = aliases.get(key, key)
        cls = self.classes.get(key)
        if cls is None:
            raise UsageError(
                f"unknown runtime {name!r}",
                hint=f"supported runtimes: {', '.join(self.names())}",
            )
        return cls(versions)
