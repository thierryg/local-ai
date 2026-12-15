"""Rendering per backend: nftables ruleset, iptables-restore v4/v6, firewalld XML, ufw argv."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.firewall.backends import (
    FirewalldBackend,
    IptablesBackend,
    NftablesBackend,
    UfwBackend,
)
from local_ai_infra.firewall.nixos import nixos_snippet
from local_ai_infra.firewall.policy import Policy, PortRule
from tests.conftest import FakeRunner
from tests.unit.firewall.conftest import Host, run_in_netns


def make_policy(**over: object) -> Policy:
    values: dict[str, object] = {
        "ssh_ports": (22,),
        "ssh_sources": (),
        "session_sources": ("203.0.113.7", "2001:db8::50"),
        "keep_ssh": True,
        "ssh_rate_limit": True,
        "rules": (
            PortRule(9443, "web", "web console (TLS)", "restrict", ("10.0.0.0/8", "fd00::/8")),
            PortRule(80, "acme", "ACME", "allow"),
            PortRule(9931, "runtime-llamacpp", "llama.cpp runtime", "block"),
            PortRule(8081, "api-internal", "API front (internal)", "block"),
        ),
        "allow_ping": True,
        "log_drops": True,
        "log_rate_per_minute": 10,
        "rate_per_minute": 30,
        "egress": "off",
        "egress_destinations": (),
    }
    values.update(over)
    return Policy(**values)  # type: ignore[arg-type]


# -- nftables -----------------------------------------------------------------------------------
def test_nft_restrict_mode(root_ctx: AppContext, host: Host) -> None:
    text = NftablesBackend(root_ctx).ruleset(make_policy(), enable=False)
    assert text.splitlines()[2:4] == ["table inet local_ai", "delete table inet local_ai"]
    assert "type filter hook input priority filter - 10; policy accept;" in text
    assert 'iif "lo" accept' in text
    assert "tcp dport { 9931, 8081 } drop" in text
    assert 'prefix "local-ai-drop "' in text
    assert "ip saddr 203.0.113.7 tcp dport 22 accept" in text  # current session
    assert "ip6 saddr 2001:db8::50 tcp dport 22 accept" in text  # IPv6 parity
    assert "ip saddr 10.0.0.0/8 tcp dport 9443 accept" in text
    assert "ip6 saddr fd00::/8 tcp dport 9443 accept" in text
    assert "nd-neighbor-solicit" in text
    assert "packet-too-big" in text
    assert "tcp dport 80 accept" in text
    assert "ct state invalid drop" not in text  # never stricter than the active manager
    lines = text.splitlines()
    assert lines.index("\t\ttcp dport 22 ct state new add @ssh_meter4 "
                       "{ ip saddr limit rate over 30/minute burst 5 packets } drop "
                       'comment "local-ai rate limit"') > lines.index(
        "\t\tip saddr 203.0.113.7 tcp dport 22 accept")  # fmt: skip


def test_nft_enable_mode_is_default_deny(root_ctx: AppContext, host: Host) -> None:
    text = NftablesBackend(root_ctx).ruleset(make_policy(allow_ping=False), enable=True)
    assert "policy drop;" in text
    assert "ct state invalid drop" in text
    assert "icmpv6 type echo-request drop" in text
    assert "nd-router-advert" in text  # ND kept even when echo is dropped


def test_nft_egress(root_ctx: AppContext, host: Host) -> None:
    text = NftablesBackend(root_ctx).ruleset(
        make_policy(egress="restricted", egress_destinations=("192.0.2.0/24",)), enable=False
    )
    assert "type filter hook output priority filter - 10; policy drop;" in text
    assert "ip daddr 192.0.2.0/24 tcp dport { 80, 443 } accept" in text
    assert "udp dport { 67, 123, 547 } accept" in text


@pytest.mark.parametrize("enable", [False, True])
def test_nft_syntax_with_real_nft(
    root_ctx: AppContext, host: Host, tmp_path: Path, enable: bool,
    netns_check: Callable[[list[str]], bool],
) -> None:  # fmt: skip
    if not netns_check(["nft", "list", "ruleset"]):
        pytest.skip("nft cannot run unprivileged in a user+net namespace here")
    policy = make_policy(egress="restricted", ssh_sources=("192.0.2.0/24",))
    path = tmp_path / "rules.nft"
    path.write_text(NftablesBackend(root_ctx).ruleset(policy, enable=enable))
    proc = run_in_netns(["nft", "-c", "-f"], path)
    assert proc.returncode == 0, proc.stderr


def test_nft_render_and_apply(root_ctx: AppContext, host: Host, fake_runner: FakeRunner) -> None:
    host.tools("nft")
    backend = NftablesBackend(root_ctx)
    rendered = backend.render(make_policy())
    rules = host.root / "etc/local-ai/firewall/local-ai.nft"
    assert list(rendered.files) == [rules]
    assert rendered.commands == [["/usr/bin/nft", "-f", str(rules)]]
    with root_ctx.transaction("t") as tx:
        backend.apply(tx, rendered)
    assert rules.read_text().startswith("# Managed by local-ai-infra")
    assert ("/usr/bin/nft", "-f", str(rules)) in fake_runner.calls
    unit = next(iter(rendered.persist_files.values()))
    assert "ExecStop=-/usr/bin/nft delete table inet local_ai" in unit


def test_nft_remove_only_our_table(
    root_ctx: AppContext, host: Host, fake_runner: FakeRunner
) -> None:
    host.tools("nft")
    host.script(
        "/usr/bin/nft", "list", "table", "inet", "local_ai", out="table inet local_ai {\n}\n"
    )
    with root_ctx.transaction("t") as tx:
        NftablesBackend(root_ctx).remove(tx)
    mutating = [c for c in fake_runner.calls if c[:2] != ("/usr/bin/nft", "list")]
    assert mutating == [("/usr/bin/nft", "delete", "table", "inet", "local_ai")]


# -- iptables -----------------------------------------------------------------------------------
def test_iptables_restore_files(root_ctx: AppContext, host: Host) -> None:
    backend = IptablesBackend(root_ctx)
    v4 = backend.restore_file(make_policy(), 4, enable=False)
    v6 = backend.restore_file(make_policy(), 6, enable=False)
    for text in (v4, v6):
        assert text.splitlines()[2:5] == ["*filter", ":LOCAL-AI - [0:0]", "-F LOCAL-AI"]
        assert text.rstrip().endswith("COMMIT")
        assert "-A LOCAL-AI -p tcp -m multiport --dports 8081,9931 -m comment --comment " \
               '"local-ai internal" -j DROP' in text  # fmt: skip
        assert "-A LOCAL-AI -i lo -j RETURN" in text  # restrict mode defers to the operator
        assert "--hashlimit-mode srcip" in text
    assert "-A LOCAL-AI -s 203.0.113.7 -p tcp -m multiport --dports 22 -j RETURN" in v4
    assert "-s 10.0.0.0/8 -p tcp --dport 9443 -j ACCEPT" in v4
    assert "-s 2001:db8::50" in v6
    assert "-s fd00::/8 -p tcp --dport 9443 -j ACCEPT" in v6
    assert "2001:db8" not in v4
    assert "203.0.113.7" not in v6
    assert "--icmpv6-type 135 -j RETURN" in v6


def test_iptables_enable_mode(root_ctx: AppContext, host: Host) -> None:
    text = IptablesBackend(root_ctx).restore_file(make_policy(), 4, enable=True)
    assert text.splitlines()[-2] == "-A LOCAL-AI -j DROP"
    assert "-A LOCAL-AI -i lo -j ACCEPT" in text


@pytest.mark.parametrize("family", [4, 6])
def test_iptables_syntax_with_real_tool(
    root_ctx: AppContext, host: Host, tmp_path: Path, family: int,
    netns_check: Callable[[list[str]], bool],
) -> None:  # fmt: skip
    tool = "iptables-restore" if family == 4 else "ip6tables-restore"
    if not netns_check([tool, "--version"]):
        pytest.skip(f"{tool} cannot run unprivileged here")
    path = tmp_path / f"rules.v{family}"
    policy = make_policy(egress="restricted", ssh_sources=("192.0.2.0/24", "2001:db8:1::/48"))
    path.write_text(IptablesBackend(root_ctx).restore_file(policy, family, enable=True))
    proc = run_in_netns([tool, "--test", "--noflush"], path)
    assert proc.returncode == 0, proc.stderr


def test_iptables_jump_added_once(root_ctx: AppContext, host: Host) -> None:
    host.tools("iptables", "ip6tables")
    host.script("/usr/bin/iptables", "-C", "INPUT", "-j", "LOCAL-AI", rc=0)
    host.script("/usr/bin/ip6tables", "-C", "INPUT", "-j", "LOCAL-AI", rc=1)
    rendered = IptablesBackend(root_ctx).render(make_policy())
    inserts = [c for c in rendered.commands if "-I" in c]
    assert inserts == [["/usr/bin/ip6tables", "-I", "INPUT", "1", "-j", "LOCAL-AI"]]


RM = "firewall-cmd --permanent --zone=public --remove-rich-rule="


# -- firewalld ----------------------------------------------------------------------------------
def test_firewalld_services_and_rich_rules(root_ctx: AppContext, host: Host) -> None:
    host.distro("rocky").tools("firewall-cmd")
    host.script("firewall-cmd", "--get-default-zone", out="public\n")
    host.script("firewall-cmd", "--get-active-zones", out="public\n  interfaces: eth0\n"
                "docker\n  interfaces: docker0\n")  # fmt: skip
    host.script(
        "firewall-cmd", "--permanent", "--zone=public", "--list-services", out="ssh dhcpv6-client\n"
    )
    host.script("firewall-cmd", "--permanent", "--zone=public", "--list-rich-rules",
                out='rule service name="local-ai-old" drop\n'
                'rule service name="cockpit" accept\n')  # fmt: skip
    backend = FirewalldBackend(root_ctx)
    rendered = backend.render(make_policy())
    backend.check(rendered)
    for path, text in rendered.files.items():
        assert path.parent == host.root / "etc/firewalld/services"
        root = ET.fromstring(text)  # noqa: S314 - generated by the code under test
        assert root.tag == "service"
        assert root.find("port") is not None
    names = sorted(p.stem for p in rendered.files)
    assert names == ["local-ai-acme", "local-ai-internal", "local-ai-ssh", "local-ai-web"]
    cmds = [" ".join(c) for c in rendered.commands]
    assert cmds[0] == "firewall-cmd --reload"
    assert cmds[-1] == "firewall-cmd --reload"
    assert not any("--zone=docker" in c for c in cmds)
    assert RM + 'rule service name="local-ai-old" drop' in cmds
    assert not any("cockpit" in c for c in cmds)  # never touches operator rules
    assert not any("--add-service=local-ai-ssh" in c for c in cmds)  # ssh already allowed
    assert any(c.endswith('rule priority="-100" family="ipv4" source address="10.0.0.0/8" '
                          'service name="local-ai-web" accept') for c in cmds)  # fmt: skip
    assert any('family="ipv6" source address="fd00::/8"' in c for c in cmds)
    assert any('service name="local-ai-internal" log prefix="local-ai-drop "' in c for c in cmds)
    assert "firewall-cmd --permanent --zone=public --add-service=local-ai-acme" in cmds
    assert any('source address="203.0.113.7" service name="local-ai-ssh" accept' in c for c in cmds)


def test_firewalld_enable_prepares_offline(root_ctx: AppContext, host: Host) -> None:
    host.distro("rocky").tools("firewall-offline-cmd")
    host.script("firewall-offline-cmd", "--get-default-zone", out="public\n")
    host.script("firewall-offline-cmd", "--zone=public", "--list-services", out="dhcpv6-client\n")
    rendered = FirewalldBackend(root_ctx).render(make_policy(ssh_ports=(2222,)), enable=True)
    cmds = [" ".join(c) for c in rendered.commands]
    assert cmds[-1] == "systemctl enable --now firewalld"
    assert (
        cmds.index("firewall-offline-cmd --zone=public --add-service=local-ai-ssh") < len(cmds) - 1
    )
    assert not any(c.startswith("firewall-cmd") for c in cmds)


def test_firewalld_remove_only_ours(
    root_ctx: AppContext, host: Host, fake_runner: FakeRunner
) -> None:
    host.tools("firewall-cmd")
    host.script("firewall-cmd", "--get-default-zone", out="public\n")
    host.script("firewall-cmd", "--permanent", "--zone=public", "--list-rich-rules",
                out='rule service name="local-ai-web" drop\n'
                'rule service name="http" accept\n')  # fmt: skip
    host.script("firewall-cmd", "--permanent", "--zone=public", "--list-services",
                out="ssh local-ai-acme\n")  # fmt: skip
    host.write("/etc/firewalld/services/local-ai-web.xml", "<service/>")
    host.write("/etc/firewalld/services/http-custom.xml", "<service/>")
    with root_ctx.transaction("t") as tx:
        FirewalldBackend(root_ctx).remove(tx)
    changes = [" ".join(c) for c in fake_runner.calls if "--list" not in " ".join(c)
               and "--get" not in " ".join(c)]  # fmt: skip
    assert changes == [
        RM + 'rule service name="local-ai-web" drop',
        "firewall-cmd --permanent --zone=public --remove-service=local-ai-acme",
        "firewall-cmd --reload",
    ]
    assert not (host.root / "etc/firewalld/services/local-ai-web.xml").exists()
    assert (host.root / "etc/firewalld/services/http-custom.xml").exists()


# -- ufw ----------------------------------------------------------------------------------------
NUMBERED = """Status: active

     To                         Action      From
     --                         ------      ----
[ 1] 9931/tcp                   DENY IN     Anywhere                   # local-ai internal
[ 2] 22/tcp                     ALLOW IN    Anywhere
[ 3] 22/tcp                     LIMIT IN    Anywhere                   # local-ai ssh
[ 4] 22/tcp (v6)                ALLOW IN    Anywhere (v6)
"""


def test_ufw_rules(root_ctx: AppContext, host: Host) -> None:
    host.tools("ufw").script("ufw", "status", "numbered", out=NUMBERED)
    rendered = UfwBackend(root_ctx).render(make_policy())
    cmds = [" ".join(c) for c in rendered.commands]
    assert cmds[:2] == ["ufw --force delete 3", "ufw --force delete 1"]  # ours, descending
    prepends = [c for c in cmds if c.startswith("ufw prepend")]
    assert prepends == [  # reversed: final order = internal deny, sources allow, other deny
        "ufw prepend deny in log proto tcp from any to any port 9443 comment local-ai web sources",
        "ufw prepend allow in proto tcp from fd00::/8 to any port 9443 comment local-ai web",
        "ufw prepend allow in proto tcp from 10.0.0.0/8 to any port 9443 comment local-ai web",
        "ufw prepend deny in log proto tcp from any to any port 8081,9931 "
        "comment local-ai internal",
    ]
    assert cmds[-1] == "ufw allow in proto tcp from any to any port 80 comment local-ai acme"
    assert "ufw limit in proto tcp from any to any port 22 comment local-ai ssh" in cmds
    assert (
        "ufw allow in proto tcp from 2001:db8::50 to any port 22 comment local-ai ssh session"
        in cmds
    )
    assert all(c[:2] == ["ufw", "--dry-run"] for c in rendered.checks)


def test_ufw_enable_sequence(root_ctx: AppContext, host: Host) -> None:
    host.tools("ufw")
    cmds = [" ".join(c) for c in UfwBackend(root_ctx).render(make_policy(), enable=True).commands]
    assert cmds[:2] == ["ufw default deny incoming", "ufw default allow outgoing"]
    assert cmds[-1] == "ufw --force enable"
    assert (
        cmds.index("ufw limit in proto tcp from any to any port 22 comment local-ai ssh")
        < len(cmds) - 1
    )
    assert not any("prepend" in c for c in cmds)


def test_ufw_remove_only_ours(root_ctx: AppContext, host: Host, fake_runner: FakeRunner) -> None:
    host.tools("ufw").script("ufw", "status", "numbered", out=NUMBERED)
    with root_ctx.transaction("t") as tx:
        UfwBackend(root_ctx).remove(tx)
    deletes = [c for c in fake_runner.calls if "delete" in c]
    assert deletes == [("ufw", "--force", "delete", "3"), ("ufw", "--force", "delete", "1")]


# -- NixOS --------------------------------------------------------------------------------------
def test_nixos_snippet() -> None:
    text = nixos_snippet(make_policy())
    assert "allowedTCPPorts = [ 22 80 ];" in text
    assert "ip saddr 10.0.0.0/8 tcp dport 9443 accept" in text
    assert "ip6 saddr fd00::/8 tcp dport 9443 accept" in text
    assert "9931 (llama.cpp runtime)" in text
