"""Version comparison per ecosystem and range matching.

Schemes
-------
* ``pep440``: PyPI (``packaging.version``, the PyPA reference implementation).
* ``semver``: Go modules, GitHub releases, Ollama, Caddy, Prometheus... (``v`` prefix ignored,
  pre-release suffix sorts before the release).
* ``llamacpp``: llama.cpp rolling builds ``b8492`` (integer build number).
* ``deb``: Debian policy §5.6.12 algorithm (epoch, upstream, revision; ``~`` sorts first) -
  same results as ``dpkg --compare-versions``.
* ``rpm``: ``rpmvercmp`` (epoch:version-release; ``~`` and ``^`` handled).
* ``generic``: alphanumeric segments, used for NVD CPE ranges whose scheme is unknown.

Ranges use the GitHub Security Advisory syntax: comma-separated constraints such as
``>= 3.0.0, < 3.1.5``, ``<= b8145`` or ``= 1.2.0``.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import cmp_to_key

from packaging.version import InvalidVersion, Version

Cmp = Callable[[str, str], int]


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


# -- Debian -------------------------------------------------------------------------------
def _deb_order(char: str) -> int:
    if char == "~":
        return -1
    if char.isdigit():
        return 0
    if char.isalpha():
        return ord(char)
    return ord(char) + 256


def _deb_part(a: str, b: str) -> int:
    i = j = 0
    while i < len(a) or j < len(b):
        first_diff = 0
        while (i < len(a) and not a[i].isdigit()) or (j < len(b) and not b[j].isdigit()):
            ac = _deb_order(a[i]) if i < len(a) and not a[i].isdigit() else 0
            bc = _deb_order(b[j]) if j < len(b) and not b[j].isdigit() else 0
            if ac != bc:
                return _sign(ac - bc)
            i += 1
            j += 1
        while i < len(a) and a[i] == "0":
            i += 1
        while j < len(b) and b[j] == "0":
            j += 1
        while i < len(a) and a[i].isdigit() and j < len(b) and b[j].isdigit():
            if not first_diff:
                first_diff = ord(a[i]) - ord(b[j])
            i += 1
            j += 1
        if i < len(a) and a[i].isdigit():
            return 1
        if j < len(b) and b[j].isdigit():
            return -1
        if first_diff:
            return _sign(first_diff)
    return 0


def _deb_split(version: str) -> tuple[int, str, str]:
    epoch = 0
    if ":" in version:
        head, version = version.split(":", 1)
        epoch = int(head) if head.isdigit() else 0
    upstream, revision = version, "0"
    if "-" in version:
        upstream, revision = version.rsplit("-", 1)
    return epoch, upstream, revision


def compare_deb(a: str, b: str) -> int:
    ea, ua, ra = _deb_split(a.strip())
    eb, ub, rb = _deb_split(b.strip())
    if ea != eb:
        return _sign(ea - eb)
    return _deb_part(ua, ub) or _deb_part(ra, rb)


# -- RPM ------------------------------------------------------------------------------------
_RPM_SEG = re.compile(r"(\d+|[A-Za-z]+|~|\^)")


def _rpmvercmp(a: str, b: str) -> int:
    if a == b:
        return 0
    sa, sb = _RPM_SEG.findall(a), _RPM_SEG.findall(b)
    while sa or sb:
        x = sa.pop(0) if sa else None
        y = sb.pop(0) if sb else None
        if x == "~" or y == "~":
            if x != y:
                return -1 if x == "~" else 1
            continue
        if x == "^" or y == "^":
            if x is None:
                return -1
            if y is None:
                return 1
            if x != y:
                return 1 if x == "^" else -1
            continue
        if x is None:
            return -1
        if y is None:
            return 1
        if x.isdigit() and y.isdigit():
            diff = int(x) - int(y)
            if diff:
                return _sign(diff)
        elif x.isdigit():
            return 1
        elif y.isdigit():
            return -1
        elif x != y:
            return 1 if x > y else -1
    return 0


def _rpm_split(evr: str) -> tuple[int, str, str]:
    epoch = 0
    if ":" in evr:
        head, evr = evr.split(":", 1)
        epoch = int(head) if head.isdigit() else 0
    version, _, release = evr.partition("-")
    return epoch, version, release


def compare_rpm(a: str, b: str) -> int:
    ea, va, ra = _rpm_split(a.strip())
    eb, vb, rb = _rpm_split(b.strip())
    if ea != eb:
        return _sign(ea - eb)
    result = _rpmvercmp(va, vb)
    if result or not ra or not rb:
        return result
    return _rpmvercmp(ra, rb)


# -- semver / generic / llama.cpp -------------------------------------------------------------
_TOKEN = re.compile(r"\d+|[A-Za-z]+")


def compare_generic(a: str, b: str) -> int:
    """Segment-wise comparison: numbers numerically, words lexically, numbers > words."""
    ta = _TOKEN.findall(a.lower().removeprefix("v"))
    tb = _TOKEN.findall(b.lower().removeprefix("v"))
    for x, y in zip(ta, tb, strict=False):
        if x == y:
            continue
        if x.isdigit() and y.isdigit():
            return _sign(int(x) - int(y))
        if x.isdigit():
            return 1
        if y.isdigit():
            return -1
        return 1 if x > y else -1
    return _sign(len(ta) - len(tb))


def compare_semver(a: str, b: str) -> int:
    def split(v: str) -> tuple[list[int], str | None]:
        v = v.strip().lower().removeprefix("v").split("+", 1)[0]
        core, _, pre = v.partition("-")
        nums = [int(p) if p.isdigit() else 0 for p in core.split(".")]
        while len(nums) < 3:
            nums.append(0)
        return nums, pre or None

    (na, pa), (nb, pb) = split(a), split(b)
    if na != nb:
        return -1 if na < nb else 1
    if pa == pb:
        return 0
    if pa is None:
        return 1
    if pb is None:
        return -1
    return compare_generic(pa, pb)


_BUILD = re.compile(r"^b(\d+)$")


def compare_llamacpp(a: str, b: str) -> int:
    ma, mb = _BUILD.match(a.strip().lower()), _BUILD.match(b.strip().lower())
    if ma and mb:
        return _sign(int(ma.group(1)) - int(mb.group(1)))
    if ma or mb:
        raise ValueError(f"cannot compare llama.cpp build {a!r} with {b!r}")
    return compare_semver(a, b)


def compare_pep440(a: str, b: str) -> int:
    try:
        va, vb = Version(a), Version(b)
    except InvalidVersion:
        return compare_generic(a, b)
    return (va > vb) - (va < vb)


SCHEMES: dict[str, Cmp] = {
    "pep440": compare_pep440,
    "semver": compare_semver,
    "llamacpp": compare_llamacpp,
    "deb": compare_deb,
    "rpm": compare_rpm,
    "generic": compare_generic,
}

ECOSYSTEM_SCHEME = {
    "pip": "pep440",
    "go": "semver",
    "npm": "semver",
    "deb": "deb",
    "rpm": "rpm",
    "llama.cpp": "llamacpp",
}


def compare(a: str, b: str, scheme: str = "generic") -> int:
    return SCHEMES[scheme](a, b)


def sort_versions(values: list[str], scheme: str) -> list[str]:
    cmp = SCHEMES[scheme]
    return sorted(values, key=cmp_to_key(cmp))


_CONSTRAINT = re.compile(r"^\s*(<=|>=|<|>|==|=|!=)?\s*(\S+)\s*$")


def in_range(version: str, expression: str, scheme: str = "generic") -> bool:
    """True when ``version`` satisfies every comma-separated constraint of ``expression``.

    Raises :class:`ValueError` on unparsable constraints or incomparable versions.
    """
    cmp = SCHEMES[scheme]
    for raw in expression.split(","):
        if not raw.strip():
            continue
        match = _CONSTRAINT.match(raw)
        if not match:
            raise ValueError(f"invalid version constraint {raw!r}")
        op, bound = match.group(1) or "=", match.group(2)
        result = cmp(version, bound)
        ok = {
            "<": result < 0,
            "<=": result <= 0,
            ">": result > 0,
            ">=": result >= 0,
            "=": result == 0,
            "==": result == 0,
            "!=": result != 0,
        }[op]
        if not ok:
            return False
    return True
