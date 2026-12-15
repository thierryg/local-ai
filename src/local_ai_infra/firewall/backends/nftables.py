"""nftables backend: one dedicated table ``inet local_ai`` (IPv4 + IPv6 in one ruleset).

nftables semantics that drive the design (wiki.nftables.org, "Netfilter hooks" and
"Configuring chains", verified 2026-12-15):

* every base chain registered on a hook sees the packet, in ascending priority order;
* ``drop`` is final: a drop in *any* table drops the packet;
* ``accept`` only ends the current base chain: the packet still traverses the base chains of
  the other tables (firewalld, iptables-nft/ufw, an operator table) and any of them may drop it.

Consequences: our ``input`` chain (priority ``filter - 10``, so it runs before firewalld and
iptables-nft at ``filter``/``filter + 10`` and logs first) can always *restrict* (drop internal
ports, drop non-allowed sources of the exposed ports) but cannot *open* a port that another
table drops. When another table has an input chain with ``policy drop``, the exposed ports must
also be accepted there: ``local-ai firewall plan`` prints which chain.

Without any other manager (``--enable-manager``), the chain policy is ``drop`` (default-deny
inbound) and the table is the host firewall.

The file is ``/etc/local-ai/firewall/local-ai.nft``; it starts with ``table`` + ``delete table``
so ``nft -f`` replaces the table atomically (one netlink transaction) and is idempotent.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

from local_ai_infra.core.transaction import Transaction
from local_ai_infra.firewall.backends.base import (
    FAIL,
    LOG_PREFIX,
    OK,
    PERSIST_UNIT,
    WARN,
    Backend,
    Check,
    Rendered,
)
from local_ai_infra.firewall.detect import NFT_TABLE, nft_input_drop_chains
from local_ai_infra.firewall.policy import Policy, PortRule, split_families

RULES_FILE = "/etc/local-ai/firewall/local-ai.nft"
# RFC 4890 §4.4.1 (must not be dropped) for traffic addressed to the host; echo separately.
ICMPV6_ESSENTIAL = (
    "destination-unreachable",
    "packet-too-big",
    "time-exceeded",
    "parameter-problem",
    "mld-listener-query",
    "mld-listener-report",
    "mld-listener-done",
    "mld2-listener-report",
    "nd-router-solicit",
    "nd-router-advert",
    "nd-neighbor-solicit",
    "nd-neighbor-advert",
    "ind-neighbor-solicit",
    "ind-neighbor-advert",
)
ICMP_ESSENTIAL = ("destination-unreachable", "time-exceeded", "parameter-problem")


def _set(items: list[str] | tuple[str, ...] | list[int]) -> str:
    values = [str(i) for i in items]
    return values[0] if len(values) == 1 else "{ " + ", ".join(values) + " }"


class NftablesBackend(Backend):
    name = "nftables"
    tool = "nft"
    tracked_files = (RULES_FILE, f"/etc/systemd/system/{PERSIST_UNIT}")

    @property
    def nft(self) -> str:
        return self.ctx.cmd.which("nft") or "/usr/sbin/nft"

    # -- rendering ------------------------------------------------------------------------
    def _log(self, policy: Policy, prefix: str = LOG_PREFIX) -> str:
        return (
            f"limit rate {policy.log_rate_per_minute}/minute burst 5 packets "
            f'log prefix "{prefix} " level info'
        )

    def _drop(self, policy: Policy, match: str, comment: str) -> list[str]:
        rules = []
        if policy.log_drops:
            rules.append(f"{match} {self._log(policy)}")
        rules.append(f'{match} drop comment "{comment}"')
        return rules

    def _meter(self, policy: Policy, ports: str, name: str) -> list[str]:
        rate = f"limit rate over {policy.rate_per_minute}/minute burst 5 packets"
        return [
            f"tcp dport {ports} ct state new add @{name}4 {{ ip saddr {rate} }} drop "
            f'comment "local-ai rate limit"',
            f"tcp dport {ports} ct state new add @{name}6 {{ ip6 saddr {rate} }} drop "
            f'comment "local-ai rate limit"',
        ]

    def _sources(self, cidrs: tuple[str, ...], ports: str, verdict: str = "accept") -> list[str]:
        v4, v6 = split_families(cidrs)
        rules = []
        if v4:
            rules.append(f"ip saddr {_set(v4)} tcp dport {ports} {verdict}")
        if v6:
            rules.append(f"ip6 saddr {_set(v6)} tcp dport {ports} {verdict}")
        return rules

    def ruleset(self, policy: Policy, *, enable: bool) -> str:
        meters: list[str] = []
        rules: list[str] = ['iif "lo" accept', "ct state established,related accept"]
        if enable:
            rules.append("ct state invalid drop")
        rules.append(f"meta l4proto ipv6-icmp icmpv6 type {_set(ICMPV6_ESSENTIAL)} accept")
        if not policy.allow_ping:
            rules += ["icmp type echo-request drop", "icmpv6 type echo-request drop"]
        elif enable:
            rules += [
                "icmp type echo-request limit rate 20/second accept",
                "icmpv6 type echo-request limit rate 20/second accept",
            ]
        if enable:
            rules.append(f"meta l4proto icmp icmp type {_set(ICMP_ESSENTIAL)} accept")
        blocked = policy.blocked
        if blocked:
            rules += self._drop(
                policy, f"tcp dport {_set([r.port for r in blocked])}", "local-ai internal"
            )
        if policy.keep_ssh:
            ssh = _set(list(policy.ssh_ports))
            rules += self._sources(policy.session_sources, ssh)
            if policy.ssh_rate_limit:
                meters.append("ssh")
                rules += self._meter(policy, ssh, "ssh_meter")
            if policy.ssh_sources:
                rules += self._sources(policy.ssh_sources, ssh)
                rules += self._drop(policy, f"tcp dport {ssh}", "local-ai ssh sources")
            else:
                rules.append(f'tcp dport {ssh} accept comment "local-ai ssh"')
        for rule in policy.exposed:
            rules += self._exposed(policy, rule, meters)
        if enable and policy.log_drops:
            rules.append(self._log(policy))
        lines = [
            "# Managed by local-ai-infra ('local-ai firewall apply'): do not edit, re-run it.",
            "# docs/administration/firewall.md. Loaded atomically by 'nft -f'.",
            f"table inet {NFT_TABLE}",
            f"delete table inet {NFT_TABLE}",
            f"table inet {NFT_TABLE} {{",
        ]
        for meter in dict.fromkeys(meters):
            for family, addr in (("4", "ipv4_addr"), ("6", "ipv6_addr")):
                lines += [
                    f"\tset {meter}_meter{family} {{",
                    f"\t\ttype {addr}",
                    "\t\tflags dynamic",
                    "\t\ttimeout 2m",
                    "\t\tsize 65535",
                    "\t}",
                ]
        verdict = "drop" if enable else "accept"
        lines += [
            "\tchain input {",
            f"\t\ttype filter hook input priority filter - 10; policy {verdict};",
            *(f"\t\t{r}" for r in rules),
            "\t}",
        ]
        if policy.egress == "restricted":
            lines += ["\tchain output {", *(f"\t\t{r}" for r in self._egress(policy)), "\t}"]
        lines.append("}")
        return "\n".join(lines) + "\n"

    def _exposed(self, policy: Policy, rule: PortRule, meters: list[str]) -> list[str]:
        port = str(rule.port)
        rules: list[str] = []
        if rule.rate_limit:
            meters.append(rule.service)
            rules += self._meter(policy, port, f"{rule.service}_meter")
        if rule.action == "allow":
            rules.append(f'tcp dport {port} accept comment "local-ai {rule.service}"')
            return rules
        rules += self._sources(rule.sources, port)
        rules += self._drop(policy, f"tcp dport {port}", f"local-ai {rule.service} sources")
        return rules

    def _egress(self, policy: Policy) -> list[str]:
        rules = [
            "type filter hook output priority filter - 10; policy drop;",
            'oif "lo" accept',
            "ct state established,related accept",
            "meta l4proto { tcp, udp } th dport 53 accept",
            "udp dport { 67, 123, 547 } accept",
            "meta l4proto { icmp, ipv6-icmp } accept",
        ]
        if policy.egress_destinations:
            v4, v6 = split_families(policy.egress_destinations)
            if v4:
                rules.append(f"ip daddr {_set(v4)} tcp dport {{ 80, 443 }} accept")
            if v6:
                rules.append(f"ip6 daddr {_set(v6)} tcp dport {{ 80, 443 }} accept")
        else:
            rules.append("tcp dport { 80, 443 } accept")
        if policy.log_drops:
            rules.append(self._log(policy, "local-ai-egress-drop"))
        return rules

    def unit(self) -> str:
        nft = self.nft
        return (
            "# Managed by local-ai-infra: reloads the nftables table inet local_ai at boot.\n"
            "# Enabled only after 'local-ai firewall confirm' (docs/administration/firewall.md).\n"
            "[Unit]\n"
            "Description=local-ai host firewall rules (nft table inet local_ai)\n"
            "Wants=network-pre.target\n"
            "Before=network-pre.target shutdown.target\n"
            "After=nftables.service\n"
            "PartOf=nftables.service\n"
            "DefaultDependencies=no\n"
            "Conflicts=shutdown.target\n"
            "\n[Service]\n"
            "Type=oneshot\n"
            "RemainAfterExit=yes\n"
            f"ExecStart={nft} -f {RULES_FILE}\n"
            f"ExecReload={nft} -f {RULES_FILE}\n"
            f"ExecStop=-{nft} delete table inet {NFT_TABLE}\n"
            "\n[Install]\n"
            "WantedBy=multi-user.target\n"
        )

    def render(self, policy: Policy, *, enable: bool = False) -> Rendered:
        path = self.host(RULES_FILE)
        rendered = Rendered(self.name, enable=enable)
        rendered.files[path] = self.ruleset(policy, enable=enable)
        rendered.checks.append([self.nft, "-c", "-f", str(path)])
        rendered.commands.append([self.nft, "-f", str(path)])
        rendered.persist_files[self.ctx.paths.systemd_units / PERSIST_UNIT] = self.unit()
        if enable:
            rendered.notes.append(
                "no firewall manager was active: table inet local_ai becomes the host firewall "
                "(policy drop on input)"
            )
        return rendered

    def check(self, rendered: Rendered) -> None:
        """``nft -c -f`` on a temporary copy (unprivileged: in a user + network namespace)."""
        text = next(iter(rendered.files.values()))
        fd, tmp = tempfile.mkstemp(prefix="local-ai-nft-", suffix=".nft")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            argv = [self.nft, "-c", "-f", tmp]
            if not self.ctx.is_root() and self.ctx.cmd.which("unshare") is not None:
                argv = ["unshare", "--user", "--map-root-user", "--net", *argv]
            self.ctx.cmd.run(
                argv,
                mutating=False,
                hint="nft rejected the generated ruleset: nothing changed (please report it)",
            )
        finally:
            os.unlink(tmp)

    # -- changes --------------------------------------------------------------------------
    def apply(self, tx: Transaction, rendered: Rendered) -> None:
        for path, text in rendered.files.items():
            tx.mkdir(path.parent, mode=0o750)
            tx.write_file(path, text.encode(), mode=0o640)
        for argv in rendered.commands:
            tx.run(argv, description=f"load nftables table inet {NFT_TABLE}")

    def persist(self, tx: Transaction, rendered: Rendered) -> None:
        if self.ctx.cmd.which("systemctl") is None:
            self.ctx.console.warn(
                f"no systemd: table inet {NFT_TABLE} is not reloaded at boot "
                f"(load {RULES_FILE} from your init system)"
            )
            return
        for path, text in rendered.persist_files.items():
            changed = tx.write_file(path, text.encode(), mode=0o644)
            if changed:
                tx.run(["systemctl", "daemon-reload"], description="systemctl daemon-reload")
        tx.run(
            ["systemctl", "enable", PERSIST_UNIT],
            undo=["systemctl", "disable", PERSIST_UNIT],
            description=f"enable {PERSIST_UNIT} (boot persistence)",
        )

    def snapshot_commands(self) -> dict[str, list[str]]:
        return {
            "nft-ruleset.nft": [self.nft, "list", "ruleset"],
            "nft-local_ai.nft": [self.nft, "list", "table", "inet", NFT_TABLE],
        }

    def restore(self, snapshot: Path, state: dict[str, Any]) -> list[str]:
        done: list[str] = []
        previous = snapshot / "nft-local_ai.nft"
        text = previous.read_text(encoding="utf-8") if previous.exists() else ""
        if text.startswith("table inet"):
            tmp = snapshot / "restore-local_ai.nft"
            tmp.write_text(f"table inet {NFT_TABLE}\ndelete table inet {NFT_TABLE}\n{text}")
            self.ctx.cmd.run([self.nft, "-f", str(tmp)])
            done.append(f"table inet {NFT_TABLE} restored")
        else:
            res = self.ctx.cmd.run([self.nft, "delete", "table", "inet", NFT_TABLE], check=False)
            done.append(
                f"table inet {NFT_TABLE} deleted" if res.ok else f"no table inet {NFT_TABLE}"
            )
        return done

    def remove(self, tx: Transaction) -> list[str]:
        done: list[str] = []
        unit = self.ctx.paths.systemd_units / PERSIST_UNIT
        if unit.exists():
            if self.ctx.cmd.which("systemctl") is not None:
                tx.run(["systemctl", "disable", PERSIST_UNIT], check=False,
                       description=f"disable {PERSIST_UNIT}")  # fmt: skip
            tx.remove_file(unit)
            done.append(f"removed {unit}")
        rc, _ = self.probe([self.nft, "list", "table", "inet", NFT_TABLE])
        if rc == 0 or self.ctx.dry_run:
            tx.run([self.nft, "delete", "table", "inet", NFT_TABLE], check=False,
                   description=f"delete table inet {NFT_TABLE}")  # fmt: skip
            done.append(f"deleted table inet {NFT_TABLE}")
        if tx.remove_file(self.host(RULES_FILE)):
            done.append(f"removed {RULES_FILE}")
        return done

    # -- read-only ------------------------------------------------------------------------
    def verify(self, policy: Policy) -> list[Check]:
        rc, table = self.probe([self.nft, "list", "table", "inet", NFT_TABLE])
        if rc != 0:
            return [Check("nft table", FAIL, f"table inet {NFT_TABLE} not loaded")]
        checks = [Check("nft table", OK, f"table inet {NFT_TABLE} loaded")]
        checks.append(_expect(table, policy))
        rc, ruleset = self.probe([self.nft, "list", "ruleset"])
        foreign = [c for c in nft_input_drop_chains(ruleset) if NFT_TABLE not in c]
        if foreign and policy.exposed:
            checks.append(
                Check(
                    "other nftables tables",
                    WARN,
                    f"{', '.join(foreign)} drop by default: add an accept for "
                    f"{', '.join(str(r.port) for r in policy.exposed)}/tcp there too "
                    "(an accept in inet local_ai cannot override a drop in another table)",
                )
            )
        return checks

    def status(self) -> dict[str, Any]:
        rc, table = self.probe([self.nft, "list", "table", "inet", NFT_TABLE])
        return {
            "backend": self.name,
            "objects": [f"table inet {NFT_TABLE}"] if rc == 0 else [],
            "rules": table.count(" drop") + table.count(" accept") if rc == 0 else 0,
            "persistent": (self.ctx.paths.systemd_units / PERSIST_UNIT).exists(),
        }


def _expect(listing: str, policy: Policy) -> Check:
    missing = []
    for rule in policy.blocked:
        if str(rule.port) not in listing:
            missing.append(str(rule.port))
    if policy.keep_ssh and not all(str(p) in listing for p in policy.ssh_ports):
        missing.append("ssh")
    if missing:
        return Check("nft rules", FAIL, f"expected rules missing for: {', '.join(missing)}")
    return Check("nft rules", OK, f"{len(policy.rules)} port rule(s) present, SSH kept")


__all__ = ["ICMPV6_ESSENTIAL", "RULES_FILE", "NftablesBackend"]
