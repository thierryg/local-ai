"""``local-ai clients install`` / ``uninstall``: install CLI clients for the current user.

Rules (docs/users/cli-quickstart.md, docs/clients/README.md):

* **Official routes only**, as recorded in each adapter (:attr:`ClientAdapter.install_methods`,
  sources in ``docs/research/clients.md`` and the adapter comments): npm global packages,
  ``uv tool`` / ``pipx``, vendor install scripts, Homebrew on macOS where the vendor documents
  it. Methods are tried in the recorded order; the first whose prerequisites are met wins.
* **Never sudo, never root**: npm installs into the user's prefix when it is writable, else
  into ``~/.local`` (``--prefix``); ``uv``/``pipx``/scripts install under ``$HOME`` by design.
  Running as root is refused (it would install for root, not for you).
* **Prerequisites first**: Node.js/npm (with the ``engines.node`` minimum of the pinned
  version), uv or pipx, bash/sh and curl for scripts, Homebrew. What is missing is printed
  with the official installation link; nothing is installed for you.
* **Pinned versions**: the version recorded on 2026-12-15 when the method can pin it, else
  the latest (reported as such).
* **No blind ``curl | sh``**: a vendor script is downloaded to a private temporary file, its
  source URL and SHA-256 are shown, and it runs only after confirmation (or ``--yes``).
* **Idempotent**: an installed client is left alone (its version is reported).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import httpx

from local_ai_infra.clients.base import (
    ClientAdapter,
    Detection,
    InstallKind,
    InstallMethod,
    SupportLevel,
)
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError, NetworkError, PermissionDeniedError

#: Official installation pages of the prerequisites (checked 2026-12-15).
LINKS = {
    "node": "https://nodejs.org/en/download",
    "uv": "https://docs.astral.sh/uv/getting-started/installation/",
    "pipx": "https://pipx.pypa.io/stable/",
    "curl": "https://curl.se/download.html",
    "bash": "https://www.gnu.org/software/bash/",
    "brew": "https://brew.sh",
}
INSTALLABLE_LEVELS = (SupportLevel.NATIVE, SupportLevel.EXPERIMENTAL)
MAX_SCRIPT_BYTES = 2 * 2**20
INSTALL_TIMEOUT = 1800.0
STATE_NAME = "installed.json"


class Action(StrEnum):
    INSTALL = "install"
    PRESENT = "already installed"
    SKIP = "skipped"
    BLOCKED = "missing prerequisites"


@dataclass(frozen=True)
class Missing:
    what: str
    link: str
    detail: str = ""

    def __str__(self) -> str:
        return f"{self.what}{f' ({self.detail})' if self.detail else ''}: {self.link}"


@dataclass(frozen=True)
class Toolchain:
    """What the workstation offers (probed once per command)."""

    system: str
    node_version: str | None = None
    npm: bool = False
    npm_prefix: Path | None = None
    npm_prefix_writable: bool = False
    uv: bool = False
    pipx: bool = False
    brew: bool = False
    bash: bool = False
    sh: bool = False
    curl: bool = False
    path_dirs: tuple[str, ...] = ()

    @property
    def node_major(self) -> int | None:
        match = re.match(r"v?(\d+)", self.node_version or "")
        return int(match.group(1)) if match else None


def probe_toolchain(ctx: AppContext, home: Path, environ: Mapping[str, str]) -> Toolchain:
    runner = ctx.cmd

    def has(name: str) -> bool:
        return runner.which(name) is not None

    node_version = None
    if has("node"):
        result = runner.run(["node", "--version"], mutating=False, check=False, timeout=15)
        node_version = result.stdout.strip() or None if result.ok else None
    prefix: Path | None = None
    writable = False
    if has("npm"):
        result = runner.run(
            ["npm", "config", "get", "prefix"], mutating=False, check=False, timeout=30
        )
        if result.ok and result.stdout.strip():
            prefix = Path(result.stdout.strip())
            target = prefix / "lib" / "node_modules"
            probe = target if target.exists() else prefix
            writable = os.access(probe, os.W_OK)
    return Toolchain(
        system=platform.system().lower(),
        node_version=node_version,
        npm=has("npm"),
        npm_prefix=prefix,
        npm_prefix_writable=writable,
        uv=has("uv"),
        pipx=has("pipx"),
        brew=has("brew"),
        bash=has("bash"),
        sh=has("sh"),
        curl=has("curl"),
        path_dirs=tuple(environ.get("PATH", "").split(os.pathsep)),
    )


# -- selection ----------------------------------------------------------------------------
def eligibility(adapter: ClientAdapter) -> str | None:
    """``None`` when ``install`` handles the client, else why it is skipped."""
    if adapter.support_level not in INSTALLABLE_LEVELS:
        return f"support level {adapter.support_level.value}: {adapter.explain()}"
    if not adapter.terminal_cli:
        return (
            f"{adapter.category}, not a terminal CLI: install it from the vendor site, then "
            f"see integrations/{adapter.name}/README.md"
        )
    if not adapter.install_methods:
        return "no scriptable official install method recorded"
    return None


def select_all(adapters: Sequence[ClientAdapter]) -> tuple[list[ClientAdapter], dict[str, str]]:
    """``--all``: every native/experimental terminal CLI; the rest with the reason."""
    chosen: list[ClientAdapter] = []
    skipped: dict[str, str] = {}
    for adapter in adapters:
        reason = eligibility(adapter)
        if reason is None:
            chosen.append(adapter)
        else:
            skipped[adapter.name] = reason
    return chosen, skipped


# -- planning -----------------------------------------------------------------------------
def prerequisites(method: InstallMethod, tc: Toolchain) -> list[Missing]:
    missing: list[Missing] = []
    if method.kind is InstallKind.NPM:
        if tc.node_version is None:
            need = f">= {method.min_node}" if method.min_node else "a maintained LTS release"
            missing.append(Missing("Node.js", LINKS["node"], need))
        elif method.min_node and (tc.node_major or 0) < method.min_node:
            missing.append(
                Missing(
                    "Node.js",
                    LINKS["node"],
                    f"{tc.node_version} found, {method.package} needs >= {method.min_node}",
                )
            )
        if not tc.npm:
            missing.append(Missing("npm", LINKS["node"], "shipped with Node.js"))
    elif method.kind is InstallKind.UV_TOOL:
        if not tc.uv:
            missing.append(Missing("uv", LINKS["uv"]))
    elif method.kind is InstallKind.PIPX:
        if not tc.pipx:
            missing.append(Missing("pipx", LINKS["pipx"]))
    elif method.kind is InstallKind.BREW:
        if not tc.brew:
            missing.append(Missing("Homebrew", LINKS["brew"]))
    elif method.kind is InstallKind.SCRIPT:
        if not (tc.bash if method.interpreter == "bash" else tc.sh):
            missing.append(Missing(method.interpreter, LINKS["bash"]))
        if not tc.curl:
            missing.append(Missing("curl", LINKS["curl"], "used by the vendor script"))
    return missing


def npm_prefix(tc: Toolchain, home: Path) -> Path | None:
    """``None`` = npm's own global prefix (writable); else the user prefix ``~/.local``."""
    return None if tc.npm_prefix_writable else home / ".local"


def command(method: InstallMethod, tc: Toolchain, home: Path) -> list[str]:
    """Argument vector (scripts: ``<script>`` stands for the downloaded file)."""
    if method.kind is InstallKind.NPM:
        prefix = npm_prefix(tc, home)
        spec = f"{method.package}@{method.version}" if method.version else method.package
        return ["npm", "install", "-g", *(["--prefix", str(prefix)] if prefix else []), spec]
    if method.kind is InstallKind.UV_TOOL:
        spec = f"{method.package}=={method.version}" if method.version else method.package
        py = ["--python", f"python{method.python}"] if method.python else []
        return ["uv", "tool", "install", *py, spec]
    if method.kind is InstallKind.PIPX:
        spec = f"{method.package}=={method.version}" if method.version else method.package
        return ["pipx", "install", spec]
    if method.kind is InstallKind.BREW:
        return ["brew", "install", *method.package.split()]
    return [method.interpreter, "<script>", *(method.expand(a) for a in method.script_args)]


def binary_dirs(method: InstallMethod, tc: Toolchain, home: Path) -> list[Path]:
    dirs = [home / d for d in method.bin_dirs]
    if method.kind is InstallKind.NPM:
        prefix = npm_prefix(tc, home) or tc.npm_prefix
        if prefix is not None:
            dirs.append(prefix / "bin")
    if method.kind in (InstallKind.UV_TOOL, InstallKind.PIPX):
        dirs.append(home / ".local" / "bin")
    return dirs


@dataclass
class InstallPlan:
    adapter: ClientAdapter
    action: Action
    method: InstallMethod | None = None
    argv: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    reason: str = ""
    missing: list[Missing] = field(default_factory=list)
    detection: Detection | None = None

    @property
    def version_label(self) -> str:
        if self.method is None:
            return "-"
        return self.method.version or "latest (the method cannot pin a version)"

    def to_json(self) -> dict[str, Any]:
        return {
            "client": self.adapter.name,
            "action": self.action.value,
            "method": self.method.kind.value if self.method else None,
            "command": self.method.display() if self.method else None,
            "version": self.method.version if self.method else None,
            "reason": self.reason,
            "missing": [str(m) for m in self.missing],
            "installed_version": self.detection.version if self.detection else None,
        }


def detect(ctx: AppContext, adapter: ClientAdapter, extra_dirs: Sequence[Path] = ()) -> Detection:
    """:meth:`ClientAdapter.detect` plus the directories install routes put binaries in."""
    found = adapter.detect(ctx.cmd)
    if found.installed or adapter.binary is None:
        return found
    for directory in extra_dirs:
        candidate = directory / adapter.binary
        if candidate.is_file() and os.access(candidate, os.X_OK):
            result = ctx.cmd.run(
                [str(candidate), "--version"], mutating=False, check=False, timeout=15
            )
            lines = (result.stdout or result.stderr).strip().splitlines()
            return Detection(
                True, str(candidate), lines[0].strip() if result.ok and lines else None
            )
    return found


def plan_client(ctx: AppContext, adapter: ClientAdapter, tc: Toolchain, home: Path) -> InstallPlan:
    reason = eligibility(adapter)
    if reason is not None:
        return InstallPlan(adapter, Action.SKIP, reason=reason)
    methods = [m for m in adapter.install_methods if tc.system in m.platforms]
    if not methods:
        return InstallPlan(
            adapter,
            Action.SKIP,
            reason=f"no official install method for {tc.system} (see the vendor documentation)",
        )
    extra = [d for m in methods for d in binary_dirs(m, tc, home)]
    found = detect(ctx, adapter, extra)
    if found.installed:
        return InstallPlan(adapter, Action.PRESENT, detection=found, reason=found.path or "")
    first_missing: list[Missing] = []
    for method in methods:
        missing = prerequisites(method, tc)
        if not missing:
            env = {k: method.expand(v) for k, v in method.script_env}
            return InstallPlan(
                adapter, Action.INSTALL, method, command(method, tc, home), env, detection=found
            )
        if not first_missing:
            first_missing = missing
    alternatives = "; ".join(m.display() for m in methods)
    return InstallPlan(
        adapter,
        Action.BLOCKED,
        methods[0],
        missing=first_missing,
        reason=f"official methods: {alternatives}",
        detection=found,
    )


# -- execution ----------------------------------------------------------------------------
@dataclass
class Outcome:
    client: str
    result: str
    version: str = "-"
    detail: str = ""

    def to_json(self) -> dict[str, str]:
        return {
            "client": self.client,
            "result": self.result,
            "version": self.version,
            "detail": self.detail,
        }


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Installer:
    def __init__(
        self,
        ctx: AppContext,
        *,
        home: Path,
        environ: Mapping[str, str],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.ctx = ctx
        self.home = home
        self.environ = environ
        self.transport = transport

    @property
    def state_file(self) -> Path:
        return self.home / ".local" / "state" / "local-ai" / "clients" / STATE_NAME

    def refuse_root(self) -> None:
        if self.ctx.is_root() and not self.ctx.dry_run:
            raise PermissionDeniedError(
                "`local-ai clients install` installs for the CURRENT user: do not run it as root",
                hint="run it as yourself, without sudo (it never needs privileges)",
            )

    def toolchain(self) -> Toolchain:
        return probe_toolchain(self.ctx, self.home, self.environ)

    def plan(self, adapters: Sequence[ClientAdapter], tc: Toolchain) -> list[InstallPlan]:
        return [plan_client(self.ctx, a, tc, self.home) for a in adapters]

    # -- scripts --------------------------------------------------------------------------
    def download(self, url: str) -> tuple[bytes, str]:
        """``(content, final URL)``; https only (redirects too), size-limited."""
        if not url.startswith("https://"):
            raise NetworkError(f"refusing a non-https install script URL: {url}")
        try:
            with httpx.Client(
                transport=self.transport, follow_redirects=True, timeout=60.0, trust_env=True
            ) as client:
                response = client.get(url)
        except httpx.HTTPError as exc:
            raise NetworkError(f"cannot download {url}: {exc}") from exc
        final = str(response.url)
        if not final.startswith("https://"):
            raise NetworkError(f"{url} redirected to a non-https URL: {final}")
        if response.status_code != 200:
            raise NetworkError(f"cannot download {url}: HTTP {response.status_code}")
        if len(response.content) > MAX_SCRIPT_BYTES:
            raise NetworkError(f"{url}: script larger than {MAX_SCRIPT_BYTES} bytes, refused")
        return response.content, final

    def run_script(self, plan: InstallPlan) -> tuple[bool, str]:
        method = plan.method
        assert method is not None  # noqa: S101 - INSTALL plans always carry a method
        console = self.ctx.console
        if self.ctx.dry_run:
            console.dry(f"would download {method.script_url}, show its SHA-256, ask, then run it")
            return True, "dry-run"
        data, final = self.download(method.script_url)
        digest = sha256_hex(data)
        console.info(f"source URL: {method.script_url}")
        if final != method.script_url:
            console.info(f"redirected to: {final}")
        console.info(f"SHA-256: {digest} ({len(data)} bytes)")
        console.info(f"official instructions: {method.docs or method.script_url}")
        self.ctx.confirm(
            f"run this vendor script for {plan.adapter.display_name} as your user "
            f"({' '.join(plan.argv)})?"
        )
        workdir = Path(tempfile.mkdtemp(prefix="local-ai-install-"))
        try:
            script = workdir / "install.sh"
            script.write_bytes(data)
            script.chmod(0o700)
            argv = [str(script) if a == "<script>" else a for a in plan.argv]
            result = self.ctx.cmd.run(
                argv,
                check=False,
                timeout=INSTALL_TIMEOUT,
                env={**plan.env, "HOME": str(self.home)},
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        detail = f"script sha256 {digest}"
        if not result.ok:
            tail = (result.stderr or result.stdout).strip()[-300:]
            return False, f"exit {result.returncode}: {tail} ({detail})"
        return True, detail

    # -- main -----------------------------------------------------------------------------
    def execute(self, plan: InstallPlan, tc: Toolchain) -> Outcome:
        name = plan.adapter.name
        if plan.action is Action.PRESENT:
            version = plan.detection.version if plan.detection else None
            return Outcome(name, "already installed", version or "?", plan.reason)
        if plan.action is Action.SKIP:
            return Outcome(name, "skipped", detail=plan.reason)
        if plan.action is Action.BLOCKED:
            return Outcome(
                name, "missing prerequisites", detail="; ".join(str(m) for m in plan.missing)
            )
        method = plan.method
        assert method is not None  # noqa: S101
        console = self.ctx.console
        console.step(f"{name}: {method.display()} (version {plan.version_label})")
        try:
            if method.kind is InstallKind.SCRIPT:
                ok, detail = self.run_script(plan)
            else:
                result = self.ctx.cmd.run(
                    plan.argv, check=False, timeout=INSTALL_TIMEOUT, env=plan.env or None
                )
                tail = (result.stderr or result.stdout).strip()[-300:]
                ok, detail = result.ok, ("" if result.ok else f"exit {result.returncode}: {tail}")
        except CommandError as exc:
            ok, detail = False, exc.message
        if self.ctx.dry_run:
            return Outcome(name, "dry-run", method.version or "latest", method.display())
        if not ok:
            return Outcome(name, "failed", detail=detail)
        found = detect(self.ctx, plan.adapter, binary_dirs(method, tc, self.home))
        if not found.installed:
            return Outcome(
                name,
                "installed, not on PATH",
                method.version or "latest",
                "open a new terminal or add "
                + " / ".join(str(d) for d in binary_dirs(method, tc, self.home))
                + " to PATH",
            )
        self.record(plan, tc)
        version = found.version or method.version or "?"
        directory = str(Path(found.path).parent) if found.path else ""
        if directory and directory not in tc.path_dirs:
            return Outcome(
                name,
                "installed, not on PATH",
                version,
                f"add {directory} to PATH (then open a new terminal)",
            )
        return Outcome(name, "installed", version, found.path or "")

    # -- state (for uninstall) ------------------------------------------------------------
    def load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def record(self, plan: InstallPlan, tc: Toolchain) -> None:
        method = plan.method
        if method is None:
            return
        state = self.load_state()
        prefix = npm_prefix(tc, self.home) if method.kind is InstallKind.NPM else None
        state[plan.adapter.name] = {
            "method": method.kind.value,
            "package": method.package,
            "version": method.version,
            "npm_prefix": str(prefix) if prefix else None,
            "installed": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        self.state_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_file.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", "utf-8")

    def uninstall_command(self, adapter: ClientAdapter) -> tuple[list[str] | None, list[str]]:
        """``(argv, manual steps)``: argv when the install route has an uninstall command."""
        record = self.load_state().get(adapter.name)
        kind: InstallKind | None = None
        method: InstallMethod | None = None
        if isinstance(record, dict):
            kind = InstallKind(record["method"])
            method = next((m for m in adapter.install_methods if m.kind is kind), None)
        else:
            found = adapter.detect(self.ctx.cmd)
            real = os.path.realpath(found.path) if found.path else ""
            for candidate, marker in (
                (InstallKind.NPM, "/node_modules/"),
                (InstallKind.UV_TOOL, "/uv/tools/"),
                (InstallKind.PIPX, "/pipx/venvs/"),
                (InstallKind.BREW, "/Cellar/"),
                (InstallKind.BREW, "/Caskroom/"),
            ):
                if marker in real:
                    kind = candidate
                    break
            method = next((m for m in adapter.install_methods if m.kind is kind), None)
            if method is None and adapter.install_methods:
                scripts = [m for m in adapter.install_methods if m.kind is InstallKind.SCRIPT]
                return None, [s for m in scripts for s in m.uninstall_steps] or [
                    "unknown install route: remove it the way you installed it "
                    "(see the vendor documentation)"
                ]
        if method is None:
            return None, ["not installed by a known route (see the vendor documentation)"]
        if method.kind is InstallKind.NPM:
            prefix = record.get("npm_prefix") if isinstance(record, dict) else None
            return [
                "npm",
                "uninstall",
                "-g",
                *(["--prefix", prefix] if prefix else []),
                method.package,
            ], []
        if method.kind is InstallKind.UV_TOOL:
            return ["uv", "tool", "uninstall", method.package], []
        if method.kind is InstallKind.PIPX:
            return ["pipx", "uninstall", method.package], []
        if method.kind is InstallKind.BREW:
            return ["brew", "uninstall", *method.package.split()], []
        return None, list(method.uninstall_steps) or ["see the vendor documentation"]

    def forget(self, adapter: ClientAdapter) -> None:
        state = self.load_state()
        if state.pop(adapter.name, None) is not None and not self.ctx.dry_run:
            self.state_file.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", "utf-8")
