"""Policy: ports from the settings, exposure needs sources, ACME only for letsencrypt."""

from __future__ import annotations

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.firewall.policy import Policy, build_policy, settings_for
from local_ai_infra.firewall.ssh import SshFacts
from local_ai_infra.settings.firewall import FirewallSettings
from tests.unit.firewall.conftest import Host

SSH = SshFacts((22,), ("test",), ("203.0.113.7",), "203.0.113.7 1 198.51.100.2 22")
LE_WEB = "web:\n  tls_mode: letsencrypt\n  domain: ai.example.org\n  acme_email: ops@example.org\n"


def web(host: Host, yaml_text: str = "web:\n  public_port: 9443\n") -> None:
    host.write("/etc/systemd/system/local-ai-caddy.service", "[Unit]\n")
    host.write("/etc/local-ai/web.yaml", yaml_text)


def policy(ctx: AppContext, ssh: SshFacts = SSH, **fw: object) -> Policy:
    return build_policy(ctx, FirewallSettings.model_validate(fw), ssh)


def ports(p: Policy, action: str) -> set[int]:
    return {r.port for r in p.rules if r.action == action}


def test_internal_ports_from_settings(app_ctx: AppContext, host: Host) -> None:
    host.write(
        "/etc/local-ai/config.yaml",
        "runtimes:\n  llama_cpp:\n    port: 9999\n  ollama:\n    enabled: true\n"
        "monitoring:\n  agent_port: 9500\n",
    )
    blocked = ports(policy(app_ctx), "block")
    assert {9999, 11434, 9500, 8081, 9090, 9093, 3000, 3100, 12345, 9100, 50052} <= blocked
    assert 9931 not in blocked  # moved by the settings: never hardcoded
    assert 8000 not in blocked  # vLLM disabled: its default port may belong to another service
    assert 22 not in blocked


def test_gpu_exporters_only_when_installed(app_ctx: AppContext, host: Host) -> None:
    assert not {9400, 5000} & ports(policy(app_ctx), "block")
    host.write("/etc/systemd/system/local-ai-dcgm-exporter.service", "")
    assert 9400 in ports(policy(app_ctx), "block")


def test_ssh_port_never_blocked(app_ctx: AppContext, host: Host) -> None:
    ssh = SshFacts((9931,), ("test",), ())
    p = policy(app_ctx, ssh)
    assert 9931 not in ports(p, "block")
    assert any("never blocked" in n for n in p.notes)


def test_exposure_requires_sources(app_ctx: AppContext, host: Host) -> None:
    web(host)
    p = policy(app_ctx)
    assert {9443, 8090, 80} <= ports(p, "block")
    assert any("allowed_sources is empty" in w for w in p.warnings)
    p = policy(app_ctx, allowed_sources=["10.0.0.0/8", "fd00::/8"])
    restricted = [r for r in p.rules if r.action == "restrict"]
    assert [(r.port, r.sources) for r in restricted] == [(9443, ("10.0.0.0/8", "fd00::/8"))]
    assert 8443 in ports(p, "block")  # API front not exposed without server.allow_lan
    assert not p.warnings


def test_api_exposed_with_allow_lan(app_ctx: AppContext, host: Host) -> None:
    web(host)
    host.write("/etc/local-ai/config.yaml", "server:\n  allow_lan: true\n  bind_address: 0.0.0.0\n")
    p = policy(app_ctx, allowed_sources=["192.168.1.0/24"], expose_web="no")
    assert ports(p, "restrict") == {8443}
    assert 9443 in ports(p, "block")


def test_wildcard_source_warns(app_ctx: AppContext, host: Host) -> None:
    web(host)
    p = policy(app_ctx, allowed_sources=["0.0.0.0/0"])
    assert any("whole Internet" in w for w in p.warnings)


def test_acme_only_for_letsencrypt(app_ctx: AppContext, host: Host) -> None:
    web(host)
    assert 80 not in ports(policy(app_ctx), "allow")
    web(host, LE_WEB)
    p = policy(app_ctx)
    acme = [r for r in p.rules if r.port == 80]
    assert [(r.action, r.sources) for r in acme] == [("allow", ())]
    assert 80 not in ports(policy(app_ctx, acme_http=False), "allow")


def test_rows_show_ssh_and_sessions(app_ctx: AppContext, host: Host) -> None:
    rows = policy(app_ctx).rows()
    assert rows[0][1] == "SSH"
    assert rows[0][3] == "any"
    assert rows[1][1] == "SSH (current sessions)"
    assert rows[1][3] == "203.0.113.7"


def test_settings_file_and_validation(app_ctx: AppContext, host: Host) -> None:
    host.write("/etc/local-ai/firewall.yaml", "firewall:\n  allowed_sources: [10.1.2.3/8]\n")
    assert settings_for(app_ctx).allowed_sources == ("10.0.0.0/8",)
    host.write("/etc/local-ai/firewall.yaml", "allowed_sources: [nope]\n")
    with pytest.raises(ConfigError, match="not an IP address"):
        settings_for(app_ctx)
