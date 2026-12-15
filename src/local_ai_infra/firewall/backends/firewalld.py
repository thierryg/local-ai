"""firewalld backend: service definitions ``local-ai-*`` + rich rules that reference them.

Objects (firewalld.service(5), firewalld.richlanguage(5), verified 2026-12-15 against
firewalld 1.3 / 2.x documentation):

* ``/etc/firewalld/services/local-ai-<name>.xml``: one service per role (``ssh``, ``web``,
  ``api``, ``acme``, ``internal``) holding the ports read from the settings;
* rich rules in every active zone (and the default zone). Each references a ``local-ai-*``
  service, so our rules are recognizable and removable without touching the operator's:

  - ``rule priority="-100" family="ipv4" source address="<cidr>" service name="local-ai-web"
    accept`` for each allowed source (negative priority = evaluated before the zone's own
    services/ports, so a restriction holds even if the zone opens the port);
  - ``rule priority="-90" service name="local-ai-web" log prefix="local-ai-drop " level="info"
    limit value="10/m" drop`` for every other source (both families);
  - ``rule priority="-90" service name="local-ai-internal" ... drop`` for internal ports.

firewalld accepts loopback traffic before any zone, so these drops never affect 127.0.0.1.
Changes are made with ``--permanent`` then ``--reload`` (a service file is only known after a
reload). ``--reload`` discards runtime-only changes: the plan warns when runtime and permanent
configurations differ. When firewalld is not running (``--enable-manager``), the permanent
configuration is prepared with ``firewall-offline-cmd`` *before* starting it, so a custom SSH
port is open from the first packet.

Rate limits in rich rules are global to the rule, not per source: ``ssh_rate_limit`` is not
implemented with firewalld (use fail2ban's firewalld action).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from local_ai_infra.core.transaction import Transaction
from local_ai_infra.firewall.backends.base import (
    FAIL,
    LOG_PREFIX,
    OK,
    WARN,
    Backend,
    Check,
    Rendered,
)
from local_ai_infra.firewall.policy import Policy, split_families

SERVICES_DIR = "/etc/firewalld/services"
ZONES_DIR = "/etc/firewalld/zones"
SKIPPED_ZONES = ("docker", "libvirt", "libvirt-routed")


def service_xml(name: str, short: str, ports: list[int]) -> str:
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<!-- Managed by local-ai-infra ('local-ai firewall apply'): do not edit. -->",
        "<service>",
        f"  <short>{escape(short)}</short>",
        f"  <description>{escape(f'local-ai-infra: {short}. docs/administration/firewall.md')}"
        "</description>",
    ]
    lines += [f'  <port protocol="tcp" port={quoteattr(str(p))}/>' for p in sorted(set(ports))]
    lines.append("</service>")
    return "\n".join(lines) + "\n"


class FirewalldBackend(Backend):
    name = "firewalld"
    tool = "firewall-cmd"
    tracked_files = (f"{SERVICES_DIR}/local-ai-*.xml", f"{ZONES_DIR}/*.xml")

    # -- facts ----------------------------------------------------------------------------
    def _cmd(self, offline: bool) -> list[str]:
        return ["firewall-offline-cmd"] if offline else ["firewall-cmd", "--permanent"]

    def zones(self, offline: bool = False) -> list[str]:
        tool = "firewall-offline-cmd" if offline else "firewall-cmd"
        rc, default = self.probe([tool, "--get-default-zone"])
        zones = [default.strip()] if rc == 0 and default.strip() else []
        if not offline:
            rc, active = self.probe(["firewall-cmd", "--get-active-zones"])
            if rc == 0:
                for line in active.splitlines():
                    if line and not line[0].isspace():
                        name = line.split()[0]
                        if name not in zones and name not in SKIPPED_ZONES:
                            zones.append(name)
        return zones or ["public"]

    def _ssh_allowed(self, zone: str, ports: tuple[int, ...], offline: bool) -> bool:
        base = self._cmd(offline)
        rc, services = self.probe([*base, f"--zone={zone}", "--list-services"])
        rc2, open_ports = self.probe([*base, f"--zone={zone}", "--list-ports"])
        allowed: set[int] = set()
        if rc == 0 and ("ssh" in services.split()):
            allowed.add(22)
        if rc == 0 and "local-ai-ssh" in services.split():
            allowed.update(ports)
        if rc2 == 0:
            for item in open_ports.split():
                match = re.match(r"^(\d+)(?:-(\d+))?/tcp$", item)
                if match:
                    low, high = int(match.group(1)), int(match.group(2) or match.group(1))
                    allowed.update(p for p in ports if low <= p <= high)
        return set(ports) <= allowed

    def runtime_differs(self) -> bool:
        rc, runtime = self.probe(["firewall-cmd", "--list-all-zones"])
        rc2, permanent = self.probe(["firewall-cmd", "--permanent", "--list-all-zones"])
        return rc == 0 and rc2 == 0 and runtime.strip() != permanent.strip()

    # -- rendering ------------------------------------------------------------------------
    def _log(self, policy: Policy) -> str:
        if not policy.log_drops:
            return ""
        return (
            f' log prefix="{LOG_PREFIX} " level="info" limit value="{policy.log_rate_per_minute}/m"'
        )

    def _accept_sources(self, cidrs: tuple[str, ...], service: str, limit: str = "") -> list[str]:
        rules = []
        for family, items in zip(("ipv4", "ipv6"), split_families(cidrs), strict=True):
            for cidr in items:
                rules.append(
                    f'rule priority="-100" family="{family}" source address="{cidr}" '
                    f'service name="{service}" accept{limit}'
                )
        return rules

    def rich_rules(self, policy: Policy) -> list[str]:
        rules: list[str] = []
        if policy.blocked:
            rules.append(
                f'rule priority="-90" service name="local-ai-internal"{self._log(policy)} drop'
            )
        if policy.keep_ssh:
            rules += self._accept_sources(policy.session_sources, "local-ai-ssh")
            if policy.ssh_sources:
                rules += self._accept_sources(policy.ssh_sources, "local-ai-ssh")
                rules.append(
                    f'rule priority="-90" service name="local-ai-ssh"{self._log(policy)} drop'
                )
        for rule in policy.exposed:
            if rule.action != "restrict":
                continue
            service = f"local-ai-{rule.service}"
            limit = f' limit value="{policy.rate_per_minute}/m"' if rule.rate_limit else ""
            rules += self._accept_sources(rule.sources, service, limit)
            rules.append(f'rule priority="-90" service name="{service}"{self._log(policy)} drop')
        return list(dict.fromkeys(rules))

    def services(self, policy: Policy) -> dict[str, str]:
        files: dict[str, str] = {}
        if policy.keep_ssh:
            files["local-ai-ssh"] = service_xml(
                "local-ai-ssh", "local-ai SSH (anti-lockout)", list(policy.ssh_ports)
            )
        if policy.blocked:
            files["local-ai-internal"] = service_xml(
                "local-ai-internal",
                "local-ai internal ports (loopback only)",
                [r.port for r in policy.blocked],
            )
        for rule in policy.exposed:
            files[f"local-ai-{rule.service}"] = service_xml(
                f"local-ai-{rule.service}", f"local-ai {rule.label}", [rule.port]
            )
        return files

    def existing_rules(self, zone: str, offline: bool = False) -> list[str]:
        rc, out = self.probe([*self._cmd(offline), f"--zone={zone}", "--list-rich-rules"])
        if rc != 0:
            return []
        return [ln.strip() for ln in out.splitlines() if 'name="local-ai-' in ln]

    def render(self, policy: Policy, *, enable: bool = False) -> Rendered:
        rendered = Rendered(self.name, enable=enable)
        wanted_services = self.services(policy)
        for name, text in wanted_services.items():
            rendered.files[self.host(f"{SERVICES_DIR}/{name}.xml")] = text
        base = self._cmd(enable)
        if not enable:
            rendered.commands.append(["firewall-cmd", "--reload"])
        rules = self.rich_rules(policy)
        for zone in self.zones(offline=enable):
            for stale in self.existing_rules(zone, offline=enable):
                if stale not in rules:
                    rendered.commands.append(
                        [*base, f"--zone={zone}", f"--remove-rich-rule={stale}"]
                    )
            if policy.keep_ssh and not self._ssh_allowed(zone, policy.ssh_ports, enable):
                rendered.commands.append([*base, f"--zone={zone}", "--add-service=local-ai-ssh"])
            for rule in policy.exposed:
                if rule.action == "allow":
                    rendered.commands.append(
                        [*base, f"--zone={zone}", f"--add-service=local-ai-{rule.service}"]
                    )
            for rule_text in rules:
                rendered.commands.append([*base, f"--zone={zone}", f"--add-rich-rule={rule_text}"])
        if enable:
            rendered.commands.append(["systemctl", "enable", "--now", "firewalld"])
            rendered.notes.append(
                "firewalld was not running: configuration prepared offline, then started "
                "(default zone: default-deny inbound except its own services)"
            )
        else:
            rendered.commands.append(["firewall-cmd", "--reload"])
            if self.runtime_differs():
                rendered.notes.append(
                    "WARNING: firewalld runtime and permanent configurations differ: "
                    "'firewall-cmd --reload' will discard the runtime-only changes"
                )
        if policy.ssh_rate_limit:
            rendered.notes.append(
                "ssh_rate_limit: not implemented with firewalld (rich-rule limits are not per "
                "source); use fail2ban with its firewalld action"
            )
        if not policy.allow_ping:
            rendered.notes.append(
                "allow_ping=false: use 'firewall-cmd --permanent --add-icmp-block=echo-request'"
            )
        return rendered

    def check(self, rendered: Rendered) -> None:
        import xml.etree.ElementTree as ET  # noqa: PLC0415 - our own generated XML

        for path, text in rendered.files.items():
            try:
                root = ET.fromstring(text)  # noqa: S314 - generated locally, not untrusted input
            except ET.ParseError as exc:
                raise ValueError(f"{path}: invalid service XML: {exc}") from exc
            if root.tag != "service" or root.find("port") is None:
                raise ValueError(f"{path}: not a firewalld service definition")

    # -- changes --------------------------------------------------------------------------
    def apply(self, tx: Transaction, rendered: Rendered) -> None:
        for path, text in rendered.files.items():
            tx.mkdir(path.parent, mode=0o750)
            tx.write_file(path, text.encode(), mode=0o644)
        for argv in rendered.commands:
            undo = None
            if argv[:3] == ["systemctl", "enable", "--now"]:
                undo = ["systemctl", "disable", "--now", argv[3]]
            tx.run(argv, undo=undo, hint="firewall-cmd --check-config")

    def restore(self, snapshot: Path, state: dict[str, Any]) -> list[str]:
        done = self.restore_files(state.get("tracked", {}), state.get("touched", []))
        if state.get("enabled_manager"):
            self.ctx.cmd.run(["systemctl", "disable", "--now", "firewalld"], check=False)
            done.append("firewalld stopped and disabled (it was not running before)")
        elif self.ctx.cmd.which("firewall-cmd") is not None:
            self.ctx.cmd.run(["firewall-cmd", "--reload"])
            done.append("firewalld reloaded with the previous permanent configuration")
        return done

    def remove(self, tx: Transaction) -> list[str]:
        done: list[str] = []
        for zone in self.zones():
            for rule in self.existing_rules(zone):
                tx.run(
                    ["firewall-cmd", "--permanent", f"--zone={zone}", f"--remove-rich-rule={rule}"]
                )
                done.append(f"{zone}: removed {rule}")
            rc, services = self.probe(
                ["firewall-cmd", "--permanent", f"--zone={zone}", "--list-services"]
            )
            for service in services.split() if rc == 0 else []:
                if service.startswith("local-ai-"):
                    tx.run(["firewall-cmd", "--permanent", f"--zone={zone}",
                            f"--remove-service={service}"])  # fmt: skip
                    done.append(f"{zone}: removed service {service}")
        for path in sorted(self.host(SERVICES_DIR).glob("local-ai-*.xml")):
            if tx.remove_file(path):
                done.append(f"removed {path}")
        if done:
            tx.run(["firewall-cmd", "--reload"])
        return done

    # -- read-only ------------------------------------------------------------------------
    def verify(self, policy: Policy) -> list[Check]:
        checks: list[Check] = []
        rules = self.rich_rules(policy)
        for zone in self.zones():
            missing = []
            for rule in rules:
                rc, out = self.probe(
                    ["firewall-cmd", f"--zone={zone}", f"--query-rich-rule={rule}"]
                )
                if rc != 0 or out.strip() != "yes":
                    missing.append(rule)
            if missing:
                checks.append(Check(f"zone {zone}", FAIL, f"{len(missing)} rich rule(s) missing"))
            else:
                checks.append(
                    Check(f"zone {zone}", OK, f"{len(rules)} local-ai rich rule(s) active")
                )
            if policy.keep_ssh and not self._ssh_allowed(zone, policy.ssh_ports, False):
                rc, out = self.probe(["firewall-cmd", f"--zone={zone}", "--list-services"])
                checks.append(
                    Check(f"zone {zone} SSH", WARN, f"SSH not in services: {out.strip()}")
                )
        return checks

    def status(self) -> dict[str, Any]:
        objects = [p.stem for p in sorted(self.host(SERVICES_DIR).glob("local-ai-*.xml"))]
        for zone in self.zones():
            objects += [f"{zone}: {r}" for r in self.existing_rules(zone)]
        return {"backend": self.name, "objects": objects, "persistent": True}

    def touched(self, enable: bool = False) -> list[str]:
        return [f"{ZONES_DIR}/{zone}.xml" for zone in self.zones(offline=enable)]


__all__ = ["FirewalldBackend", "service_xml"]
