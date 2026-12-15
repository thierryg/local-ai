"""Read-only detection of the firewall manager that is active on the host.

Probes (none of them changes anything; most need root to see the kernel ruleset, so without
root the result is marked *uncertain* and based on service state and configuration files):

=============  =====================================================================
Manager        Active when
=============  =====================================================================
firewalld      ``systemctl is-active firewalld`` = active, or ``firewall-cmd --state``
               = running
ufw            ``ufw status`` = ``Status: active`` (root), else ``ENABLED=yes`` in
               ``/etc/ufw/ufw.conf`` (what ``ufw-init`` reads at boot)
nftables       ``nft list ruleset`` holds a native table owned by nobody we know
               (not firewalld, not the iptables-nft compatibility tables, not a
               container/VM network, not ours), or ``nftables.service`` is active
iptables       rules in ``iptables-legacy-save``/``ip6tables-legacy-save``, or
               ``iptables-save`` rules outside the chains of ufw, firewalld, Docker,
               Podman, libvirt, fail2ban and ours, or ``iptables.service`` /
               ``netfilter-persistent.service`` is active
=============  =====================================================================

The service list comes from :data:`local_ai_infra.hardware.osinfo.FIREWALL_UNITS`, the same
read-only probe the machine sheet uses (``local-ai system inventory``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError, UnsupportedError
from local_ai_infra.distributions import Distribution, Family, detect_distribution
from local_ai_infra.hardware.hostfs import ProbeEnv
from local_ai_infra.hardware.osinfo import FIREWALL_UNITS

MANAGERS = ("firewalld", "ufw", "nftables", "iptables")
NFT_TABLE = "local_ai"
IPT_CHAIN = "LOCAL-AI"
IPT_OUT_CHAIN = "LOCAL-AI-OUT"

# nftables tables that do not make "nftables" a manager of its own.
_IPTABLES_NFT_TABLES = {"filter", "nat", "mangle", "raw", "security", "broute"}
_OWNED_NFT_TABLES = {
    ("inet", "firewalld"): "firewalld",
    ("ip", "firewalld"): "firewalld",
    ("ip6", "firewalld"): "firewalld",
    ("inet", NFT_TABLE): "local-ai",
}
_NETWORK_NFT_TABLES = re.compile(
    r"^(netavark|podman|docker.*|libvirt.*|lxd|incus|cni.*|kube.*|cilium.*|calico.*|tailscale.*|"
    r"nm-.*|crowdsec.*|fail2ban.*|f2b.*|sshguard)$"
)
# iptables chains that belong to another tool (not an operator ruleset).
_FOREIGN_CHAINS = re.compile(
    r"^(ufw6?-.*|DOCKER.*|CNI-.*|NETAVARK.*|PODMAN.*|LIBVIRT_.*|f2b-.*|fail2ban-.*|"
    r"sshguard|KUBE-.*|cali-.*|ts-.*|LOCAL-AI.*|"
    r"(INPUT|FORWARD|OUTPUT|PREROUTING|POSTROUTING)_(direct|ZONES.*)|"
    r"(IN|FWDI|FWDO|FWD|PRE|POST)_.*)$"
)


@dataclass
class ManagerState:
    name: str
    installed: bool = False
    active: bool = False
    certain: bool = True
    """False when the decision relies on service state/files because the probe needs root."""
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "installed": self.installed,
            "active": self.active,
            "certain": self.certain,
            "evidence": self.evidence,
        }


@dataclass
class FirewallFacts:
    distro: Distribution | None
    managers: dict[str, ManagerState]
    root: bool
    systemd: bool
    ours: list[str] = field(default_factory=list)
    """local-ai objects already present (table, chains, rules, service definitions)."""
    containers: list[str] = field(default_factory=list)
    """Container engines with their own netfilter chains (Docker, Podman)."""
    nft_foreign_input_drop: list[str] = field(default_factory=list)
    """Other nftables base chains on the input hook with a drop policy (accept cannot win)."""

    @property
    def active(self) -> list[str]:
        return [m.name for m in self.managers.values() if m.active]

    @property
    def nixos(self) -> bool:
        return self.distro is not None and self.distro.family is Family.NIXOS

    def to_dict(self) -> dict[str, Any]:
        return {
            "distribution": self.distro.pretty_name if self.distro else None,
            "family": self.distro.family.value if self.distro else None,
            "root": self.root,
            "systemd": self.systemd,
            "active": self.active,
            "managers": {k: v.to_dict() for k, v in self.managers.items()},
            "local_ai_objects": self.ours,
            "containers": self.containers,
            "nft_foreign_input_drop": self.nft_foreign_input_drop,
            "default_manager": default_manager(self)[0],
            "support": default_manager(self)[1],
        }


# -- distribution defaults (docs/research/distributions.md §2, verified 2026-12-15) ----------
def default_manager(facts: FirewallFacts) -> tuple[str | None, str]:
    """(manager to enable when none is active, support statement)."""
    distro = facts.distro
    family = distro.family if distro else Family.UNKNOWN
    if family is Family.NIXOS:
        return None, "advice only: NixOS generates the firewall from networking.firewall"
    if family in (Family.REDHAT, Family.SUSE):
        # RHEL/rebuilds/Fedora ship firewalld enabled; openSUSE Leap 16 / SLES 16 too (§2.6).
        return "firewalld", "supported (distribution default: firewalld)"
    if distro is not None and distro.id in ("ubuntu", "linuxmint"):
        if facts.managers["ufw"].installed:
            return "ufw", "supported (distribution default: ufw, installed but inactive)"
        return "nftables", "supported (ufw not installed: native nftables table)"
    if family in (Family.DEBIAN, Family.ARCH):
        return "nftables", "supported (no manager enabled by default: native nftables table)"
    if family is Family.ALPINE:
        return "nftables", (
            "best effort: rules applied by nft, OpenRC boot persistence not managed, "
            "automatic rollback needs util-linux setsid (awall is not driven)"
        )
    if family is Family.GENTOO:
        return "nftables", "best effort: rules applied by nft; boot persistence only with systemd"
    return "nftables", "best effort: unknown distribution, native nftables table"


# -- probes ---------------------------------------------------------------------------------
def _is_active(env: ProbeEnv, unit: str, systemd: bool) -> bool:
    if not systemd:
        return False
    res = env.run(["systemctl", "is-active", unit])
    return res is not None and res.stdout.strip() == "active"


def _firewalld(env: ProbeEnv, systemd: bool) -> ManagerState:
    state = ManagerState("firewalld", installed=env.has_program("firewall-cmd"))
    if _is_active(env, "firewalld", systemd):
        state.active = True
        state.evidence.append("firewalld.service is active")
    if state.installed and not state.active:
        res = env.run(["firewall-cmd", "--state"])
        if res is not None and res.stdout.strip() == "running":
            state.active = True
            state.evidence.append("firewall-cmd --state: running")
    return state


def _ufw(env: ProbeEnv, systemd: bool) -> ManagerState:
    state = ManagerState("ufw", installed=env.has_program("ufw"))
    if not state.installed:
        return state
    res = env.run(["ufw", "status"]) if env.is_root else None
    if res is not None and res.ok:
        state.active = "Status: active" in res.stdout
        state.evidence.append(f"ufw status: {'active' if state.active else 'inactive'}")
        return state
    state.certain = False
    conf = env.read("/etc/ufw/ufw.conf") or ""
    if re.search(r"^\s*ENABLED\s*=\s*yes\b", conf, re.MULTILINE):
        state.active = True
        state.evidence.append("ENABLED=yes in /etc/ufw/ufw.conf (ufw status needs root)")
    elif conf:
        state.evidence.append("ENABLED=no in /etc/ufw/ufw.conf")
    if _is_active(env, "ufw", systemd):
        # oneshot unit: active (exited) even when ufw.conf says ENABLED=no
        state.evidence.append("ufw.service active (oneshot, not proof of filtering)")
    return state


def parse_nft_tables(ruleset: str) -> list[tuple[str, str]]:
    return re.findall(r"^table\s+(\S+)\s+(\S+)\s*\{", ruleset, re.MULTILINE)


def nft_input_drop_chains(ruleset: str) -> list[str]:
    """``family table/chain`` of base chains hooked on input with ``policy drop``."""
    found: list[str] = []
    table = ""
    chain = ""
    for line in ruleset.splitlines():
        stripped = line.strip()
        match = re.match(r"^table\s+(\S+)\s+(\S+)", stripped)
        if match:
            table = f"{match.group(1)} {match.group(2)}"
            continue
        match = re.match(r"^chain\s+(\S+)", stripped)
        if match:
            chain = match.group(1)
            continue
        if "hook input" in stripped and "policy drop" in stripped:
            found.append(f"{table}/{chain}")
    return found


def _nftables(env: ProbeEnv, systemd: bool, facts: FirewallFacts) -> ManagerState:
    state = ManagerState("nftables", installed=env.has_program("nft"))
    if not state.installed:
        return state
    res = env.run(["nft", "list", "ruleset"]) if env.is_root else None
    if res is not None and res.ok:
        for family, name in parse_nft_tables(res.stdout):
            owner = _OWNED_NFT_TABLES.get((family, name))
            if owner == "local-ai":
                facts.ours.append(f"nft table {family} {name}")
                continue
            if owner is not None:
                continue
            if family in ("ip", "ip6", "arp", "bridge") and name in _IPTABLES_NFT_TABLES:
                continue  # iptables-nft compatibility table (judged by the iptables probe)
            if _NETWORK_NFT_TABLES.match(name):
                continue
            state.active = True
            state.evidence.append(f"native table {family} {name}")
        facts.nft_foreign_input_drop = [
            c for c in nft_input_drop_chains(res.stdout) if not c.startswith(f"inet {NFT_TABLE}/")
        ]
    else:
        state.certain = False
    if _is_active(env, "nftables", systemd):
        state.active = True
        state.evidence.append("nftables.service is active")
    return state


def _rules_outside_known_chains(save: str) -> list[str]:
    rules = []
    for line in save.splitlines():
        if line.startswith(":") and re.match(r"^:(INPUT|FORWARD|OUTPUT) (DROP|REJECT)", line):
            rules.append(line)
            continue
        if not line.startswith("-A "):
            continue
        parts = line.split()
        chain = parts[1]
        target = parts[parts.index("-j") + 1] if "-j" in parts else ""
        if _FOREIGN_CHAINS.match(chain) or _FOREIGN_CHAINS.match(target):
            continue
        rules.append(line)
    return rules


def _iptables(env: ProbeEnv, systemd: bool, facts: FirewallFacts, ufw: bool) -> ManagerState:
    state = ManagerState("iptables", installed=env.has_program("iptables"))
    if not state.installed:
        return state
    if not env.is_root:
        state.certain = False
    for unit in (*(u for u in FIREWALL_UNITS if u in ("iptables", "netfilter-persistent")),
                 "ip6tables"):  # fmt: skip
        if _is_active(env, unit, systemd):
            state.active = True
            state.evidence.append(f"{unit}.service is active")
    if not env.is_root:
        return state
    for tool in (
        "iptables-legacy-save",
        "ip6tables-legacy-save",
        "iptables-save",
        "ip6tables-save",
    ):
        if not env.has_program(tool):
            continue
        res = env.run([tool, "-t", "filter"])
        if res is None or not res.ok:
            continue
        if f":{IPT_CHAIN} " in res.stdout and f"{tool}: chain {IPT_CHAIN}" not in facts.ours:
            facts.ours.append(f"{tool}: chain {IPT_CHAIN}")
        if ufw and "legacy" not in tool:
            continue  # ufw drives iptables(-nft): its rules are ufw's
        foreign = _rules_outside_known_chains(res.stdout)
        if foreign:
            state.active = True
            state.evidence.append(f"{tool}: {len(foreign)} rule(s) outside known chains")
    return state


def _containers(env: ProbeEnv, systemd: bool) -> list[str]:
    found = []
    for engine, unit in (("docker", "docker"), ("podman", "podman")):
        # Podman is daemonless: installed means its netfilter rules may exist.
        if env.has_program(engine) and (engine == "podman" or _is_active(env, unit, systemd)):
            found.append(engine)
    return found


def detect_firewall(ctx: AppContext) -> FirewallFacts:
    """Probe the host (read-only) and return what is active."""
    env = ProbeEnv.from_context(ctx)
    try:
        distro: Distribution | None = detect_distribution(ctx.paths.os_release)
    except UnsupportedError:
        distro = None
    systemd = env.exists("/run/systemd/system") and env.has_program("systemctl")
    facts = FirewallFacts(distro=distro, managers={}, root=env.is_root, systemd=systemd)
    facts.managers["firewalld"] = _firewalld(env, systemd)
    facts.managers["ufw"] = _ufw(env, systemd)
    facts.managers["nftables"] = _nftables(env, systemd, facts)
    facts.managers["iptables"] = _iptables(env, systemd, facts, ufw=facts.managers["ufw"].active)
    facts.containers = _containers(env, systemd)
    _ours_on_disk(ctx, facts)
    return facts


def _ours_on_disk(ctx: AppContext, facts: FirewallFacts) -> None:
    services = ctx.paths.host("/etc/firewalld/services")
    if services.is_dir():
        facts.ours += [
            f"firewalld service {p.stem}" for p in sorted(services.glob("local-ai-*.xml"))
        ]
    unit = ctx.paths.systemd_units / "local-ai-firewall.service"
    if unit.exists():
        facts.ours.append(f"unit {unit.name}")
    for rules in ("user.rules", "user6.rules"):
        path = ctx.paths.host(f"/etc/ufw/{rules}")
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        # ufw stores rule comments hex-encoded: "local-ai" = 6c6f63616c2d6169.
        count = len(re.findall(r"^### tuple ###.* comment=6c6f63616c2d6169", text, re.MULTILINE))
        if count:
            facts.ours.append(f"ufw {rules}: {count} local-ai rule(s)")


def choose_backend(facts: FirewallFacts, wanted: str = "auto") -> tuple[str, bool]:
    """(backend, enable) where ``enable`` means no manager is active and one must be enabled.

    Raises :class:`ConflictError` when several managers are active or when ``wanted`` names a
    manager other than the active one (two managers would fight over the same packets).
    """
    active = facts.active
    if len(active) > 1:
        details = "; ".join(
            f"{name}: {', '.join(facts.managers[name].evidence) or 'active'}" for name in active
        )
        raise ConflictError(
            f"several firewall managers are active ({', '.join(active)}): {details}",
            hint="keep exactly one (e.g. 'systemctl disable --now nftables' when ufw or "
            "firewalld owns the rules); local-ai never disables or flushes a manager itself",
        )
    if active:
        current = active[0]
        if wanted not in ("auto", current):
            raise ConflictError(
                f"firewall.backend={wanted} but {current} is the active manager",
                hint=f"set firewall.backend: auto (or {current}); local-ai never runs a second, "
                "competing firewall manager",
            )
        return current, False
    if facts.nixos:
        return "nixos", False
    if wanted != "auto":
        return wanted, True
    manager, _ = default_manager(facts)
    return manager or "nftables", True


__all__ = [
    "IPT_CHAIN",
    "IPT_OUT_CHAIN",
    "MANAGERS",
    "NFT_TABLE",
    "FirewallFacts",
    "ManagerState",
    "choose_backend",
    "default_manager",
    "detect_firewall",
    "nft_input_drop_chains",
    "parse_nft_tables",
]
