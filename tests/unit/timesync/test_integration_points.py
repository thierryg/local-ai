"""Firewall egress already allows NTP; Prometheus rules use node_exporter's timex metrics."""

from __future__ import annotations

import inspect
from pathlib import Path

import yaml

from local_ai_infra.firewall.backends import iptables, nftables

REPO = Path(__file__).resolve().parents[3]


def test_restricted_egress_allows_ntp() -> None:
    # firewall.egress=restricted is the only egress filter (nftables/iptables; ufw and
    # firewalld do not filter output): UDP 123 is in its allow list, nothing to add.
    assert "udp dport { 67, 123, 547 } accept" in inspect.getsource(nftables)
    assert '"67,123,547"' in inspect.getsource(iptables)


def test_time_alert_rules() -> None:
    data = yaml.safe_load((REPO / "monitoring/prometheus/rules/local-ai.rules.yml").read_text())
    group = next(g for g in data["groups"] if g["name"] == "local-ai-time")
    alerts = {r["alert"]: r for r in group["rules"]}
    assert "node_timex_sync_status" in alerts["LocalAIClockNotSynchronized"]["expr"]
    assert "node_timex_maxerror_seconds" in alerts["LocalAIClockNotSynchronized"]["expr"]
    assert "node_timex_offset_seconds" in alerts["LocalAIClockOffsetHigh"]["expr"]
    assert all(r["labels"]["severity"] == "warning" for r in group["rules"])
