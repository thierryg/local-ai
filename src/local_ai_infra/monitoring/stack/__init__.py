"""Monitoring stack installation: plan, install (transactional), verify.

Public contract used by ``services/installer.py`` (keep the names stable)::

    from local_ai_infra.monitoring.stack import (
        plan_monitoring_stack, install_monitoring_stack, verify_monitoring_stack,
    )
    components = plan_monitoring_stack(ctx, inventory_dict)
    with ctx.transaction("install") as tx:
        install_monitoring_stack(ctx, tx, components)
    results = verify_monitoring_stack(ctx, components)

Install methods (decision D-04, versions in ``config/monitoring-versions.toml``):

* ``release-archive``: official upstream archive, pinned version + SHA-256, extracted to
  ``/opt/local-ai/<component>/<version>`` with a ``current`` symlink (Prometheus,
  Alertmanager, node_exporter, smartctl_exporter, Loki, Alloy, Grafana).
* ``container``: official image pinned by digest, run by a systemd unit through podman or
  docker (DCGM exporter, AMD Device Metrics Exporter).
* ``builtin``: the local-ai agent (this package), only a unit is written.
* ``skip``: not installed; ``reason`` says why (settings, missing GPU, missing engine...).

Every listener is bound to 127.0.0.1. Every change goes through the transaction
(``write_file``/``mkdir``/``run`` with undo, ``on_rollback`` for extracted trees).
"""

from __future__ import annotations

import os
import secrets
import shutil
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import httpx

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, ConflictError, IntegrityError, UsageError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.monitoring.agent import check_bind_address
from local_ai_infra.monitoring.stack.artifacts import (
    download_verified,
    extract_archive,
    make_executable,
    point_symlink,
    read_marker,
    write_marker,
)
from local_ai_infra.monitoring.stack.catalog import ComponentSpec, host_arch, load_catalog
from local_ai_infra.monitoring.stack.health import (
    CheckResult,
    check_endpoint,
    check_prometheus_targets,
    stack_endpoints,
)
from local_ai_infra.monitoring.stack.render import (
    MONITORING_USER,
    OPT,
    UNIT_FILES,
    agent_credentials,
    component_files,
    prometheus_credentials,
    render_unit,
)

Method = Literal["release-archive", "container", "builtin", "skip"]

COMPONENT_ORDER = (
    "node-exporter",
    "smartctl-exporter",
    "dcgm-exporter",
    "amd-metrics-exporter",
    "agent",
    "loki",
    "alloy",
    "prometheus",
    "alertmanager",
    "grafana",
)
CATALOG_KEY = {
    "node-exporter": "node_exporter",
    "smartctl-exporter": "smartctl_exporter",
    "dcgm-exporter": "dcgm_exporter",
    "amd-metrics-exporter": "amd_device_metrics_exporter",
    "prometheus": "prometheus",
    "alertmanager": "alertmanager",
    "loki": "loki",
    "alloy": "alloy",
    "grafana": "grafana",
}
_NEEDS_SERVICE_USER = {"agent", "prometheus", "alertmanager", "loki", "alloy", "grafana"}

__all__ = [
    "COMPONENT_ORDER",
    "CheckResult",
    "PlannedComponent",
    "install_monitoring_stack",
    "plan_monitoring_stack",
    "select_components",
    "verify_monitoring_stack",
]


@dataclass(frozen=True)
class PlannedComponent:
    name: str
    version: str | None
    method: Method
    port: int | None
    reason: str
    spec: ComponentSpec | None = field(default=None, repr=False, compare=False)
    engine: str | None = None
    """Container engine binary (``podman``/``docker``) for ``container`` components."""
    gpu_flags: tuple[str, ...] = ()

    @property
    def selected(self) -> bool:
        return self.method != "skip"

    @property
    def unit(self) -> str:
        return UNIT_FILES[self.name]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "method": self.method,
            "port": self.port,
            "reason": self.reason,
            "unit": self.unit,
            "engine": self.engine,
        }


# -- planning --------------------------------------------------------------------------------
def _vendor_of(text: str) -> str | None:
    lowered = text.lower()
    if "nvidia" in lowered or lowered in ("0x10de", "10de"):
        return "nvidia"
    if any(k in lowered for k in ("amd", "advanced micro", "ati")) or lowered in ("0x1002", "1002"):
        return "amd"
    if "intel" in lowered or lowered in ("0x8086", "8086"):
        return "intel"
    return None


def gpu_vendors(inventory: Mapping[str, Any] | None, ctx: AppContext) -> set[str]:
    """GPU vendors from the hardware inventory dict; minimal PCI fallback when absent.

    The inventory comes from ``local_ai_infra.hardware`` (owned elsewhere). Accepted shapes:
    ``{"gpus": [{"vendor": ...}, ...]}`` or ``{"gpu": {"devices": [...]}}``.
    """
    if inventory is not None:
        devices: Iterable[Any] = inventory.get("gpus") or []
        gpu = inventory.get("gpu")
        if not devices and isinstance(gpu, Mapping):
            devices = gpu.get("devices") or []
        vendors = set()
        for device in devices:
            if isinstance(device, Mapping):
                vendor = _vendor_of(str(device.get("vendor", "")))
                if vendor:
                    vendors.add(vendor)
        return vendors
    vendors = set()
    pci = ctx.paths.host("/sys/bus/pci/devices")
    for dev in sorted(pci.glob("*")) if pci.is_dir() else []:
        try:
            klass = (dev / "class").read_text().strip()
            vendor_id = (dev / "vendor").read_text().strip()
        except OSError:
            continue
        if klass.startswith("0x03"):  # display controller
            vendor = _vendor_of(vendor_id)
            if vendor:
                vendors.add(vendor)
    return vendors


def _container_engine(ctx: AppContext) -> str | None:
    for engine in ("podman", "docker"):
        path = ctx.cmd.which(engine)
        if path:
            return path
    return None


def _plan_gpu(
    ctx: AppContext, inventory: Mapping[str, Any] | None, catalog: Mapping[str, ComponentSpec]
) -> list[PlannedComponent]:
    choice = ctx.settings.monitoring.gpu_exporter
    vendors = gpu_vendors(inventory, ctx)
    dcgm, amd = catalog["dcgm_exporter"], catalog["amd_device_metrics_exporter"]
    want_dcgm = choice == "dcgm" or (choice == "auto" and "nvidia" in vendors)
    want_amd = choice == "amd" or (choice == "auto" and "amd" in vendors)
    engine = _container_engine(ctx)
    out = []
    if want_dcgm:
        name = "dcgm-exporter"
        if engine is None:
            out.append(
                _skip(
                    name,
                    dcgm,
                    "NVIDIA GPU found but no container engine (podman or "
                    "docker): DCGM exporter ships with DCGM only in its container. "
                    "Live GPU metrics remain available through the agent and "
                    "`local-ai monitoring gpu`",
                )
            )
        elif engine.endswith("podman") and not any(
            ctx.paths.host(p).exists() for p in ("/etc/cdi/nvidia.yaml", "/var/run/cdi/nvidia.yaml")
        ):
            out.append(
                _skip(
                    name,
                    dcgm,
                    "podman found but no NVIDIA CDI spec "
                    "(/etc/cdi/nvidia.yaml): run `nvidia-ctk cdi generate` first",
                )
            )
        elif engine.endswith("docker") and not (
            ctx.cmd.which("nvidia-container-runtime") or ctx.cmd.which("nvidia-ctk")
        ):
            out.append(_skip(name, dcgm, "docker found but no NVIDIA Container Toolkit"))
        else:
            flags = (
                ("--device", "nvidia.com/gpu=all")
                if engine.endswith("podman")
                else ("--gpus", "all")
            )
            out.append(
                PlannedComponent(
                    name,
                    dcgm.version,
                    "container",
                    dcgm.port,
                    f"NVIDIA GPU detected; official image pinned by digest via {Path(engine).name}",
                    dcgm,
                    engine,
                    flags,
                )
            )
    if want_amd:
        name = "amd-metrics-exporter"
        if engine is None:
            out.append(_skip(name, amd, "AMD GPU found but no container engine (podman or docker)"))
        else:
            out.append(
                PlannedComponent(
                    name,
                    amd.version,
                    "container",
                    amd.port,
                    f"AMD GPU detected; official image pinned by digest via {Path(engine).name}",
                    amd,
                    engine,
                )
            )
    if not want_dcgm:
        why = (
            "gpu_exporter: none in settings"
            if choice == "none"
            else (
                "Intel GPU: no official Intel exporter for consumer GPUs (observability.md §1)"
                if "intel" in vendors and "nvidia" not in vendors
                else "no NVIDIA GPU in the hardware inventory"
            )
        )
        out.append(_skip("dcgm-exporter", dcgm, why))
    if not want_amd:
        out.append(
            _skip(
                "amd-metrics-exporter",
                amd,
                "gpu_exporter: none in settings"
                if choice == "none"
                else "no AMD GPU in the hardware inventory",
            )
        )
    return out


def _skip(name: str, spec: ComponentSpec | None, reason: str) -> PlannedComponent:
    return PlannedComponent(
        name, spec.version if spec else None, "skip", spec.port if spec else None, reason, spec
    )


def plan_monitoring_stack(
    ctx: AppContext, inventory_dict: Mapping[str, Any] | None
) -> list[PlannedComponent]:
    """Decide what to install from settings, the hardware inventory and host facts."""
    settings = ctx.settings.monitoring
    catalog = load_catalog()
    arch = host_arch()

    def archive(name: str, reason: str) -> PlannedComponent:
        spec = catalog[CATALOG_KEY[name]]
        if arch is None:
            return _skip(name, spec, "unsupported CPU architecture (amd64/arm64 only)")
        return PlannedComponent(name, spec.version, "release-archive", spec.port, reason, spec)

    agent_port = settings.agent_port
    if not settings.enabled or settings.stack == "none":
        why = "monitoring disabled in settings" if not settings.enabled else "stack: none"
        skipped = [_skip(n, catalog.get(CATALOG_KEY.get(n, "")), why) for n in COMPONENT_ORDER]
        return [replace(p, port=agent_port) if p.name == "agent" else p for p in skipped]

    full = settings.stack == "prometheus-grafana"
    logs = full and settings.logs == "loki-alloy"
    plan: dict[str, PlannedComponent] = {}
    plan["node-exporter"] = (
        archive("node-exporter", "host CPU/RAM/PSI/disk/network metrics")
        if settings.node_exporter
        else _skip("node-exporter", catalog["node_exporter"], "node_exporter: false in settings")
    )
    smartctl = catalog["smartctl_exporter"]
    if not settings.smartctl_exporter:
        plan["smartctl-exporter"] = _skip("smartctl-exporter", smartctl, "disabled in settings")
    elif not ctx.cmd.which("smartctl"):
        plan["smartctl-exporter"] = _skip(
            "smartctl-exporter",
            smartctl,
            "smartctl not found: install the distribution package smartmontools",
        )
    else:
        plan["smartctl-exporter"] = archive("smartctl-exporter", "NVMe/SATA health (SMART)")
    for item in _plan_gpu(ctx, inventory_dict, catalog):
        plan[item.name] = item
    check_bind_address(settings.agent_bind, allow_non_loopback=settings.allow_non_loopback)
    plan["agent"] = PlannedComponent(
        "agent",
        None,
        "builtin",
        agent_port,
        "synthetic probes and per-model attribution (no exporter covers them)",
    )
    backend_reason = "stack: exporters-only in settings"
    for name, reason in (
        ("prometheus", "metrics storage and rule evaluation"),
        ("alertmanager", "alert routing"),
        ("grafana", "dashboards (metrics and logs)"),
    ):
        plan[name] = (
            archive(name, reason)
            if full
            else _skip(name, catalog[CATALOG_KEY[name]], backend_reason)
        )
    for name, reason in (
        ("loki", "log storage"),
        ("alloy", "log shipping from journald and /var/log/local-ai (replaces Promtail, EOL)"),
    ):
        if logs:
            plan[name] = archive(name, reason)
        else:
            why = backend_reason if not full else "logs: journald-only in settings"
            plan[name] = _skip(name, catalog[CATALOG_KEY[name]], why)
    return [plan[n] for n in COMPONENT_ORDER]


def select_components(
    plan: Sequence[PlannedComponent], names: Iterable[str] | None
) -> list[PlannedComponent]:
    """Restrict a plan to ``names`` (``--components``); others become ``skip``."""
    if not names:
        return list(plan)
    wanted = {n.strip() for n in names if n.strip()}
    unknown = wanted - set(COMPONENT_ORDER)
    if unknown:
        raise UsageError(
            f"unknown component(s): {', '.join(sorted(unknown))}",
            hint=f"choose from: {', '.join(COMPONENT_ORDER)}",
        )
    return [
        p if p.name in wanted else replace(p, method="skip", reason="not requested") for p in plan
    ]


# -- installation ------------------------------------------------------------------------------
def _ensure_user(ctx: AppContext, tx: Transaction) -> None:
    exists = ctx.cmd.run(["getent", "passwd", MONITORING_USER], mutating=False, check=False)
    if exists.ok and not exists.dry_run:
        return
    argv = [
        "useradd",
        "--system",
        "--user-group",
        "--no-create-home",
        "--home-dir",
        "/nonexistent",
        "--shell",
        "/usr/sbin/nologin",
    ]
    group = ctx.settings.server.service_group
    has_group = ctx.cmd.run(["getent", "group", group], mutating=False, check=False)
    if has_group.ok and not has_group.dry_run:
        # Lets the monitoring services traverse /var/lib/local-ai (0750 root:<group>).
        argv += ["--groups", group]
    tx.run(
        [*argv, MONITORING_USER],
        undo=["userdel", MONITORING_USER],
        description=f"create system user {MONITORING_USER}",
    )


def _local_ai_bin(ctx: AppContext) -> str:
    return ctx.cmd.which("local-ai") or f"{OPT}/venv/bin/local-ai"


def _credentials(ctx: AppContext, name: str) -> str:
    """``LoadCredential=`` line of a unit: the runtime API key for the components that call a
    runtime (Prometheus scrapes llama.cpp ``/metrics``, the agent probes every runtime)."""
    if name == "prometheus":
        return prometheus_credentials(ctx.settings)
    if name in ("agent", "local-ai-agent"):
        return agent_credentials(ctx.settings)
    return ""


def _unit_values(ctx: AppContext, comp: PlannedComponent) -> dict[str, str]:
    s = ctx.settings.monitoring
    bind = f"[{s.agent_bind}]" if ":" in s.agent_bind else s.agent_bind
    spec = comp.spec
    return {
        "VERSION": comp.version or "",
        "LOCAL_AI_BIN": _local_ai_bin(ctx),
        "AGENT_LISTEN": f"{bind}:{s.agent_port}",
        "PROMETHEUS_RETENTION": s.prometheus_retention,
        "SMARTCTL": ctx.cmd.which("smartctl") or "/usr/sbin/smartctl",
        "ENGINE": comp.engine or "/usr/bin/podman",
        "IMAGE": (spec.pinned_image if spec and spec.pinned_image else ""),
        "GPU_FLAGS": " ".join(comp.gpu_flags),
        "CREDENTIALS": _credentials(ctx, comp.name),
    }


def _install_archive(
    ctx: AppContext,
    tx: Transaction,
    comp: PlannedComponent,
    arch: str,
    archive: tuple[Path, str] | None,
) -> bool:
    spec, version = _spec(comp), comp.version or _spec(comp).version
    base = ctx.paths.host(f"{OPT}/{spec.key}")
    dest = base / version
    tx.mkdir(base, mode=0o755)
    if tx.dry_run or archive is None:
        if not (read_marker(dest) or {}).get("sha256"):
            ctx.console.dry(f"would extract {comp.name} {version} into {dest}")
        return True
    path, digest = archive
    changed = False
    marker = read_marker(dest)
    if marker is None and dest.exists():
        raise ConflictError(
            f"{dest} exists but was not installed by local-ai",
            hint="move it away, then re-run the install",
        )
    if marker is not None and marker.get("sha256") != digest:
        raise ConflictError(
            f"{dest} holds a different build of {comp.name} {version}",
            hint="remove the directory to reinstall this version",
        )
    if marker is None:
        extract_archive(
            path, dest, strip=spec.strip, rename=spec.renames(arch), executable=spec.binary
        )
        write_marker(
            dest,
            {
                "component": comp.name,
                "version": version,
                "sha256": digest,
                "source": spec.archive_url(arch),
            },
        )
        tx.on_rollback(f"remove {dest}", lambda: shutil.rmtree(dest, ignore_errors=True))
        ctx.console.ok(f"installed {comp.name} {version} into {dest}")
        changed = True
    if spec.binary and not (dest / spec.binary).is_file():
        raise IntegrityError(f"{comp.name}: {spec.binary} missing from {dest}")
    if spec.binary:
        binary = dest / spec.binary
        before = binary.stat().st_mode & 0o7777
        if not ctx.dry_run and make_executable(binary):
            # Repairs a tree extracted by an earlier release without the execute bit.
            tx.on_rollback(f"restore mode of {binary}", lambda: os.chmod(binary, before))
            ctx.console.ok(f"{binary}: made executable (0755)")
            changed = True
    link = base / "current"
    previous = point_symlink(link, version)
    if previous != version:

        def restore(link: Path = link, previous: str | None = previous) -> None:
            if previous is None:
                link.unlink(missing_ok=True)
            else:
                point_symlink(link, previous)

        tx.on_rollback(f"repoint {link}", restore)
        changed = True
    return changed


def _ensure_grafana_password(ctx: AppContext, tx: Transaction) -> bool:
    path = ctx.paths.etc / "tokens" / "grafana-admin"
    if path.exists():
        return False
    tx.mkdir(path.parent, mode=0o700)
    tx.write_file(path, (secrets.token_urlsafe(24) + "\n").encode(), mode=0o600)
    ctx.console.info(f"Grafana admin password generated in {path} (root only, not displayed)")
    return True


def _spec(comp: PlannedComponent) -> ComponentSpec:
    if comp.spec is None:  # pragma: no cover - plan_monitoring_stack always sets it
        raise ConfigError(f"{comp.name}: no catalog entry")
    return comp.spec


def _check_checksums(
    ctx: AppContext, archives: Sequence[PlannedComponent], arch: str, allow_unverified: bool
) -> None:
    """Refuse, before any change, an archive without a pinned checksum."""
    for comp in archives:
        if _spec(comp).expected_sha256(arch) is not None:
            continue
        if not allow_unverified:
            raise IntegrityError(
                f"no pinned SHA-256 for {comp.name} {comp.version} ({arch})",
                hint="add it to config/monitoring-versions.toml from the upstream checksum "
                "file, or re-run with --allow-unverified-download (not recommended)",
            )
        ctx.console.warn(f"{comp.name}: no pinned checksum, download will NOT be verified")


def _download_all(
    ctx: AppContext,
    archives: Sequence[PlannedComponent],
    arch: str,
    *,
    dry_run: bool,
    http_client: httpx.Client | None,
) -> dict[str, tuple[Path, str]]:
    """Fetch every archive into the cache and verify it before anything is extracted."""
    fetched: dict[str, tuple[Path, str]] = {}
    if dry_run:
        for comp in archives:
            spec = _spec(comp)
            ctx.console.dry(
                f"would download {spec.archive_url(arch)} "
                f"(sha256 {spec.expected_sha256(arch) or 'UNVERIFIED'})"
            )
        return fetched
    if not archives:
        return fetched
    client = http_client or httpx.Client(timeout=httpx.Timeout(60.0, connect=15.0))
    try:
        for comp in archives:
            spec = _spec(comp)
            url = spec.archive_url(arch)
            dest = ctx.paths.cache / "downloads" / url.rsplit("/", 1)[-1]
            digest = download_verified(client, url, dest, spec.expected_sha256(arch), ctx.console)
            fetched[comp.name] = (dest, digest)
    finally:
        if http_client is None:
            client.close()
    return fetched


def _install_files(
    ctx: AppContext,
    tx: Transaction,
    comp: PlannedComponent,
    names: Sequence[str],
) -> bool:
    dirty = False
    for rendered in component_files(comp.name, ctx.settings, names):
        target = ctx.paths.host(rendered.path)
        tx.mkdir(target.parent, mode=0o755)
        dirty |= tx.write_file(target, rendered.content.encode(), mode=rendered.mode)
    if comp.name == "grafana":
        dirty |= _ensure_grafana_password(ctx, tx)
    if comp.name == "alloy":
        dirty |= _grant_log_read(ctx, tx)
    unit = render_unit(comp.name, _unit_values(ctx, comp))
    tx.mkdir(ctx.paths.systemd_units, mode=0o755)
    dirty |= tx.write_file(ctx.paths.systemd_units / comp.unit, unit.encode(), mode=0o644)
    return dirty


def _grant_log_read(ctx: AppContext, tx: Transaction) -> bool:
    """POSIX ACL: Alloy (``local-ai-mon``) reads ``/var/log/local-ai/*.log``.

    The directory is ``1770 root:local-ai`` (services append their audit trails) and the
    files ``0640 root``: the monitoring account is in neither, so the CLI's operation logs
    never reached Loki. Adding it to the ``local-ai`` group would expose the tokens
    (``/etc/local-ai/tokens``, group-readable); an ACL grants read on this directory only.
    The default ACL covers files created later. Skipped (with a warning) without setfacl."""
    logs = ctx.paths.logs
    if ctx.paths.root != Path("/") or not logs.is_dir():
        return False
    setfacl, getfacl = ctx.cmd.which("setfacl"), ctx.cmd.which("getfacl")
    if not setfacl or not getfacl:
        ctx.console.warn(
            f"setfacl not found: Alloy cannot read {logs}/*.log (install the 'acl' package, "
            "then re-run the install)"
        )
        return False
    user = MONITORING_USER
    wanted = {
        logs: (f"user:{user}:r-x", f"default:user:{user}:r--"),
        **{f: (f"user:{user}:r--",) for f in sorted(logs.glob("*.log")) if f.is_file()},
    }
    changed = False
    for path, entries in wanted.items():
        res = ctx.cmd.run([getfacl, "-p", "-c", str(path)], mutating=False, check=False)
        have = {line.strip() for line in res.stdout.splitlines()}
        for entry in entries:
            if entry in have:
                continue
            default = entry.startswith("default:")
            spec = entry.removeprefix("default:").removeprefix("user:")
            flag = ["-d"] if default else []
            tx.run(
                [setfacl, *flag, "-m", f"u:{spec}", str(path)],
                undo=[setfacl, *flag, "-x", f"u:{user}", str(path)],
                description=f"ACL: {user} may read {path}",
            )
            changed = True
    return changed


def _enable_units(
    ctx: AppContext,
    tx: Transaction,
    selected: Sequence[PlannedComponent],
    changed: Mapping[str, bool],
) -> None:
    tx.run(["systemctl", "daemon-reload"], description="reload systemd units")
    for comp in selected:
        enabled = ctx.cmd.run(
            ["systemctl", "is-enabled", "--quiet", comp.unit], mutating=False, check=False
        )
        active = ctx.cmd.run(
            ["systemctl", "is-active", "--quiet", comp.unit], mutating=False, check=False
        )
        was_enabled = enabled.ok and not enabled.dry_run
        was_active = active.ok and not active.dry_run
        tx.run(
            ["systemctl", "enable", "--now", comp.unit],
            undo=None if was_enabled else ["systemctl", "disable", "--now", comp.unit],
            description=f"enable and start {comp.unit}",
        )
        if was_active and changed.get(comp.name):
            tx.run(["systemctl", "restart", comp.unit], description=f"restart {comp.unit}")


def install_monitoring_stack(
    ctx: AppContext,
    tx: Transaction,
    components: Sequence[PlannedComponent],
    *,
    allow_unverified: bool = False,
    http_client: httpx.Client | None = None,
) -> None:
    """Install the selected components inside ``tx`` (idempotent; rollback-safe).

    Order: checksum policy -> verified downloads -> service user -> binaries, configs and
    units -> ``systemctl enable --now`` (restart only when a file of the unit changed).
    """
    selected = [c for c in components if c.selected]
    if not selected:
        ctx.console.info("monitoring: nothing to install")
        return
    ctx.require_root("installing the monitoring stack")
    arch = host_arch() or "amd64"
    needed = [c for c in selected if c.method == "release-archive"]
    _check_checksums(ctx, needed, arch, allow_unverified)
    archives = _download_all(ctx, needed, arch, dry_run=tx.dry_run, http_client=http_client)
    if any(c.name in _NEEDS_SERVICE_USER for c in selected):
        _ensure_user(ctx, tx)
    names = [c.name for c in selected]
    changed: dict[str, bool] = {}
    for comp in selected:
        dirty = False
        if comp.method == "release-archive":
            dirty |= _install_archive(ctx, tx, comp, arch, archives.get(comp.name))
        dirty |= _install_files(ctx, tx, comp, names)
        changed[comp.name] = dirty
    _enable_units(ctx, tx, selected, changed)


def verify_monitoring_stack(
    ctx: AppContext,
    components: Sequence[PlannedComponent],
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 3.0,
    settle: float = 0.0,
    interval: float = 5.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[CheckResult]:
    """HTTP readiness of each selected component, then Prometheus target health.

    ``settle``: seconds during which failed checks are retried. Right after a start Loki
    answers 503 until its ring is ready and Prometheus reports a target "down" until its
    next scrape: without a settle window the installer warned about services that were
    fine a few seconds later."""
    ports = {c.name: c.port for c in components if c.selected and c.port is not None}
    deadline = clock() + max(0.0, settle)
    while True:
        results: list[CheckResult] = []
        with httpx.Client(transport=transport, timeout=timeout) as client:
            for endpoint in stack_endpoints(ports):
                results.append(check_endpoint(client, endpoint))
            if "prometheus" in ports:
                results.extend(
                    check_prometheus_targets(client, f"http://127.0.0.1:{ports['prometheus']}")
                )
        if all(r.ok for r in results) or clock() + interval > deadline:
            return results
        sleep(interval)
