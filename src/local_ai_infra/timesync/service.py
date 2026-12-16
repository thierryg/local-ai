# ruff: noqa: PLC0415 - peer subsystems are imported lazily
"""Plan, apply and verify the time zone and time synchronization of the host.

Public API (used by the installer, the doctor, the CLI and the web console)::

    plan_time(ctx, settings)      -> list[PlannedTimeStep]     read-only
    apply_time(ctx, tx, plan)     -> None                      journaled, undoable
    verify_time(ctx)              -> list[TimeCheck]           read-only
    time_status(ctx)              -> dict (JSON)               read-only
    change_time(ctx, timezone=..., servers=...)                CLI and console bridge

Client policy (``time.ntp.client``):

* ``auto``: an active client is kept as it is (operator's choice; only chrony and
  systemd-timesyncd get our servers). Otherwise an installed chrony, then an installed
  systemd-timesyncd, is enabled; chrony is installed only when no client exists.
* ``chrony`` / ``timesyncd``: that client is used (chrony is installed when missing). An
  active systemd-timesyncd is disabled in favor of chrony; any other active client
  (ntpd, openntpd, chrony) is a conflict unless ``--force``: we never remove an operator's
  choice silently.

Every change goes through the :class:`~local_ai_infra.core.transaction.Transaction`: the time
zone is restored with ``timedatectl set-timezone <previous>``, drop-ins and ``chrony.conf``
are restored from their backups and the client restarted on the previous configuration.
Package installation is not undone (as everywhere in the installer). A clock that is not
synchronized yet after the bounded wait is a warning, not a failure.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import stat
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import (
    ConfigError,
    ConflictError,
    LocalAIError,
    PrecheckError,
    UnsupportedError,
    UsageError,
)
from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.settings.time import NtpSettings, TimeSettings, validate_servers, validate_zone
from local_ai_infra.timesync import config as cfg
from local_ai_infra.timesync.detect import (
    distribution,
    probe_host,
    read_sample,
    timedatectl_show,
)
from local_ai_infra.timesync.model import (
    MANAGED_CLIENTS,
    HostTime,
    PlannedTimeStep,
    TimeCheck,
)
from local_ai_infra.timesync.zones import is_valid_zone, zone_details

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

SYNC_TIMEOUT = 30.0
SYNC_INTERVAL = 2.0
ZONEINFO = "/usr/share/zoneinfo"
CLIENT_LABEL = {
    "chrony": "chrony",
    "timesyncd": "systemd-timesyncd",
    "ntpd": "ntpd",
    "openntpd": "OpenNTPD",
}
Log = Callable[[str], None]


def time_settings(ctx: AppContext) -> TimeSettings:
    """``time:`` section of the configuration; defaults when the file is invalid."""
    try:
        return ctx.settings.time
    except (ConfigError, OSError):
        return TimeSettings()


def _chrony_unit(family: str | None) -> str:
    return "chrony.service" if family == "debian" else "chronyd.service"


def _unit_of(host: HostTime, client: str) -> str:
    info = host.clients.get(client)
    if info is not None and info.unit:
        return info.unit
    return _chrony_unit(host.family) if client == "chrony" else "systemd-timesyncd.service"


# -- plan ---------------------------------------------------------------------------------------
def _choose_client(host: HostTime) -> tuple[str, bool]:
    """(client, install?) for ``auto``."""
    if host.active_client:
        return host.active_client, False
    prefer = ("chrony", "timesyncd")
    if host.family in ("debian", "arch"):
        prefer = ("timesyncd", "chrony")
    for name in prefer:
        if host.clients.get(name) and host.clients[name].installed:
            return name, False
    return "chrony", True


def _install_step(ctx: AppContext, allow_install: bool) -> PlannedTimeStep:
    from local_ai_infra.distributions import package_manager_for

    if not allow_install:
        raise PrecheckError(
            "no NTP client is installed on this host",
            hint="install one with 'sudo local-ai time apply' or the installer (chrony)",
        )
    distro = distribution(ctx)
    if distro is None:
        raise UnsupportedError("cannot identify the distribution to install chrony")
    manager = package_manager_for(ctx.cmd, distro)
    missing = manager.missing(["chrony"])
    return PlannedTimeStep(
        "install-client",
        f"install chrony ({manager.name}: {', '.join(missing) or 'already installed'})",
        {"client": "chrony", "packages": missing, "argv": manager.install_argv(missing)},
        changes=bool(missing),
    )


def _conflict_steps(
    ctx: AppContext, host: HostTime, client: str, *, installing: bool
) -> list[PlannedTimeStep]:
    steps: list[PlannedTimeStep] = []
    for other in host.active_clients:
        if other == client:
            continue
        unit = _unit_of(host, other)
        if other != "timesyncd" and not ctx.force:
            raise ConflictError(
                f"{CLIENT_LABEL[other]} is active; time.ntp.client asks for {CLIENT_LABEL[client]}",
                hint=f"stop it yourself (systemctl disable --now {unit}), set "
                "time.ntp.client: auto to keep it, or re-run with --force to disable it",
            )
        reason = "installed in its place" if installing else "replaced"
        steps.append(
            PlannedTimeStep(
                "disable-client",
                f"disable {CLIENT_LABEL[other]} ({unit}): {CLIENT_LABEL[client]} {reason}",
                {"client": other, "unit": unit},
            )
        )
    return steps


def _config_step(
    ctx: AppContext, host: HostTime, client: str, servers: tuple[str, ...], unit: str
) -> PlannedTimeStep | None:
    if client == "timesyncd":
        path, content, include, conf = (
            cfg.TIMESYNCD_DROPIN,
            cfg.render_timesyncd(servers),
            False,
            "",
        )
    else:
        layout = cfg.chrony_layout(ctx, host.family)
        path, content = layout.dropin, cfg.render_chrony(servers)
        include, conf = layout.include_needed, layout.conf
    target = ctx.paths.host(path)
    exists = target.is_file()
    if not servers and not exists:
        return PlannedTimeStep(
            "info", f"NTP servers: distribution defaults ({CLIENT_LABEL[client]})", changes=False
        )
    try:
        same = exists and target.read_text("utf-8") == content
    except OSError:
        same = False
    what = ", ".join(servers) if servers else "distribution defaults"
    return PlannedTimeStep(
        "write-config",
        f"NTP servers of {CLIENT_LABEL[client]}: {what} ({path}"
        + (f", include line added to {conf}" if include else "")
        + ")",
        {
            "client": client,
            "path": path,
            "content": content,
            "servers": list(servers),
            "include": include,
            "conf": conf,
            "unit": unit,
            "active": bool(host.clients.get(client) and host.clients[client].active),
        },
        changes=not same,
    )


def _enable_step(host: HostTime, client: str, unit: str, installing: bool) -> PlannedTimeStep:
    info = host.clients.get(client)
    active = bool(info and info.active) and not installing
    enabled = bool(info and info.enabled) and not installing
    label = CLIENT_LABEL[client]
    if client == "timesyncd" and host.ntp_enabled is not True:
        return PlannedTimeStep(
            "enable-client",
            f"enable time synchronization: timedatectl set-ntp true ({label})",
            {"client": client, "unit": unit, "method": "timedatectl"},
        )
    if active and enabled:
        return PlannedTimeStep("info", f"{label} is enabled and active ({unit})", changes=False)
    return PlannedTimeStep(
        "enable-client",
        f"enable and start {label} ({unit})",
        {
            "client": client,
            "unit": unit,
            "method": "systemctl",
            "was_active": active,
            "was_enabled": enabled,
        },
    )


def plan_time(
    ctx: AppContext,
    settings: TimeSettings,
    *,
    host: HostTime | None = None,
    allow_install: bool = True,
) -> list[PlannedTimeStep]:
    """Steps that bring the host to ``settings`` (read-only; see the module docstring)."""
    host = host or probe_host(ctx)
    steps: list[PlannedTimeStep] = []
    if host.tier not in ("tier1", "tier2") or not host.systemd:
        steps.append(
            PlannedTimeStep(
                "info",
                f"{host.distro_id or 'unknown distribution'} ({host.tier or 'unknown tier'}"
                f"{', no systemd' if not host.systemd else ''}): time configuration is "
                "detect-only; set the time zone and NTP with the distribution's tools",
                {"unsupported": True},
                changes=False,
            )
        )
        return steps
    if settings.timezone and settings.timezone != host.timezone:
        steps.append(
            PlannedTimeStep(
                "set-timezone",
                f"time zone: {host.timezone or 'unknown'} -> {settings.timezone}",
                {
                    "zone": settings.timezone,
                    "previous": host.timezone,
                    "method": "timedatectl" if ctx.cmd.which("timedatectl") else "link",
                },
            )
        )
    else:
        steps.append(
            PlannedTimeStep(
                "info", f"time zone: {host.timezone or 'unknown'} (unchanged)", changes=False
            )
        )
    ntp = settings.ntp
    if not ntp.enabled:
        steps.append(
            PlannedTimeStep("info", "NTP is not managed (time.ntp.enabled is false)", changes=False)
        )
        return steps
    if ntp.client == "auto":
        client, install = _choose_client(host)
    else:
        client = ntp.client
        install = not (host.clients.get(client) and host.clients[client].installed)
    if client not in MANAGED_CLIENTS:
        steps.append(
            PlannedTimeStep(
                "info",
                f"{CLIENT_LABEL[client]} is active and kept (operator's choice)",
                changes=False,
                warning=(
                    f"time.ntp.servers is not applied to {CLIENT_LABEL[client]}: configure "
                    "its servers yourself, or set time.ntp.client: chrony"
                )
                if ntp.servers
                else None,
            )
        )
    else:
        if install:
            steps.append(_install_step(ctx, allow_install))
        unit = _unit_of(host, client) if not install else _chrony_unit(host.family)
        steps.extend(_conflict_steps(ctx, host, client, installing=install))
        config = _config_step(ctx, host, client, ntp.servers, unit)
        if config is not None:
            steps.append(config)
        steps.append(_enable_step(host, client, unit, install))
        if (
            config is not None
            and config.kind == "write-config"
            and config.changes
            and config.details["active"]
            and not install
        ):
            steps.append(
                PlannedTimeStep(
                    "restart-client",
                    f"restart {CLIENT_LABEL[client]} ({unit}) to load the servers",
                    {"client": client, "unit": unit},
                )
            )
    steps.append(
        PlannedTimeStep(
            "wait-sync",
            f"wait up to {SYNC_TIMEOUT:.0f} s for synchronization (warning only)",
            {"client": client, "timeout": SYNC_TIMEOUT},
        )
    )
    return steps


# -- apply ----------------------------------------------------------------------------------------
def _backup_path(tx: Transaction, path: Path) -> Path:
    try:
        relative = path.relative_to(tx.paths.root)
    except ValueError:
        relative = Path(str(path).lstrip("/"))
    return tx.paths.backups / tx.op_id / relative


def edit_system_file(ctx: AppContext, tx: Transaction, path: Path, data: bytes) -> bool:
    """Additive edit of a distribution file (``chrony.conf``, ``/etc/timezone``).

    Unlike :meth:`Transaction.write_file` the file is not ours: the caller only appends a
    marked line (or writes the single value the file holds), the rest is kept verbatim, a
    backup is taken and the undo restores it byte for byte (mode and owner kept)."""
    try:
        old = path.read_bytes()
    except FileNotFoundError:
        old = None
    if old == data:
        return False
    if tx.dry_run:
        ctx.console.dry(f"would update {path}")
        return True
    info = path.stat() if old is not None else None
    backup = _backup_path(tx, path)
    if old is not None:
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        os.chmod(backup, 0o600)
    atomic_write(path, data, stat.S_IMODE(info.st_mode) if info else 0o644)
    if info is not None and os.geteuid() == 0:
        os.chown(path, info.st_uid, info.st_gid)

    def undo() -> None:
        if old is None:
            path.unlink(missing_ok=True)
            return
        atomic_write(path, old, stat.S_IMODE(info.st_mode) if info else 0o644)
        if info is not None and os.geteuid() == 0:
            os.chown(path, info.st_uid, info.st_gid)

    tx.on_rollback(f"restore {path}" + (f" (backup {backup})" if old is not None else ""), undo)
    ctx.console.ok(f"updated {path}" + (f" (backup {backup})" if old is not None else ""))
    return True


def _link_localtime(ctx: AppContext, tx: Transaction, zone: str) -> None:
    """Fallback without timedatectl: ``/etc/localtime`` -> ``/usr/share/zoneinfo/<zone>``
    and ``/etc/timezone`` (Debian family) when that file exists."""
    if not is_valid_zone(zone):
        raise UsageError(f"unknown time zone {zone!r}")
    target = f"{ZONEINFO}/{zone}"
    if not ctx.paths.host(target).is_file():
        raise PrecheckError(f"{target} not found", hint="install the tzdata package")
    link = ctx.paths.host("/etc/localtime")
    if tx.dry_run:
        ctx.console.dry(f"would link {link} -> {target}")
    else:
        old_target: str | None = None
        backup: Path | None = None
        if link.is_symlink():
            old_target = os.readlink(link)
        elif link.exists():
            backup = _backup_path(tx, link)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(link, backup)
        tmp = link.with_name(".localtime.local-ai")
        tmp.unlink(missing_ok=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, tmp)
        os.replace(tmp, link)

        def undo() -> None:
            if old_target is not None:
                tmp.unlink(missing_ok=True)
                os.symlink(old_target, tmp)
                os.replace(tmp, link)
            elif backup is not None:
                link.unlink(missing_ok=True)
                shutil.copy2(backup, link)
            else:
                link.unlink(missing_ok=True)

        tx.on_rollback(f"restore {link}", undo)
        ctx.console.ok(f"linked {link} -> {target}")
    timezone_file = ctx.paths.host("/etc/timezone")
    if timezone_file.is_file():
        edit_system_file(ctx, tx, timezone_file, f"{zone}\n".encode())


def _write_config(ctx: AppContext, tx: Transaction, step: PlannedTimeStep) -> bool:
    details = step.details
    client = str(details["client"])
    servers = validate_servers(details.get("servers") or ())
    unit = str(details["unit"])
    if details.get("active") and not tx.dry_run:
        # Registered first so that it runs LAST on rollback, after the files are restored.

        def restart() -> None:
            ctx.cmd.run(["systemctl", "restart", unit], timeout=60)

        tx.on_rollback(f"restart {unit} with the previous configuration", restart)
    if client == "timesyncd":
        path = ctx.paths.host(cfg.TIMESYNCD_DROPIN)
        tx.mkdir(path.parent, mode=0o755)
        return tx.write_file(path, cfg.render_timesyncd(servers).encode(), mode=0o644)
    # chrony: resolved again now (the package may have been installed by a previous step).
    layout = cfg.chrony_layout(ctx, details.get("family") or _family(ctx))
    path = ctx.paths.host(layout.dropin)
    tx.mkdir(path.parent, mode=0o755)
    changed = tx.write_file(path, cfg.render_chrony(servers).encode(), mode=0o644)
    if layout.include_needed:
        conf = ctx.paths.host(layout.conf)
        if not conf.is_file():
            raise PrecheckError(f"{layout.conf} not found: is chrony installed?")
        text = conf.read_text("utf-8")
        changed = (
            edit_system_file(ctx, tx, conf, cfg.with_include(text, layout.dropin).encode())
            or changed
        )
    return changed


def _family(ctx: AppContext) -> str | None:
    distro = distribution(ctx)
    return distro.family.value if distro else None


def wait_for_sync(
    ctx: AppContext,
    client: str | None,
    *,
    timeout: float = SYNC_TIMEOUT,
    interval: float = SYNC_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Poll the client until synchronized or ``timeout``; a warning (not an error) after."""
    deadline = clock() + max(timeout, 0.0)
    while True:
        sample = read_sample(ctx, client, timedatectl_show(ctx))
        if sample.synchronized:
            ctx.console.ok(
                "clock synchronized"
                + (f" with {sample.source}" if sample.source else "")
                + (f" (offset {sample.offset_ms:+.3f} ms)" if sample.offset_ms is not None else "")
            )
            return True
        if clock() >= deadline:
            ctx.console.warn(
                f"the clock is not synchronized yet after {timeout:.0f} s: this is normal right "
                "after a change (first poll, DNS, firewall); check later with 'local-ai time "
                "status' (outbound UDP 123 must be allowed)"
            )
            return False
        sleep(interval)


def apply_time(
    ctx: AppContext,
    tx: Transaction,
    plan: Sequence[PlannedTimeStep],
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    sync_timeout: float | None = None,
) -> None:
    """Execute ``plan`` inside ``tx`` (every change journaled and undoable)."""
    changed: dict[str, bool] = {}
    for step in plan:
        if step.warning:
            ctx.console.warn(step.warning)
        if not step.changes:
            ctx.console.skip(step.description)
            continue
        d = step.details
        ctx.console.step(step.description)
        if step.kind == "set-timezone":
            zone = str(d["zone"])
            if not is_valid_zone(zone):
                raise UsageError(f"unknown time zone {zone!r}")
            previous = d.get("previous")
            if d.get("method") == "link":
                _link_localtime(ctx, tx, zone)
            else:
                tx.run(
                    ["timedatectl", "set-timezone", zone],
                    undo=["timedatectl", "set-timezone", str(previous)]
                    if previous and is_valid_zone(str(previous))
                    else None,
                    description=f"set the time zone to {zone}",
                    timeout=60,
                )
        elif step.kind == "install-client":
            for argv in d.get("argv") or []:
                tx.run(argv, description=f"install {d['client']} (not undone)", timeout=1800,
                       hint="check the package repositories and network")  # fmt: skip
        elif step.kind == "disable-client":
            unit = str(d["unit"])
            tx.run(["systemctl", "disable", "--now", unit],
                   undo=["systemctl", "enable", "--now", unit], timeout=120)  # fmt: skip
        elif step.kind == "write-config":
            changed[str(d["client"])] = _write_config(ctx, tx, step)
        elif step.kind == "enable-client":
            unit = str(d["unit"])
            if d.get("method") == "timedatectl":
                tx.run(["timedatectl", "set-ntp", "true"],
                       undo=["timedatectl", "set-ntp", "false"], timeout=60)  # fmt: skip
            else:
                undo = (
                    ["systemctl", "disable", "--now", unit]
                    if not d.get("was_active") and not d.get("was_enabled")
                    else None
                )
                tx.run(["systemctl", "enable", "--now", unit], undo=undo, timeout=120)
        elif step.kind == "restart-client":
            if changed.get(str(d["client"]), True):
                tx.run(["systemctl", "restart", str(d["unit"])], timeout=120)
            else:
                ctx.console.skip(f"{d['unit']}: configuration unchanged, no restart")
        elif step.kind == "wait-sync":
            if ctx.dry_run:
                ctx.console.dry("would wait for the clock to synchronize")
                continue
            timeout = (
                float(d.get("timeout", SYNC_TIMEOUT)) if sync_timeout is None else sync_timeout
            )
            wait_for_sync(ctx, d.get("client"), timeout=timeout, sleep=sleep, clock=clock)


# -- verify and status ----------------------------------------------------------------------------
def verify_time(
    ctx: AppContext,
    *,
    host: HostTime | None = None,
    settings: TimeSettings | None = None,
) -> list[TimeCheck]:
    """Read-only checks for the doctor, the installer and the console."""
    host = host or probe_host(ctx)
    settings = settings or time_settings(ctx)
    checks: list[TimeCheck] = []
    if host.timezone is None:
        checks.append(TimeCheck("timezone", "warn", "the time zone of the host is unknown",
                                "sudo local-ai time set-timezone <Region/City>"))  # fmt: skip
    elif settings.timezone and settings.timezone != host.timezone:
        checks.append(
            TimeCheck(
                "timezone",
                "warn",
                f"time.timezone is {settings.timezone} but the host uses {host.timezone}",
                f"sudo local-ai time set-timezone {settings.timezone}",
            )
        )
    else:
        checks.append(TimeCheck("timezone", "ok", f"time zone {host.timezone}"))
    active = host.active_clients
    if not active:
        checks.append(
            TimeCheck(
                "ntp-client",
                "warn",
                "no NTP client is active: the clock drifts (TLS, TOTP codes, logs and "
                "certificates depend on it)",
                "sudo local-ai time apply (installs or enables chrony/systemd-timesyncd)",
            )
        )
    elif len(active) > 1:
        checks.append(
            TimeCheck(
                "ntp-client",
                "warn",
                f"several NTP clients are active: {', '.join(CLIENT_LABEL[a] for a in active)}",
                "keep one (systemctl disable --now <unit> for the others)",
            )
        )
    else:
        checks.append(TimeCheck("ntp-client", "ok", f"NTP client {CLIENT_LABEL[active[0]]}"))
    synced = host.synchronized
    if synced is True:
        checks.append(
            TimeCheck(
                "sync",
                "ok",
                "clock synchronized"
                + (f" with {host.sample.source}" if host.sample.source else ""),
            )
        )
    elif synced is False:
        checks.append(
            TimeCheck(
                "sync",
                "warn",
                "the clock is not synchronized",
                "local-ai time status; check that outbound UDP 123 is allowed and the servers "
                "resolve",
            )
        )
    else:
        checks.append(TimeCheck("sync", "info", "synchronization state unknown"))
    offset = host.sample.offset_ms
    limit = settings.ntp.max_offset_ms
    if offset is not None:
        if abs(offset) > limit:
            checks.append(
                TimeCheck(
                    "offset",
                    "warn",
                    f"clock offset {offset:+.3f} ms exceeds {limit:g} ms",
                    "chrony steps a large offset at start only: 'sudo local-ai time sync-now'",
                )
            )
        else:
            checks.append(TimeCheck("offset", "ok", f"clock offset {offset:+.3f} ms"))
    if host.local_rtc:
        checks.append(
            TimeCheck(
                "rtc",
                "warn",
                "the hardware clock (RTC) is kept in local time: DST changes and dual boot "
                "corrupt it",
                "sudo timedatectl set-local-rtc 0",
            )
        )
    if settings.ntp.enabled and settings.ntp.servers and host.active_client in MANAGED_CLIENTS:
        configured = cfg.current_servers(ctx, host.active_client, host.family)
        if configured != list(settings.ntp.servers):
            checks.append(
                TimeCheck(
                    "servers",
                    "warn",
                    f"time.ntp.servers ({', '.join(settings.ntp.servers)}) differ from the "
                    f"configured servers ({', '.join(configured) or 'defaults'})",
                    "sudo local-ai time apply",
                )
            )
    return checks


def time_status(
    ctx: AppContext,
    *,
    host: HostTime | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    """JSON-serializable status for the doctor, the console, the chat and ``time status``."""
    host = host or probe_host(ctx)
    settings = time_settings(ctx)
    moment = now or dt.datetime.now(dt.UTC)
    checks = verify_time(ctx, host=host, settings=settings)
    client = host.active_client
    return {
        "utc_time": moment.astimezone(dt.UTC).isoformat(timespec="seconds"),
        "timezone": {**zone_details(host.timezone, moment), "source": host.tz_source},
        "configured_timezone": settings.timezone,
        "display": settings.display,
        "rtc_local": host.local_rtc,
        "ntp": {
            "managed": settings.ntp.enabled,
            "client": client,
            "client_label": CLIENT_LABEL.get(client or ""),
            "unit": host.clients[client].unit if client and client in host.clients else None,
            "enabled": host.ntp_enabled,
            "can_ntp": host.can_ntp,
            "synchronized": host.synchronized,
            "offset_ms": host.sample.offset_ms,
            "max_offset_ms": settings.ntp.max_offset_ms,
            "stratum": host.sample.stratum,
            "source": host.sample.source,
            "last_sync": host.sample.last_sync,
            "poll_s": host.sample.poll_s,
            "leap": host.sample.leap,
            "sources": [s.to_dict() for s in host.sample.sources],
            "configured_servers": list(settings.ntp.servers),
            "servers": cfg.current_servers(ctx, client, host.family),
            "clients": {k: v.to_dict() for k, v in host.clients.items()},
        },
        "distro": {"id": host.distro_id, "family": host.family, "tier": host.tier},
        "checks": [c.to_dict() for c in checks],
        "warnings": [c.message for c in checks if c.status in ("warn", "fail")],
    }


# -- one-shot changes (CLI, console bridge) -----------------------------------------------------
def _persist(ctx: AppContext, tx: Transaction, values: dict[str, Any]) -> None:
    """Record the new values in config.yaml when it exists, so that a later ``install``
    keeps them. A config.yaml edited by hand is left alone (warning)."""
    from local_ai_infra import configstore

    path = ctx.config_file or ctx.paths.config_file
    if not path.is_file():
        return
    try:
        for key, value in values.items():
            files = configstore.with_key(ctx, key, value)
            tx.write_file(path, str(files[configstore.CONFIG]).encode(), mode=0o640)
    except ConflictError as exc:
        ctx.console.warn(f"{path} not updated ({exc.message}): set {', '.join(values)} there")
    except (LocalAIError, OSError) as exc:
        ctx.console.warn(f"{path} not updated: {exc}")


def change_time(
    ctx: AppContext,
    *,
    timezone: str | None = None,
    servers: Sequence[str] | None = None,
    default_servers: bool = False,
    allow_install: bool = True,
    sleep: Callable[[float], None] = time.sleep,
    sync_timeout: float | None = None,
) -> dict[str, Any]:
    """Change the time zone and/or the NTP servers now (root). Returns a JSON summary."""
    if timezone is None and servers is None and not default_servers:
        raise UsageError("nothing to change: give a time zone or NTP servers")
    if servers and default_servers:
        raise UsageError("give NTP servers or ask for the defaults, not both")
    try:
        zone = validate_zone(timezone) if timezone is not None else None
        chosen = () if default_servers else validate_servers(list(servers or ()))
    except ValueError as exc:
        raise UsageError(str(exc)) from exc
    if servers is not None and not default_servers and not chosen:
        raise UsageError("no NTP server given", hint="--server NAME (repeat) or --default")
    base = time_settings(ctx)
    ntp_change = servers is not None or default_servers
    settings = TimeSettings(
        timezone=zone,
        ntp=NtpSettings(
            enabled=ntp_change,
            servers=chosen,
            client=base.ntp.client,
            max_offset_ms=base.ntp.max_offset_ms,
        ),
        display=base.display,
    )
    host = probe_host(ctx)
    plan = plan_time(ctx, settings, host=host, allow_install=allow_install)
    if any(s.details.get("unsupported") for s in plan):
        raise UnsupportedError(plan[0].description)
    if ntp_change and host.active_client and host.active_client not in MANAGED_CLIENTS:
        raise UnsupportedError(
            f"{CLIENT_LABEL[host.active_client]} is active: its servers are not managed by "
            "local-ai",
            hint="edit its configuration, or switch to chrony (time.ntp.client: chrony, "
            "then 'sudo local-ai --force time apply')",
        )
    if not ntp_change:
        plan = [s for s in plan if s.kind != "info" or s.details.get("unsupported")]
    values: dict[str, Any] = {}
    if zone is not None:
        values["time.timezone"] = zone
    if ntp_change:
        values["time.ntp.servers"] = list(chosen)
    with ctx.transaction("time") as tx:
        apply_time(ctx, tx, plan, sleep=sleep, sync_timeout=sync_timeout)
        if not ctx.dry_run:
            _persist(ctx, tx, values)
        op_id = tx.op_id
    return {
        "ok": True,
        "op_id": op_id,
        "timezone": zone,
        "servers": list(chosen) if ntp_change else None,
        "steps": [s.to_dict() for s in plan],
    }


def sync_now(ctx: AppContext) -> dict[str, Any]:
    """Step the clock now when the client supports it (root, after confirmation)."""
    host = probe_host(ctx)
    client = host.active_client
    if client == "chrony":
        ctx.confirm("step the system clock now (chronyc makestep)? Running programs may see "
                    "a time jump")  # fmt: skip
        ctx.cmd.run(["chronyc", "makestep"], timeout=30)
        return {"ok": True, "client": client, "action": "chronyc makestep"}
    if client == "timesyncd":
        unit = _unit_of(host, client)
        ctx.confirm(f"restart {unit} to synchronize now?")
        ctx.cmd.run(["systemctl", "restart", unit], timeout=60)
        return {"ok": True, "client": client, "action": f"systemctl restart {unit}"}
    raise UnsupportedError(
        "immediate synchronization is not supported with "
        + CLIENT_LABEL.get(client or "", "no NTP client"),
        hint="chrony: chronyc makestep; ntpd: restart it (ntpd -g steps at start)",
    )


__all__ = [
    "apply_time",
    "change_time",
    "edit_system_file",
    "plan_time",
    "sync_now",
    "time_settings",
    "time_status",
    "verify_time",
    "wait_for_sync",
]
