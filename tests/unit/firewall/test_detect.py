"""Detection matrix: which manager is active, conflicts, distribution defaults."""

from __future__ import annotations

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConflictError
from local_ai_infra.firewall.detect import (
    choose_backend,
    detect_firewall,
    nft_input_drop_chains,
    parse_nft_tables,
)
from tests.unit.firewall.conftest import Host

FIREWALLD_NFT = """table inet firewalld {
\tchain filter_INPUT {
\t\ttype filter hook input priority filter + 10; policy accept;
\t}
}
table ip nat {
}
"""
OPERATOR_NFT = """table inet filter {
\tchain input {
\t\ttype filter hook input priority filter; policy drop;
\t}
}
table ip netavark {
}
"""


def test_firewalld_active(root_ctx: AppContext, host: Host) -> None:
    host.distro("rocky").tools("firewall-cmd", "nft").active("firewalld")
    host.script("nft", "list", "ruleset", out=FIREWALLD_NFT)
    facts = detect_firewall(root_ctx)
    assert facts.active == ["firewalld"]
    assert choose_backend(facts) == ("firewalld", False)


def test_ufw_active_as_root(root_ctx: AppContext, host: Host) -> None:
    host.tools("ufw", "iptables", "iptables-save")
    host.script("ufw", "status", out="Status: active\n")
    host.script(
        "iptables-save", out="*filter\n:ufw-user-input - [0:0]\n-A INPUT -j ufw-before-input\n"
    )
    facts = detect_firewall(root_ctx)
    assert facts.active == ["ufw"]
    assert choose_backend(facts) == ("ufw", False)


def test_ufw_without_root_reads_ufw_conf(app_ctx: AppContext, host: Host) -> None:
    host.tools("ufw").active("ufw").write("/etc/ufw/ufw.conf", "ENABLED=yes\nLOGLEVEL=low\n")
    facts = detect_firewall(app_ctx)
    ufw = facts.managers["ufw"]
    assert ufw.active
    assert not ufw.certain
    host.write("/etc/ufw/ufw.conf", "ENABLED=no\n")
    assert not detect_firewall(app_ctx).managers["ufw"].active  # ufw.service alone is not proof


def test_native_nftables_table(root_ctx: AppContext, host: Host) -> None:
    host.distro("debian").tools("nft")
    host.script("nft", "list", "ruleset", out=OPERATOR_NFT)
    facts = detect_firewall(root_ctx)
    assert facts.active == ["nftables"]
    assert facts.nft_foreign_input_drop == ["inet filter/input"]
    assert "native table inet filter" in facts.managers["nftables"].evidence


def test_known_tables_are_not_a_manager(root_ctx: AppContext, host: Host) -> None:
    host.distro("debian").tools("nft")
    ruleset = "table ip filter {\n}\ntable ip6 nat {\n}\ntable inet local_ai {\n}\n"
    host.script("nft", "list", "ruleset", out=ruleset + "table ip libvirt_network {\n}\n")
    facts = detect_firewall(root_ctx)
    assert facts.active == []
    assert "nft table inet local_ai" in facts.ours


def test_iptables_legacy_rules(root_ctx: AppContext, host: Host) -> None:
    host.distro("debian").tools("iptables", "iptables-legacy-save")
    host.script(
        "iptables-legacy-save",
        out="*filter\n:INPUT ACCEPT [0:0]\n-A INPUT -p tcp --dport 22 -j ACCEPT\n"
        "-A DOCKER-USER -j RETURN\n-A INPUT -j f2b-sshd\nCOMMIT\n",
    )
    facts = detect_firewall(root_ctx)
    assert facts.active == ["iptables"]
    assert "1 rule(s) outside known chains" in facts.managers["iptables"].evidence[0]


def test_iptables_only_tool_chains_is_not_a_manager(root_ctx: AppContext, host: Host) -> None:
    host.distro("debian").tools("iptables", "iptables-save")
    host.script(
        "iptables-save",
        out="*filter\n-A FORWARD -j DOCKER-USER\n-A DOCKER-USER -j RETURN\n"
        "-A INPUT -j LOCAL-AI\n:LOCAL-AI - [0:0]\nCOMMIT\n",
    )
    facts = detect_firewall(root_ctx)
    assert facts.active == []
    assert any("LOCAL-AI" in o for o in facts.ours)


@pytest.mark.parametrize(
    ("distro", "tools", "expected"),
    [
        ("ubuntu", ("ufw",), "ufw"),
        ("ubuntu", (), "nftables"),
        ("debian", (), "nftables"),
        ("rocky", (), "firewalld"),
        ("opensuse", (), "firewalld"),
        ("arch", (), "nftables"),
        ("alpine", (), "nftables"),
        ("nixos", (), "nixos"),
    ],
)
def test_none_active_uses_distribution_default(
    root_ctx: AppContext, host: Host, distro: str, tools: tuple[str, ...], expected: str
) -> None:
    host.distro(distro).tools(*tools)
    facts = detect_firewall(root_ctx)
    backend, enable = choose_backend(facts)
    assert backend == expected
    assert enable is (expected != "nixos")
    if distro == "alpine":
        assert "best effort" in facts.to_dict()["support"]


def test_several_active_refused(root_ctx: AppContext, host: Host) -> None:
    host.tools("ufw", "nft").active("nftables")
    host.script("ufw", "status", out="Status: active\n")
    facts = detect_firewall(root_ctx)
    assert sorted(facts.active) == ["nftables", "ufw"]
    with pytest.raises(ConflictError, match="several firewall managers"):
        choose_backend(facts)


def test_forced_backend_must_match_active(root_ctx: AppContext, host: Host) -> None:
    host.tools("ufw")
    host.script("ufw", "status", out="Status: active\n")
    facts = detect_firewall(root_ctx)
    with pytest.raises(ConflictError, match="but ufw is the active manager"):
        choose_backend(facts, "nftables")
    assert choose_backend(facts, "ufw") == ("ufw", False)


def test_parsers() -> None:
    assert parse_nft_tables(OPERATOR_NFT) == [("inet", "filter"), ("ip", "netavark")]
    assert nft_input_drop_chains(FIREWALLD_NFT) == []
