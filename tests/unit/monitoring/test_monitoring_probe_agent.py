"""Synthetic probe client (httpx.MockTransport, injected clock) and the metrics agent."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.monitoring.agent import (
    AgentServer,
    MetricsAgent,
    ModelEntry,
    check_bind_address,
    discover_models,
    parse_listen,
    route,
)
from local_ai_infra.monitoring.collectors import RuntimeProcess, RuntimesSection
from local_ai_infra.monitoring.probe import (
    ProbeClient,
    ProbeResult,
    ProbeTarget,
    default_token_file,
    iter_sse_data,
    read_token_file,
)
from local_ai_infra.monitoring.prometheus import parse_text

TOKEN = "lai_" + "x" * 40


def chunk(content: str | None = None, usage: dict[str, int] | None = None) -> bytes:
    body: dict[str, Any] = {"object": "chat.completion.chunk", "choices": []}
    if content is not None:
        body["choices"] = [{"index": 0, "delta": {"content": content}}]
    if usage is not None:
        body["usage"] = usage
    return f"data: {json.dumps(body)}\n\n".encode()


class StepClock:
    """Returns the given instants in order (start, one per text chunk, end)."""

    def __init__(self, *values: float) -> None:
        self._it: Iterator[float] = iter(values)

    def __call__(self) -> float:
        return next(self._it)


def sse_handler(
    events: list[bytes], seen: list[httpx.Request], status: int = 200
) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            status,
            headers={"content-type": "text/event-stream"},
            stream=httpx.ByteStream(b"".join(events)),
        )

    return handler


def test_probe_measures_ttft_itl_and_tokens_per_second() -> None:
    seen: list[httpx.Request] = []
    events = [
        b": keep-alive\n\n",
        chunk(""),  # role-only/empty delta: not a token
        chunk("1"),
        chunk(" 2"),
        chunk(" 3"),
        chunk(usage={"prompt_tokens": 20, "completion_tokens": 5}),
        b"data: [DONE]\n\n",
    ]
    client = ProbeClient(
        transport=httpx.MockTransport(sse_handler(events, seen)),
        clock=StepClock(10.0, 10.25, 10.30, 10.40, 10.5),
    )
    result = client.run(ProbeTarget("http://127.0.0.1:9931", "qwen", "llama.cpp", TOKEN))
    assert result.ok, result.error
    assert result.ttft_seconds == pytest.approx(0.25)
    assert result.inter_token_latencies == pytest.approx([0.05, 0.10])
    assert result.itl_mean == pytest.approx(0.075)
    assert result.itl_p95 == pytest.approx(0.10)
    # 5 completion tokens reported by usage: 4 decode steps over 0.15 s.
    assert result.tokens_per_second == pytest.approx(4 / 0.15)
    assert (result.prompt_tokens, result.completion_tokens) == (20, 5)
    assert result.e2e_seconds == pytest.approx(0.5)
    assert result.stream_options_supported is True
    request = seen[0]
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    payload = json.loads(request.content)
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}
    assert payload["temperature"] == 0
    assert TOKEN not in repr(ProbeTarget("u", "m", token=TOKEN))
    assert TOKEN not in json.dumps(result.to_dict())


def test_probe_retries_without_stream_options() -> None:
    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        if "stream_options" in payload:
            return httpx.Response(400, json={"error": "unknown field stream_options"})
        return httpx.Response(
            200, stream=httpx.ByteStream(chunk("a") + chunk("b") + b"data: [DONE]\n\n")
        )

    result = ProbeClient(
        transport=httpx.MockTransport(handler), clock=StepClock(0.0, 1.0, 1.1, 1.3, 1.4)
    ).run(ProbeTarget("http://h/v1", "m"))
    assert result.ok
    assert len(calls) == 2
    assert "stream_options" not in calls[1]
    assert result.stream_options_supported is False
    assert result.usage_reported is False
    assert result.tokens_per_second == pytest.approx(1 / 0.2)  # chunk count fallback


@pytest.mark.parametrize(
    ("handler", "error_class"),
    [
        (lambda r: httpx.Response(503, text="overloaded"), "http_5xx"),
        (lambda r: httpx.Response(401, text="unauthorized"), "http_4xx"),
        (
            lambda r: httpx.Response(200, stream=httpx.ByteStream(b"data: {not json\n\n")),
            "protocol",
        ),
        (
            lambda r: httpx.Response(200, stream=httpx.ByteStream(b"data: [DONE]\n\n")),
            "empty_response",
        ),
        (
            lambda r: httpx.Response(
                200, stream=httpx.ByteStream(b'data: {"error": {"message": "boom"}}\n\n')
            ),
            "stream_error",
        ),
    ],
)
def test_probe_error_classes(
    handler: Callable[[httpx.Request], httpx.Response], error_class: str
) -> None:
    clock = StepClock(*[float(i) for i in range(10)])
    result = ProbeClient(transport=httpx.MockTransport(handler), clock=clock).run(
        ProbeTarget("http://h", "m")
    )
    assert not result.ok
    assert result.error_class == error_class


def test_probe_transport_errors() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    for handler, kind in ((refuse, "connect"), (slow, "timeout")):
        result = ProbeClient(transport=httpx.MockTransport(handler)).run(
            ProbeTarget("http://h", "m")
        )
        assert result.error_class == kind


def test_probe_counts_reasoning_content() -> None:
    body = (
        b'data: {"choices":[{"delta":{"reasoning_content":"think"}}]}\n\n'
        + chunk("x")
        + b"data: [DONE]\n\n"
    )
    result = ProbeClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=httpx.ByteStream(body))),
        clock=StepClock(0.0, 0.5, 0.6, 0.7),
    ).run(ProbeTarget("http://h/v1/chat/completions", "m"))
    assert result.ttft_seconds == 0.5


def test_endpoint_forms_and_sse_parsing() -> None:
    assert ProbeTarget("http://h:1/", "m").endpoint == "http://h:1/v1/chat/completions"
    assert ProbeTarget("http://h:1/v1", "m").endpoint == "http://h:1/v1/chat/completions"
    assert list(iter_sse_data(iter(["event: x", "data: 1", "data:2", ": c"]))) == ["1", "2"]


def test_read_token_file(tmp_path: Path) -> None:
    path = tmp_path / "t"
    path.write_text(f"{TOKEN}\n")
    os.chmod(path, 0o600)
    token = read_token_file(path)
    assert token.token == TOKEN
    assert not token.loose_permissions
    assert TOKEN not in repr(token)
    os.chmod(path, 0o644)
    assert read_token_file(path).loose_permissions
    path.write_text("\n")
    with pytest.raises(ConfigError, match="empty"):
        read_token_file(path)
    with pytest.raises(ConfigError, match="not found"):
        read_token_file(tmp_path / "missing")


def test_default_token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    assert default_token_file(tmp_path) is None
    (tmp_path / "tokens").mkdir()
    (tmp_path / "tokens" / "monitoring.token").write_text("x")
    assert default_token_file(tmp_path) == tmp_path / "tokens" / "monitoring.token"
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "probe-token").write_text("y")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(creds))
    assert default_token_file(tmp_path) == creds / "probe-token"


# -- agent ------------------------------------------------------------------------------------
class FakeProbeClient(ProbeClient):
    def __init__(self, results: list[ProbeResult]) -> None:
        super().__init__()
        self.results = results

    def run(self, target: ProbeTarget) -> ProbeResult:
        return self.results.pop(0)


def ok_result() -> ProbeResult:
    return ProbeResult(
        "http://127.0.0.1:9931",
        "qwen",
        "llama.cpp",
        ok=True,
        ttft_seconds=0.2,
        e2e_seconds=1.0,
        inter_token_latencies=[0.02, 0.03],
        tokens_per_second=40.0,
        completion_tokens=32,
    )


def runtime_section() -> RuntimesSection:
    return RuntimesSection(
        [RuntimeProcess("llama.cpp", 42, "llama-server", "qwen", 150.0, 2**30, 3 * 2**30)], True
    )


def make_agent(results: list[ProbeResult]) -> MetricsAgent:
    target = ProbeTarget("http://127.0.0.1:9931", "qwen", "llama.cpp")
    return MetricsAgent(
        [target],
        probe_client=FakeProbeClient(results),
        runtime_reader=runtime_section,
        models=[
            ModelEntry("qwen", "llama.cpp", "http://127.0.0.1:9931", "configured", "Q4_K_M", "8192")
        ],
        wall_clock=lambda: 1_765_000_000.0,
    )


def values(text: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    parsed = parse_text(text)
    assert parsed.errors == []
    return {(s.name, tuple(sorted(s.labels.items()))): s.value for s in parsed.samples}


def test_agent_exports_probe_and_attribution_metrics() -> None:
    error = ProbeResult("http://127.0.0.1:9931", "qwen", "llama.cpp", error_class="timeout")
    agent = make_agent([ok_result(), error])
    agent.probe_once()
    agent.probe_once()
    v = values(agent.render())
    lbl = (("endpoint", "http://127.0.0.1:9931"), ("model", "qwen"), ("runtime", "llama.cpp"))
    assert v[("local_ai_probe_tokens_per_second", lbl)] == 40.0
    assert v[("local_ai_probe_requests_total", lbl)] == 2
    assert v[("local_ai_probe_success", lbl)] == 0
    assert v[("local_ai_probe_ttft_seconds_count", lbl)] == 1
    assert v[("local_ai_probe_inter_token_latency_seconds_count", lbl)] == 2
    err = tuple(sorted((*lbl, ("error", "timeout"))))
    assert v[("local_ai_probe_errors_total", err)] == 1
    assert v[("local_ai_probe_errors_total", tuple(sorted((*lbl, ("error", "connect")))))] == 0
    assert v[("local_ai_probe_last_run_timestamp_seconds", lbl)] == 1_765_000_000.0
    info = (
        ("context_length", "8192"),
        ("endpoint", "http://127.0.0.1:9931"),
        ("model", "qwen"),
        ("quantization", "Q4_K_M"),
        ("runtime", "llama.cpp"),
        ("source", "configured"),
    )
    assert v[("local_ai_model_info", info)] == 1
    proc = (("model", "qwen"), ("pid", "42"), ("process", "llama-server"), ("runtime", "llama.cpp"))
    assert v[("local_ai_runtime_process_resident_bytes", proc)] == 2**30
    assert v[("local_ai_runtime_gpu_memory_bytes", proc)] == 3 * 2**30
    assert v[("local_ai_runtime_gpu_attribution_available", ())] == 1


def test_agent_refresh_replaces_models() -> None:
    agent = make_agent([])
    new_target = ProbeTarget("http://127.0.0.1:8000", "m2", "vllm")
    agent.discover = lambda: (
        [new_target],
        [ModelEntry("m2", "vllm", "http://127.0.0.1:8000", "discovered")],
    )
    agent.refresh()
    text = agent.render()
    assert 'model="m2"' in text
    assert 'local_ai_model_info{model="qwen"' not in text
    assert agent.targets == [new_target]


def test_route() -> None:
    agent = make_agent([])
    status, ctype, body = route(agent, "GET", "/metrics?x=1")
    assert status == 200
    assert ctype.startswith("text/plain; version=0.0.4")
    assert b"local_ai_agent_info" in body
    assert route(agent, "GET", "/healthz")[0] == 200
    assert route(agent, "GET", "/")[0] == 200
    assert route(agent, "GET", "/nope")[0] == 404
    assert route(agent, "POST", "/metrics")[0] == 405


def test_agent_server_on_loopback() -> None:
    agent = make_agent([])
    server = AgentServer(agent, "127.0.0.1", 0)
    server.start(probes=False)
    try:
        host, port = server.address
        response = httpx.get(f"http://{host}:{port}/metrics", timeout=5)
        assert response.status_code == 200
        assert "local_ai_agent_info" in response.text
        assert httpx.post(f"http://{host}:{port}/metrics", timeout=5).status_code == 405
    finally:
        server.stop()


def test_bind_policy_and_listen_parsing() -> None:
    check_bind_address("127.0.0.1", allow_non_loopback=False)
    check_bind_address("::1", allow_non_loopback=False)
    check_bind_address("localhost", allow_non_loopback=False)
    with pytest.raises(ConfigError, match="non-loopback"):
        check_bind_address("0.0.0.0", allow_non_loopback=False)  # noqa: S104
    check_bind_address("192.168.1.10", allow_non_loopback=True)
    with pytest.raises(ConfigError, match="IP address"):
        check_bind_address("example.org", allow_non_loopback=True)
    assert parse_listen("127.0.0.1:9464") == ("127.0.0.1", 9464)
    assert parse_listen("[::1]:9464") == ("::1", 9464)
    with pytest.raises(ConfigError):
        parse_listen("127.0.0.1")


def test_discover_models_only_loaded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b", "size_vram": 1}]})
        if request.url.host == "router":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "a", "status": {"value": "loaded"}},
                        {"id": "b", "status": {"value": "unloaded"}},
                    ]
                },
            )
        if request.url.host == "down":
            return httpx.Response(500)
        return httpx.Response(200, json={"data": [{"id": "Qwen/Qwen3-8B"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert discover_models(client, "ollama", "http://o") == ["qwen3:8b"]
        assert discover_models(client, "llama.cpp", "http://router") == ["a"]
        assert discover_models(client, "vllm", "http://v") == ["Qwen/Qwen3-8B"]
        assert discover_models(client, "vllm", "http://down") == []
