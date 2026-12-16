"""Package-manager strategies.

Commands differ in semantics, not just names (``apt-get`` needs an index refresh, ``dnf``
does not; ``zypper`` needs ``--non-interactive``; ``pacman -S`` on a partial upgrade is
unsupported by Arch), so each manager is its own class. Logical package names are mapped
per family in :data:`PACKAGE_MAP`; a logical name without a mapping is an explicit error,
never a guess.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence

from local_ai_infra.core.errors import UnsupportedError
from local_ai_infra.core.runner import CommandRunner
from local_ai_infra.distributions.detect import Distribution, Family

# logical name -> family -> distro package names. Verified 2026-12-15 (distributions.md).
PACKAGE_MAP: dict[str, dict[Family, tuple[str, ...]]] = {
    "pciutils": {
        Family.DEBIAN: ("pciutils",),
        Family.REDHAT: ("pciutils",),
        Family.SUSE: ("pciutils",),
        Family.ARCH: ("pciutils",),
        Family.ALPINE: ("pciutils",),
    },
    "curl": {
        f: ("curl",)
        for f in (Family.DEBIAN, Family.REDHAT, Family.SUSE, Family.ARCH, Family.ALPINE)
    },
    "ca-certificates": {
        f: ("ca-certificates",)
        for f in (Family.DEBIAN, Family.REDHAT, Family.SUSE, Family.ARCH, Family.ALPINE)
    },
    "tar": {
        f: ("tar",) for f in (Family.DEBIAN, Family.REDHAT, Family.SUSE, Family.ARCH, Family.ALPINE)
    },
    "unzip": {
        f: ("unzip",)
        for f in (Family.DEBIAN, Family.REDHAT, Family.SUSE, Family.ARCH, Family.ALPINE)
    },
    "vulkan-runtime": {
        Family.DEBIAN: ("libvulkan1", "mesa-vulkan-drivers"),
        Family.REDHAT: ("vulkan-loader", "mesa-vulkan-drivers"),
        Family.SUSE: ("libvulkan1", "Mesa-vulkan-device-select"),
        Family.ARCH: ("vulkan-icd-loader",),
        Family.ALPINE: ("vulkan-loader", "mesa-vulkan-ati", "mesa-vulkan-intel"),
    },
    # SSH brute-force protection: fail2ban with its systemd journal backend.
    "fail2ban": {
        Family.DEBIAN: ("fail2ban", "python3-systemd"),
        Family.REDHAT: ("fail2ban-server", "fail2ban-systemd"),  # EPEL on RHEL clones
        Family.SUSE: ("fail2ban",),
        Family.ARCH: ("fail2ban", "python-systemd"),
    },
    "smartmontools": {
        f: ("smartmontools",)
        for f in (Family.DEBIAN, Family.REDHAT, Family.SUSE, Family.ARCH, Family.ALPINE)
    },
    "nvme-cli": {
        f: ("nvme-cli",)
        for f in (Family.DEBIAN, Family.REDHAT, Family.SUSE, Family.ARCH, Family.ALPINE)
    },
    "chrony": {
        f: ("chrony",)
        for f in (Family.DEBIAN, Family.REDHAT, Family.SUSE, Family.ARCH, Family.ALPINE)
    },
    "libgomp": {
        Family.DEBIAN: ("libgomp1",),
        Family.REDHAT: ("libgomp",),
        Family.SUSE: ("libgomp1",),
        Family.ARCH: ("gcc-libs",),
        Family.ALPINE: ("libgomp",),
    },
}


class PackageManager(ABC):
    """Install/query distribution packages. All commands are argv lists."""

    name: str

    def __init__(self, runner: CommandRunner, distro: Distribution) -> None:
        self.runner = runner
        self.distro = distro

    def resolve(self, logical: Sequence[str]) -> list[str]:
        names: list[str] = []
        for item in logical:
            mapping = PACKAGE_MAP.get(item, {}).get(self.distro.family)
            if mapping is None:
                raise UnsupportedError(
                    f"no package mapping for '{item}' on {self.distro.pretty_name}",
                    hint="install it manually, then re-run (the installer never guesses names)",
                )
            names.extend(mapping)
        return names

    @abstractmethod
    def is_installed(self, package: str) -> bool: ...

    @abstractmethod
    def install_argv(self, packages: Sequence[str]) -> list[list[str]]:
        """Argument vectors that install ``packages`` non-interactively."""

    def missing(self, logical: Sequence[str]) -> list[str]:
        return [p for p in self.resolve(logical) if not self.is_installed(p)]

    def install(self, logical: Sequence[str]) -> list[str]:
        """Install missing packages; return the names that were (or would be) installed."""
        todo = self.missing(logical)
        for argv in self.install_argv(todo) if todo else []:
            self.runner.run(argv, timeout=1800, hint="check the package repositories and network")
        return todo


APT_LOCK_WAIT = ("-o", "DPkg::Lock::Timeout=600")
"""Wait up to 10 min for the dpkg lock instead of failing at once (exit 100, "Could not get
lock"): unattended-upgrades on a fresh host, or an admin's ``apt upgrade``, routinely hold
it. Supported since apt 1.9.11 (Ubuntu 20.04, Debian 11)."""


class Apt(PackageManager):
    name = "apt"

    def is_installed(self, package: str) -> bool:
        res = self.runner.run(
            ["dpkg-query", "-W", "-f=${Status}", package], mutating=False, check=False
        )
        return res.ok and "install ok installed" in res.stdout

    def install_argv(self, packages: Sequence[str]) -> list[list[str]]:
        env_args = ["env", "DEBIAN_FRONTEND=noninteractive"]
        return [
            [*env_args, "apt-get", *APT_LOCK_WAIT, "update"],
            [
                *env_args,
                "apt-get",
                *APT_LOCK_WAIT,
                "install",
                "-y",
                "--no-install-recommends",
                *packages,
            ],
        ]


class Dnf(PackageManager):
    name = "dnf"

    def is_installed(self, package: str) -> bool:
        return self.runner.run(["rpm", "-q", package], mutating=False, check=False).ok

    def install_argv(self, packages: Sequence[str]) -> list[list[str]]:
        return [["dnf", "install", "-y", *packages]]


class Zypper(PackageManager):
    name = "zypper"

    def is_installed(self, package: str) -> bool:
        return self.runner.run(["rpm", "-q", package], mutating=False, check=False).ok

    def install_argv(self, packages: Sequence[str]) -> list[list[str]]:
        return [["zypper", "--non-interactive", "install", "--no-recommends", *packages]]


class Pacman(PackageManager):
    name = "pacman"

    def is_installed(self, package: str) -> bool:
        return self.runner.run(["pacman", "-Q", package], mutating=False, check=False).ok

    def install_argv(self, packages: Sequence[str]) -> list[list[str]]:
        # -Syu, not -Sy: partial upgrades are unsupported on Arch.
        return [["pacman", "-Syu", "--noconfirm", "--needed", *packages]]


class Apk(PackageManager):
    name = "apk"

    def is_installed(self, package: str) -> bool:
        return self.runner.run(["apk", "info", "-e", package], mutating=False, check=False).ok

    def install_argv(self, packages: Sequence[str]) -> list[list[str]]:
        return [["apk", "add", "--no-cache", *packages]]


_MANAGERS: dict[Family, type[PackageManager]] = {
    Family.DEBIAN: Apt,
    Family.REDHAT: Dnf,
    Family.SUSE: Zypper,
    Family.ARCH: Pacman,
    Family.ALPINE: Apk,
}


def package_manager_for(runner: CommandRunner, distro: Distribution) -> PackageManager:
    """Factory. Gentoo and NixOS are detect-only: their models (source builds, declarative
    configuration) do not fit imperative installation, so we refuse rather than fake it."""
    cls = _MANAGERS.get(distro.family)
    if cls is None:
        raise UnsupportedError(
            f"package installation is not implemented for {distro.pretty_name}",
            hint="Gentoo/NixOS: install dependencies with emerge / configuration.nix, then use "
            "local-ai with --skip-packages",
        )
    return cls(runner, distro)
