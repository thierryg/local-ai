"""NTP client configuration files written by local-ai (drop-ins only, never a rewrite).

* systemd-timesyncd: ``/etc/systemd/timesyncd.conf.d/local-ai.conf`` (``[Time] NTP=``). An
  empty ``NTP=`` first resets the list, so only our servers are used (drop-ins override the
  main file; timesyncd.conf(5)).
* chrony: a ``local-ai.conf`` file in the first ``confdir`` of ``chrony.conf`` (Debian and
  Ubuntu ship ``confdir /etc/chrony/conf.d``), else in the directory of an ``include
  <dir>/*.conf`` directive (openSUSE), else ``/etc/chrony.d/local-ai.conf`` plus a marked
  ``include`` line appended once to ``chrony.conf`` (RHEL and Fedora ship neither). Our
  servers are **added** to the distribution's ``pool`` lines; chrony selects among all.
  Because ``include`` fails on a missing file, the drop-in is never removed once the include
  exists: "distribution defaults" writes a comment-only drop-in.

Server names are validated (:func:`local_ai_infra.settings.time.validate_servers`) before they
are rendered: no value can inject a directive.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from local_ai_infra.settings.time import validate_servers
from local_ai_infra.timesync.parsers import parse_chrony_conf

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext

DROPIN_NAME = "local-ai.conf"
TIMESYNCD_DROPIN = "/etc/systemd/timesyncd.conf.d/local-ai.conf"
CHRONY_CONF_CANDIDATES = ("/etc/chrony/chrony.conf", "/etc/chrony.conf")
CHRONY_FALLBACK_DIR = "/etc/chrony.d"
INCLUDE_MARK = (
    "# local-ai: NTP servers (drop-in managed by local-ai, see docs/administration/time.md)"
)
HEADER = (
    "# Managed by local-ai-infra ('local-ai time set-ntp', console 'Date & time').\n"
    "# Do not edit: changes are overwritten. See docs/administration/time.md.\n"
)


def render_timesyncd(servers: tuple[str, ...]) -> str:
    servers = validate_servers(servers)
    if not servers:
        return HEADER + "# No server set: the distribution's defaults apply.\n"
    return HEADER + "[Time]\nNTP=\nNTP=" + " ".join(servers) + "\n"


def render_chrony(servers: tuple[str, ...]) -> str:
    servers = validate_servers(servers)
    if not servers:
        return HEADER + "# No server set: the distribution's defaults (pool) apply.\n"
    return HEADER + "".join(f"server {s} iburst\n" for s in servers)


@dataclass(frozen=True)
class ChronyLayout:
    conf: str
    """Absolute host path of chrony.conf."""
    dropin: str
    """Absolute host path of our drop-in."""
    include_needed: bool
    """``True``: chrony.conf does not read the drop-in yet (an include line is appended)."""
    conf_exists: bool = True


def default_chrony_conf(family: str | None) -> str:
    return CHRONY_CONF_CANDIDATES[0] if family == "debian" else CHRONY_CONF_CANDIDATES[1]


def chrony_layout(ctx: AppContext, family: str | None = None) -> ChronyLayout:
    """Where the chrony drop-in goes on this host (read-only)."""
    conf = next(
        (c for c in CHRONY_CONF_CANDIDATES if ctx.paths.host(c).is_file()),
        None,
    )
    if conf is None:
        # Not installed yet: the distribution's layout once the package is installed.
        if family == "debian":
            return ChronyLayout(
                CHRONY_CONF_CANDIDATES[0], f"/etc/chrony/conf.d/{DROPIN_NAME}", False, False
            )
        return ChronyLayout(
            CHRONY_CONF_CANDIDATES[1], f"{CHRONY_FALLBACK_DIR}/{DROPIN_NAME}", True, False
        )
    text = ctx.paths.host(conf).read_text("utf-8", errors="replace")
    directives = parse_chrony_conf(text)
    if directives.confdirs:
        directory = directives.confdirs[0].rstrip("/")
        return ChronyLayout(conf, f"{directory}/{DROPIN_NAME}", False)
    for pattern in directives.includes:
        path = PurePosixPath(pattern)
        if str(path) == f"{CHRONY_FALLBACK_DIR}/{DROPIN_NAME}":
            return ChronyLayout(conf, str(path), False)
        if path.name == "*.conf" and path.is_absolute():
            return ChronyLayout(conf, f"{path.parent}/{DROPIN_NAME}", False)
    return ChronyLayout(conf, f"{CHRONY_FALLBACK_DIR}/{DROPIN_NAME}", True)


def with_include(conf_text: str, dropin: str) -> str:
    """``chrony.conf`` with our marked include line appended (idempotent)."""
    line = f"include {dropin}"
    if any(raw.strip() == line for raw in conf_text.splitlines()):
        return conf_text
    sep = "" if conf_text.endswith("\n") or not conf_text else "\n"
    return f"{conf_text}{sep}\n{INCLUDE_MARK}\n{line}\n"


def current_servers(ctx: AppContext, client: str | None, family: str | None = None) -> list[str]:
    """Servers configured by local-ai (our drop-in), for display."""
    if client == "timesyncd":
        path = ctx.paths.host(TIMESYNCD_DROPIN)
    elif client == "chrony":
        path = ctx.paths.host(chrony_layout(ctx, family).dropin)
    else:
        return []
    try:
        text = path.read_text("utf-8", errors="replace")
    except OSError:
        return []
    out: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("server "):
            out.append(line.split()[1])
        elif line.startswith("NTP=") and line[4:].strip():
            out = line[4:].split()
    return out


def host_path(ctx: AppContext, absolute: str) -> Path:
    return ctx.paths.host(absolute)


__all__ = [
    "CHRONY_CONF_CANDIDATES",
    "TIMESYNCD_DROPIN",
    "ChronyLayout",
    "chrony_layout",
    "current_servers",
    "default_chrony_conf",
    "render_chrony",
    "render_timesyncd",
    "with_include",
]
