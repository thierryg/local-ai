"""SSH brute-force protection: a fail2ban ``sshd`` jail managed by local-ai.

The host firewall already rate-limits new SSH connections per source (``ssh_rate_limit``);
fail2ban adds what a rate limit cannot: it reads the authentication failures of ``sshd``
from the systemd journal and bans the offending address for a while, longer at each new
offence (``bantime.increment``), up to ``ban_time_max``.

Everything local-ai writes is one file, ``/etc/fail2ban/jail.d/local-ai.conf`` (journaled,
backed up, removed on rollback); the distribution's ``jail.conf`` and the operator's other
``jail.d`` files are never touched. The ban action follows the active firewall manager
(ufw, firewalld, nftables, iptables) so bans land in the same rule set local-ai manages.

Anti-lockout: loopback, the source addresses of the SSH sessions open while the installer
runs (``firewall/ssh.py``), ``firewall.ssh_sources`` and ``firewall.ssh_guard.ignore_sources``
are never banned. A whole LAN is deliberately not ignored by default: an attacker on the LAN
would then never be banned.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.settings.firewall import SshGuardSettings

JAIL_FILE = "/etc/fail2ban/jail.d/local-ai.conf"
UNIT = "fail2ban.service"
LOGICAL_PACKAGE = "fail2ban"

# firewall manager -> fail2ban ban action (action.d/ of fail2ban >= 0.11).
BANACTIONS = {
    "ufw": "ufw",
    "firewalld": "firewallcmd-rich-rules",
    "nftables": "nftables-multiport",
    "iptables": "iptables-multiport",
}
DEFAULT_BANACTION = "nftables-multiport"

# sshd logs as sshd (OpenSSH < 9.8) or sshd-session (>= 9.8), in ssh.service (Debian,
# Ubuntu) or sshd.service (Fedora, RHEL, SUSE, Arch): match them all ("+" = or).
JOURNALMATCH = (
    "_SYSTEMD_UNIT=sshd.service + _SYSTEMD_UNIT=ssh.service + _COMM=sshd + _COMM=sshd-session"
)
LOOPBACK = ("127.0.0.1/8", "::1")


@dataclass(frozen=True)
class SshGuardPlan:
    enabled: bool
    skipped: str | None = None
    """Why nothing is applied (disabled, no systemd...)."""
    banaction: str = DEFAULT_BANACTION
    ports: tuple[int, ...] = (22,)
    ignore: tuple[str, ...] = LOOPBACK
    jail: str = ""
    notes: tuple[str, ...] = field(default=())

    def summary(self) -> str:
        if self.skipped:
            return f"SSH brute-force protection skipped: {self.skipped}"
        return (
            f"fail2ban sshd jail on port(s) {', '.join(map(str, self.ports))}, "
            f"ban action {self.banaction}; never banned: {', '.join(self.ignore)}"
        )


def banaction_for(backend: str | None) -> str:
    return BANACTIONS.get((backend or "").lower(), DEFAULT_BANACTION)


def render_jail(
    settings: SshGuardSettings,
    *,
    ports: Sequence[int],
    ignore: Sequence[str],
    banaction: str,
) -> str:
    """Content of ``/etc/fail2ban/jail.d/local-ai.conf``."""
    port_list = ",".join(str(p) for p in ports) or "ssh"
    return (
        "# Managed by local-ai-infra (local-ai install): SSH brute-force protection.\n"
        "# Changes are overwritten; set firewall.ssh_guard in /etc/local-ai/config.yaml.\n"
        "# Docs: docs/administration/firewall.md (SSH brute-force protection).\n"
        "\n"
        "[DEFAULT]\n"
        f"ignoreip = {' '.join(ignore)}\n"
        f"banaction = {banaction}\n"
        f"bantime = {settings.ban_time}\n"
        "bantime.increment = true\n"
        "bantime.factor = 2\n"
        f"bantime.maxtime = {settings.ban_time_max}\n"
        f"findtime = {settings.find_time}\n"
        f"maxretry = {settings.max_retry}\n"
        "\n"
        "[sshd]\n"
        "enabled = true\n"
        "mode = aggressive\n"
        f"port = {port_list}\n"
        "backend = systemd\n"
        f"journalmatch = {JOURNALMATCH}\n"
    )


def plan_ssh_guard(
    ctx: AppContext,
    *,
    backend: str | None,
    ssh_ports: Sequence[int] = (),
    sessions: Sequence[str] = (),
) -> SshGuardPlan:
    """What the installer would write; never mutates anything."""
    settings = ctx.settings.firewall.ssh_guard
    if not settings.enabled:
        return SshGuardPlan(False, "firewall.ssh_guard.enabled is false")
    if ctx.cmd.which("systemctl") is None:
        return SshGuardPlan(False, "no systemd (the jail reads the systemd journal)")
    ignore = tuple(
        dict.fromkeys(
            (*LOOPBACK, *sessions, *ctx.settings.firewall.ssh_sources, *settings.ignore_sources)
        )
    )
    ports = tuple(dict.fromkeys(ssh_ports)) or (22,)
    banaction = banaction_for(backend)
    notes = []
    if sessions:
        notes.append(f"current SSH session(s) never banned: {', '.join(sessions)}")
    jail = render_jail(settings, ports=ports, ignore=ignore, banaction=banaction)
    return SshGuardPlan(True, None, banaction, ports, ignore, jail, tuple(notes))


def apply_ssh_guard(ctx: AppContext, tx: Transaction, plan: SshGuardPlan) -> bool:
    """Write the jail, validate it, (re)start fail2ban. The package is installed by the
    caller (``fail2ban`` logical package). Returns ``True`` when something changed."""
    if not plan.enabled:
        return False
    if not ctx.dry_run and ctx.cmd.which("fail2ban-client") is None:
        # --skip-packages, or a package repository without fail2ban (RHEL without EPEL).
        ctx.console.warn(
            "SSH brute-force protection skipped: fail2ban is not installed "
            "(install the fail2ban package, then re-run 'local-ai install')"
        )
        return False
    path = ctx.paths.host(JAIL_FILE)
    run = ctx.cmd.run
    was_enabled = run(["systemctl", "is-enabled", UNIT], mutating=False, check=False).ok
    was_active = run(["systemctl", "is-active", UNIT], mutating=False, check=False).ok
    data = plan.jail.encode()
    differs = not path.is_file() or path.read_bytes() != data
    if not ctx.dry_run and differs:
        path.parent.mkdir(parents=True, exist_ok=True)

        # Registered first, so it runs last on rollback: after the jail file is restored
        # (or removed), fail2ban reloads the previous configuration.
        def reload_previous() -> None:
            run(["systemctl", "try-restart", UNIT], check=False)

        tx.on_rollback(f"restart {UNIT} with the previous jails", reload_previous)
    changed = tx.write_file(path, data, mode=0o644)
    if ctx.dry_run:
        return changed
    test = run(["fail2ban-client", "-t"], mutating=False, check=False)
    if not test.ok:
        raise LocalAIError(
            "fail2ban rejected the configuration: " + (test.stderr or test.stdout).strip()[:300],
            hint=f"check {JAIL_FILE} and the jail.d files ('fail2ban-client -t')",
        )
    if not was_enabled:
        tx.run(["systemctl", "enable", UNIT], undo=["systemctl", "disable", UNIT],
               description=f"enable {UNIT}")  # fmt: skip
    if changed or not was_active:
        tx.run(
            ["systemctl", "restart", UNIT],
            undo=None if was_active else ["systemctl", "stop", UNIT],
            description=f"restart {UNIT} (sshd jail)",
        )
    return changed or not was_enabled or not was_active


def verify_ssh_guard(ctx: AppContext, plan: SshGuardPlan) -> list[str]:
    """Post-check: the sshd jail is loaded. Returns failure messages."""
    if not plan.enabled or ctx.dry_run:
        return []
    result = ctx.cmd.run(["fail2ban-client", "status", "sshd"], mutating=False, check=False)
    if result.ok:
        return []
    detail = (result.stderr or result.stdout).strip().splitlines()
    return [f"fail2ban sshd jail not running ({detail[0] if detail else 'no answer'})"]
