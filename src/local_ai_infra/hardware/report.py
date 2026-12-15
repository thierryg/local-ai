"""Human rendering of the inventory and readiness report, and ``run_system_check``."""

from __future__ import annotations

from local_ai_infra.core.console import Console
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UnsupportedError
from local_ai_infra.distributions.detect import Distribution, detect_distribution
from local_ai_infra.hardware.inventory import collect_inventory
from local_ai_infra.hardware.model import GIB, DimmInfo, Inventory
from local_ai_infra.hardware.readiness import (
    PortChecker,
    ReadinessReport,
    Status,
    Verdict,
    evaluate_readiness,
)
from local_ai_infra.hardware.recommend import summarize


def _gib(value: int | None) -> str:
    return "-" if value is None else f"{value / GIB:.1f} GiB"


def _dimm(d: DimmInfo) -> str:
    speed = d.configured_speed or d.speed or ""
    return f"{d.locator}: {d.size} {d.type or ''} {speed}".strip()


def detect_distro(ctx: AppContext) -> Distribution | None:
    try:
        return detect_distribution(ctx.paths.os_release)
    except UnsupportedError as exc:
        ctx.console.warn(exc.message)
        return None


# -- inventory -------------------------------------------------------------------------------
def render_section(console: Console, inv: Inventory, section: str) -> None:
    if section == "cpu":
        c = inv.cpu
        console.kv(
            "CPU",
            {
                "Architecture": c.arch,
                "Vendor": c.vendor,
                "Model": c.model,
                "Sockets / cores / threads": f"{c.sockets or '?'} / {c.physical_cores or '?'} / "
                f"{c.threads or '?'}",
                "Max frequency": f"{c.max_freq_mhz:.0f} MHz" if c.max_freq_mhz else None,
                "Inference ISA flags": sorted(c.flags - {"hypervisor"}),
                "NUMA nodes": c.numa_nodes,
                "Caches": [f"L{x.level} {x.type} {x.size}" for x in c.caches],
                "Hypervisor": c.hypervisor or "none detected",
                "Container": c.container or "none detected",
            },
        )
    elif section == "platform":
        p = inv.platform
        up = p.uptime_seconds
        console.kv(
            "Platform",
            {
                "Hostname": p.hostname,
                "Machine id (sha256, truncated)": p.machine_id_sha256,
                **{k.replace("_", " ").capitalize(): v for k, v in p.dmi.items()},
                "Chassis": p.chassis,
                **{f"{k.replace('_', ' ')}": v for k, v in p.serials.items()},
                "Firmware": p.firmware,
                "Secure Boot": p.secure_boot,
                "TPM": list(p.tpm) or "none",
                "Virtualization": p.virtualization or "none detected",
                "Container": p.container or "none detected",
                "Uptime": f"{up // 86400}d {up % 86400 // 3600}h {up % 3600 // 60}m"
                if up is not None
                else None,
                "Boot time (UTC)": p.boot_time,
            },
        )
    elif section == "os":
        o = inv.os
        console.kv(
            "Operating system",
            {
                **{f"os-release {k}": v for k, v in o.os_release.items()},
                "Support tier": o.distribution_tier,
                "Family": o.distribution_family,
                "Kernel": f"{o.kernel_release or '?'} {o.kernel_version or ''}".strip(),
                "Kernel cmdline": o.kernel_cmdline,
                "Architecture": o.arch,
                "Init": o.init_system,
                "systemd": o.systemd_version,
                "Default target": o.default_target,
                "libc": f"{o.libc or 'unknown'} {o.libc_version or ''}".strip(),
                "Python": [f"{k} {v}" for k, v in o.python_versions.items()],
                "Package manager": o.package_manager,
                "Timezone": o.timezone,
                "Locale": o.locale,
                "Time sync": [f"{k}={v}" for k, v in o.time_sync.items()],
                "SELinux": o.selinux,
                "AppArmor": f"{o.apparmor}"
                + (f" ({o.apparmor_profiles} profiles)" if o.apparmor_profiles is not None else ""),
                "Firewall (active)": list(o.firewall) or "none detected",
                "AI kernel modules": [f"{k} {v}" for k, v in o.ai_modules.items()],
                **{f"sysctl {k}": v for k, v in o.sysctls.items()},
                "cgroup": o.cgroup_version,
                **{f"ulimit {k}": v for k, v in o.ulimits.items()},
            },
        )
    elif section == "config":
        cfg = inv.config
        console.kv(
            "local-ai configuration and deployment",
            {
                "Config file": cfg.config_file,
                "Config sha256": cfg.config_sha256 or cfg.unknown.get("config_sha256"),
                "Config modified (UTC)": cfg.config_mtime,
                "Default runtime": cfg.settings.get("runtimes", {}).get("default")
                if isinstance(cfg.settings.get("runtimes"), dict)
                else None,
                "Installed models": cfg.models_installed
                if cfg.models_installed is not None
                else cfg.unknown.get("models_installed"),
                "Catalog age (days)": cfg.catalog_age_days,
                "Journal entries": cfg.journal_entries,
                "Last operation": cfg.last_operation,
                "Managed files": cfg.managed_files,
                "Runtimes on disk": [f"{k} -> {v}" for k, v in cfg.runtimes.items()]
                or "not installed",
                "systemd units": [f"{k}: {v}" for k, v in cfg.units.items()] or "not installed",
            },
        )
        console.verbose("effective settings: use --json to see them in full")
    elif section == "memory":
        m = inv.memory
        psi = {k: f"some={v.some_avg60} full={v.full_avg60}" for k, v in m.pressure.items()}
        console.kv(
            "Memory",
            {
                "Total": _gib(m.total_bytes),
                "Available": _gib(m.available_bytes),
                "Swap total / free": f"{_gib(m.swap_total_bytes)} / {_gib(m.swap_free_bytes)}",
                "HugePages total / free": f"{m.hugepages_total} / {m.hugepages_free}",
                "cgroup": m.cgroup_version,
                "cgroup memory.max": _gib(m.cgroup_memory_max_bytes)
                if m.cgroup_memory_max_bytes
                else "unlimited",
                **{f"PSI {k} (avg60 %)": v for k, v in psi.items()},
                "ECC": m.ecc,
                "DIMMs": [_dimm(d) for d in m.dimms] or m.dimm_source,
                "Memory speed": f"{m.memory_speed_mts} MT/s" if m.memory_speed_mts else None,
            },
        )
    elif section == "accelerators":
        rows = [
            (
                a.kind.value.upper(),
                a.model,
                a.pci_address or "-",
                a.driver or "-",
                _gib(a.memory_bytes) if a.memory_bytes else "-",
                ", ".join(a.compute_api) or "-",
                "yes" if a.usable_for_inference else "no",
            )
            for a in inv.accelerators
        ]
        console.table(
            "Accelerators", ("Kind", "Model", "PCI", "Driver", "Memory", "APIs", "Inference"), rows
        )
        for a in inv.accelerators:
            extra = [f"vendor {a.vendor}"]
            if a.compute_capability:
                extra.append(f"compute capability {a.compute_capability}")
            if a.cuda_version:
                extra.append(f"CUDA <= {a.cuda_version}")
            if a.gfx_target:
                extra.append(a.gfx_target)
            if a.pcie:
                extra.append(
                    f"PCIe x{a.pcie.current_width or '?'}/x{a.pcie.max_width or '?'} "
                    f"{a.pcie.current_speed or '?'}/{a.pcie.max_speed or '?'}"
                )
            console.info(f"{a.kind.value.upper()} {a.model}: {'; '.join(extra + list(a.notes))}")
    elif section == "storage":
        s = inv.storage
        console.kv(
            "Model store",
            {
                "Path": s.model_store,
                "Mount": f"{s.model_store_mount.mountpoint} ({s.model_store_mount.fstype}, "
                f"{s.model_store_mount.device})"
                if s.model_store_mount
                else None,
                "Free / total": f"{_gib(s.model_store_free_bytes)} / "
                f"{_gib(s.model_store_total_bytes)}",
                "Device": s.model_store_device,
                "Backing disks": list(s.model_store_disks),
            },
        )
        console.table(
            "Block devices",
            ("Name", "Size", "Type", "Model", "Scheduler", "nr_requests", "Health"),
            [
                (
                    b.name,
                    _gib(b.size_bytes),
                    "NVMe" if b.nvme else ("HDD" if b.rotational else "SSD"),
                    b.model or "-",
                    b.scheduler or "-",
                    b.nr_requests or "-",
                    b.health or "-",
                )
                for b in s.block_devices
            ],
        )
    elif section == "network":
        n = inv.network
        console.table(
            "Network interfaces",
            ("Name", "State", "Speed", "MTU", "Driver", "Addresses"),
            [
                (
                    i.name,
                    i.operstate or "-",
                    f"{i.speed_mbps} Mb/s" if i.speed_mbps else "-",
                    i.mtu or "-",
                    i.driver or ("virtual" if i.virtual else "-"),
                    ", ".join(i.addresses) or "-",
                )
                for i in n.interfaces
            ],
        )
        console.kv(
            "Routes", {"IPv4 default": n.default_route_ipv4, "IPv6 default": n.default_route_ipv6}
        )
    elif section == "software":
        s2 = inv.software
        console.kv(
            "Software",
            {
                "Python": s2.python_version,
                "Kernel": s2.kernel,
                "libc": f"{s2.libc or 'unknown'} {s2.libc_version or ''}".strip(),
                "systemd": s2.systemd,
                "Container engines": sorted(s2.container_engines),
                "SELinux": s2.selinux,
                "AppArmor": s2.apparmor,
                "Secure Boot": s2.secure_boot,
                "Kernel modules": [f"{k} {v}" for k, v in s2.kernel_modules.items()],
            },
        )
    unknown = getattr(getattr(inv, section, None), "unknown", {})
    for key, reason in unknown.items():
        console.verbose(f"{section}.{key}: unknown ({reason})")


# -- readiness -------------------------------------------------------------------------------
def render_report(console: Console, report: ReadinessReport) -> None:
    if console.json_mode:
        return
    console.heading("Readiness checks")
    for check in report.checks:
        line = f"{check.title}: {check.detail}"
        if check.status is Status.PASS:
            console.ok(line)
        elif check.status is Status.INFO:
            console.info(line + (f" ({check.remediation})" if check.remediation else ""))
        elif check.status is Status.WARN:
            console.warn(line + (f" -> {check.remediation}" if check.remediation else ""))
        else:
            console.fail(line, hint=check.remediation)
    console.heading("Recommendations (estimates, not guarantees)")
    console.table("Recommendation", ("Item", "Value"), summarize(report.recommendation))
    console.info(report.recommendation.disclaimer)
    verdict = report.verdict
    message = f"verdict: {verdict.value.upper()} (exit code {int(report.exit_code)})"
    if verdict is Verdict.READY:
        console.ok(message)
    elif verdict is Verdict.READY_WITH_WARNINGS:
        console.warn(message)
    else:
        console.fail(
            message, hint="fix the [FAIL] items above, then re-run 'local-ai system check'"
        )


def run_system_check(
    ctx: AppContext, *, port_checker: PortChecker | None = None
) -> ReadinessReport:
    """Collect the inventory, evaluate readiness, render it and emit the JSON result."""
    console = ctx.console
    console.step("inspecting hardware and prerequisites (read-only)")
    distro = detect_distro(ctx)
    inventory = collect_inventory(ctx)
    report = evaluate_readiness(inventory, ctx.settings, distro, port_checker=port_checker)
    render_report(console, report)
    console.result(report.to_dict())
    return report
