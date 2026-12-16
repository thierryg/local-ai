"""Shipped stack configuration: syntax, loopback binding, metric names, hardening, pins.

promtool / amtool / `alloy fmt` are not required: these checks run everywhere. Operators with
promtool can additionally run `promtool check rules monitoring/prometheus/rules/*.yml`.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from local_ai_infra.monitoring.normalize import RULES, TARGETS
from local_ai_infra.monitoring.stack.render import UNIT_FILES, render_prometheus, render_unit
from local_ai_infra.settings import Settings

REPO = Path(__file__).resolve().parents[3]
MON = REPO / "monitoring"
UNITS = REPO / "systemd"
OLD_DCGM = re.compile(
    r"DCGM_FI_DEV_(GPU_UTIL|FB_USED|FB_FREE|POWER_USAGE|GPU_TEMP|MEM_COPY_UTIL)\b"
)


def load_yaml(relative: str) -> Any:
    return yaml.safe_load((MON / relative).read_text())


def dashboards() -> dict[str, dict[str, Any]]:
    return {
        p.name: json.loads(p.read_text()) for p in (MON / "grafana" / "dashboards").glob("*.json")
    }


def all_exprs(dashboard: dict[str, Any]) -> list[str]:
    return [t["expr"] for p in dashboard["panels"] for t in p.get("targets", [])]


@pytest.mark.parametrize("path", sorted(str(p.relative_to(MON)) for p in MON.rglob("*.y*ml")))
def test_yaml_files_parse(path: str) -> None:
    assert isinstance(load_yaml(path), dict)


def test_prometheus_scrapes_loopback_only() -> None:
    config = load_yaml("prometheus/prometheus.yml")
    targets = [
        t for job in config["scrape_configs"] for sc in job["static_configs"] for t in sc["targets"]
    ]
    assert targets
    assert all(t.startswith("127.0.0.1:") for t in targets)
    ports = {
        job["job_name"]: job["static_configs"][0]["targets"][0].split(":")[1]
        for job in config["scrape_configs"]
    }
    assert ports["node"] == "9100"
    assert ports["dcgm"] == "9400"
    assert ports["smartctl"] == "9633"
    assert ports["local-ai-agent"] == "9464"
    assert ports["vllm"] == "8000"
    assert ports["llama-cpp"] == "9931"


def test_rules_structure_and_new_dcgm_names() -> None:
    text = (MON / "prometheus/rules/local-ai.rules.yml").read_text()
    assert not OLD_DCGM.search(text)
    rules = [r for g in yaml.safe_load(text)["groups"] for r in g["rules"]]
    alerts = {r["alert"]: r for r in rules if "alert" in r}
    expected = {
        "LocalAITargetDown",
        "LocalAIGpuMemoryHigh",
        "LocalAIGpuTemperatureHigh",
        "LocalAINodeMemoryPressure",
        "LocalAIDiskFreeLow",
        "LocalAIProbeTtftHigh",
        "LocalAIProbeErrors",
    }
    assert expected <= set(alerts)
    for alert in alerts.values():
        assert alert["labels"]["severity"] in ("warning", "critical")
        assert alert["annotations"]["summary"]
    assert "0.95" in alerts["LocalAIGpuMemoryHigh"]["expr"]
    assert (
        "node_pressure_memory_waiting_seconds_total" in alerts["LocalAINodeMemoryPressure"]["expr"]
    )


def test_recording_rules_cover_the_python_normalizer() -> None:
    rules = [
        r for g in load_yaml("prometheus/rules/local-ai.rules.yml")["groups"] for r in g["rules"]
    ]
    records = {r["record"] for r in rules if "record" in r}
    exprs = " ".join(r["expr"] for r in rules if "record" in r)
    for name in TARGETS:
        base = name.removesuffix("_total")
        assert any(rec == name or rec.startswith(base + ":") for rec in records), name
    for rule in RULES:
        assert rule.source in exprs, rule.source


def test_dashboards_are_valid_and_use_provisioned_datasources() -> None:
    uids = {
        d["uid"] for d in load_yaml("grafana/provisioning/datasources/local-ai.yml")["datasources"]
    }
    boards = dashboards()
    assert set(boards) == {"local-ai-overview.json", "local-ai-logs.json"}
    for board in boards.values():
        ids = [p["id"] for p in board["panels"]]
        assert len(ids) == len(set(ids))
        for panel in board["panels"]:
            if panel["type"] == "row":
                continue
            assert panel["datasource"]["uid"] in uids
            assert panel["targets"]
            grid = panel["gridPos"]
            assert grid["x"] + grid["w"] <= 24
    overview = " ".join(all_exprs(boards["local-ai-overview.json"]))
    assert not OLD_DCGM.search(overview)
    for metric in (
        "node_cpu_seconds_total",
        "node_memory_MemAvailable_bytes",
        "node_pressure_memory_waiting_seconds_total",
        "DCGM_FI_DEV_GPU_UTIL_RATIO",
        "DCGM_FI_DEV_FB_USED_BYTES",
        "DCGM_FI_DEV_GPU_TEMP_CELSIUS",
        "DCGM_FI_DEV_BOARD_POWER_WATTS",
        "node_disk_read_bytes_total",
        "node_network_receive_bytes_total",
        "node_network_transmit_bytes_total",
        "local_ai_runtime_ttft_seconds:p95",
        "local_ai_runtime_kv_cache_usage_ratio",
        "local_ai_runtime_requests_waiting",
        "local_ai_probe_ttft_seconds:p95_1h",
        "local_ai_probe_tokens_per_second",
    ):
        assert metric in overview, metric
    logs = " ".join(all_exprs(boards["local-ai-logs.json"]))
    assert 'event="oom"' in logs
    assert "gpu_xid" in logs
    assert 'unit=~"local-ai-.+"' in logs


def test_loki_and_grafana_bind_loopback() -> None:
    loki = load_yaml("loki/loki-config.yaml")
    assert loki["auth_enabled"] is False
    assert loki["server"]["http_listen_address"] == "127.0.0.1"
    assert loki["server"]["grpc_listen_address"] == "127.0.0.1"
    assert loki["common"]["path_prefix"] == "/var/lib/local-ai/loki"
    assert loki["compactor"]["retention_enabled"] is True
    ini = (MON / "grafana" / "grafana.ini").read_text()
    assert re.search(r"(?m)^http_addr = 127\.0\.0\.1$", ini)
    assert "admin_password" not in ini
    assert re.search(r"(?m)^reporting_enabled = false$", ini)


def test_alloy_config_shape() -> None:
    text = (MON / "alloy" / "config.alloy").read_text()
    code = "\n".join(line.split("//", 1)[0] for line in text.splitlines())
    code = re.sub(r'"(?:\\.|[^"\\])*"', '""', code)  # drop string contents
    assert code.count("{") == code.count("}")
    assert code.count("[") == code.count("]")
    for component in (
        'loki.source.journal "local_ai"',
        'loki.source.file "local_ai_logs"',
        'local.file_match "local_ai_logs"',
        'loki.write "local"',
        'loki.relabel "journal"',
        'loki.process "journal"',
    ):
        assert component in text
    assert "http://127.0.0.1:3100/loki/api/v1/push" in text
    assert "/var/log/local-ai/*.log" in text
    assert "NVRM: Xid" in text
    assert "Out of memory" in text
    assert "prometheus.exporter.unix" not in code  # node_exporter is the metrics source


def test_alertmanager_example() -> None:
    am = load_yaml("alertmanager/alertmanager.yml")
    names = {r["name"] for r in am["receivers"]}
    assert am["route"]["receiver"] in names


def test_versions_catalog_is_pinned() -> None:
    data = tomllib.loads((REPO / "config" / "monitoring-versions.toml").read_text())
    for key, comp in data["components"].items():
        if "url" in comp:
            assert set(comp["sha256"]) == {"amd64", "arm64"}, key
            assert all(re.fullmatch(r"[0-9a-f]{64}", v) for v in comp["sha256"].values()), key
            assert comp["url"].startswith("https://")
        else:
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", comp["digest"]), key
    assert data["components"]["loki"]["version"].startswith("3.")  # 4.0 is only an RC


VALUES = {
    "VERSION": "1.0",
    "LOCAL_AI_BIN": "/usr/bin/local-ai",
    "AGENT_LISTEN": "127.0.0.1:9464",
    "PROMETHEUS_RETENTION": "30d",
    "SMARTCTL": "/usr/sbin/smartctl",
    "ENGINE": "/usr/bin/podman",
    "IMAGE": "nvcr.io/x@sha256:" + "0" * 64,
    "GPU_FLAGS": "--device nvidia.com/gpu=all",
    "CREDENTIALS": "LoadCredential=runtime-api-key:/etc/local-ai/tokens/api.token",
}


@pytest.mark.parametrize("component", sorted(UNIT_FILES))
def test_units_render_hardened_and_loopback(component: str) -> None:
    text = render_unit(component, VALUES)
    assert not re.search(r"@[A-Z_]+@", text)
    assert "[Install]" in text
    assert "WantedBy=multi-user.target" in text
    exec_start = next(line for line in text.splitlines() if line.startswith("ExecStart="))
    listen = re.findall(r"(?:listen-addr(?:ess)?=|--listen |-p )(\S+)", exec_start)
    assert all(v.startswith("127.0.0.1:") for v in listen), exec_start
    if " run --rm " in exec_start:  # container units: the engine needs privileges
        assert "-p 127.0.0.1:" in exec_start
        assert "@sha256:" in exec_start  # pinned by digest
        return
    for key in (
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "ProtectHome=yes",
        "PrivateTmp=yes",
        "SystemCallFilter=@system-service",
        "RestrictNamespaces=yes",
        "CapabilityBoundingSet=",
    ):
        assert key in text, (component, key)
    assert "User=root" not in text or component == "smartctl-exporter"


def test_render_prometheus_follows_settings() -> None:
    settings = Settings.model_validate(
        {
            "runtimes": {"vllm": {"enabled": True, "port": 8001}, "llama_cpp": {"enabled": False}},
            "monitoring": {"agent_port": 9500},
        }
    )
    rendered = yaml.safe_load(
        render_prometheus(settings, ["prometheus", "node-exporter", "agent", "alertmanager"])
    )
    jobs = {j["job_name"]: j["static_configs"][0]["targets"] for j in rendered["scrape_configs"]}
    assert jobs == {
        "prometheus": ["127.0.0.1:9090"],
        "node": ["127.0.0.1:9100"],
        "local-ai-agent": ["127.0.0.1:9500"],
        "local-ai-api": ["127.0.0.1:8081"],
        "alertmanager": ["127.0.0.1:9093"],
        "vllm": ["127.0.0.1:8001"],
    }
    assert rendered["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"] == [
        "127.0.0.1:9093"
    ]
