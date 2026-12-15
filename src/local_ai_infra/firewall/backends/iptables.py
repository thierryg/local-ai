"""iptables backend (legacy or nf_tables flavor): chains ``LOCAL-AI`` (+ ``LOCAL-AI-OUT``).

IPv4 and IPv6 get the same policy from two ``iptables-restore`` files
(``/etc/local-ai/firewall/local-ai.v4`` / ``.v6``) loaded with ``--noflush``: only our chain is
declared and flushed, every other chain and rule is left alone. The chain is jumped to from
the first position of ``INPUT`` (``-I INPUT 1 -j LOCAL-AI``), checked with ``-C`` first so the
jump exists exactly once.

Unlike nftables, an ``ACCEPT`` in a chain jumped from ``INPUT`` is final for the filter table.
So, when another ruleset owns the host (restrict mode), SSH and loopback ``RETURN`` to the
operator's rules (fail2ban and operator denies keep working); only the exposed TLS ports
``ACCEPT`` their allowed sources, and everything we block is ``DROP``.

Docker/Podman-published ports are DNAT-ed in ``nat PREROUTING`` and then traverse
``FORWARD``, not ``INPUT``: these rules do not filter them (``DOCKER-USER`` would, and it is
Docker's chain: we do not touch it). local-ai publishes containers on 127.0.0.1 only.
"""

from __future__ import annotations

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
from local_ai_infra.firewall.detect import IPT_CHAIN, IPT_OUT_CHAIN
from local_ai_infra.firewall.policy import Policy, split_families

RULES_V4 = "/etc/local-ai/firewall/local-ai.v4"
RULES_V6 = "/etc/local-ai/firewall/local-ai.v6"
# RFC 4890 §4.4.1 types by number: 1-4 errors, 130-132/143 MLD, 133-136 ND, 141/142 inverse ND.
ICMPV6_ESSENTIAL = (1, 2, 3, 4, 130, 131, 132, 133, 134, 135, 136, 141, 142, 143)
MULTIPORT_MAX = 15


def _chunks(ports: list[int]) -> list[str]:
    return [
        ",".join(str(p) for p in ports[i : i + MULTIPORT_MAX])
        for i in range(0, len(ports), MULTIPORT_MAX)
    ]


class IptablesBackend(Backend):
    name = "iptables"
    tool = "iptables"
    tracked_files = (RULES_V4, RULES_V6, f"/etc/systemd/system/{PERSIST_UNIT}")

    def bin(self, family: int, tool: str = "") -> str:
        name = ("iptables" if family == 4 else "ip6tables") + (f"-{tool}" if tool else "")
        return self.ctx.cmd.which(name) or f"/usr/sbin/{name}"

    # -- rendering ------------------------------------------------------------------------
    def _log(self, policy: Policy, prefix: str = LOG_PREFIX) -> list[str]:
        return [
            "-m", "limit", "--limit", f"{policy.log_rate_per_minute}/min", "--limit-burst", "5",
            "-j", "LOG", "--log-prefix", f'"{prefix} "', "--log-level", "6",
        ]  # fmt: skip

    def _drop(self, policy: Policy, match: list[str], comment: str) -> list[list[str]]:
        rules = []
        if policy.log_drops:
            rules.append([*match, *self._log(policy)])
        rules.append([*match, "-m", "comment", "--comment", f'"{comment}"', "-j", "DROP"])
        return rules

    def chain_rules(self, policy: Policy, family: int, *, enable: bool) -> list[list[str]]:
        allow = "ACCEPT" if enable else "RETURN"
        rules: list[list[str]] = [["-i", "lo", "-j", allow]]
        rules.append(["-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", allow])
        if enable:
            rules.append(["-m", "conntrack", "--ctstate", "INVALID", "-j", "DROP"])
        if family == 6:
            for icmp_type in ICMPV6_ESSENTIAL:
                rules.append(["-p", "ipv6-icmp", "--icmpv6-type", str(icmp_type), "-j", allow])
            echo = ["-p", "ipv6-icmp", "--icmpv6-type", "128"]
        else:
            if enable:
                for name in ("destination-unreachable", "time-exceeded", "parameter-problem"):
                    rules.append(["-p", "icmp", "--icmp-type", name, "-j", allow])
            echo = ["-p", "icmp", "--icmp-type", "echo-request"]
        if not policy.allow_ping:
            rules.append([*echo, "-j", "DROP"])
        elif enable:
            rules.append([*echo, "-m", "limit", "--limit", "20/sec", "-j", "ACCEPT"])
        blocked = sorted(r.port for r in policy.blocked)
        for ports in _chunks(blocked):
            rules += self._drop(
                policy, ["-p", "tcp", "-m", "multiport", "--dports", ports], "local-ai internal"
            )
        v = 0 if family == 4 else 1
        if policy.keep_ssh:
            ssh = ["-p", "tcp", "-m", "multiport", "--dports", ",".join(map(str, policy.ssh_ports))]
            for source in split_families(policy.session_sources)[v]:
                rules.append(["-s", source, *ssh, "-j", allow])
            if policy.ssh_rate_limit:
                rules.append(self._limit(policy, ssh, "ssh", family))
            if policy.ssh_sources:
                for source in split_families(policy.ssh_sources)[v]:
                    rules.append(["-s", source, *ssh, "-j", allow])
                rules += self._drop(policy, ssh, "local-ai ssh sources")
            else:
                rules.append([*ssh, "-m", "comment", "--comment", '"local-ai ssh"', "-j", allow])
        for rule in policy.exposed:
            port = ["-p", "tcp", "--dport", str(rule.port)]
            if rule.rate_limit:
                rules.append(self._limit(policy, port, rule.service, family))
            if rule.action == "allow":
                rules.append([*port, "-m", "comment", "--comment", f'"local-ai {rule.service}"',
                              "-j", "ACCEPT"])  # fmt: skip
                continue
            for source in split_families(rule.sources)[v]:
                rules.append(["-s", source, *port, "-j", "ACCEPT"])
            rules += self._drop(policy, port, f"local-ai {rule.service} sources")
        if enable:
            if policy.log_drops:
                rules.append(self._log(policy))
            rules.append(["-j", "DROP"])
        return rules

    def _limit(self, policy: Policy, match: list[str], name: str, family: int) -> list[str]:
        return [
            *match, "-m", "conntrack", "--ctstate", "NEW",
            "-m", "hashlimit", "--hashlimit-above", f"{policy.rate_per_minute}/min",
            "--hashlimit-burst", "5", "--hashlimit-mode", "srcip",
            "--hashlimit-name", f"local-ai-{name}{family}", "-j", "DROP",
        ]  # fmt: skip

    def _egress(self, policy: Policy, family: int) -> list[list[str]]:
        rules = [
            ["-o", "lo", "-j", "RETURN"],
            ["-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "RETURN"],
            ["-p", "udp", "--dport", "53", "-j", "RETURN"],
            ["-p", "tcp", "--dport", "53", "-j", "RETURN"],
            ["-p", "udp", "-m", "multiport", "--dports", "67,123,547", "-j", "RETURN"],
            ["-p", "ipv6-icmp" if family == 6 else "icmp", "-j", "RETURN"],
        ]
        dests = split_families(policy.egress_destinations)[0 if family == 4 else 1]
        web = ["-p", "tcp", "-m", "multiport", "--dports", "80,443"]
        if policy.egress_destinations:
            rules += [["-d", d, *web, "-j", "RETURN"] for d in dests]
        else:
            rules.append([*web, "-j", "RETURN"])
        if policy.log_drops:
            rules.append(self._log(policy, "local-ai-egress-drop"))
        rules.append(["-j", "DROP"])
        return rules

    def restore_file(self, policy: Policy, family: int, *, enable: bool) -> str:
        lines = [
            "# Managed by local-ai-infra ('local-ai firewall apply'): do not edit, re-run it.",
            f"# Loaded with {'ip6tables' if family == 6 else 'iptables'}-restore --noflush: "
            f"only chain {IPT_CHAIN} is (re)defined.",
            "*filter",
            f":{IPT_CHAIN} - [0:0]",
            f"-F {IPT_CHAIN}",
        ]
        lines += [
            " ".join(["-A", IPT_CHAIN, *r]) for r in self.chain_rules(policy, family, enable=enable)
        ]
        if policy.egress == "restricted":
            lines += [f":{IPT_OUT_CHAIN} - [0:0]", f"-F {IPT_OUT_CHAIN}"]
            lines += [" ".join(["-A", IPT_OUT_CHAIN, *r]) for r in self._egress(policy, family)]
        lines.append("COMMIT")
        return "\n".join(lines) + "\n"

    def _jumps(self, policy: Policy) -> list[tuple[str, str]]:
        jumps = [("INPUT", IPT_CHAIN)]
        if policy.egress == "restricted":
            jumps.append(("OUTPUT", IPT_OUT_CHAIN))
        return jumps

    def render(self, policy: Policy, *, enable: bool = False) -> Rendered:
        rendered = Rendered(self.name, enable=enable)
        for family, name in ((4, RULES_V4), (6, RULES_V6)):
            path = self.host(name)
            rendered.files[path] = self.restore_file(policy, family, enable=enable)
            rendered.checks.append([self.bin(family, "restore"), "--test", "--noflush", str(path)])
            rendered.commands.append([self.bin(family, "restore"), "--noflush", str(path)])
            for parent, chain in self._jumps(policy):
                rc, _ = self.probe([self.bin(family), "-C", parent, "-j", chain])
                if rc != 0:
                    rendered.commands.append([self.bin(family), "-I", parent, "1", "-j", chain])
        rendered.persist_files[self.ctx.paths.systemd_units / PERSIST_UNIT] = self.unit(policy)
        return rendered

    def unit(self, policy: Policy) -> str:
        lines = [
            "# Managed by local-ai-infra: reloads chains LOCAL-AI (IPv4 + IPv6) at boot.",
            "# Enabled only after 'local-ai firewall confirm' (docs/administration/firewall.md).",
            "[Unit]",
            "Description=local-ai host firewall rules (iptables chain LOCAL-AI)",
            "Wants=network-pre.target",
            "Before=network-pre.target shutdown.target",
            "After=netfilter-persistent.service iptables.service ip6tables.service",
            "DefaultDependencies=no",
            "Conflicts=shutdown.target",
            "",
            "[Service]",
            "Type=oneshot",
            "RemainAfterExit=yes",
        ]
        for family, path in ((4, RULES_V4), (6, RULES_V6)):
            lines.append(f"ExecStart={self.bin(family, 'restore')} --noflush {path}")
            for parent, chain in self._jumps(policy):
                lines.append(f"ExecStart=-{self.bin(family)} -D {parent} -j {chain}")
                lines.append(f"ExecStart={self.bin(family)} -I {parent} 1 -j {chain}")
        for family in (4, 6):
            for parent, chain in self._jumps(policy):
                lines += [
                    f"ExecStop=-{self.bin(family)} -D {parent} -j {chain}",
                    f"ExecStop=-{self.bin(family)} -F {chain}",
                    f"ExecStop=-{self.bin(family)} -X {chain}",
                ]
        lines += ["", "[Install]", "WantedBy=multi-user.target"]
        return "\n".join(lines) + "\n"

    def check(self, rendered: Rendered) -> None:
        import os  # noqa: PLC0415
        import tempfile  # noqa: PLC0415

        for path, text in rendered.files.items():
            family = 6 if path.name.endswith(".v6") else 4
            fd, tmp = tempfile.mkstemp(prefix="local-ai-ipt-", suffix=path.suffix)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                argv = [self.bin(family, "restore"), "--test", "--noflush", tmp]
                if not self.ctx.is_root() and self.ctx.cmd.which("unshare") is not None:
                    argv = ["unshare", "--user", "--map-root-user", "--net", *argv]
                self.ctx.cmd.run(argv, mutating=False,
                                 hint="iptables-restore rejected the generated rules")  # fmt: skip
            finally:
                os.unlink(tmp)

    # -- changes --------------------------------------------------------------------------
    def apply(self, tx: Transaction, rendered: Rendered) -> None:
        for path, text in rendered.files.items():
            tx.mkdir(path.parent, mode=0o750)
            tx.write_file(path, text.encode(), mode=0o640)
        for argv in rendered.commands:
            undo = None
            if "-I" in argv:
                undo = [argv[0], "-D", argv[argv.index("-I") + 1], "-j", argv[-1]]
            tx.run(argv, undo=undo)

    def persist(self, tx: Transaction, rendered: Rendered) -> None:
        if self.ctx.cmd.which("systemctl") is None:
            self.ctx.console.warn("no systemd: chains LOCAL-AI are not reloaded at boot")
            return
        for path, text in rendered.persist_files.items():
            if tx.write_file(path, text.encode(), mode=0o644):
                tx.run(["systemctl", "daemon-reload"])
        tx.run(["systemctl", "enable", PERSIST_UNIT], undo=["systemctl", "disable", PERSIST_UNIT])

    def snapshot_commands(self) -> dict[str, list[str]]:
        return {
            "iptables-save.txt": [self.bin(4, "save")],
            "ip6tables-save.txt": [self.bin(6, "save")],
        }

    def _delete_chain(self, family: int, parent: str, chain: str) -> None:
        tool = self.bin(family)
        for _ in range(10):  # remove every jump, however many were added
            if not self.ctx.cmd.run([tool, "-D", parent, "-j", chain], check=False).ok:
                break
        self.ctx.cmd.run([tool, "-F", chain], check=False)
        self.ctx.cmd.run([tool, "-X", chain], check=False)

    def restore(self, snapshot: Path, state: dict[str, Any]) -> list[str]:
        done: list[str] = []
        for family, name in ((4, "iptables-save.txt"), (6, "ip6tables-save.txt")):
            for parent, chain in (("INPUT", IPT_CHAIN), ("OUTPUT", IPT_OUT_CHAIN)):
                self._delete_chain(family, parent, chain)
            saved = snapshot / name
            text = saved.read_text(encoding="utf-8") if saved.exists() else ""
            previous = _extract_chains(text)
            if previous:
                tmp = snapshot / f"restore-{family}.rules"
                tmp.write_text(previous)
                self.ctx.cmd.run([self.bin(family, "restore"), "--noflush", str(tmp)])
                for parent, chain in (("INPUT", IPT_CHAIN), ("OUTPUT", IPT_OUT_CHAIN)):
                    if f":{chain} " in previous:
                        self.ctx.cmd.run([self.bin(family), "-I", parent, "1", "-j", chain])
                done.append(f"IPv{family}: previous {IPT_CHAIN} chain restored")
            else:
                done.append(f"IPv{family}: chains {IPT_CHAIN}* removed")
        return done

    def remove(self, tx: Transaction) -> list[str]:
        done: list[str] = []
        unit = self.ctx.paths.systemd_units / PERSIST_UNIT
        if unit.exists():
            if self.ctx.cmd.which("systemctl") is not None:
                tx.run(["systemctl", "disable", PERSIST_UNIT], check=False)
            tx.remove_file(unit)
            done.append(f"removed {unit}")
        for family in (4, 6):
            tool = self.bin(family)
            for parent, chain in (("INPUT", IPT_CHAIN), ("OUTPUT", IPT_OUT_CHAIN)):
                rc, _ = self.probe([tool, "-S", chain])
                if rc != 0 and not self.ctx.dry_run:
                    continue
                tx.run([tool, "-D", parent, "-j", chain], check=False)
                tx.run([tool, "-F", chain], check=False)
                tx.run([tool, "-X", chain], check=False)
                done.append(f"IPv{family}: removed chain {chain}")
        for name in (RULES_V4, RULES_V6):
            if tx.remove_file(self.host(name)):
                done.append(f"removed {name}")
        return done

    # -- read-only ------------------------------------------------------------------------
    def verify(self, policy: Policy) -> list[Check]:
        checks: list[Check] = []
        for family in (4, 6):
            tool = self.bin(family)
            rc, listing = self.probe([tool, "-S", IPT_CHAIN])
            if rc != 0:
                checks.append(Check(f"IPv{family} chain", FAIL, f"chain {IPT_CHAIN} missing"))
                continue
            jump, _ = self.probe([tool, "-C", "INPUT", "-j", IPT_CHAIN])
            if jump != 0:
                checks.append(
                    Check(f"IPv{family} jump", FAIL, f"INPUT does not jump to {IPT_CHAIN}")
                )
                continue
            missing = [str(r.port) for r in policy.blocked if str(r.port) not in listing]
            if missing:
                checks.append(Check(f"IPv{family} rules", FAIL, f"missing: {', '.join(missing)}"))
            else:
                checks.append(Check(f"IPv{family} rules", OK, f"chain {IPT_CHAIN} complete"))
            rc, rules = self.probe([tool, "-S", "INPUT"])
            first = rules.splitlines()[0] if rc == 0 and rules else ""
            if "DROP" in first and policy.exposed:
                detail = f"INPUT policy is DROP: {IPT_CHAIN} accepts the exposed ports' sources"
                checks.append(Check(f"IPv{family} INPUT policy", WARN, detail))
        return checks

    def status(self) -> dict[str, Any]:
        objects = []
        for family in (4, 6):
            rc, _ = self.probe([self.bin(family), "-S", IPT_CHAIN])
            if rc == 0:
                objects.append(f"IPv{family} chain {IPT_CHAIN}")
        return {
            "backend": self.name,
            "objects": objects,
            "persistent": (self.ctx.paths.systemd_units / PERSIST_UNIT).exists(),
        }


def _extract_chains(save: str) -> str:
    """Our chains from an ``iptables-save`` dump, as a ``--noflush`` restore file."""
    chains = [
        ln for ln in save.splitlines() if ln.startswith((f":{IPT_CHAIN} ", f":{IPT_OUT_CHAIN} "))
    ]
    if not chains:
        return ""
    rules = [
        ln
        for ln in save.splitlines()
        if ln.startswith((f"-A {IPT_CHAIN} ", f"-A {IPT_OUT_CHAIN} "))
    ]
    return "\n".join(["*filter", *chains, *rules, "COMMIT"]) + "\n"


__all__ = ["RULES_V4", "RULES_V6", "IptablesBackend"]
