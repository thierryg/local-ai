# ruff: noqa: PLC0415 - optional subsystems (web, API front, monitoring) are imported lazily
"""``local-ai doctor``: read-only, end-to-end diagnosis of an installation.

The doctor never changes the host: no transaction, every external command is run with
``mutating=False`` (so it also runs under ``--dry-run``), HTTP only goes to loopback. Each
check yields ``OK``, ``WARN``, ``FAIL`` or ``SKIP`` with a concrete remediation.

Sections (in order; ``--section`` / ``--skip`` select them)::

    system      hardware readiness (local-ai system check, ports excluded)
    config      config.yaml validation, runtime version pins
    units       systemctl is-active / is-enabled of every local-ai unit present
    runtimes    detection and health endpoint of every enabled runtime
    api         API front /healthz on its loopback port (when installed)
    monitoring  readiness endpoint of each installed monitoring component
    web         web console units, one HTTPS probe, certificate status of every site
    firewall    local-ai firewall rules, SSH kept, no owned port on a public address
    models      models.lock + installed files (quick mode: presence and sizes)
    disk        free space of the model store vs models.min_free_disk_gib
    logs        recent [FAIL] / ERROR / Traceback lines in /var/log/local-ai/*.log

Verdict and exit code (documented in docs/operations/usage.md):

=========  =====================  ============================================
Verdict    Exit code              Meaning
=========  =====================  ============================================
OK         0 (OK)                 every check is OK or SKIP
DEGRADED   14 (DEGRADED)          at least one WARN, no FAIL
FAILED     1 (FAILURE)            at least one FAIL
=========  =====================  ============================================
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from local_ai_infra.core.console import redact
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConfigError,
    ExitCode,
    IntegrityError,
    LocalAIError,
    UsageError,
)
from local_ai_infra.runtimes import base as rt_base
from local_ai_infra.runtimes import get_runtime, runtime_names, systemd
from local_ai_infra.runtimes.versions import load_versions
from local_ai_infra.settings import Settings, load_settings

OK, WARN, FAIL, SKIP = "OK", "WARN", "FAIL", "SKIP"
SECTIONS = (
    "system",
    "config",
    "units",
    "runtimes",
    "api",
    "monitoring",
    "web",
    "firewall",
    "models",
    "disk",
    "logs",
)
API_UNIT = "local-ai-api.service"
LOG_PATTERNS = ("[FAIL]", "ERROR", "Traceback")
LOG_FILES = 5
LOG_LINES = 500
LOG_WINDOW = 24 * 3600.0
CERT_REMEDIATION = (
    "local-ai web cert status; journalctl -u local-ai-caddy.service -e (provided "
    "certificates: sudo local-ai web cert install --cert FILE --key FILE)"
)
GIB = 1024**3


@dataclass(frozen=True)
class Check:
    section: str
    name: str
    status: str
    detail: str
    remediation: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class DoctorReport:
    checks: list[Check] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        statuses = {c.status for c in self.checks}
        if FAIL in statuses:
            return "FAILED"
        if WARN in statuses:
            return "DEGRADED"
        return "OK"

    @property
    def exit_code(self) -> ExitCode:
        return {"OK": ExitCode.OK, "DEGRADED": ExitCode.DEGRADED, "FAILED": ExitCode.FAILURE}[
            self.verdict
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.verdict == "OK",
            "verdict": self.verdict,
            "exit_code": int(self.exit_code),
            "checks": [c.to_dict() for c in self.checks],
        }


# -- injectable probes ---------------------------------------------------------------------


def _readiness(ctx: AppContext) -> tuple[str, list[str]]:
    """Readiness verdict without rendering (ports are checked per component by the doctor)."""
    from local_ai_infra.hardware.inventory import collect_inventory
    from local_ai_infra.hardware.readiness import Status, evaluate_readiness
    from local_ai_infra.hardware.report import detect_distro

    report = evaluate_readiness(
        collect_inventory(ctx),
        ctx.settings,
        detect_distro(ctx),
        port_checker=lambda _host, _port: "checked per component by doctor",
    )
    problems = [
        f"{c.status.value.upper()} {c.title}: {c.detail}"
        for c in report.checks
        if c.status in (Status.FAIL, Status.WARN)
    ]
    return str(report.verdict.value), problems


def _cert_report(ctx: AppContext, settings: Any) -> Any:
    from local_ai_infra.webadmin.certstatus import check_certificates

    return check_certificates(ctx, settings)


def _https_probe(  # noqa: PLR0917 - mirrors webadmin.setup.https_probe
    address: str, port: int, name: str, path: str, cafile: Path | None, verify: bool
) -> Any:
    from local_ai_infra.webadmin.setup import https_probe

    return https_probe(address, port, name, path, cafile, verify=verify)


@dataclass
class DoctorProbes:
    """Every probe that reaches outside the process; tests replace them."""

    readiness: Callable[[AppContext], tuple[str, list[str]]] = _readiness
    listening: Callable[[AppContext, int], list[str]] = rt_base.listening_addresses
    https: Callable[[str, int, str, str, Path | None, bool], Any] = _https_probe
    certs: Callable[[AppContext, Any], Any] = _cert_report
    transport: httpx.BaseTransport | None = None
    disk_usage: Callable[[Path], Any] = shutil.disk_usage
    now: Callable[[], float] = time.time


# -- helpers --------------------------------------------------------------------------------


def _exists_parent(path: Path) -> Path:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe


def _client(probes: DoctorProbes) -> httpx.Client:
    return httpx.Client(
        transport=probes.transport, timeout=3.0, follow_redirects=False, trust_env=False
    )


class _Doctor:
    def __init__(self, ctx: AppContext, probes: DoctorProbes) -> None:
        self.ctx = ctx
        self.probes = probes
        self.settings: Settings | None = None

    # 1 -----------------------------------------------------------------------------
    def system(self) -> list[Check]:
        verdict, problems = self.probes.readiness(self.ctx)
        detail = "; ".join(problems[:3]) or "all checks passed"
        status = {"ready": OK, "ready_with_warnings": WARN}.get(verdict, FAIL)
        return [
            Check(
                "system",
                f"readiness: {verdict}",
                status,
                detail,
                "" if status == OK else "local-ai system check",
            )
        ]

    # 2 -----------------------------------------------------------------------------
    def config(self) -> list[Check]:
        path = self.ctx.config_file or self.ctx.paths.config_file
        checks: list[Check] = []
        try:
            self.settings = load_settings(path)
        except ConfigError as exc:
            checks.append(
                Check("config", str(path), FAIL, exc.message, f"fix {path} (see its comments)")
            )
        else:
            if path.exists():
                checks.append(Check("config", str(path), OK, "valid"))
            else:
                checks.append(
                    Check(
                        "config",
                        str(path),
                        WARN,
                        "file missing: packaged defaults in use",
                        "sudo local-ai install (writes it)",
                    )
                )
        try:
            pins = load_versions()
            checks.append(
                Check(
                    "config",
                    "runtime version pins",
                    OK,
                    f"llama.cpp {pins.llama_cpp.version}, vllm {pins.vllm.version}, "
                    f"ollama {pins.ollama.version}",
                )
            )
        except ConfigError as exc:
            checks.append(
                Check(
                    "config",
                    "runtime version pins",
                    FAIL,
                    exc.message,
                    "reinstall local-ai-infra",
                )
            )
        return checks

    # 3 -----------------------------------------------------------------------------
    def _managed_units(self) -> list[str]:
        units_dir = self.ctx.paths.systemd_units
        names: set[str] = set()
        if units_dir.is_dir():
            names |= {p.name for p in units_dir.glob("local-ai-*.service")}
        settings = self._settings()
        for name in runtime_names():
            runtime = get_runtime(name)
            if runtime.config(settings).enabled:
                for unit in runtime.units(self.ctx):
                    if (units_dir / unit).exists() or (units_dir / f"{unit}.d").is_dir():
                        names.add(unit)
        return sorted(names)

    def units(self) -> list[Check]:
        if not systemd.systemd_available(self.ctx):
            return [Check("units", "systemd", SKIP, "systemd is not running on this host")]
        units = self._managed_units()
        if not units:
            return [Check("units", "local-ai units", SKIP, "no local-ai unit installed")]
        checks = []
        for unit in units:
            run = self.ctx.cmd.run
            active = (
                run(
                    ["systemctl", "is-active", unit], mutating=False, check=False, timeout=10
                ).stdout.strip()
                or "unknown"
            )
            enabled = (
                run(
                    ["systemctl", "is-enabled", unit], mutating=False, check=False, timeout=10
                ).stdout.strip()
                or "unknown"
            )
            detail = f"{active}, {enabled}"
            if active != "active" and enabled in ("enabled", "static", "alias"):
                checks.append(
                    Check(
                        "units",
                        unit,
                        FAIL,
                        detail,
                        f"journalctl -u {unit} -e; sudo systemctl restart {unit}",
                    )
                )
            elif enabled not in ("enabled", "static", "alias", "generated"):
                checks.append(
                    Check("units", unit, WARN, detail, f"sudo systemctl enable --now {unit}")
                )
            elif active != "active":
                checks.append(Check("units", unit, FAIL, detail, f"journalctl -u {unit} -e"))
            else:
                checks.append(Check("units", unit, OK, detail))
        return checks

    # 4 -----------------------------------------------------------------------------
    def runtimes(self) -> list[Check]:
        settings = self._settings()
        checks: list[Check] = []
        for name in runtime_names():
            runtime = get_runtime(name)
            if not runtime.config(settings).enabled:
                continue
            status = runtime.detect(self.ctx)
            if not status.installed:
                checks.append(
                    Check(
                        "runtimes",
                        name,
                        WARN,
                        f"enabled but not installed ({status.detail})",
                        f"sudo local-ai install --runtime {name}",
                    )
                )
                continue
            health = runtime.health(self.ctx)
            bad = [h for h in health if not h.ok]
            if not health:
                checks.append(
                    Check("runtimes", name, WARN, "no endpoint to check", "local-ai install")
                )
            elif bad:
                detail = "; ".join(f"{h.url} -> {h.status or h.detail}" for h in bad)
                checks.append(
                    Check(
                        "runtimes",
                        name,
                        FAIL,
                        f"{status.version or '?'}: {detail}",
                        f"local-ai runtime status {name}; local-ai runtime logs {name}",
                    )
                )
            else:
                checks.append(
                    Check(
                        "runtimes",
                        name,
                        OK,
                        f"{status.version or '?'}, {len(health)} endpoint(s) healthy",
                    )
                )
        return checks or [Check("runtimes", "runtimes", SKIP, "no runtime enabled")]

    # 5 -----------------------------------------------------------------------------
    def api(self) -> list[Check]:
        port = 8081
        try:
            from local_ai_infra.apifront.server import front_settings_for

            port = front_settings_for(self.ctx).internal_port
        except ImportError:
            pass
        unit_exists = systemd.unit_path(self.ctx, API_UNIT).exists()
        if not unit_exists and not self.probes.listening(self.ctx, port):
            return [Check("api", "API front", SKIP, "not installed")]
        url = f"http://127.0.0.1:{port}/healthz"
        try:
            with _client(self.probes) as client:
                response = client.get(url, headers={"Host": "127.0.0.1"})
        except httpx.HTTPError as exc:
            return [
                Check(
                    "api",
                    "API front /healthz",
                    FAIL,
                    f"{url}: {type(exc).__name__}",
                    f"journalctl -u {API_UNIT} -e",
                )
            ]
        if response.status_code == 200:
            return [Check("api", "API front /healthz", OK, f"{url} -> 200")]
        return [
            Check(
                "api",
                "API front /healthz",
                FAIL,
                f"{url} -> {response.status_code}",
                f"journalctl -u {API_UNIT} -e",
            )
        ]

    # 6 -----------------------------------------------------------------------------
    def monitoring(self) -> list[Check]:
        from local_ai_infra.monitoring.service import stack_ports
        from local_ai_infra.monitoring.stack.health import check_endpoint, stack_endpoints
        from local_ai_infra.monitoring.stack.render import UNIT_FILES

        units_dir = self.ctx.paths.systemd_units
        installed = {n for n, u in UNIT_FILES.items() if (units_dir / u).exists()}
        if not installed:
            return [Check("monitoring", "stack", SKIP, "no monitoring component installed")]
        ports = {n: p for n, p in stack_ports(self.ctx).items() if n in installed}
        checks = []
        with _client(self.probes) as client:
            for endpoint in stack_endpoints(ports):
                result = check_endpoint(client, endpoint)
                if result.ok:
                    checks.append(Check("monitoring", endpoint.name, OK, result.detail))
                else:
                    unit = UNIT_FILES[endpoint.name]
                    checks.append(
                        Check(
                            "monitoring",
                            endpoint.name,
                            WARN,
                            f"{endpoint.url}: {result.detail}",
                            f"journalctl -u {unit} -e; sudo local-ai monitoring install",
                        )
                    )
        return checks or [Check("monitoring", "stack", SKIP, "no readiness endpoint known")]

    # 7 -----------------------------------------------------------------------------
    def web(self) -> list[Check]:
        from local_ai_infra.settings.web import web_settings_file
        from local_ai_infra.webadmin import caddy, units
        from local_ai_infra.webadmin.server import web_settings_for

        if not web_settings_file(self.ctx.paths.etc).exists():
            return [Check("web", "web console", SKIP, "not installed")]
        settings = web_settings_for(self.ctx)
        checks: list[Check] = []
        if systemd.systemd_available(self.ctx):
            for unit in (units.WEB_UNIT, units.CADDY_UNIT):
                state = (
                    self.ctx.cmd.run(
                        ["systemctl", "is-active", unit], mutating=False, check=False, timeout=10
                    ).stdout.strip()
                    or "unknown"
                )
                checks.append(
                    Check(
                        "web",
                        unit,
                        OK if state == "active" else FAIL,
                        state,
                        "" if state == "active" else f"journalctl -u {unit} -e",
                    )
                )
        # Chain verification: public roots for Let's Encrypt, the local CA for 'internal';
        # staging and operator-provided chains are probed for reachability and expiry only.
        cafile: Path | None = None
        verify = settings.tls_mode == "letsencrypt" and not settings.acme_staging
        if settings.tls_mode == "internal":
            root = caddy.CaddyLayout.from_ctx(self.ctx).local_ca_root()
            cafile, verify = (root, True) if root.exists() else (None, False)
        name = settings.server_names()[0]
        result = self.probes.https(
            "127.0.0.1", settings.public_port, name, "/admin/login", cafile, verify
        )
        if result.status == 200:
            checks.append(Check("web", "HTTPS GET /admin/login", OK, "HTTP 200"))
        else:
            checks.append(
                Check(
                    "web",
                    "HTTPS GET /admin/login",
                    FAIL,
                    f"HTTP {result.status}" if result.status else str(result.error),
                    "local-ai web status; journalctl -u local-ai-caddy.service -e",
                )
            )
        # Certificate validity of every Caddy site: shared with the console and the timer.
        report = self.probes.certs(self.ctx, settings)
        level_map = {"OK": OK, "WARNING": WARN, "CRITICAL": FAIL, "UNKNOWN": WARN}
        for site in report.sites:
            det = site.details
            detail = (
                f"{site.level}: {det.issuer_label}, expires in {site.days_left:.0f} days"
                if det is not None and site.days_left is not None
                else site.level
            )
            if site.reasons:
                detail += " - " + "; ".join(site.reasons)
            checks.append(
                Check(
                    "web",
                    f"certificate {site.site.name} :{site.site.port}",
                    level_map.get(site.level, WARN),
                    detail,
                    "; ".join(site.hints) or ("" if site.level == "OK" else CERT_REMEDIATION),
                )
            )
        return checks

    # 8 -----------------------------------------------------------------------------
    def models(self) -> list[Check]:
        from local_ai_infra.models.service import verify_models
        from local_ai_infra.models.store import ModelLock

        settings = self._settings()
        try:
            lock = ModelLock.load(self.ctx.paths)
        except ConfigError as exc:
            return [Check("models", "models.lock", FAIL, exc.message, exc.hint or "")]
        if not lock.entries:
            if settings.models.selected:
                return [
                    Check(
                        "models",
                        "installed models",
                        WARN,
                        f"{len(settings.models.selected)} selected, none installed",
                        "sudo local-ai install (or local-ai models install ID)",
                    )
                ]
            return [Check("models", "installed models", SKIP, "no model installed")]
        try:
            results = verify_models(self.ctx, quick=True)
        except IntegrityError as exc:
            return [
                Check(
                    "models",
                    "installed files (quick)",
                    FAIL,
                    exc.message,
                    "local-ai models verify (full hashes); " + (exc.hint or ""),
                )
            ]
        return [
            Check(
                "models",
                "installed files (quick)",
                OK,
                f"{len(results)} revision(s): files present with expected sizes",
            )
        ]

    # 9 -----------------------------------------------------------------------------
    def firewall(self) -> list[Check]:
        from local_ai_infra.firewall import verify_firewall

        checks = []
        for c in verify_firewall(self.ctx):
            hint = "local-ai firewall plan" if c.status in (WARN, FAIL) else ""
            checks.append(Check("firewall", c.name, c.status, c.detail, hint))
        return checks

    def disk(self) -> list[Check]:
        settings = self._settings()
        target = _exists_parent(self.ctx.paths.models)
        usage = self.probes.disk_usage(target)
        free = float(usage.free) / GIB
        reserve = settings.models.min_free_disk_gib
        detail = f"{free:.1f} GiB free on {target} (reserve {reserve:g} GiB)"
        if free < reserve:
            return [
                Check(
                    "disk",
                    "model store",
                    FAIL,
                    detail,
                    "local-ai models remove ID --revision OLD_SHA, or grow the filesystem",
                )
            ]
        if free < 2 * reserve:
            return [
                Check("disk", "model store", WARN, detail, "plan space before the next download")
            ]
        return [Check("disk", "model store", OK, detail)]

    # 10 ----------------------------------------------------------------------------
    def logs(self) -> list[Check]:
        directory = self.ctx.paths.logs
        try:
            files = [p for p in directory.glob("*.log") if p.is_file()]
            newest = sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:LOG_FILES]
        except PermissionError:
            return [Check("logs", str(directory), SKIP, "not readable", "run as root")]
        if not directory.is_dir():
            return [Check("logs", str(directory), SKIP, "no operation log yet")]
        cutoff = self.probes.now() - LOG_WINDOW
        recent = [p for p in newest if p.stat().st_mtime >= cutoff]
        hits: list[tuple[float, str, str]] = []
        unreadable = 0
        for path in recent:
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except PermissionError:
                unreadable += 1
                continue
            for line in lines[-LOG_LINES:]:
                if any(p in line for p in LOG_PATTERNS):
                    hits.append((path.stat().st_mtime, path.name, line.strip()))
        if unreadable and not hits and unreadable == len(recent):
            return [Check("logs", str(directory), SKIP, "log files not readable", "run as root")]
        if not hits:
            return [
                Check("logs", "recent errors", OK, f"{len(recent)} log file(s) of the last 24 h")
            ]
        _, name, line = hits[-1]
        return [
            Check(
                "logs",
                "recent errors",
                WARN,
                f"{len(hits)} error line(s) in the last 24 h; "
                f"newest ({name}): {redact(line)[:160]}",
                f"less {directory / name}",
            )
        ]

    # -----------------------------------------------------------------------------
    def _settings(self) -> Settings:
        if self.settings is None:
            self.settings = self.ctx.settings
        return self.settings


def _guard(section: str, func: Callable[[], list[Check]]) -> list[Check]:
    """Run one section; an unexpected error becomes a FAIL of that section, never a crash."""
    try:
        return func()
    except LocalAIError as exc:
        return [Check(section, "check", FAIL, exc.message, exc.hint or "")]
    except (OSError, ImportError, httpx.HTTPError, ValueError, KeyError) as exc:
        return [
            Check(
                section,
                "check",
                FAIL,
                f"{type(exc).__name__}: {exc}",
                "re-run with --debug and report it",
            )
        ]


def run_doctor(
    ctx: AppContext,
    *,
    sections: Sequence[str] | None = None,
    skip: Iterable[str] = (),
    probes: DoctorProbes | None = None,
) -> DoctorReport:
    """Run the selected sections and return the report (does not print)."""
    wanted = list(sections or SECTIONS)
    unknown = sorted((set(wanted) | set(skip)) - set(SECTIONS))
    if unknown:
        raise UsageError(
            f"unknown doctor section(s): {', '.join(unknown)}",
            hint=f"sections: {', '.join(SECTIONS)}",
        )
    doctor = _Doctor(ctx, probes or DoctorProbes())
    report = DoctorReport()
    # The configuration is validated first: when it is invalid, the sections that depend on
    # it are skipped instead of failing again with the same message.
    config_checks = _guard("config", doctor.config)
    config_ok = all(c.status != FAIL for c in config_checks if c.name != "runtime version pins")
    independent = {"config", "logs"}
    for section in SECTIONS:
        if section not in wanted or section in skip:
            continue
        if section == "config":
            report.checks += config_checks
            continue
        if not config_ok and section not in independent:
            report.checks.append(
                Check(section, section, SKIP, "configuration invalid (see config)", "")
            )
            continue
        ctx.console.debug(f"doctor: {section}")
        report.checks += _guard(section, getattr(doctor, section))
    return report


def render(ctx: AppContext, report: DoctorReport) -> None:
    console = ctx.console
    console.table(
        "local-ai doctor",
        ("Section", "Check", "Status", "Detail"),
        [(c.section, c.name, c.status, c.detail) for c in report.checks],
    )
    for check in report.checks:
        if check.status in (WARN, FAIL) and check.remediation:
            console.info(f"{check.section}/{check.name}: {check.remediation}")
    message = f"verdict: {report.verdict} (exit {int(report.exit_code)})"
    if report.verdict == "OK":
        console.ok(message)
    elif report.verdict == "DEGRADED":
        console.warn(message)
    else:
        console.fail(message)
    console.result(report.to_dict())
