"""Identify the distribution and its support tier (research: docs/research/distributions.md).

Support tiers (decision D-07):

* ``TIER1`` — tested in CI; the installer runs without ``--allow-unsupported``.
* ``TIER2`` — best effort; same code paths, not tested on every change.
* ``TIER3`` — detection and inventory only; installation is refused unless
  ``--allow-unsupported`` (and even then only for steps with a known package mapping).
* ``UNSUPPORTED`` — end-of-life or not a target; installation is refused.

Never pretend an unsupported distribution is supported: unknown ids are UNSUPPORTED.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from local_ai_infra.core.errors import UnsupportedError
from local_ai_infra.distributions.os_release import read_os_release


class Family(StrEnum):
    DEBIAN = "debian"
    REDHAT = "redhat"
    SUSE = "suse"
    ARCH = "arch"
    GENTOO = "gentoo"
    NIXOS = "nixos"
    ALPINE = "alpine"
    UNKNOWN = "unknown"


class Tier(StrEnum):
    TIER1 = "tier1"
    TIER2 = "tier2"
    TIER3 = "tier3"
    UNSUPPORTED = "unsupported"

    @property
    def installable(self) -> bool:
        return self in (Tier.TIER1, Tier.TIER2)


_FAMILY_BY_ID: dict[str, Family] = {
    "debian": Family.DEBIAN,
    "ubuntu": Family.DEBIAN,
    "linuxmint": Family.DEBIAN,
    "rhel": Family.REDHAT,
    "rocky": Family.REDHAT,
    "almalinux": Family.REDHAT,
    "ol": Family.REDHAT,
    "fedora": Family.REDHAT,
    "centos": Family.REDHAT,
    "opensuse-leap": Family.SUSE,
    "opensuse-tumbleweed": Family.SUSE,
    "sles": Family.SUSE,
    "sled": Family.SUSE,
    "arch": Family.ARCH,
    "manjaro": Family.ARCH,
    "gentoo": Family.GENTOO,
    "nixos": Family.NIXOS,
    "alpine": Family.ALPINE,
}

# (id, major version or None for rolling) -> tier. Versions absent from the table for a
# known id are UNSUPPORTED (typically end-of-life). Verified 2026-12-15.
_TIERS: dict[tuple[str, str | None], Tier] = {
    ("ubuntu", "24.04"): Tier.TIER1,
    ("ubuntu", "26.04"): Tier.TIER1,
    ("debian", "13"): Tier.TIER1,
    ("rhel", "9"): Tier.TIER1,
    ("rhel", "10"): Tier.TIER1,
    ("rocky", "9"): Tier.TIER1,
    ("rocky", "10"): Tier.TIER1,
    ("ubuntu", "22.04"): Tier.TIER2,
    ("debian", "12"): Tier.TIER2,
    ("rhel", "8"): Tier.TIER2,
    ("rocky", "8"): Tier.TIER2,
    ("almalinux", "8"): Tier.TIER2,
    ("almalinux", "9"): Tier.TIER2,
    ("almalinux", "10"): Tier.TIER2,
    ("ol", "8"): Tier.TIER2,
    ("ol", "9"): Tier.TIER2,
    ("ol", "10"): Tier.TIER2,
    ("fedora", "44"): Tier.TIER2,
    ("fedora", "45"): Tier.TIER2,
    ("opensuse-leap", "16"): Tier.TIER2,
    ("sles", "15"): Tier.TIER2,
    ("sles", "16"): Tier.TIER2,
    ("linuxmint", "22"): Tier.TIER2,
    ("arch", None): Tier.TIER2,
    ("opensuse-tumbleweed", None): Tier.TIER3,
    ("manjaro", None): Tier.TIER3,
    ("gentoo", None): Tier.TIER3,
    ("nixos", None): Tier.TIER3,
    ("alpine", None): Tier.TIER3,
}

_ROLLING = {"arch", "manjaro", "gentoo", "opensuse-tumbleweed", "nixos", "alpine"}


@dataclass(frozen=True)
class Distribution:
    id: str
    id_like: tuple[str, ...]
    version_id: str
    pretty_name: str
    family: Family
    tier: Tier

    @property
    def major(self) -> str:
        """Comparable major version: ``24.04`` for Ubuntu/Mint-style ids, else ``9``."""
        if self.id == "ubuntu":
            return ".".join(self.version_id.split(".")[:2])
        return self.version_id.split(".")[0] if self.version_id else ""

    def require_installable(self, *, allow_unsupported: bool = False) -> None:
        if self.tier.installable:
            return
        if self.tier is Tier.TIER3 and allow_unsupported:
            return
        raise UnsupportedError(
            f"{self.pretty_name} is {self.tier.value}: installation is not supported",
            hint="see docs/installation/supported-distributions.md; Tier 3 can be forced with "
            "--allow-unsupported (no support claim)",
        )


def _family(os_id: str, id_like: tuple[str, ...]) -> Family:
    if os_id in _FAMILY_BY_ID:
        return _FAMILY_BY_ID[os_id]
    for like in id_like:
        if like in _FAMILY_BY_ID:
            return _FAMILY_BY_ID[like]
    if "rhel" in id_like or "fedora" in id_like:
        return Family.REDHAT
    if "suse" in id_like:
        return Family.SUSE
    return Family.UNKNOWN


def classify(fields: dict[str, str]) -> Distribution:
    os_id = fields.get("ID", "linux").lower()
    id_like = tuple(fields.get("ID_LIKE", "").lower().split())
    version_id = fields.get("VERSION_ID", "")
    family = _family(os_id, id_like)
    if os_id in _ROLLING:
        key: tuple[str, str | None] = (os_id, None)
    elif os_id == "ubuntu":
        key = (os_id, ".".join(version_id.split(".")[:2]))
    else:
        key = (os_id, version_id.split(".")[0] if version_id else "")
    tier = _TIERS.get(key, Tier.UNSUPPORTED)
    pretty = fields.get("PRETTY_NAME") or f"{os_id} {version_id}".strip()
    return Distribution(os_id, id_like, version_id, pretty, family, tier)


def detect_distribution(os_release: Path) -> Distribution:
    if not os_release.exists():
        raise UnsupportedError(
            f"{os_release} not found: cannot identify the distribution",
            hint="os-release(5) is required (present on every supported distribution)",
        )
    return classify(read_os_release(os_release))
