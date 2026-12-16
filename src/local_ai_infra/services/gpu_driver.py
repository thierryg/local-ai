"""GPU driver step of ``local-ai install``: detect, decide, plan and (only when asked) install.

Decision (docs/installation/installation.md, stage 3 "GPU driver"; research:
docs/research/gpu-stacks.md §7):

* ``--gpu-driver none`` skips the step; ``auto`` (the default with ``--yes``) installs the
  NVIDIA driver **only** when a GPU is supported for inference (compute capability >= 5.0)
  and no working driver is bound; ``<package>`` installs that package (Debian/Ubuntu).
* NVIDIA driver packages of another branch already installed are **never** removed unless
  ``--gpu-driver-replace`` is given (critical confirmation, like ``--expose-lan``).
* Ubuntu: the ``-server`` (ERD, compute) variant chosen from ``ubuntu-drivers list --gpgpu``,
  with Canonical's pre-built **signed** kernel modules when they exist for the running kernel
  (Secure Boot works), otherwise DKMS (Secure Boot needs MOK enrollment). Debian:
  ``nvidia-driver`` + ``firmware-misc-nonfree`` from ``contrib non-free non-free-firmware``
  (DKMS). Fedora/RHEL/SUSE/Arch: advisory only. AMD and Intel use in-kernel drivers
  (``amdgpu``, ``i915``/``xe``): nothing to install, advice when no driver is bound.
* The install runs inside the installer's transaction as ONE journaled apt command whose undo
  purges exactly the packages the step installed (from ``apt-get -s``) and reinstalls the
  packages it removed: pre-existing packages are never purged.
* A new kernel module needs a reboot: verify never fails on it; the runtimes stay on their CPU
  backend, and ``local-ai install`` after the reboot switches them to the GPU backend.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, UsageError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.distributions.detect import Distribution, Family
from local_ai_infra.distributions.packages import APT_LOCK_WAIT
from local_ai_infra.hardware.gpu_support import (
    CUDA13_MIN_CC,
    GpuAssessment,
    assess_inventory,
    gpu_entries,
    parse_cc,
)
from local_ai_infra.runtimes.base import PlannedStep

AUTO = "auto"
NONE = "none"
PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]{1,99}$")
MARKER = "gpu-driver.json"
"""``/var/lib/local-ai/gpu-driver.json``: what the step installed and in which boot."""
BOOT_ID = "/proc/sys/kernel/random/boot_id"
AUTO_MIN_BRANCH = 525
"""Oldest branch ``auto`` installs: CUDA 12.x minimum (gpu-stacks.md §6)."""
CUDA13_MIN_BRANCH = 580
UBUNTU_DRIVER_RE = re.compile(r"^nvidia-driver-(\d{3})(-server)?(-open)?$")
DRIVER_PACKAGE_RE = re.compile(
    r"^(?:nvidia-(?:driver|dkms|headless(?:-no-dkms)?|kernel-common|kernel-source|utils|"
    r"compute-utils|firmware)|libnvidia-(?:compute|gl|extra|decode|encode|fbc1|cfg1|common)|"
    r"linux-(?:modules|objects|signatures)-nvidia|xserver-xorg-video-nvidia)-(\d{3})(?:\b|-)"
)
DEBIAN_DRIVER_PACKAGES = ("nvidia-driver", "nvidia-kernel-dkms", "nvidia-tesla-driver")
MOK_COMMAND = {
    "ubuntu": "sudo mokutil --import /var/lib/shim-signed/mok/MOK.der",
    "debian": "sudo mokutil --import /var/lib/dkms/mok.pub",
}


def validate_choice(value: str | None) -> str | None:
    """``auto`` | ``none`` | a package name (``--gpu-driver``); raises UsageError."""
    if value is None or value in (AUTO, NONE):
        return value
    if not PACKAGE_RE.match(value):
        raise UsageError(
            f"--gpu-driver must be auto, none or a package name (got {value!r})",
            hint="e.g. --gpu-driver nvidia-driver-580-server-open",
        )
    return value


@dataclass(frozen=True)
class HostFacts:
    kernel: str | None = None
    headers: bool = False
    secure_boot: str | None = None
    installed: tuple[str, ...] = ()
    """Installed NVIDIA driver packages (Debian family)."""


@dataclass
class DriverPlan:
    choice: str
    family: str
    gpus: list[GpuAssessment] = field(default_factory=list)
    facts: HostFacts = field(default_factory=HostFacts)
    action: str = "none"
    """none | skip | advisory | blocked | install | unchanged"""
    packages: tuple[str, ...] = ()
    install_set: tuple[str, ...] = ()
    remove_set: tuple[str, ...] = ()
    upgrades: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()
    branch: int | None = None
    module_source: str | None = None
    """signed (pre-built, Canonical key) | dkms | None"""
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    advisory: str | None = None

    @property
    def installs(self) -> bool:
        return self.action == "install"

    @property
    def replaces(self) -> bool:
        return self.installs and bool(self.remove_set)

    def steps(self) -> list[PlannedStep]:
        rows: list[PlannedStep] = []
        for gpu in self.gpus:
            rows.append(PlannedStep("gpu", gpu.label, gpu.status, gpu.reason))
        if self.conflicts:
            verb = "remove" if self.remove_set else "keep (conflict)"
            rows += [
                PlannedStep("gpu-driver", p, verb, "installed NVIDIA driver of another branch")
                for p in self.conflicts
            ]
        if self.installs:
            source = {"signed": "pre-built signed kernel modules", "dkms": "DKMS build"}.get(
                self.module_source or "", "kernel modules from the package"
            )
            for name in self.install_set:
                rows.append(PlannedStep("gpu-driver", name, "install", f"{source}; undo purges it"))
            extra = [p for p in self.remove_set if p not in self.conflicts]
            rows += [PlannedStep("gpu-driver", p, "remove", "replaced (apt)") for p in extra]
            rows += [PlannedStep("gpu-driver", p, "upgrade", "not undone") for p in self.upgrades]
            rows.append(
                PlannedStep(
                    "gpu-driver",
                    "reboot",
                    "required",
                    "runtimes stay on CPU until reboot, then run 'local-ai install' again",
                )
            )
        elif self.action in ("skip", "advisory", "blocked", "unchanged") and self.gpus:
            detail = self.advisory or (self.notes[-1] if self.notes else "")
            rows.append(PlannedStep("gpu-driver", self.choice, self.action, detail))
        return rows

    def to_dict(self) -> dict[str, Any]:
        return {
            "choice": self.choice,
            "action": self.action,
            "branch": self.branch,
            "module_source": self.module_source,
            "packages": list(self.packages),
            "install": list(self.install_set),
            "remove": list(self.remove_set),
            "conflicts": list(self.conflicts),
            "gpus": [g.to_dict() for g in self.gpus],
            "warnings": list(self.warnings),
        }


# -- host facts ------------------------------------------------------------------------------
def _get(data: Mapping[str, Any] | None, *path: str) -> Any:
    value: Any = data or {}
    for key in path:
        value = value.get(key) if isinstance(value, Mapping) else None
    return value


def installed_driver_packages(ctx: AppContext) -> tuple[str, ...]:
    """Installed NVIDIA driver packages (dpkg); empty on other package managers."""
    res = ctx.cmd.run(
        [
            "dpkg-query",
            "-W",
            "-f=${db:Status-Abbrev}\t${Package}\n",
            "nvidia-*",
            "libnvidia-*",
            "linux-modules-nvidia-*",
            "linux-objects-nvidia-*",
            "linux-signatures-nvidia-*",
            "xserver-xorg-video-nvidia-*",
        ],
        mutating=False,
        check=False,
    )
    names: list[str] = []
    for line in res.stdout.splitlines():
        status, sep, name = line.partition("\t")
        name = name.strip()
        if not sep or not status.startswith("ii"):
            continue
        if DRIVER_PACKAGE_RE.match(name) or name in DEBIAN_DRIVER_PACKAGES:
            names.append(name)
    return tuple(sorted(set(names)))


def package_branch(name: str) -> int | None:
    match = DRIVER_PACKAGE_RE.match(name)
    return int(match.group(1)) if match else None


def host_facts(
    ctx: AppContext, distro: Distribution, inventory: Mapping[str, Any] | None
) -> HostFacts:
    kernel = _get(inventory, "software", "kernel") or _get(inventory, "os", "kernel_release")
    if not kernel:
        res = ctx.cmd.run(["uname", "-r"], mutating=False, check=False)
        kernel = res.stdout.strip() or None if res.ok else None
    secure_boot = _get(inventory, "software", "secure_boot") or _get(
        inventory, "platform", "secure_boot"
    )
    if not secure_boot and ctx.cmd.which("mokutil"):
        res = ctx.cmd.run(["mokutil", "--sb-state"], mutating=False, check=False)
        text = (res.stdout + res.stderr).lower()
        secure_boot = (
            "enabled"
            if "secureboot enabled" in text
            else "disabled"
            if "secureboot disabled" in text
            else None
        )
    headers = False
    installed: tuple[str, ...] = ()
    if distro.family is Family.DEBIAN:
        if kernel:
            headers = ctx.paths.host(f"/lib/modules/{kernel}/build").exists() or _dpkg_installed(
                ctx, f"linux-headers-{kernel}"
            )
        installed = installed_driver_packages(ctx)
    elif kernel:
        headers = ctx.paths.host(f"/lib/modules/{kernel}/build").exists()
    return HostFacts(str(kernel) if kernel else None, headers, secure_boot, installed)


def _dpkg_installed(ctx: AppContext, package: str) -> bool:
    res = ctx.cmd.run(["dpkg-query", "-W", "-f=${Status}", package], mutating=False, check=False)
    return res.ok and "install ok installed" in res.stdout


def _apt_candidate(ctx: AppContext, package: str) -> str | None:
    """Candidate version from ``apt-cache policy`` (None: not available)."""
    res = ctx.cmd.run(["apt-cache", "policy", package], mutating=False, check=False)
    match = re.search(r"Candidate:\s*(\S+)", res.stdout)
    if not res.ok or match is None or match.group(1) == "(none)":
        return None
    return match.group(1)


def boot_id(ctx: AppContext) -> str | None:
    try:
        return ctx.paths.host(BOOT_ID).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def read_marker(ctx: AppContext) -> dict[str, Any]:
    try:
        data = json.loads((ctx.paths.state / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def reboot_pending(ctx: AppContext, marker: Mapping[str, Any] | None = None) -> bool:
    """True when the step installed a driver during the current boot (module not loaded yet)."""
    marker = read_marker(ctx) if marker is None else marker
    current = boot_id(ctx)
    return (
        bool(marker.get("installed")) and current is not None and marker.get("boot_id") == current
    )


def smallest_model_bytes(ctx: AppContext) -> int | None:
    """Lowest memory estimate of a catalog model (models.estimator); None when unavailable."""
    try:
        from local_ai_infra.models.catalog import load_catalog  # noqa: PLC0415
        from local_ai_infra.models.estimator import estimate_memory  # noqa: PLC0415

        lows = [
            est.low
            for entry in load_catalog(ctx.paths)
            if (est := estimate_memory(entry)).weights_source != "unknown"
        ]
    except Exception:  # noqa: BLE001 - optional input of an advisory check
        return None
    return min(lows) if lows else None


# -- planning --------------------------------------------------------------------------------
def plan_gpu_driver(
    ctx: AppContext,
    distro: Distribution,
    inventory: Mapping[str, Any] | None,
    choice: str = AUTO,
    *,
    replace: bool = False,
    min_model_bytes: int | None = None,
    facts: HostFacts | None = None,
) -> DriverPlan:
    """Read-only: what the GPU driver step would do (see the module docstring)."""
    choice = validate_choice(choice) or AUTO
    pending = reboot_pending(ctx)
    gpus = assess_inventory(inventory, min_model_bytes=min_model_bytes, reboot_pending=pending)
    plan = DriverPlan(choice=choice, family=distro.family.value, gpus=gpus)
    explicit = choice not in (AUTO, NONE)
    if not gpus and not explicit:
        plan.notes.append("no GPU on the PCI bus: nothing to install")
        return plan
    plan.facts = facts or host_facts(ctx, distro, inventory)
    for gpu in gpus:
        if gpu.status == "unsupported":
            plan.warnings.append(
                f"{gpu.label}: not supported by current CUDA runtimes; inference stays on CPU"
            )
            if gpu.legacy_branch in (390, 470):
                plan.notes.append(
                    f"{gpu.name}: the {gpu.legacy_branch} legacy driver gives monitoring and "
                    f"Vulkan only: local-ai install --gpu-driver "
                    f"nvidia-driver-{gpu.legacy_branch}-server (explicit request)"
                )
        elif gpu.vendor in ("amd", "intel") and gpu.status == "no-driver":
            plan.warnings.append(f"{gpu.label}: {gpu.reason}; {gpu.remediation}")
        elif gpu.status == "low-vram":
            plan.warnings.append(f"{gpu.label}: {gpu.reason}")
        elif gpu.status == "reboot-required":
            plan.notes.append(f"{gpu.label}: driver installed, reboot required")
    nvidia = [g for g in gpus if g.vendor == "nvidia"]
    if plan.facts.installed and nvidia and not any(g.driver == "nvidia" for g in nvidia):
        plan.warnings.append(
            "NVIDIA driver packages installed but no NVIDIA driver bound: "
            f"{', '.join(plan.facts.installed)} (wrong branch for this GPU, failed DKMS build "
            "- see 'dkms status' - or a reboot is pending)"
        )
    if choice == NONE:
        plan.action = "skip"
        plan.notes.append("GPU driver step skipped (--gpu-driver none)")
        return plan
    if explicit:
        if not nvidia:
            raise UsageError(
                f"--gpu-driver {choice}: no NVIDIA GPU on the PCI bus",
                hint="AMD and Intel GPUs use in-kernel drivers (amdgpu, i915/xe)",
            )
        targets = nvidia
    else:
        targets = [g for g in nvidia if g.needs_driver and g.supported is not False]
        if not targets:
            plan.action = "none"
            plan.notes.append("no NVIDIA GPU needs a driver (auto)")
            return plan
    _resolve(ctx, distro, plan, targets, explicit=explicit)
    if plan.action == "install":
        _simulate(ctx, plan, replace=replace, explicit=explicit)
    if plan.action == "install":
        _secure_boot(distro, plan)
        if any(g.status == "unsupported" for g in targets):
            plan.warnings.append(
                f"{choice}: installed on request for monitoring/Vulkan only; inference stays "
                "on CPU (GPU not supported by current CUDA runtimes)"
            )
    if replace and not plan.remove_set:
        plan.notes.append("--gpu-driver-replace: nothing to remove")
    return plan


def _is_ubuntu(distro: Distribution) -> bool:
    return distro.id == "ubuntu" or "ubuntu" in distro.id_like


def _advisory(plan: DriverPlan, distro: Distribution, explicit: bool) -> None:
    family = distro.family
    text = {
        Family.REDHAT: "Fedora: RPM Fusion (akmod-nvidia); RHEL/Rocky/Alma/Oracle: NVIDIA CUDA "
        "repository, 'dnf install nvidia-open' (precompiled streams are signed for Secure Boot)",
        Family.SUSE: "NVIDIA repository: 'zypper install nvidia-open' (or the compute-only "
        "nvidia-compute-G07 + nvidia-open-driver-G07)",
        Family.ARCH: "'pacman -S nvidia-open' (Turing or newer)",
    }.get(family, "install the NVIDIA driver with the distribution's own tools")
    if explicit:
        raise UsageError(
            f"--gpu-driver <package> is implemented for Debian and Ubuntu only "
            f"({distro.pretty_name})",
            hint=text,
        )
    plan.action = "advisory"
    plan.advisory = f"not installed automatically on {distro.pretty_name}: {text}"
    plan.warnings.append(plan.advisory)


def _resolve(
    ctx: AppContext,
    distro: Distribution,
    plan: DriverPlan,
    targets: Sequence[GpuAssessment],
    *,
    explicit: bool,
) -> None:
    if distro.family is not Family.DEBIAN:
        _advisory(plan, distro, explicit)
        return
    if _is_ubuntu(distro):
        _resolve_ubuntu(ctx, plan, targets, explicit=explicit)
    elif distro.id == "debian":
        _resolve_debian(ctx, plan, explicit=explicit)
    else:
        _advisory(plan, distro, explicit)


def _turing_or_newer(targets: Sequence[GpuAssessment]) -> bool:
    ccs = [parse_cc(g.compute_capability) for g in targets]
    return bool(ccs) and all(cc is not None and cc >= CUDA13_MIN_CC for cc in ccs)


def ubuntu_candidates(text: str) -> list[tuple[int, bool, bool, str]]:
    """``ubuntu-drivers list --gpgpu`` -> [(branch, server, open, package)]."""
    out: list[tuple[int, bool, bool, str]] = []
    for line in text.splitlines():
        name = line.split(",", 1)[0].strip()
        match = UBUNTU_DRIVER_RE.match(name)
        if match:
            out.append((int(match.group(1)), bool(match.group(2)), bool(match.group(3)), name))
    return out


def _resolve_ubuntu(
    ctx: AppContext, plan: DriverPlan, targets: Sequence[GpuAssessment], *, explicit: bool
) -> None:
    if explicit:
        package = plan.choice
    else:
        if not ctx.cmd.which("ubuntu-drivers"):
            plan.action = "advisory"
            plan.advisory = (
                "ubuntu-drivers not found: 'apt install ubuntu-drivers-common', "
                "then re-run local-ai install"
            )
            plan.warnings.append(plan.advisory)
            return
        res = ctx.cmd.run(["ubuntu-drivers", "list", "--gpgpu"], mutating=False, check=False)
        candidates = ubuntu_candidates(res.stdout) if res.ok else []
        # Open kernel modules need Turing or newer (gpu-stacks.md §1.2).
        want_open = _turing_or_newer(targets)
        usable = [c for c in candidates if c[2] == want_open] or [c for c in candidates if not c[2]]
        servers = [c for c in usable if c[1]] or usable
        if not servers:
            plan.action = "advisory"
            plan.advisory = "ubuntu-drivers lists no NVIDIA driver for this GPU (--gpgpu)"
            plan.warnings.append(plan.advisory)
            return
        branch, _server, _open, package = max(servers)
        if branch < AUTO_MIN_BRANCH:
            plan.action = "advisory"
            plan.advisory = (
                f"recommended driver {package} is older than branch "
                f"{AUTO_MIN_BRANCH} (CUDA 12): not installed automatically"
            )
            plan.warnings.append(plan.advisory)
            return
    match = UBUNTU_DRIVER_RE.match(package)
    packages: list[str] = [package]
    if match:
        branch, server, opened = int(match.group(1)), match.group(2) or "", match.group(3) or ""
        plan.branch = branch
        flavor = f"{branch}{server}{opened}"
        kmod = f"linux-modules-nvidia-{flavor}-{plan.facts.kernel}" if plan.facts.kernel else None
        if kmod and _apt_candidate(ctx, kmod):
            packages.insert(0, kmod)
            plan.module_source = "signed"
        else:
            packages.insert(0, f"nvidia-dkms-{flavor}")
            plan.module_source = "dkms"
            if plan.facts.kernel and not plan.facts.headers:
                packages.insert(0, f"linux-headers-{plan.facts.kernel}")
        if server:
            packages.append(f"nvidia-utils-{branch}{server}")
        if branch < CUDA13_MIN_BRANCH:
            plan.notes.append(
                f"branch {branch}: CUDA 12.x at most (the llama.cpp CUDA 13.5 "
                "build needs >= 580; Ollama CUDA and Vulkan work)"
            )
    plan.packages = tuple(packages)
    plan.action = "install"


def _resolve_debian(ctx: AppContext, plan: DriverPlan, *, explicit: bool) -> None:
    package = plan.choice if explicit else "nvidia-driver"
    candidate = _apt_candidate(ctx, package)
    if candidate is None:
        text = (
            f"{package} is not available: enable the 'contrib non-free non-free-firmware' "
            "components in /etc/apt/sources.list.d/debian.sources, run 'apt update', "
            "then re-run local-ai install"
        )
        if explicit:
            raise UsageError(text)
        plan.action = "advisory"
        plan.advisory = text
        plan.warnings.append(text)
        return
    major = re.match(r"(?:\d+:)?(\d{3})\.", candidate)
    plan.branch = int(major.group(1)) if major else None
    if not explicit and plan.branch is not None and plan.branch < AUTO_MIN_BRANCH:
        plan.action = "advisory"
        plan.advisory = f"Debian's {package} {candidate} is older than branch {AUTO_MIN_BRANCH}"
        plan.warnings.append(plan.advisory)
        return
    packages = [package]
    if package == "nvidia-driver":
        packages.append("firmware-misc-nonfree")
    if plan.facts.kernel and not plan.facts.headers:
        packages.insert(0, f"linux-headers-{plan.facts.kernel}")
    plan.packages = tuple(packages)
    plan.module_source = "dkms"
    plan.action = "install"


def parse_simulation(text: str) -> tuple[list[str], list[str], list[str]]:
    """``apt-get -s`` output -> (new packages, removed packages, upgraded packages)."""
    new: list[str] = []
    removed: list[str] = []
    upgraded: list[str] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[1].split(":", 1)[0]
        if parts[0] == "Inst":
            (upgraded if len(parts) > 2 and parts[2].startswith("[") else new).append(name)
        elif parts[0] == "Remv":
            removed.append(name)
    return new, removed, upgraded


def apt_env() -> list[str]:
    return ["env", "DEBIAN_FRONTEND=noninteractive", "apt-get", *APT_LOCK_WAIT]


def _simulate(ctx: AppContext, plan: DriverPlan, *, replace: bool, explicit: bool) -> None:
    target = plan.branch
    plan.conflicts = tuple(
        p
        for p in plan.facts.installed
        if (branch := package_branch(p)) is not None and target is not None and branch != target
    )
    removals = [f"{p}-" for p in plan.conflicts] if replace else []
    argv = ["apt-get", "install", "-s", "-y", "--no-install-recommends", *plan.packages, *removals]
    res = ctx.cmd.run(argv, mutating=False, check=False, timeout=600)
    if not res.ok:
        detail = (res.stderr or res.stdout).strip().splitlines()
        reason = detail[-1] if detail else f"exit {res.returncode}"
        if explicit:
            raise UsageError(
                f"apt cannot install {' '.join(plan.packages)}: {reason}",
                hint="check the package name and 'apt update'",
            )
        plan.action = "advisory"
        plan.advisory = f"apt cannot install {' '.join(plan.packages)}: {reason}"
        plan.warnings.append(plan.advisory)
        return
    new, removed, upgraded = parse_simulation(res.stdout)
    if not new and not removed and not res.stdout.strip():
        # No simulation output (dry runner): fall back to the packages not installed yet.
        new = [p for p in plan.packages if not _dpkg_installed(ctx, p)]
    unexpected = sorted(set(removed) - set(plan.conflicts))
    conflicts = sorted(set(plan.conflicts) | set(removed))
    plan.conflicts = tuple(conflicts)
    if conflicts and not replace:
        text = (
            f"NVIDIA driver packages of another branch are installed: {', '.join(conflicts)}; "
            "they are never removed automatically: pass --gpu-driver-replace to replace "
            "them (critical confirmation)"
        )
        if explicit:
            raise ConflictError(text, hint="review them with 'dpkg -l \"*nvidia*\"'")
        plan.action = "blocked"
        plan.advisory = text
        plan.warnings.append(text)
        return
    if unexpected:
        plan.notes.append(f"apt also removes: {', '.join(unexpected)} (reinstalled on undo)")
    plan.install_set = tuple(new)
    plan.remove_set = tuple(sorted(set(removed) | set(plan.conflicts if replace else ())))
    plan.upgrades = tuple(upgraded)
    if not plan.install_set and not plan.remove_set:
        plan.action = "unchanged"
        plan.notes.append(f"{' '.join(plan.packages)}: already installed")


def _secure_boot(distro: Distribution, plan: DriverPlan) -> None:
    if plan.facts.secure_boot != "enabled":
        return
    if plan.module_source == "signed":
        plan.notes.append(
            "Secure Boot enabled: pre-built modules are signed by Canonical (no "
            "MOK enrollment needed)"
        )
        return
    command = MOK_COMMAND["ubuntu" if _is_ubuntu(distro) else "debian"]
    plan.warnings.append(
        "Secure Boot is enabled: the DKMS-built NVIDIA module loads only after its signing "
        f"key is enrolled: run '{command}', set a one-time password, reboot and choose "
        "'Enroll MOK' in the blue MOK manager screen"
    )


# -- apply -----------------------------------------------------------------------------------
def apply_gpu_driver(ctx: AppContext, tx: Transaction, plan: DriverPlan) -> bool:
    """Install (journaled, undoable) the planned packages. True when a reboot is required."""
    if not plan.installs:
        return False
    ctx.console.step(f"GPU driver: {', '.join(plan.packages)}")
    tx.run(
        [*apt_env(), "update"],
        description="apt-get update (GPU driver)",
        hint="check the package repositories and network",
        timeout=1800,
    )
    removals = [f"{p}-" for p in plan.remove_set]
    # Undo: purge exactly what this step installed, reinstall what it removed.
    undo = [
        *apt_env(),
        "install",
        "-y",
        "--no-install-recommends",
        *[f"{p}_" for p in plan.install_set],
        *plan.remove_set,
    ]
    tx.run(
        [*apt_env(), "install", "-y", "--no-install-recommends", *plan.packages, *removals],
        undo=undo,
        description=f"install GPU driver {' '.join(plan.packages)}"
        + (f" (removes {' '.join(plan.remove_set)})" if plan.remove_set else ""),
        hint="see /var/log/apt/term.log; DKMS build logs: /var/lib/dkms/*/build/make.log",
        timeout=3600,
    )
    marker = {
        "installed": list(plan.install_set),
        "removed": list(plan.remove_set),
        "packages": list(plan.packages),
        "branch": plan.branch,
        "module_source": plan.module_source,
        "boot_id": boot_id(ctx),
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "op_id": tx.op_id,
    }
    tx.write_file(
        ctx.paths.state / MARKER, (json.dumps(marker, indent=2) + "\n").encode(), mode=0o644
    )
    return True


def held_by_updates(packages: Sequence[str], family: Family) -> list[str]:
    """Packages of ``packages`` covered by the updates wrapper's GPU hold patterns."""
    from local_ai_infra.updates.backends import GPU_HOLDS, matches_any  # noqa: PLC0415

    patterns = list(GPU_HOLDS.get(family, ()))
    return [p for p in packages if matches_any(p, patterns)]


__all__ = [
    "AUTO",
    "NONE",
    "DriverPlan",
    "HostFacts",
    "apply_gpu_driver",
    "gpu_entries",
    "held_by_updates",
    "host_facts",
    "parse_simulation",
    "plan_gpu_driver",
    "read_marker",
    "reboot_pending",
    "smallest_model_bytes",
    "ubuntu_candidates",
    "validate_choice",
]
