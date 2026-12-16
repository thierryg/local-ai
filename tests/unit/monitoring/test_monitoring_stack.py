"""Monitoring stack plan / install / verify with FakeRunner, fake_root and MockTransport."""

from __future__ import annotations

import hashlib
import io
import re
import stat
import tarfile
import zipfile
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import yaml
from tests.conftest import FakeRunner

from local_ai_infra.core.console import Console
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, IntegrityError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.monitoring import stack
from local_ai_infra.monitoring.stack import (
    PlannedComponent,
    install_monitoring_stack,
    plan_monitoring_stack,
    select_components,
    verify_monitoring_stack,
)
from local_ai_infra.monitoring.stack.artifacts import extract_archive, make_executable
from local_ai_infra.monitoring.stack.catalog import ComponentSpec, load_catalog


def by_name(plan: list[PlannedComponent]) -> dict[str, PlannedComponent]:
    return {p.name: p for p in plan}


def write_config(root: Path, text: str) -> None:
    path = root / "etc" / "local-ai" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# -- plan ------------------------------------------------------------------------------------
def test_plan_nvidia_with_podman_and_cdi(
    app_ctx: AppContext, fake_runner: FakeRunner, fake_root: Path
) -> None:
    fake_runner.available = {"podman", "smartctl"}
    (fake_root / "etc" / "cdi").mkdir(parents=True)
    (fake_root / "etc" / "cdi" / "nvidia.yaml").write_text("cdiVersion: 0.6.0\n")
    plan = by_name(plan_monitoring_stack(app_ctx, {"gpus": [{"vendor": "NVIDIA Corporation"}]}))
    dcgm = plan["dcgm-exporter"]
    assert dcgm.method == "container"
    assert dcgm.gpu_flags == ("--device", "nvidia.com/gpu=all")
    assert dcgm.spec is not None
    assert dcgm.spec.pinned_image is not None
    assert dcgm.spec.pinned_image.startswith("nvcr.io/nvidia/k8s/dcgm-exporter@sha256:")
    assert plan["amd-metrics-exporter"].method == "skip"
    assert plan["smartctl-exporter"].method == "release-archive"
    assert {plan[n].method for n in ("prometheus", "loki", "alloy", "grafana")} == {
        "release-archive"
    }
    assert plan["agent"].method == "builtin"
    assert plan["agent"].port == 9464


def test_plan_gpu_exporter_reasons(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    plan = by_name(plan_monitoring_stack(app_ctx, {"gpus": [{"vendor": "nvidia"}]}))
    assert plan["dcgm-exporter"].method == "skip"
    assert "container engine" in plan["dcgm-exporter"].reason
    assert "smartmontools" in plan["smartctl-exporter"].reason

    fake_runner.available = {"docker"}
    plan = by_name(plan_monitoring_stack(app_ctx, {"gpus": [{"vendor": "nvidia"}]}))
    assert "Container Toolkit" in plan["dcgm-exporter"].reason
    fake_runner.available = {"docker", "nvidia-ctk"}
    plan = by_name(plan_monitoring_stack(app_ctx, {"gpus": [{"vendor": "nvidia"}]}))
    assert plan["dcgm-exporter"].gpu_flags == ("--gpus", "all")

    plan = by_name(
        plan_monitoring_stack(
            app_ctx, {"gpu": {"devices": [{"vendor": "Advanced Micro Devices, Inc. [AMD/ATI]"}]}}
        )
    )
    assert plan["amd-metrics-exporter"].method == "container"
    assert plan["dcgm-exporter"].reason == "no NVIDIA GPU in the hardware inventory"

    plan = by_name(plan_monitoring_stack(app_ctx, {"gpus": [{"vendor": "Intel"}]}))
    assert "Intel" in plan["dcgm-exporter"].reason


def test_plan_pci_fallback_without_inventory(
    app_ctx: AppContext, fake_runner: FakeRunner, fake_root: Path
) -> None:
    fake_runner.available = {"docker", "nvidia-container-runtime"}
    dev = fake_root / "sys" / "bus" / "pci" / "devices" / "0000:01:00.0"
    dev.mkdir(parents=True)
    (dev / "class").write_text("0x030200\n")
    (dev / "vendor").write_text("0x10de\n")
    assert by_name(plan_monitoring_stack(app_ctx, None))["dcgm-exporter"].method == "container"


@pytest.mark.parametrize(
    ("config", "skipped", "kept"),
    [
        (
            "monitoring:\n  stack: exporters-only\n",
            {"prometheus", "grafana", "loki", "alloy", "alertmanager"},
            {"node-exporter", "agent"},
        ),
        ("monitoring:\n  logs: journald-only\n", {"loki", "alloy"}, {"prometheus", "grafana"}),
        ("monitoring:\n  stack: none\n", set(stack.COMPONENT_ORDER), set()),
        (
            "monitoring:\n  node_exporter: false\n  gpu_exporter: none\n",
            {"node-exporter", "dcgm-exporter"},
            {"prometheus"},
        ),
    ],
)
def test_plan_follows_settings(
    fake_root: Path, app_ctx: AppContext, config: str, skipped: set[str], kept: set[str]
) -> None:
    write_config(fake_root, config)
    plan = by_name(plan_monitoring_stack(app_ctx, {"gpus": [{"vendor": "nvidia"}]}))
    assert {n for n in skipped if plan[n].selected} == set()
    assert all(plan[n].selected for n in kept)


def test_plan_refuses_non_loopback_agent(fake_root: Path, app_ctx: AppContext) -> None:
    write_config(fake_root, "monitoring:\n  agent_bind: 0.0.0.0\n")
    with pytest.raises(ConfigError, match="non-loopback"):
        plan_monitoring_stack(app_ctx, None)


def test_select_components(app_ctx: AppContext) -> None:
    plan = plan_monitoring_stack(app_ctx, {"gpus": []})
    chosen = by_name(select_components(plan, ["prometheus", " agent"]))
    assert chosen["prometheus"].selected
    assert chosen["agent"].selected
    assert chosen["grafana"].reason == "not requested"
    with pytest.raises(UsageError, match="promtail"):
        select_components(plan, ["promtail"])


# -- install -----------------------------------------------------------------------------------
def make_tar(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def make_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in members.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFREG | 0o755) << 16
            zf.writestr(info, data)
    return buf.getvalue()


class Artifacts:
    """Fake release host: URL -> bytes, plus specs pointing at it."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []

    def spec(
        self, base: ComponentSpec, data: bytes, ext: str, *, sha: str | None = "auto"
    ) -> ComponentSpec:
        url = f"https://releases.example.invalid/{base.key}-{{version}}-{{arch}}.{ext}"
        self.files[url.format(version=base.version, arch="amd64")] = data
        digest = hashlib.sha256(data).hexdigest() if sha == "auto" else sha
        return replace(base, url=url, sha256={"amd64": digest} if digest else {})

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(str(request.url))
            data = self.files.get(str(request.url))
            return httpx.Response(200, content=data) if data is not None else httpx.Response(404)

        return httpx.MockTransport(handler)


@pytest.fixture
def amd64(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stack, "host_arch", lambda: "amd64")


def build_plan(
    app_ctx: AppContext, artifacts: Artifacts, **sha: str | None
) -> list[PlannedComponent]:
    catalog = load_catalog()
    plan = select_components(
        plan_monitoring_stack(app_ctx, {"gpus": []}), ["prometheus", "loki", "grafana", "agent"]
    )
    archives = {
        "prometheus": (
            make_tar(
                {
                    "prometheus-3.17.0.linux-amd64/prometheus": b"#!prom",
                    "prometheus-3.17.0.linux-amd64/LICENSE": b"Apache",
                }
            ),
            "tar.gz",
        ),
        "loki": (make_zip({"loki-linux-amd64": b"#!loki"}), "zip"),
        "grafana": (make_tar({"grafana-13.4.0/bin/grafana": b"#!graf"}), "tar.gz"),
    }
    out = []
    for planned in plan:
        comp = planned
        if comp.name in archives:
            data, ext = archives[comp.name]
            spec = artifacts.spec(
                catalog[stack.CATALOG_KEY[comp.name]], data, ext, sha=sha.get(comp.name, "auto")
            )
            comp = replace(comp, spec=spec)
        out.append(comp)
    return out


def run_install(
    ctx: AppContext, plan: list[PlannedComponent], artifacts: Artifacts, **kw: bool
) -> None:
    with httpx.Client(transport=artifacts.transport()) as client, ctx.transaction("test") as tx:
        install_monitoring_stack(ctx, tx, plan, http_client=client, **kw)


@pytest.mark.usefixtures("amd64")
def test_install_writes_everything_through_the_transaction(
    app_ctx: AppContext, fake_runner: FakeRunner, fake_root: Path, console_stream: io.StringIO
) -> None:
    fake_runner.script[("getent", "passwd", "local-ai-mon")] = (2, "", "")
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    fake_runner.script[("systemctl", "is-active")] = (3, "", "")
    artifacts = Artifacts()
    plan = build_plan(app_ctx, artifacts)
    run_install(app_ctx, plan, artifacts)

    opt = fake_root / "opt" / "local-ai"
    assert (opt / "prometheus" / "3.17.0" / "prometheus").read_bytes() == b"#!prom"
    assert (opt / "prometheus" / "current").readlink() == Path("3.17.0")
    loki_bin = opt / "loki" / "3.7.11" / "loki"
    assert loki_bin.read_bytes() == b"#!loki"
    assert loki_bin.stat().st_mode & stat.S_IXUSR
    assert (opt / "grafana" / "current" / "bin" / "grafana").exists()

    etc = fake_root / "etc" / "local-ai" / "monitoring"
    prom = yaml.safe_load((etc / "prometheus" / "prometheus.yml").read_text())
    assert [j["job_name"] for j in prom["scrape_configs"]] == [
        "prometheus",
        "local-ai-agent",
        "local-ai-api",
        "loki",
        "grafana",
        "llama-cpp",
    ]
    assert "alerting" not in prom  # alertmanager not selected
    assert (etc / "prometheus" / "rules" / "local-ai.rules.yml").exists()
    datasources = yaml.safe_load(
        (etc / "grafana/provisioning/datasources/local-ai.yml").read_text()
    )
    assert {d["uid"] for d in datasources["datasources"]} == {
        "local-ai-prometheus",
        "local-ai-loki",
    }
    assert (etc / "grafana" / "dashboards" / "local-ai-logs.json").exists()

    password = fake_root / "etc" / "local-ai" / "tokens" / "grafana-admin"
    assert stat.S_IMODE(password.stat().st_mode) == 0o600
    assert password.read_text().strip() not in console_stream.getvalue()

    units = fake_root / "etc" / "systemd" / "system"
    for unit in ("local-ai-prometheus", "local-ai-loki", "local-ai-grafana", "local-ai-agent"):
        text = (units / f"{unit}.service").read_text()
        assert not re.search(r"@[A-Z_]+@", text), unit
        assert "NoNewPrivileges=yes" in text
    assert (
        "--web.listen-address=127.0.0.1:9090" in (units / "local-ai-prometheus.service").read_text()
    )
    assert "--listen 127.0.0.1:9464" in (units / "local-ai-agent.service").read_text()

    calls = fake_runner.calls
    useradd = next(c for c in calls if c[0] == "useradd")
    assert useradd[-1] == "local-ai-mon"
    assert "--system" in useradd
    assert ("systemctl", "daemon-reload") in calls
    assert ("systemctl", "enable", "--now", "local-ai-grafana.service") in calls
    assert not any(c[:2] == ("systemctl", "restart") for c in calls)


@pytest.mark.usefixtures("amd64")
def test_install_is_idempotent(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    artifacts = Artifacts()
    plan = build_plan(app_ctx, artifacts)
    run_install(app_ctx, plan, artifacts)
    downloads = len(artifacts.requests)
    fake_runner.calls.clear()
    with (
        httpx.Client(transport=artifacts.transport()) as client,
        app_ctx.transaction("again") as tx,
    ):
        install_monitoring_stack(app_ctx, tx, plan, http_client=client)
        kinds = {a.kind for a in tx.actions}
    assert len(artifacts.requests) == downloads  # verified cache reused
    assert kinds == {"run"}  # no file written, nothing extracted
    assert not any(c[:2] == ("systemctl", "restart") for c in fake_runner.calls)
    assert not any(c[0] == "useradd" for c in fake_runner.calls)


@pytest.mark.usefixtures("amd64")
def test_config_change_restarts_active_unit(
    app_ctx: AppContext, fake_runner: FakeRunner, fake_root: Path
) -> None:
    artifacts = Artifacts()
    plan = [p for p in build_plan(app_ctx, artifacts) if p.name in ("prometheus",)]
    run_install(app_ctx, plan, artifacts)
    write_config(fake_root, "monitoring:\n  prometheus_retention: 90d\n")
    ctx = AppContext(
        console=app_ctx.console, paths=app_ctx.paths, runner=fake_runner, interactive=False
    )
    run_install(ctx, plan, artifacts)
    assert ("systemctl", "restart", "local-ai-prometheus.service") in fake_runner.calls
    unit = fake_root / "etc" / "systemd" / "system" / "local-ai-prometheus.service"
    assert "--storage.tsdb.retention.time=90d" in unit.read_text()


@pytest.mark.usefixtures("amd64")
def test_missing_checksum_is_refused_before_any_change(
    app_ctx: AppContext, fake_root: Path
) -> None:
    artifacts = Artifacts()
    plan = build_plan(app_ctx, artifacts, loki=None)
    with pytest.raises(IntegrityError, match="no pinned SHA-256 for loki"):
        run_install(app_ctx, plan, artifacts)
    assert artifacts.requests == []
    assert not (fake_root / "opt").exists()
    assert not (fake_root / "etc" / "systemd").exists()


@pytest.mark.usefixtures("amd64")
def test_allow_unverified_download(
    app_ctx: AppContext, fake_root: Path, console_stream: io.StringIO
) -> None:
    artifacts = Artifacts()
    plan = build_plan(app_ctx, artifacts, loki=None)
    run_install(app_ctx, plan, artifacts, allow_unverified=True)
    assert (fake_root / "opt" / "local-ai" / "loki" / "current" / "loki").exists()
    assert "NOT be verified" in console_stream.getvalue()


@pytest.mark.usefixtures("amd64")
def test_checksum_mismatch_rolls_back(app_ctx: AppContext, fake_root: Path) -> None:
    artifacts = Artifacts()
    plan = build_plan(app_ctx, artifacts, grafana="0" * 64)
    with pytest.raises(IntegrityError, match="mismatch"):
        run_install(app_ctx, plan, artifacts)
    assert not (fake_root / "opt" / "local-ai" / "prometheus").exists()
    assert not list((fake_root / "var" / "cache" / "local-ai" / "downloads").glob("grafana*"))


@pytest.mark.usefixtures("amd64")
def test_failure_after_install_rolls_everything_back(
    app_ctx: AppContext, fake_runner: FakeRunner, fake_root: Path
) -> None:
    fake_runner.script[("systemctl", "is-enabled")] = (1, "", "")
    artifacts = Artifacts()
    plan = build_plan(app_ctx, artifacts)

    def install_then_fail() -> None:
        with (
            httpx.Client(transport=artifacts.transport()) as client,
            app_ctx.transaction("boom") as tx,
        ):
            install_monitoring_stack(app_ctx, tx, plan, http_client=client)
            raise RuntimeError("later step failed")

    with pytest.raises(RuntimeError, match="later step"):
        install_then_fail()
    assert not (fake_root / "opt" / "local-ai" / "prometheus" / "3.17.0").exists()
    assert not (fake_root / "opt" / "local-ai" / "prometheus" / "current").is_symlink()
    assert not (fake_root / "etc" / "systemd" / "system" / "local-ai-prometheus.service").exists()
    assert ("systemctl", "disable", "--now", "local-ai-prometheus.service") in fake_runner.calls


@pytest.mark.usefixtures("amd64")
def test_dry_run_changes_nothing(fake_root: Path, console: Console) -> None:
    runner = FakeRunner(console, dry_run=True)
    ctx = AppContext(
        console=console, paths=Paths(fake_root), runner=runner, dry_run=True, interactive=False
    )
    artifacts = Artifacts()
    plan = build_plan(ctx, artifacts)
    run_install(ctx, plan, artifacts)
    assert artifacts.requests == []
    assert not (fake_root / "opt").exists()
    assert not (fake_root / "etc" / "local-ai" / "monitoring").exists()


def test_nothing_selected(app_ctx: AppContext, console_stream: io.StringIO) -> None:
    plan = [replace(p, method="skip") for p in plan_monitoring_stack(app_ctx, None)]
    with app_ctx.transaction("noop") as tx:
        install_monitoring_stack(app_ctx, tx, plan)
    assert "nothing to install" in console_stream.getvalue()


def test_extraction_rejects_traversal(tmp_path: Path) -> None:
    evil_tar = tmp_path / "evil.tar.gz"
    evil_tar.write_bytes(make_tar({"../escape": b"x"}))
    with pytest.raises(IntegrityError, match="unsafe"):
        extract_archive(evil_tar, tmp_path / "out")
    evil_zip = tmp_path / "evil.zip"
    evil_zip.write_bytes(make_zip({"a/../../escape": b"x"}))
    with pytest.raises(IntegrityError, match="unsafe"):
        extract_archive(evil_zip, tmp_path / "out")
    assert not (tmp_path / "escape").exists()
    assert not (tmp_path / "out").exists()


def test_zip_without_unix_modes_yields_an_executable_binary(tmp_path: Path) -> None:
    """Alloy's release zip records no Unix modes: the binary came out 0644 (203/EXEC)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("alloy-linux-amd64")
        info.external_attr = 0  # no Unix mode, as in the real archive
        zf.writestr(info, b"\x7fELF")
    archive = tmp_path / "alloy.zip"
    archive.write_bytes(buf.getvalue())
    out = tmp_path / "out"
    extract_archive(archive, out, rename={"alloy-linux-amd64": "alloy"}, executable="alloy")
    assert stat.S_IMODE((out / "alloy").stat().st_mode) == 0o755


def test_make_executable_repairs_an_installed_binary(tmp_path: Path) -> None:
    binary = tmp_path / "alloy"
    binary.write_bytes(b"x")
    binary.chmod(0o644)
    assert make_executable(binary) is True
    assert stat.S_IMODE(binary.stat().st_mode) == 0o755
    assert make_executable(binary) is False  # idempotent
    binary.chmod(0o4755)
    assert make_executable(binary) is True  # setuid dropped
    assert stat.S_IMODE(binary.stat().st_mode) == 0o755


# -- verify ------------------------------------------------------------------------------------
def test_verify_checks_readiness_and_targets(app_ctx: AppContext) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/targets":
            return httpx.Response(
                200,
                json={
                    "status": "success",
                    "data": {
                        "activeTargets": [
                            {
                                "labels": {"job": "node", "instance": "127.0.0.1:9100"},
                                "health": "up",
                                "scrapeUrl": "http://127.0.0.1:9100/metrics",
                            },
                            {
                                "labels": {"job": "vllm", "instance": "127.0.0.1:8000"},
                                "health": "down",
                                "lastError": "connection refused",
                                "scrapeUrl": "http://127.0.0.1:8000/metrics",
                            },
                        ]
                    },
                },
            )
        if request.url.port == 3100:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, text="ok")

    plan = select_components(
        plan_monitoring_stack(app_ctx, {"gpus": []}),
        ["prometheus", "loki", "grafana", "node-exporter"],
    )
    results = {
        r.name: r
        for r in verify_monitoring_stack(app_ctx, plan, transport=httpx.MockTransport(handler))
    }
    assert results["prometheus"].ok
    assert results["grafana"].ok
    assert results["prometheus"].url == "http://127.0.0.1:9090/-/ready"
    assert results["grafana"].url == "http://127.0.0.1:3000/api/health"
    assert not results["loki"].ok
    assert "refused" in results["loki"].detail
    assert results["target node 127.0.0.1:9100"].ok
    assert not results["target vllm 127.0.0.1:8000"].ok


def test_verify_retries_within_the_settle_window(app_ctx: AppContext) -> None:
    """Loki answers 503 for a few seconds after its start: retried, then reported ready."""
    calls = {"loki": 0}
    now = [0.0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.port == 3100:
            calls["loki"] += 1
            return httpx.Response(503 if calls["loki"] < 3 else 200, text="")
        return httpx.Response(200, text="ok")

    def sleep(seconds: float) -> None:
        now[0] += seconds

    plan = select_components(plan_monitoring_stack(app_ctx, {"gpus": []}), ["loki"])
    results = verify_monitoring_stack(
        app_ctx,
        plan,
        transport=httpx.MockTransport(handler),
        settle=60.0,
        clock=lambda: now[0],
        sleep=sleep,
    )
    assert all(r.ok for r in results)
    assert calls["loki"] == 3
    assert now[0] == 10.0

    calls["loki"] = -100  # never ready: gives up at the deadline, still reported
    now[0] = 0.0
    results = verify_monitoring_stack(
        app_ctx,
        plan,
        transport=httpx.MockTransport(handler),
        settle=12.0,
        clock=lambda: now[0],
        sleep=sleep,
    )
    assert not all(r.ok for r in results)
    assert now[0] <= 12.0


# -- llama.cpp /metrics behind the API key ---------------------------------------------------
def test_llama_scrape_uses_the_runtime_key_through_a_credential() -> None:
    """llama.cpp --api-key-file protects /metrics too: without the key Prometheus got 401."""
    from local_ai_infra.monitoring.stack import render  # noqa: PLC0415
    from local_ai_infra.settings import Settings  # noqa: PLC0415

    settings = Settings()
    data = yaml.safe_load(render.render_prometheus(settings, ["prometheus"]))
    job = next(j for j in data["scrape_configs"] if j["job_name"] == "llama-cpp")
    assert job["authorization"] == {
        "type": "Bearer",
        "credentials_file": "/run/credentials/local-ai-prometheus.service/runtime-api-key",
    }
    line = "LoadCredential=runtime-api-key:/etc/local-ai/tokens/api.token"
    assert render.prometheus_credentials(settings) == line
    unit = render.render_unit(
        "prometheus",
        {"VERSION": "x", "PROMETHEUS_RETENTION": "15d", "CREDENTIALS": line},
    )
    assert f"\n{line}\n" in unit
    assert "SupplementaryGroups" not in unit  # never the local-ai group (all tokens)

    open_settings = settings.model_copy(
        update={"security": settings.security.model_copy(update={"require_token": False})}
    )
    data = yaml.safe_load(render.render_prometheus(open_settings, ["prometheus"]))
    job = next(j for j in data["scrape_configs"] if j["job_name"] == "llama-cpp")
    assert "authorization" not in job
    assert render.prometheus_credentials(open_settings) == ""


def test_agent_probes_with_the_runtime_key_through_a_credential() -> None:
    """The agent's synthetic probes call llama.cpp directly: without the key llama.cpp
    logged "Invalid API Key" every probe interval and local_ai_probe_success stayed 0."""
    from local_ai_infra.monitoring.stack import render  # noqa: PLC0415
    from local_ai_infra.settings import Settings  # noqa: PLC0415

    settings = Settings()
    line = "LoadCredential=probe-token:/etc/local-ai/tokens/api.token"
    assert render.agent_credentials(settings) == line
    unit = render.render_unit(
        "agent",
        {"USER": "local-ai-mon", "LOCAL_AI_BIN": "/usr/local/bin/local-ai",
         "AGENT_LISTEN": "127.0.0.1:9464", "CREDENTIALS": line},
    )  # fmt: skip
    assert f"\n{line}\n" in unit
    assert "#LoadCredential" not in unit
    open_settings = settings.model_copy(
        update={"security": settings.security.model_copy(update={"require_token": False})}
    )
    assert render.agent_credentials(open_settings) == ""


def test_llama_router_scrape_names_the_served_model() -> None:
    """Router mode: /metrics without ?model= answers 400 "model name is missing"."""
    from local_ai_infra.monitoring.stack import render  # noqa: PLC0415
    from local_ai_infra.settings import Settings  # noqa: PLC0415

    def job(settings: Settings) -> dict:  # type: ignore[type-arg]
        data = yaml.safe_load(render.render_prometheus(settings, ["prometheus"]))
        return next(j for j in data["scrape_configs"] if j["job_name"] == "llama-cpp")

    assert "params" not in job(Settings())  # nothing selected yet
    settings = Settings.model_validate(
        {
            "models": {
                "selected": [
                    {"id": "big-vllm", "runtime": "vllm"},
                    {"id": "qwen3-8b-gguf"},
                    {"id": "other-gguf", "runtime": "llama.cpp", "alias": "other"},
                ]
            }
        }
    )
    assert job(settings)["params"] == {"model": ["qwen3-8b-gguf"]}  # only the first one


def test_alloy_gets_read_acl_on_the_log_dir(tmp_path: Path) -> None:
    """local-ai-mon could not read /var/log/local-ai (1770 root:local-ai, files 0640 root)."""
    from types import SimpleNamespace  # noqa: PLC0415

    logs = tmp_path / "log"
    logs.mkdir()
    (logs / "install-1.log").write_text("x")
    acl: dict[str, set[str]] = {}
    runs: list[tuple[list[str], list[str] | None]] = []

    def run(argv, mutating=True, check=True, **_):  # type: ignore[no-untyped-def]
        return SimpleNamespace(stdout="\n".join(sorted(acl.get(argv[-1], set()))))

    def tx_run(argv, undo=None, **_):  # type: ignore[no-untyped-def]
        runs.append((argv, undo))
        prefix = "default:" if "-d" in argv else ""
        acl.setdefault(argv[-1], set()).add(f"{prefix}user:{argv[-2].removeprefix('u:')}")

    ctx = SimpleNamespace(
        paths=SimpleNamespace(root=Path("/"), logs=logs),
        cmd=SimpleNamespace(which=lambda name: f"/usr/bin/{name}", run=run),
        console=SimpleNamespace(warn=lambda *_: None),
    )
    tx = SimpleNamespace(run=tx_run)
    assert stack._grant_log_read(ctx, tx) is True  # type: ignore[arg-type]
    argvs = [r[0] for r in runs]
    assert ["/usr/bin/setfacl", "-m", "u:local-ai-mon:r-x", str(logs)] in argvs
    assert ["/usr/bin/setfacl", "-d", "-m", "u:local-ai-mon:r--", str(logs)] in argvs
    assert ["/usr/bin/setfacl", "-m", "u:local-ai-mon:r--", str(logs / "install-1.log")] in argvs
    assert all(undo and "-x" in undo and "u:local-ai-mon" in undo for _, undo in runs)
    assert not any(a.split(":")[-1] == "local-ai" for a, _ in runs for a in a)  # no group grant

    runs.clear()
    assert stack._grant_log_read(ctx, tx) is False  # idempotent: ACL already present
    assert runs == []
