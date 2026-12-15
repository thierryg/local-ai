"""SSH port detection and current-session sources (anti-lockout facts)."""

from __future__ import annotations

from local_ai_infra.core.context import AppContext
from local_ai_infra.firewall.ssh import detect_ssh
from tests.unit.firewall.conftest import Host


def test_sshd_t_wins(root_ctx: AppContext, host: Host) -> None:
    host.tools("sshd").script("sshd", "-T", out="port 2222\nport 22\nlistenaddress [::]:2222\n")
    facts = detect_ssh(root_ctx)
    assert facts.ports == (2222, 22)
    assert facts.port_sources == ("sshd -T",)


def test_config_and_includes(app_ctx: AppContext, host: Host) -> None:
    host.write("/etc/ssh/sshd_config", "Include /etc/ssh/sshd_config.d/*.conf\n#Port 99\n")
    host.write("/etc/ssh/sshd_config.d/10-port.conf", "Port 2200\nListenAddress 10.0.0.1:2201\n")
    host.write("/etc/ssh/sshd_config.d/20-match.conf", "Match User x\n  Port 7\n")
    facts = detect_ssh(app_ctx)
    assert facts.ports == (2200, 2201)


def test_socket_activation(app_ctx: AppContext, host: Host) -> None:
    host.write("/etc/ssh/sshd_config", "")
    host.write(
        "/etc/systemd/system/ssh.socket.d/addresses.conf",
        "[Socket]\nListenStream=\nListenStream=0.0.0.0:2022\n",
    )
    assert detect_ssh(app_ctx).ports == (2022,)


def test_fallback_22(app_ctx: AppContext, host: Host) -> None:
    (host.root / "etc/ssh/sshd_config").unlink()
    facts = detect_ssh(app_ctx)
    assert facts.ports == (22,)
    assert "fallback" in facts.port_sources[0]


def test_current_session_kept(app_ctx: AppContext, host: Host) -> None:
    host.ssh_session("203.0.113.7 51234 198.51.100.2 2222")
    host.script(
        "ss", "-Htn", "state", "established",
        out="0 0 198.51.100.2:2222 203.0.113.7:51234\n"
        "0 0 [::ffff:198.51.100.2]:22 [::ffff:192.0.2.9]:40000\n"
        "0 0 [2001:db8::2]:22 [2001:db8::50]:40001\n"
        "0 0 127.0.0.1:22 127.0.0.1:5555\n"
        "0 0 198.51.100.2:443 192.0.2.77:1\n",
    )  # fmt: skip
    facts = detect_ssh(app_ctx)
    assert facts.ports == (22, 2222)  # the session's port is added even if not configured
    assert facts.sessions == ("203.0.113.7", "192.0.2.9", "2001:db8::50")
    assert facts.current == "203.0.113.7 51234 198.51.100.2 2222"


def test_configured_ports_keep_session_port(app_ctx: AppContext, host: Host) -> None:
    host.ssh_session("203.0.113.7 51234 198.51.100.2 22")
    facts = detect_ssh(app_ctx, (2222,))
    assert facts.ports == (2222, 22)
    assert "absent from firewall.ssh_ports" in facts.notes[0]
