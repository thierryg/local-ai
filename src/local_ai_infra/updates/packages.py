"""Pending OS package updates: list, holds, reboot hints, advisories and changelogs.

Read-only native commands (formats captured from Debian 13, Rocky 9, Fedora 44 and
openSUSE Leap 16 containers on 2026-12-15; fixtures in ``tests/fixtures/updates``):

* apt: ``apt list --upgradable`` (``name/suite version arch [upgradable from: old]``), after
  ``apt-get update`` in the root unit. No advisory ids: APT does not carry DSA/USN numbers;
  the changelog (``apt-get changelog``, network access to the distribution's changelog
  server) gives the CVE ids.
* dnf4/dnf5: ``dnf check-update`` (``name.arch version repo``; exit 100 = updates) and
  ``dnf updateinfo list --security --updates`` (dnf4: ``ID TYPE NEVRA``; dnf5: ``ID TYPE
  SEVERITY NEVRA DATE TIME``); changelog: ``dnf changelog --upgrades NAME``
  (dnf-plugins-core on dnf4, built in on dnf5): only entries newer than the installed one.
* zypper: ``zypper list-updates`` (table) and ``zypper list-patches`` (security patches are
  patches, not packages: the per-package security flag is unknown); changelog: the
  description of the needed patches that update the package (``zypper info -t patch``).
* pacman: ``checkupdates`` (``name old -> new``); no changelog command.

The changelog text is untrusted: it is stored and rendered as escaped text, limited to
:data:`MAX_CHANGELOG` bytes.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any

from local_ai_infra.updates.backends import (
    GPU_HOLDS,
    KERNEL_HOLDS,
    AptBackend,
    Backend,
    DnfBackend,
    NativeStep,
    PacmanBackend,
    ZypperBackend,
    parse_advisory_ids,
)

if TYPE_CHECKING:
    from local_ai_infra.settings.updates import UpdatesSettings

MAX_CHANGELOG = 64 * 1024
ARCHES = ("x86_64", "aarch64", "noarch", "i686", "ppc64le", "s390x", "armv7hl")
CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b")
REBOOT_HINTS: tuple[tuple[str, str], ...] = (
    ("glibc*", "C library: running services keep the old one until restarted or a reboot"),
    ("libc6", "C library: running services keep the old one until restarted or a reboot"),
    ("libc-bin", "C library: running services keep the old one until restarted or a reboot"),
    ("systemd", "systemd: a reboot applies it completely"),
    ("systemd-*", "systemd: a reboot applies it completely"),
    ("dbus*", "D-Bus: a reboot applies it completely"),
    ("linux-firmware*", "firmware: loaded at boot"),
    ("*microcode*", "CPU microcode: loaded at boot"),
)


@dataclass
class PendingPackage:
    name: str
    candidate: str
    installed: str = ""
    arch: str = ""
    repository: str = ""
    security: bool | None = None
    """``None``: the tool cannot tell (zypper: patches, pacman)."""
    advisories: list[str] = field(default_factory=list)
    held: bool = False
    hold_reason: str = ""
    reboot_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["advisory_links"] = [
            {"id": a, "url": advisory_url(a)} for a in self.advisories if advisory_url(a)
        ]
        return data


def advisory_url(ident: str) -> str | None:
    """Official page of an advisory id (only formats whose URL scheme was checked)."""
    if re.match(r"^RH[SBE]A-\d{4}:\d+$", ident):
        return f"https://access.redhat.com/errata/{ident}"
    if re.match(r"^RL[SBE]A-\d{4}:\d+$", ident):
        return f"https://errata.rockylinux.org/{ident}"
    if re.match(r"^FEDORA-(EPEL-)?\d{4}-[0-9a-f]+$", ident):
        return f"https://bodhi.fedoraproject.org/updates/{ident}"
    if re.match(r"^USN-\d+-\d+$", ident):
        return f"https://ubuntu.com/security/notices/{ident}"
    if re.match(r"^D[SL]A-\d+(-\d+)?$", ident):
        return f"https://security-tracker.debian.org/tracker/{ident}"
    if CVE_RE.fullmatch(ident):
        return f"https://www.cve.org/CVERecord?id={ident}"
    return None


# -- holds and hints ------------------------------------------------------------------------
def hold_reason(backend: Backend, settings: UpdatesSettings, name: str) -> str:
    base = name.split(":", 1)[0]

    def hit(patterns: tuple[str, ...]) -> bool:
        return any(fnmatchcase(base, p) for p in patterns)

    if settings.hold_gpu_stack and hit(GPU_HOLDS.get(backend.family, ())):
        return (
            "GPU stack (updates.hold_gpu_stack): can break inference until a reboot or a "
            "driver rebuild"
        )
    if settings.hold_kernel and hit(KERNEL_HOLDS.get(backend.family, ())):
        return "kernel (updates.hold_kernel)"
    if hit(settings.hold):
        return "operator hold (updates.hold)"
    return ""


def reboot_hint(backend: Backend, name: str) -> str:
    base = name.split(":", 1)[0]
    if any(fnmatchcase(base, p) for p in KERNEL_HOLDS.get(backend.family, ())):
        return "kernel: takes effect at the next reboot"
    if any(fnmatchcase(base, p) for p in GPU_HOLDS.get(backend.family, ())):
        return "GPU stack: driver reload or reboot needed before inference works again"
    for pattern, text in REBOOT_HINTS:
        if fnmatchcase(base, pattern):
            return text
    return ""


def _decorate(backend: Backend, settings: UpdatesSettings, pkgs: list[PendingPackage]) -> None:
    for pkg in pkgs:
        pkg.hold_reason = hold_reason(backend, settings, pkg.name)
        pkg.held = bool(pkg.hold_reason)
        pkg.reboot_hint = reboot_hint(backend, pkg.name)


# -- parsers ----------------------------------------------------------------------------------
def parse_apt_upgradable(text: str) -> list[PendingPackage]:
    out = []
    for line in text.splitlines():
        match = re.match(
            r"^(\S+?)/(\S+)\s+(\S+)\s+(\S+)(?:\s+\[upgradable from:\s*([^\]]+)\])?", line
        )
        if not match:
            continue
        name, suites, version, arch, old = match.groups()
        out.append(
            PendingPackage(
                name=name,
                candidate=version,
                installed=(old or "").strip(),
                arch=arch,
                repository=suites,
                security=any(s.endswith("-security") for s in suites.split(",")),
            )
        )
    return out


def split_name_arch(token: str) -> tuple[str, str]:
    stem, _, arch = token.rpartition(".")
    return (stem, arch) if stem and arch in ARCHES else (token, "")


def parse_dnf_check_update(text: str) -> list[PendingPackage]:
    out = []
    for line in text.splitlines():
        if line.lower().startswith(("obsoleting", "security:")):
            break
        parts = line.split()
        if len(parts) != 3 or line.startswith(" "):
            continue
        name, arch = split_name_arch(parts[0])
        if not arch:
            continue
        out.append(PendingPackage(name=name, arch=arch, candidate=parts[1], repository=parts[2]))
    return out


def nevra_name(nevra: str) -> str:
    """``openssl-1:3.5.10-1.el9_9.x86_64`` -> ``openssl``."""
    stem, _ = split_name_arch(nevra)
    parts = stem.rsplit("-", 2)
    return parts[0] if len(parts) == 3 else stem


def parse_dnf_updateinfo(text: str) -> dict[str, list[str]]:
    """Package name -> security advisory ids (dnf4 and dnf5 layouts)."""
    out: dict[str, list[str]] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3 or parts[0] == "Name":
            continue
        ident = parts[0]
        nevra = next((p for p in parts[2:] if split_name_arch(p)[1]), None)
        if nevra is None or not parse_advisory_ids(ident):
            continue
        ids = out.setdefault(nevra_name(nevra), [])
        if ident not in ids:
            ids.append(ident)
    return out


def _table(text: str) -> tuple[list[str], list[list[str]]]:
    header: list[str] = []
    rows: list[list[str]] = []
    for line in text.splitlines():
        if "|" not in line or set(line.strip()) <= set("-+|"):
            continue
        cols = [c.strip() for c in line.split("|")]
        if not header:
            header = cols
            continue
        rows.append(cols)
    return header, rows


def parse_zypper_list_updates(text: str) -> list[PendingPackage]:
    header, rows = _table(text)
    idx = {name: i for i, name in enumerate(header)}
    need = ("Repository", "Name", "Current Version", "Available Version")
    if not all(k in idx for k in need):
        return []
    out = []
    for cols in rows:
        if len(cols) < len(header):
            continue
        out.append(
            PendingPackage(
                name=cols[idx["Name"]],
                installed=cols[idx["Current Version"]],
                candidate=cols[idx["Available Version"]],
                arch=cols[idx["Arch"]] if "Arch" in idx else "",
                repository=cols[idx["Repository"]],
            )
        )
    return out


def parse_zypper_patches(text: str) -> list[dict[str, str]]:
    header, rows = _table(text)
    idx = {name: i for i, name in enumerate(header)}
    if "Name" not in idx or "Category" not in idx:
        return []
    keys = ("Name", "Category", "Severity", "Status", "Summary", "Repository")
    return [
        {k.lower(): cols[idx[k]] for k in keys if k in idx}
        for cols in rows
        if len(cols) >= len(header)
    ]


def parse_checkupdates(text: str) -> list[PendingPackage]:
    out = []
    for line in text.splitlines():
        match = re.match(r"^(\S+)\s+(\S+)\s+->\s+(\S+)", line)
        if match:
            out.append(PendingPackage(match[1], match[3], installed=match[2]))
    return out


# -- listing (root unit) ------------------------------------------------------------------------
@dataclass
class PendingList:
    packages: list[PendingPackage] = field(default_factory=list)
    patches: list[dict[str, str]] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "packages": [p.to_dict() for p in self.packages],
            "patches": self.patches,
            "error": self.error,
            "total": len(self.packages),
            "security": sum(1 for p in self.packages if p.security),
            "held": sum(1 for p in self.packages if p.held),
            "security_held": sum(1 for p in self.packages if p.security and p.held),
        }


def _last_error(err: str, default: str) -> str:
    return (err.strip().splitlines() or [default])[-1][:300]


def list_pending(backend: Backend, settings: UpdatesSettings) -> PendingList:
    """Pending packages after a metadata refresh done by the caller (root)."""
    run = backend._run
    result = PendingList()
    if isinstance(backend, AptBackend):
        rc, out, err = run(["apt", "list", "--upgradable"], 300)
        if rc != 0:
            return PendingList(error=_last_error(err, "apt list --upgradable failed"))
        result.packages = parse_apt_upgradable(out)
    elif isinstance(backend, DnfBackend):
        rc, out, err = run(["dnf", "-q", "check-update"], 900)
        if rc not in (0, 100):
            return PendingList(error=_last_error(err, "dnf check-update failed"))
        result.packages = parse_dnf_check_update(out)
        installed = _installed_rpm(backend)
        rc, info, _ = run(["dnf", "-q", "updateinfo", "list", "--security", "--updates"], 900)
        advisories = parse_dnf_updateinfo(info) if rc == 0 else {}
        for pkg in result.packages:
            pkg.installed = installed.get(f"{pkg.name}.{pkg.arch}", "")
            pkg.advisories = advisories.get(pkg.name, [])
            pkg.security = bool(pkg.advisories) if rc == 0 else None
    elif isinstance(backend, ZypperBackend):
        rc, out, err = run(["zypper", "--non-interactive", "-q", "list-updates"], 900)
        if rc != 0:
            return PendingList(error=_last_error(err, "zypper list-updates failed"))
        result.packages = parse_zypper_list_updates(out)
        rc, out, _ = run(["zypper", "--non-interactive", "-q", "list-patches"], 900)
        if rc in (0, 100, 101):
            result.patches = parse_zypper_patches(out)
    elif isinstance(backend, PacmanBackend):
        if backend.ctx.cmd.which("checkupdates") is None:
            return PendingList(error="checkupdates not found: install pacman-contrib")
        rc, out, err = run(["checkupdates"], 900)
        if rc not in (0, 2):
            return PendingList(error=_last_error(err, "checkupdates failed"))
        result.packages = parse_checkupdates(out)
    else:
        return PendingList(error=f"{backend.distro.pretty_name}: {backend.note()}")
    _decorate(backend, settings, result.packages)
    return result


def _installed_rpm(backend: Backend) -> dict[str, str]:
    argv = backend.snapshot_argv()
    if argv is None:
        return {}
    rc, out, _ = backend._run(argv, 300)
    return backend.parse_snapshot(out) if rc == 0 else {}


# -- changelogs ---------------------------------------------------------------------------------
def filter_debian_changelog(text: str, installed: str) -> str:
    """Keep the entries newer than ``installed`` (entries are newest first)."""
    if not installed:
        return text
    kept: list[str] = []
    for line in text.splitlines():
        match = re.match(r"^\S+ \(([^)]+)\) ", line)
        if match and match.group(1) == installed:
            break
        kept.append(line)
    body = "\n".join(kept).rstrip()
    return body + "\n" if body else ""


def _clip(text: str) -> tuple[str, bool]:
    data = text.encode("utf-8", "replace")
    if len(data) <= MAX_CHANGELOG:
        return text, False
    return data[:MAX_CHANGELOG].decode("utf-8", "ignore") + "\n[... truncated]\n", True


def fetch_changelog(backend: Backend, pkg: PendingPackage) -> dict[str, Any]:
    """Changelog of the candidate version: ``{text, cves, error, filtered, truncated}``."""
    run = backend._run
    text, error, filtered = "", None, False
    if isinstance(backend, AptBackend):
        rc, out, err = run(["apt-get", "changelog", pkg.name], 120)
        failed = rc != 0 or "\nE: " in "\n" + err or not out.strip()
        if failed:
            error = _last_error(err, "no changelog returned") + (
                " (apt-get changelog downloads it from the distribution's changelog server: "
                "check the network/proxy)"
            )
        else:
            text, filtered = filter_debian_changelog(out, pkg.installed), bool(pkg.installed)
            if not text.strip():
                error = "no changelog entry newer than the installed version"
    elif isinstance(backend, DnfBackend):
        rc, out, err = run(["dnf", "-q", "changelog", "--upgrades", pkg.name], 600)
        lines = [ln for ln in out.splitlines() if not ln.startswith("Listing only new")]
        if rc != 0:
            error = _last_error(err, "dnf changelog failed (dnf-plugins-core installed?)")
        elif not any(ln.strip() for ln in lines):
            error = "no new changelog entry published for this update"
        text, filtered = "\n".join(lines).strip() + "\n", True
        if pkg.advisories:
            argv = ["dnf", "-q", "updateinfo", "info", "--updates", *pkg.advisories[:20]]
            rc, info, _ = run(argv, 600)
            if rc == 0 and info.strip():
                text += "\n" + info.strip() + "\n"
                error = None
    elif isinstance(backend, ZypperBackend):
        text, error = _zypper_patch_notes(backend, pkg)
    else:
        error = "no changelog command for this package manager"
    text, truncated = _clip(text)
    cves = sorted(set(CVE_RE.findall(text)))
    return {
        "package": pkg.name,
        "candidate": pkg.candidate,
        "installed": pkg.installed,
        "text": text if not error or text.strip() else "",
        "error": error,
        "filtered": filtered,
        "truncated": truncated,
        "cves": cves[:200],
    }


def _zypper_patch_notes(backend: Backend, pkg: PendingPackage) -> tuple[str, str | None]:
    rc, out, _ = backend._run(["zypper", "--non-interactive", "-q", "list-patches"], 600)
    patches = [p["name"] for p in parse_zypper_patches(out)] if rc in (0, 100, 101) else []
    chunks: list[str] = []
    for name in patches[:20]:
        rc, info, _ = backend._run(
            ["zypper", "--non-interactive", "-q", "info", "-t", "patch", "--conflicts", name], 300
        )
        if rc == 0 and re.search(rf"(^|\s){re.escape(pkg.name)}(\.|\s|<|$)", info, re.M):
            chunks.append(info.strip())
    if not chunks:
        return "", "no needed patch lists this package (zypper has no per-package changelog)"
    return "\n\n".join(chunks) + "\n", None


# -- manual installation (console) ------------------------------------------------------------
def install_steps(backend: Backend, names: list[str], held: list[str]) -> list[NativeStep]:
    """Native commands that upgrade exactly ``names`` (already validated)."""
    if not names:
        return []
    if isinstance(backend, AptBackend):
        argv = (
            "apt-get",
            "install",
            "--only-upgrade",
            "-y",
            "-o",
            "Dpkg::Options::=--force-confdef",
            "-o",
            "Dpkg::Options::=--force-confold",
            "--",
            *names,
        )
        return [NativeStep(argv, f"apt-get install --only-upgrade ({len(names)} packages)")]
    if isinstance(backend, DnfBackend):
        tool = "dnf5" if backend.mechanism.value == "dnf5-automatic" else "dnf"
        return [NativeStep((tool, "upgrade", "-y", "--", *names), f"{tool} upgrade")]
    if isinstance(backend, ZypperBackend):
        steps = [
            NativeStep(("zypper", "--non-interactive", "removelock", h), f"unlock {h}")
            for h in held
        ]
        steps.append(
            NativeStep(
                ("zypper", "--non-interactive", "update", "--", *names),
                "zypper update",
                ok_codes=(0, 102, 103, 106),
                rerun_codes=(103,),
            )
        )
        return steps
    return []


def zypper_relock_steps(held: list[str]) -> list[NativeStep]:
    from local_ai_infra.updates.backends import LOCK_COMMENT  # noqa: PLC0415

    return [
        NativeStep(
            ("zypper", "--non-interactive", "addlock", "--comment", LOCK_COMMENT, h), f"lock {h}"
        )
        for h in held
    ]


__all__ = [
    "MAX_CHANGELOG",
    "PendingList",
    "PendingPackage",
    "advisory_url",
    "fetch_changelog",
    "filter_debian_changelog",
    "hold_reason",
    "install_steps",
    "list_pending",
    "nevra_name",
    "parse_apt_upgradable",
    "parse_checkupdates",
    "parse_dnf_check_update",
    "parse_dnf_updateinfo",
    "parse_zypper_list_updates",
    "parse_zypper_patches",
    "reboot_hint",
    "zypper_relock_steps",
]
