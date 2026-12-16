"""Native update mechanism of each distribution family (Strategy pattern).

Every fact below was checked on 2026-12-15; sources are in docs/administration/updates.md.

=====================  ========================================================================
Family                 Mechanism (what ``local-ai-update.service`` runs)
=====================  ========================================================================
Debian 12/13, Ubuntu   ``unattended-upgrade -v`` (unattended-upgrades 2.12 on Debian 13, 2.9.1 on
                       Ubuntu 24.04), policy in ``/etc/apt/apt.conf.d/52local-ai-unattended-
                       upgrades`` (``#clear`` + ``Origins-Pattern``, ``Package-Blacklist`` =
                       Python regexes matched with ``re.match``). ``APT::Periodic::Unattended-
                       Upgrade "0"`` stops ``apt-daily-upgrade.timer`` from installing too
                       (``unattended-upgrade`` itself never reads ``APT::Periodic``).
EL 8/9/10 (dnf4)       ``dnf-automatic <conf> --installupdates`` with a private configuration
                       ``/etc/local-ai/updates/dnf-automatic.conf`` (positional ``conf_path``;
                       ``[base]`` overrides dnf.conf, used for ``excludepkgs``). RHEL 10 ships
                       dnf 4.20 (AlmaLinux 10 repository), not dnf5.
Fedora 41+ (dnf5)      ``dnf5 automatic --installupdates`` with the drop-in
                       ``/etc/dnf/automatic.conf.d/50-local-ai.conf`` (no config path option).
openSUSE Leap 16, SLES ``zypper --non-interactive patch --skip-not-applicable-patches
                       [--category security]``; holds are zypper package locks tagged with the
                       comment ``local-ai-updates``. Exit 103 = the update stack was updated:
                       run again. ``os-update`` (Leap 16) has no security-only mode.
Arch, Manjaro          notify only: ``checkupdates`` (pacman-contrib); no unattended upgrade
                       (Arch: partial upgrades unsupported, read the news before upgrading).
Alpine, NixOS, Gentoo, detect only: documented native alternatives, nothing installed.
Tumbleweed
=====================  ========================================================================
"""

from __future__ import annotations

import os
import re
from abc import ABC
from dataclasses import dataclass, field
from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING

from local_ai_infra.core.errors import UnsupportedError
from local_ai_infra.distributions.detect import Distribution, Family, Tier, detect_distribution
from local_ai_infra.distributions.packages import APT_LOCK_WAIT

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.updates import UpdatesSettings

MANAGED_HEADER = "Managed by local-ai-infra (local-ai updates)"
LOCK_COMMENT = "local-ai-updates"
APT_DROPIN = "/etc/apt/apt.conf.d/52local-ai-unattended-upgrades"
NEEDRESTART_DROPIN = "/etc/needrestart/conf.d/50-local-ai.conf"
DNF4_CONF = "/etc/local-ai/updates/dnf-automatic.conf"
DNF5_DROPIN = "/etc/dnf/automatic.conf.d/50-local-ai.conf"
RUNTIME_UNITS = ("local-ai-llama.service", "local-ai-vllm.service", "ollama.service")
"""Never restarted by the updater (a restart reloads the model: minutes of downtime)."""


class Mechanism(StrEnum):
    UNATTENDED_UPGRADES = "unattended-upgrades"
    DNF_AUTOMATIC = "dnf-automatic"
    DNF5_AUTOMATIC = "dnf5-automatic"
    ZYPPER_PATCH = "zypper-patch"
    NOTIFY_ONLY = "notify-only"
    DETECT_ONLY = "detect-only"

    @property
    def installs(self) -> bool:
        return self in (
            Mechanism.UNATTENDED_UPGRADES,
            Mechanism.DNF_AUTOMATIC,
            Mechanism.DNF5_AUTOMATIC,
            Mechanism.ZYPPER_PATCH,
        )


# -- holds ------------------------------------------------------------------------------------
_GPU_COMMON = (
    "nvidia-*",
    "libnvidia-*",
    "cuda-*",
    "libcudnn*",
    "libnccl*",
    "libcublas*",
    "nvidia-container-toolkit*",
    "libnvidia-container*",
    "rocm*",
    "hip-*",
    "hipblas*",
    "hsa-*",
    "rocblas*",
    "miopen*",
    "rccl*",
    "amdgpu-*",
)
GPU_HOLDS: dict[Family, tuple[str, ...]] = {
    Family.DEBIAN: (
        *_GPU_COMMON,
        "libcuda*",
        "linux-modules-nvidia-*",
        "linux-objects-nvidia-*",
        "linux-signatures-nvidia-*",
        "xserver-xorg-video-nvidia*",
        "firmware-nvidia-*",
    ),
    Family.REDHAT: (*_GPU_COMMON, "kmod-nvidia*", "xorg-x11-drv-nvidia*", "dkms-nvidia*"),
    Family.SUSE: (*_GPU_COMMON, "kernel-firmware-nvidia*"),
    Family.ARCH: (*_GPU_COMMON,),
}
KERNEL_HOLDS: dict[Family, tuple[str, ...]] = {
    Family.DEBIAN: (
        "linux-image-*",
        "linux-headers-*",
        "linux-modules-*",
        "linux-kbuild-*",
        "linux-generic*",
        "linux-virtual*",
    ),
    Family.REDHAT: ("kernel", "kernel-*"),
    Family.SUSE: ("kernel-default*", "kernel-devel*", "kernel-source*", "kernel-syms*"),
    Family.ARCH: ("linux", "linux-lts", "linux-headers", "linux-lts-headers"),
}


def hold_patterns(family: Family, settings: UpdatesSettings) -> list[str]:
    """Package globs excluded from automatic updates, in a stable order."""
    out: list[str] = []
    groups: list[tuple[str, ...]] = []
    if settings.hold_gpu_stack:
        groups.append(GPU_HOLDS.get(family, ()))
    if settings.hold_kernel:
        groups.append(KERNEL_HOLDS.get(family, ()))
    groups.append(settings.hold)
    for group in groups:
        for pattern in group:
            if pattern not in out:
                out.append(pattern)
    return out


def glob_to_regex(pattern: str) -> str:
    """Anchored Python regex for unattended-upgrades (``re.match`` on the package name)."""
    body = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return f"^{body}$"


def matches_any(name: str, patterns: list[str]) -> bool:
    base = name.split(":", 1)[0]
    if "." in base and not any("." in p for p in patterns):
        # rpm "name.arch": the arch suffix is not part of the hold pattern.
        stem, _, arch = base.rpartition(".")
        if arch in ("x86_64", "aarch64", "noarch", "i686", "ppc64le", "s390x"):
            base = stem
    return any(fnmatchcase(base, p) for p in patterns)


# -- data -------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ConfigFile:
    path: str
    """Absolute host path (mapped under the context root when written)."""
    content: str
    mode: int = 0o644


@dataclass
class Pending:
    total: int | None = None
    security: int | None = None
    packages: list[str] = field(default_factory=list)
    security_packages: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "total": self.total,
            "security": self.security,
            "packages": self.packages[:500],
            "security_packages": self.security_packages[:500],
            "error": self.error,
        }


@dataclass(frozen=True)
class NativeStep:
    argv: tuple[str, ...]
    description: str
    mutating: bool = True
    ok_codes: tuple[int, ...] = (0,)
    rerun_codes: tuple[int, ...] = ()
    """Run the same command again once on these codes (zypper 103: update stack updated)."""


def _header(comment: str) -> str:
    return (
        f"{comment} {MANAGED_HEADER}. Do not edit: set updates.* in /etc/local-ai/config.yaml\n"
        f"{comment} or use the console (/admin/updates); see docs/administration/updates.md.\n"
    )


# -- strategies --------------------------------------------------------------------------------
class Backend(ABC):  # noqa: B024 - concrete defaults = detect-only
    """Base strategy: also the detect-only behavior."""

    mechanism: Mechanism = Mechanism.DETECT_ONLY
    tool: str | None = None
    """Program that must exist for the mechanism to work."""
    package: str | None = None
    """Distribution package providing :attr:`tool` (installed by the installer)."""
    native_timers: tuple[str, ...] = ()
    """Native schedulers disabled while local-ai-update.timer is the single scheduler."""
    env: dict[str, str] = {}  # noqa: RUF012 - read-only class default

    def __init__(self, ctx: AppContext, distro: Distribution) -> None:
        self.ctx = ctx
        self.distro = distro

    # -- description ---------------------------------------------------------------------
    @property
    def family(self) -> Family:
        return self.distro.family

    def note(self) -> str:
        return ""

    def holds(self, settings: UpdatesSettings) -> list[str]:
        return hold_patterns(self.family, settings)

    def tool_installed(self) -> bool:
        return self.tool is None or self.ctx.cmd.which(self.tool) is not None

    def install_argv(self) -> list[list[str]]:
        return []

    # -- configuration -------------------------------------------------------------------
    def config_files(self, settings: UpdatesSettings) -> list[ConfigFile]:
        return []

    def managed_paths(self) -> tuple[str, ...]:
        """Every file this backend may write (removed on uninstall)."""
        return ()

    # -- run -----------------------------------------------------------------------------
    def refresh_steps(self) -> list[NativeStep]:
        return []

    def run_steps(self, settings: UpdatesSettings, *, dry_run: bool) -> list[NativeStep]:
        return []

    def pending(self, settings: UpdatesSettings) -> Pending:
        return Pending(error=f"not available with {self.mechanism.value}")

    def advisories(self, settings: UpdatesSettings) -> list[str]:
        return []

    def snapshot_argv(self) -> list[str] | None:
        return None

    def parse_snapshot(self, text: str) -> dict[str, str]:
        return {}

    def reboot_required(self) -> tuple[bool | None, str]:
        return None, "unknown"

    def lock_files(self) -> tuple[str, ...]:
        return ()

    def busy_extra(self) -> str | None:
        """A blocking state of the package database (``dpkg --audit``...)."""
        return None

    def recovery(self) -> str:
        return "No automatic installation on this distribution: nothing to recover."

    # -- helpers ---------------------------------------------------------------------------
    def _run(self, argv: list[str], timeout: float = 300.0) -> tuple[int, str, str]:
        result = self.ctx.cmd.run(argv, mutating=False, check=False, timeout=timeout)
        return result.returncode, result.stdout, result.stderr

    def _exists(self, absolute: str) -> bool:
        return self.ctx.paths.host(absolute).exists()


def _rpm_snapshot_argv(ctx: AppContext) -> list[str]:
    argv = ["rpm", "-qa", "--queryformat", "%{NAME}.%{ARCH}\\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\\n"]
    if ctx.paths.root != Path("/"):
        argv[1:1] = ["--root", str(ctx.paths.root)]
    return argv


def _parse_tab_pairs(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        name, sep, version = line.partition("\t")
        if sep and name and not name.startswith("gpg-pubkey"):
            out[name.strip()] = version.strip().removeprefix("0:")
    return out


class AptBackend(Backend):
    mechanism = Mechanism.UNATTENDED_UPGRADES
    tool = "unattended-upgrade"
    package = "unattended-upgrades"
    env = {"DEBIAN_FRONTEND": "noninteractive", "APT_LISTCHANGES_FRONTEND": "none"}  # noqa: RUF012

    @property
    def ubuntu(self) -> bool:
        return self.distro.id in ("ubuntu", "linuxmint") or "ubuntu" in self.distro.id_like

    def install_argv(self) -> list[list[str]]:
        env = ["env", "DEBIAN_FRONTEND=noninteractive"]
        return [
            [*env, "apt-get", *APT_LOCK_WAIT, "update"],
            [
                *env,
                "apt-get",
                *APT_LOCK_WAIT,
                "install",
                "-y",
                "--no-install-recommends",
                "unattended-upgrades",
            ],
        ]

    def origins(self, settings: UpdatesSettings) -> list[str]:
        if self.ubuntu:
            out = [
                "origin=Ubuntu,archive=${distro_codename}-security,label=Ubuntu",
                "origin=UbuntuESMApps,archive=${distro_codename}-apps-security",
                "origin=UbuntuESM,archive=${distro_codename}-infra-security",
            ]
            if settings.mode == "all":
                out.append("origin=Ubuntu,archive=${distro_codename}-updates,label=Ubuntu")
            return out
        out = [
            "origin=Debian,codename=${distro_codename},label=Debian-Security",
            "origin=Debian,codename=${distro_codename}-security,label=Debian-Security",
        ]
        if settings.mode == "all":
            out[:0] = ["origin=Debian,codename=${distro_codename},label=Debian"]
            out.append("origin=Debian,codename=${distro_codename}-updates")
        return out

    def config_files(self, settings: UpdatesSettings) -> list[ConfigFile]:
        lines = [
            _header("//"),
            "// Single scheduler: local-ai-update.timer runs unattended-upgrade itself;",
            "// apt-daily-upgrade.timer keeps running but no longer installs (remove this file",
            "// to restore the distribution behavior).",
            'APT::Periodic::Unattended-Upgrade "0";',
            "#clear Unattended-Upgrade::Origins-Pattern;",
            "#clear Unattended-Upgrade::Allowed-Origins;",
            "Unattended-Upgrade::Origins-Pattern {",
            *(f'        "{o}";' for o in self.origins(settings)),
            "};",
            "// Holds (GPU stack, kernel, operator list): Python regexes (re.match).",
            "Unattended-Upgrade::Package-Blacklist {",
            *(f'        "{glob_to_regex(p)}";' for p in self.holds(settings)),
            "};",
            "// Reboots are decided by local-ai (updates.reboot / reboot_window).",
            'Unattended-Upgrade::Automatic-Reboot "false";',
            "// The report e-mail is sent by local-ai (updates.notify).",
            'Unattended-Upgrade::Mail "";',
            "",
        ]
        files = [ConfigFile(APT_DROPIN, "\n".join(lines))]
        if self._exists("/etc/needrestart"):
            files.append(
                ConfigFile(
                    NEEDRESTART_DROPIN,
                    _header("#")
                    + "# needrestart (Ubuntu: automatic restart mode from the APT hook) must not\n"
                    "# restart the inference runtimes: a restart reloads the model.\n"
                    "$nrconf{override_rc}{qr(^local-ai-(llama|vllm)\\.service$)} = 0;\n"
                    "$nrconf{override_rc}{qr(^ollama\\.service$)} = 0;\n",
                )
            )
        return files

    def managed_paths(self) -> tuple[str, ...]:
        return (APT_DROPIN, NEEDRESTART_DROPIN)

    def refresh_steps(self) -> list[NativeStep]:
        return [NativeStep(("apt-get", "update", "-q"), "refresh the package lists")]

    def run_steps(self, settings: UpdatesSettings, *, dry_run: bool) -> list[NativeStep]:
        if dry_run:
            return [
                NativeStep(
                    ("unattended-upgrade", "-v", "--dry-run"),
                    "unattended-upgrade --dry-run (downloads, installs nothing)",
                    mutating=False,
                )
            ]
        return [NativeStep(("unattended-upgrade", "-v"), "unattended-upgrade")]

    def pending(self, settings: UpdatesSettings) -> Pending:
        rc, out, err = self._run(
            ["apt-get", "-s", "-q", "-o", "Debug::NoLocking=true", "dist-upgrade"]
        )
        if rc != 0:
            return Pending(error=(err.strip().splitlines() or ["apt-get -s failed"])[-1][:300])
        return parse_apt_simulation(out)

    def snapshot_argv(self) -> list[str]:
        argv = [
            "dpkg-query",
            "-W",
            "-f",
            "${Package}:${Architecture}\\t${Version}\\t${db:Status-Abbrev}\\n",
        ]
        if self.ctx.paths.root != Path("/"):
            argv.insert(1, f"--admindir={self.ctx.paths.host('/var/lib/dpkg')}")
        return argv

    def parse_snapshot(self, text: str) -> dict[str, str]:
        out: dict[str, str] = {}
        for line in text.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and parts[2].strip().startswith("ii"):
                out[parts[0]] = parts[1]
        return out

    def reboot_required(self) -> tuple[bool | None, str]:
        flag = self.ctx.paths.host("/run/reboot-required")
        if flag.exists():
            pkgs = self.ctx.paths.host("/run/reboot-required.pkgs")
            try:
                names = sorted(set(pkgs.read_text(encoding="utf-8").split()))
            except OSError:
                names = []
            return True, "/run/reboot-required" + (f" ({', '.join(names[:10])})" if names else "")
        if self.ctx.cmd.which("needrestart"):
            rc, out, _ = self._run(["needrestart", "-b"], timeout=120)
            match = re.search(r"^NEEDRESTART-KSTA:\s*(\d)", out, re.MULTILINE)
            if rc == 0 and match:
                state = int(match.group(1))
                if state in (2, 3):
                    return True, "needrestart: the running kernel is not the newest installed"
                if state == 1:
                    return False, "needrestart: running the newest kernel"
        return False, "no /run/reboot-required"

    def lock_files(self) -> tuple[str, ...]:
        return ("/var/lib/dpkg/lock-frontend", "/var/lib/dpkg/lock")

    def busy_extra(self) -> str | None:
        rc, out, _ = self._run(["dpkg", "--audit"], timeout=120)
        if rc == 0 and out.strip():
            return "dpkg reports half-installed or unconfigured packages (dpkg --audit)"
        return None

    def recovery(self) -> str:
        return (
            "See /var/log/unattended-upgrades/ and /var/log/apt/history.log for what changed. "
            "APT has no transaction undo: downgrade a package explicitly with "
            "'apt-get install PACKAGE=OLD_VERSION' (old .deb files may still be in "
            "/var/cache/apt/archives; snapshot.debian.org has every Debian version). "
            "Interrupted run: 'dpkg --configure -a' then 'apt-get -f install'."
        )


def parse_apt_simulation(text: str) -> Pending:
    """``Inst name [old] (new origin [arch])`` lines of ``apt-get -s``."""
    packages: list[str] = []
    security: list[str] = []
    for line in text.splitlines():
        if not line.startswith("Inst "):
            continue
        name = line.split()[1]
        packages.append(name)
        origin = line.partition("(")[2]
        if "-security" in origin or "Debian-Security" in origin:
            security.append(name)
    return Pending(len(packages), len(security), packages, security)


class DnfBackend(Backend):
    mechanism = Mechanism.DNF_AUTOMATIC
    tool = "dnf-automatic"
    package = "dnf-automatic"
    native_timers: tuple[str, ...] = (
        "dnf-automatic.timer",
        "dnf-automatic-install.timer",
        "dnf-automatic-download.timer",
        "dnf-automatic-notifyonly.timer",
    )
    conf_path = DNF4_CONF

    def install_argv(self) -> list[list[str]]:
        return [["dnf", "install", "-y", self.package or "dnf-automatic"]]

    def config_text(self, settings: UpdatesSettings) -> str:
        holds = self.holds(settings)
        lines = [
            _header("#"),
            "[commands]",
            f"upgrade_type = {'security' if settings.mode == 'security' else 'default'}",
            "random_sleep = 0",
            "network_online_timeout = 60",
            "download_updates = yes",
            "# local-ai-update.service passes --installupdates; reboots are decided by local-ai.",
            "apply_updates = no",
            "reboot = never",
            "",
            "[emitters]",
            "emit_via = stdio",
            "",
            "[base]",
            "debuglevel = 1",
        ]
        if holds:
            lines.append("# Holds (GPU stack, kernel, operator list).")
            lines.append("excludepkgs = " + ",".join(holds))
        return "\n".join(lines) + "\n"

    def config_files(self, settings: UpdatesSettings) -> list[ConfigFile]:
        return [ConfigFile(self.conf_path, self.config_text(settings))]

    def managed_paths(self) -> tuple[str, ...]:
        return (self.conf_path,)

    def automatic_argv(self) -> list[str]:
        return ["dnf-automatic", self.conf_path]

    def run_steps(self, settings: UpdatesSettings, *, dry_run: bool) -> list[NativeStep]:
        if dry_run:
            return [
                NativeStep(
                    (*self.automatic_argv(), "--no-installupdates", "--no-downloadupdates"),
                    f"{self.mechanism.value}: list the updates, install nothing",
                    mutating=False,
                )
            ]
        return [NativeStep((*self.automatic_argv(), "--installupdates"), self.mechanism.value)]

    def _check(self, *extra: str) -> tuple[list[str] | None, str | None]:
        rc, out, err = self._run(["dnf", "-q", "check-update", *extra], timeout=600)
        if rc not in (0, 100):
            return None, (err.strip().splitlines() or ["dnf check-update failed"])[-1][:300]
        names = []
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 3 and "." in parts[0] and not line.startswith(" "):
                names.append(parts[0])
            elif line.strip().lower().startswith("obsoleting"):
                break
        return names, None

    def pending(self, settings: UpdatesSettings) -> Pending:
        names, error = self._check()
        if names is None:
            return Pending(error=error)
        security, _ = self._check("--security")
        sec = security or []
        return Pending(len(names), len(sec) if security is not None else None, names, sec)

    def advisories(self, settings: UpdatesSettings) -> list[str]:
        rc, out, _ = self._run(["dnf", "-q", "updateinfo", "list", "--security", "--updates"])
        return parse_advisory_ids(out) if rc == 0 else []

    def snapshot_argv(self) -> list[str]:
        return _rpm_snapshot_argv(self.ctx)

    def parse_snapshot(self, text: str) -> dict[str, str]:
        return _parse_tab_pairs(text)

    def reboot_required(self) -> tuple[bool | None, str]:
        rc, _, _ = self._run(["dnf", "-q", "needs-restarting", "-r"], timeout=300)
        if rc == 1:
            return True, "dnf needs-restarting: core libraries or the kernel were updated"
        if rc == 0:
            return False, "dnf needs-restarting: no reboot needed"
        return None, f"dnf needs-restarting failed (exit {rc}; dnf-plugins-core installed?)"

    def lock_files(self) -> tuple[str, ...]:
        return ("/var/lib/rpm/.rpm.lock",)

    def recovery(self) -> str:
        return (
            "'dnf history list' then 'dnf history info ID' shows a transaction; "
            "'dnf history undo ID' reverts it when the old packages are still available in the "
            "repositories (often not for security updates: check first with --assumeno). "
            "Never undo a kernel or glibc transaction blindly."
        )


class Dnf5Backend(DnfBackend):
    mechanism = Mechanism.DNF5_AUTOMATIC
    tool = "dnf5"
    package = "dnf5-plugin-automatic"
    native_timers = ("dnf5-automatic.timer", "dnf-automatic.timer")
    conf_path = DNF5_DROPIN

    def tool_installed(self) -> bool:
        if self.ctx.cmd.which("dnf5") is None:
            return False
        # The plugin ships its vendor configuration here (dnf5-plugin-automatic 5.4.9).
        return self._exists("/usr/share/dnf5/dnf5-plugins/automatic.conf")

    def automatic_argv(self) -> list[str]:
        return ["dnf5", "automatic"]

    def reboot_required(self) -> tuple[bool | None, str]:
        rc, _, _ = self._run(["dnf5", "-q", "needs-restarting"], timeout=300)
        if rc == 1:
            return True, "dnf5 needs-restarting: core libraries or the kernel were updated"
        if rc == 0:
            return False, "dnf5 needs-restarting: no reboot needed"
        return None, f"dnf5 needs-restarting failed (exit {rc})"

    def recovery(self) -> str:
        return super().recovery().replace("'dnf history", "'dnf5 history")


def parse_advisory_ids(text: str) -> list[str]:
    """First column of ``dnf updateinfo list`` / ``zypper list-patches`` style output."""
    ids: list[str] = []
    for line in text.splitlines():
        token = line.split("|")[1].strip() if "|" in line else (line.split() or [""])[0]
        valid = re.match(r"^[A-Za-z][A-Za-z0-9._-]*[-:][A-Za-z0-9._:-]+$", token)
        if valid and re.search(r"\d", token) and token not in ids:
            ids.append(token)
    return ids


class ZypperBackend(Backend):
    mechanism = Mechanism.ZYPPER_PATCH
    tool = "zypper"
    package = None
    native_timers = ("os-update.timer",)

    def refresh_steps(self) -> list[NativeStep]:
        return [NativeStep(("zypper", "--non-interactive", "refresh"), "refresh the repositories")]

    def run_steps(self, settings: UpdatesSettings, *, dry_run: bool) -> list[NativeStep]:
        argv = ["zypper", "--non-interactive", "patch", "--skip-not-applicable-patches"]
        if settings.mode == "security":
            argv += ["--category", "security"]
        if dry_run:
            argv.append("--dry-run")
        return [
            NativeStep(
                tuple(argv),
                "zypper patch" + (" --dry-run" if dry_run else ""),
                mutating=not dry_run,
                # 102: reboot needed (reported), 103: update stack updated (run again),
                # 106: some repositories skipped (reported as a warning).
                ok_codes=(0, 102, 103, 106),
                rerun_codes=(103,),
            )
        ]

    def pending(self, settings: UpdatesSettings) -> Pending:
        rc, out, err = self._run(["zypper", "--non-interactive", "patch-check"], timeout=600)
        match = re.search(r"(\d+) patch(?:es)? needed \((\d+) security", out)
        if rc not in (0, 100, 101) or not match:
            return Pending(error=(err.strip().splitlines() or ["zypper patch-check failed"])[-1])
        return Pending(int(match.group(1)), int(match.group(2)))

    def advisories(self, settings: UpdatesSettings) -> list[str]:
        argv = ["zypper", "--non-interactive", "-q", "list-patches"]
        if settings.mode == "security":
            argv += ["--category", "security"]
        rc, out, _ = self._run(argv, timeout=600)
        return parse_advisory_ids(out) if rc in (0, 100, 101) else []

    def snapshot_argv(self) -> list[str]:
        return _rpm_snapshot_argv(self.ctx)

    def parse_snapshot(self, text: str) -> dict[str, str]:
        return _parse_tab_pairs(text)

    def reboot_required(self) -> tuple[bool | None, str]:
        rc, _, _ = self._run(["zypper", "needs-rebooting"], timeout=120)
        if rc == 102:
            return True, "zypper needs-rebooting: a core library or the kernel was updated"
        if rc == 0:
            return False, "zypper needs-rebooting: no reboot needed"
        return None, f"zypper needs-rebooting failed (exit {rc})"

    def current_locks(self) -> list[str]:
        """Package locks carrying our comment."""
        rc, out, _ = self._run(["zypper", "--non-interactive", "locks"])
        if rc != 0:
            return []
        return parse_zypper_locks(out)

    def lock_files(self) -> tuple[str, ...]:
        return ("/var/lib/rpm/.rpm.lock",)

    def recovery(self) -> str:
        return (
            "'zypper patches --category security' and /var/log/zypp/history list what "
            "changed. Downgrade explicitly with 'zypper install --oldpackage PACKAGE-VERSION'; "
            "on Btrfs with snapper, 'snapper list' and 'snapper rollback' restore a "
            "pre-update snapshot (reboot required)."
        )


def parse_zypper_locks(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) >= 5 and cols[-1] == LOCK_COMMENT and cols[1]:
            out.append(cols[1])
    return out


class PacmanBackend(Backend):
    mechanism = Mechanism.NOTIFY_ONLY
    tool = "checkupdates"
    package = "pacman-contrib"

    def note(self) -> str:
        return (
            "Arch Linux: no unattended upgrade (partial upgrades are unsupported and the "
            "news must be read before upgrading). Pending updates are reported; upgrade "
            "with 'pacman -Syu' in a maintenance window."
        )

    def install_argv(self) -> list[list[str]]:
        return [["pacman", "-S", "--noconfirm", "--needed", "pacman-contrib"]]

    def pending(self, settings: UpdatesSettings) -> Pending:
        if self.ctx.cmd.which("checkupdates") is None:
            return Pending(error="checkupdates not found: install pacman-contrib")
        rc, out, err = self._run(["checkupdates"], timeout=600)
        if rc == 2:
            return Pending(0, None)
        if rc != 0:
            return Pending(error=(err.strip().splitlines() or ["checkupdates failed"])[-1])
        names = [line.split()[0] for line in out.splitlines() if line.strip()]
        return Pending(len(names), None, names)

    def snapshot_argv(self) -> list[str]:
        return ["pacman", "-Q"]

    def parse_snapshot(self, text: str) -> dict[str, str]:
        out = {}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) == 2:
                out[parts[0]] = parts[1]
        return out

    def reboot_required(self) -> tuple[bool | None, str]:
        release = os.uname().release
        if not self.ctx.paths.host(f"/usr/lib/modules/{release}").exists():
            return True, f"the modules of the running kernel {release} were removed by an upgrade"
        return False, "running kernel modules present"


class DetectOnlyBackend(Backend):
    mechanism = Mechanism.DETECT_ONLY

    def note(self) -> str:
        notes = {
            Family.ALPINE: "Alpine: no native unattended mechanism in the main repositories "
            "(apk-autoupdate is in testing only); run 'apk upgrade' from a cron job or "
            "manually.",
            Family.NIXOS: "NixOS: declare system.autoUpgrade (enable, dates, allowReboot, "
            "rebootWindow) in configuration.nix; local-ai changes nothing.",
            Family.GENTOO: "Gentoo: source-based; schedule 'emerge --sync' and "
            "'emerge -uDN @world' yourself.",
        }
        if self.distro.id == "opensuse-tumbleweed":
            return (
                "openSUSE Tumbleweed (rolling, tier 3): patches do not apply; use the "
                "distribution's os-update (UPDATE_CMD=auto runs 'zypper dup') or "
                "transactional-update on MicroOS."
            )
        return notes.get(self.family, f"{self.distro.pretty_name}: no supported mechanism.")


def backend_for(ctx: AppContext, distro: Distribution | None = None) -> Backend:
    """Factory: the backend of this host (never raises; unknown = detect-only)."""
    if distro is None:
        try:
            distro = detect_distribution(ctx.paths.os_release)
        except UnsupportedError:
            distro = Distribution(
                "linux", (), "", "unknown Linux", Family.UNKNOWN, Tier.UNSUPPORTED
            )
    if distro.id == "opensuse-tumbleweed":
        return DetectOnlyBackend(ctx, distro)
    if distro.family is Family.DEBIAN:
        return AptBackend(ctx, distro)
    if distro.family is Family.REDHAT:
        dnf5 = distro.id == "fedora" or ctx.cmd.which("dnf5") is not None
        return Dnf5Backend(ctx, distro) if dnf5 else DnfBackend(ctx, distro)
    if distro.family is Family.SUSE:
        return ZypperBackend(ctx, distro)
    if distro.family is Family.ARCH:
        return PacmanBackend(ctx, distro)
    return DetectOnlyBackend(ctx, distro)


__all__ = [
    "GPU_HOLDS",
    "KERNEL_HOLDS",
    "RUNTIME_UNITS",
    "AptBackend",
    "Backend",
    "ConfigFile",
    "DetectOnlyBackend",
    "Dnf5Backend",
    "DnfBackend",
    "Mechanism",
    "NativeStep",
    "PacmanBackend",
    "Pending",
    "ZypperBackend",
    "backend_for",
    "glob_to_regex",
    "hold_patterns",
    "matches_any",
    "parse_advisory_ids",
    "parse_apt_simulation",
    "parse_zypper_locks",
]
