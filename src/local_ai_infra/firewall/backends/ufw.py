"""ufw backend: rules whose comment starts with ``local-ai`` (ufw ≥ 0.36 for ``prepend``).

ufw(8), verified 2026-12-15 against ufw 0.36.x (Ubuntu 22.04/24.04, Debian 12/13):

* ``comment`` is stored hex-encoded in ``/etc/ufw/user.rules`` / ``user6.rules`` and shown by
  ``ufw status``: it identifies our rules for removal (``ufw --force delete NUM``);
* rules are evaluated in order, first match wins. Restrictions (internal ports dropped,
  exposed ports limited to ``allowed_sources``, SSH sources) are *prepended* so an operator's
  broad ``allow`` cannot bypass them; plain allows (SSH, ACME) are *appended* so an operator's
  ``deny from <attacker>`` keeps precedence;
* ``limit`` = 6 new connections in 30 s per source (fixed by ufw), used for SSH;
* loopback is accepted in ``before.rules`` before user rules, so drops never hit 127.0.0.1;
* log lines use ufw's own prefix (``[UFW BLOCK]``/``[UFW DENY]``); ``local-ai-drop`` cannot be
  set with ufw.

Re-applying first deletes our previous rules, then adds the new set (the current SSH session
survives: ufw accepts established connections in ``before.rules``).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from local_ai_infra.core.errors import PermissionDeniedError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.firewall.backends.base import FAIL, OK, WARN, Backend, Check, Rendered
from local_ai_infra.firewall.policy import Policy

COMMENT = "local-ai"
MULTIPORT_MAX = 15
_NUMBERED = re.compile(r"^\[\s*(\d+)\]\s+(.*?)\s*(?:#\s*(.*))?$")


def parse_numbered(text: str) -> list[tuple[int, str, str]]:
    """``ufw status numbered`` -> [(number, rule, comment)]."""
    rules = []
    for line in text.splitlines():
        match = _NUMBERED.match(line.strip())
        if match:
            rules.append((int(match.group(1)), match.group(2), (match.group(3) or "").strip()))
    return rules


class UfwBackend(Backend):
    name = "ufw"
    tool = "ufw"
    tracked_files = (
        "/etc/ufw/user.rules",
        "/etc/ufw/user6.rules",
        "/etc/ufw/ufw.conf",
        "/etc/default/ufw",
    )

    def numbered(self) -> list[tuple[int, str, str]]:
        rc, out = self.probe(["ufw", "status", "numbered"])
        return parse_numbered(out) if rc == 0 else []

    # -- rendering ------------------------------------------------------------------------
    def _rule(self, verb: str, port: str, comment: str, source: str = "any",
              log: bool = False) -> list[str]:  # fmt: skip
        argv = [verb, "in"]
        if log:
            argv.append("log")
        argv += ["proto", "tcp", "from", source, "to", "any", "port", port]
        return [*argv, "comment", f"{COMMENT} {comment}"]

    def rule_groups(self, policy: Policy) -> tuple[list[list[str]], list[list[str]]]:
        """(top: restrictions in final top-down order, bottom: plain allows)."""
        top: list[list[str]] = []
        bottom: list[list[str]] = []
        ssh = ",".join(str(p) for p in policy.ssh_ports)
        if policy.keep_ssh:
            sessions = [self._rule("allow", ssh, "ssh session", s) for s in policy.session_sources]
            if policy.ssh_sources:
                top += sessions
                top += [self._rule("allow", ssh, "ssh", s) for s in policy.ssh_sources]
                top.append(self._rule("deny", ssh, "ssh sources", log=policy.log_drops))
            else:
                bottom += sessions
                verb = "limit" if policy.ssh_rate_limit else "allow"
                bottom.append(self._rule(verb, ssh, "ssh"))
        blocked = sorted(r.port for r in policy.blocked)
        for i in range(0, len(blocked), MULTIPORT_MAX):
            ports = ",".join(str(p) for p in blocked[i : i + MULTIPORT_MAX])
            top.append(self._rule("deny", ports, "internal", log=policy.log_drops))
        for rule in policy.exposed:
            if rule.action == "allow":
                bottom.append(self._rule("allow", str(rule.port), rule.service))
                continue
            verb = "limit" if rule.rate_limit else "allow"
            top += [self._rule(verb, str(rule.port), rule.service, s) for s in rule.sources]
            top.append(self._rule("deny", str(rule.port), f"{rule.service} sources",
                                  log=policy.log_drops))  # fmt: skip
        return top, bottom

    def render(self, policy: Policy, *, enable: bool = False) -> Rendered:
        rendered = Rendered(self.name, enable=enable)
        existing = [] if enable else self.numbered()
        ours = [n for n, _rule, comment in existing if comment.startswith(COMMENT)]
        for number in sorted(ours, reverse=True):
            rendered.commands.append(["ufw", "--force", "delete", str(number)])
        top, bottom = self.rule_groups(policy)
        others = len(existing) - len(ours)
        if enable:
            rendered.commands += [
                ["ufw", "default", "deny", "incoming"],
                ["ufw", "default", "allow", "outgoing"],
            ]
        if others > 0:
            # prepend in reverse so the final order is the order of ``top``
            rendered.commands += [["ufw", "prepend", *r] for r in reversed(top)]
        else:
            rendered.commands += [["ufw", *r] for r in top]
        rendered.commands += [["ufw", *r] for r in bottom]
        rendered.checks = [["ufw", "--dry-run", *r] for r in (*top, *bottom)]
        if enable:
            rendered.commands.append(["ufw", "--force", "enable"])
            rendered.notes.append(
                "ufw was inactive: default deny incoming / allow outgoing, SSH allowed before "
                "'ufw --force enable'"
            )
        if policy.egress == "restricted":
            rendered.notes.append(
                "egress=restricted is not applied with ufw ('ufw default deny outgoing' is a "
                "host-wide change): see docs/administration/firewall.md §6"
            )
        if not policy.allow_ping:
            rendered.notes.append("allow_ping=false: ICMP is configured in /etc/ufw/before.rules")
        return rendered

    def check(self, rendered: Rendered) -> None:
        if not self.ctx.is_root():
            raise PermissionDeniedError("ufw --dry-run needs root: rule syntax not checked")
        super().check(rendered)

    # -- changes --------------------------------------------------------------------------
    def apply(self, tx: Transaction, rendered: Rendered) -> None:
        for argv in rendered.commands:
            undo = ["ufw", "--force", "disable"] if argv == ["ufw", "--force", "enable"] else None
            tx.run(argv, undo=undo, hint="ufw status verbose")

    def snapshot_commands(self) -> dict[str, list[str]]:
        return {
            "ufw-status-verbose.txt": ["ufw", "status", "verbose"],
            "ufw-status-numbered.txt": ["ufw", "status", "numbered"],
        }

    def restore(self, snapshot: Path, state: dict[str, Any]) -> list[str]:
        done: list[str] = []
        if state.get("enabled_manager"):
            self.ctx.cmd.run(["ufw", "--force", "disable"], check=False)
            done.append("ufw disabled (it was inactive before)")
        done += self.restore_files(state.get("tracked", {}), [])
        if not state.get("enabled_manager"):
            self.ctx.cmd.run(["ufw", "reload"])
            done.append("ufw reloaded with the previous rules")
        return done

    def remove(self, tx: Transaction) -> list[str]:
        done: list[str] = []
        for number, rule, comment in sorted(self.numbered(), reverse=True):
            if comment.startswith(COMMENT):
                tx.run(["ufw", "--force", "delete", str(number)],
                       description=f"ufw delete [{number}] {rule} # {comment}")  # fmt: skip
                done.append(f"deleted ufw rule [{number}] {rule} # {comment}")
        return done

    # -- read-only ------------------------------------------------------------------------
    def verify(self, policy: Policy) -> list[Check]:
        rc, verbose = self.probe(["ufw", "status", "verbose"])
        if rc != 0:
            return [Check("ufw", FAIL, "ufw status failed (root required)")]
        checks = [
            Check(
                "ufw active",
                OK if "Status: active" in verbose else FAIL,
                verbose.splitlines()[0] if verbose else "no output",
            )
        ]
        if "deny (incoming)" not in verbose and "reject (incoming)" not in verbose:
            checks.append(Check("ufw default", WARN, "default incoming policy is not deny"))
        ours = [c for _n, _r, c in self.numbered() if c.startswith(COMMENT)]
        top, bottom = self.rule_groups(policy)
        expected = len({tuple(r) for r in (*top, *bottom)})
        # ufw shows one line per address family for rules without a source address
        if len(ours) < expected:
            checks.append(
                Check("ufw rules", FAIL, f"{len(ours)} local-ai rule(s), expected ≥ {expected}")
            )
        else:
            checks.append(Check("ufw rules", OK, f"{len(ours)} local-ai rule line(s)"))
        ssh_ok = any(
            str(policy.ssh_ports[0]) in r and ("ALLOW" in r or "LIMIT" in r)
            for _n, r, _c in self.numbered()
        )
        if policy.keep_ssh:
            detail = "SSH allowed" if ssh_ok else "no ALLOW/LIMIT rule for SSH"
            checks.append(Check("ufw SSH", OK if ssh_ok else FAIL, detail))
        return checks

    def status(self) -> dict[str, Any]:
        ours = [f"[{n}] {r} # {c}" for n, r, c in self.numbered() if c.startswith(COMMENT)]
        return {"backend": self.name, "objects": ours, "persistent": True}


__all__ = ["COMMENT", "UfwBackend", "parse_numbered"]
