"""The API front scrape job follows settings.api_front (added during integration)."""

from __future__ import annotations

import yaml

from local_ai_infra.monitoring.stack.render import render_prometheus
from local_ai_infra.settings import load_settings


def _jobs(environ: dict[str, str]) -> dict[str, list[str]]:
    text = render_prometheus(load_settings(None, environ=environ), ["prometheus", "agent"])
    data = yaml.safe_load(text)
    return {j["job_name"]: j["static_configs"][0]["targets"] for j in data["scrape_configs"]}


def test_api_front_job_follows_internal_port() -> None:
    jobs = _jobs({"LOCAL_AI__API_FRONT__INTERNAL_PORT": "18081"})
    assert jobs["local-ai-api"] == ["127.0.0.1:18081"]


def test_api_front_job_dropped_when_disabled() -> None:
    assert "local-ai-api" not in _jobs({"LOCAL_AI__API_FRONT__ENABLED": "false"})
