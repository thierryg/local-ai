"""Unit tests of the API front building blocks: settings, capabilities, policy, usage, Caddy."""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_infra.apifront import capabilities as caps
from local_ai_infra.apifront.auth import credential_path, extract_secret
from local_ai_infra.apifront.caddy import render_site_block
from local_ai_infra.apifront.config import ApiFrontSettings, UpstreamSpec, load_api_front_settings
from local_ai_infra.apifront.dialects import dialect_for, error_body
from local_ai_infra.apifront.policy import RateLimiter, StreamLimiter, retry_after
from local_ai_infra.apifront.routing import RoutingTable, upstreams_from_settings
from local_ai_infra.apifront.usage import UsageTracker
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.web import WebSettings
from tests.unit.apifront.conftest import ANTHROPIC_CHUNKS, OPENAI_CHUNKS


def test_settings_validation_and_yaml_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="loopback"):
        ApiFrontSettings(bind="0.0.0.0")  # noqa: S104 - the point of the test
    with pytest.raises(ValueError, match="loopback"):
        UpstreamSpec(name="x", base_url="http://10.0.0.5:8000")
    with pytest.raises(ValueError, match="target must be a model name"):
        ApiFrontSettings(model_map={"claude-*": "qwen*"})
    cfg = ApiFrontSettings(model_map={"claude-opus-4-1": "big", "claude-*": "small"})
    assert cfg.map_model("claude-opus-4-1") == "big"
    assert cfg.map_model("claude-haiku-4-5") == "small"
    assert cfg.map_model("gpt-4o") is None
    (tmp_path / "api-front.yaml").write_text("api_front:\n  internal_port: 8099\n")
    assert load_api_front_settings(tmp_path).internal_port == 8099
    (tmp_path / "api-front.yaml").write_text("api_front:\n  bogus: 1\n")
    with pytest.raises(ConfigError, match="bogus"):
        load_api_front_settings(tmp_path)


def test_capabilities_match_research_matrix() -> None:
    assert caps.COUNT_TOKENS not in caps.capabilities_for("ollama")
    assert caps.MESSAGES in caps.capabilities_for("ollama")
    for runtime in ("llama.cpp", "vllm"):
        assert {caps.MESSAGES, caps.COUNT_TOKENS, caps.RESPONSES} <= caps.capabilities_for(runtime)
    assert caps.capabilities_for("vllm", ("chat_completions", "nonsense")) == {"chat_completions"}
    route = caps.match_route("POST", "/v1/messages/count_tokens")
    assert route is not None
    assert route.capability == caps.COUNT_TOKENS
    retrieve = caps.match_route("GET", "/v1/responses/resp_abc")
    assert retrieve is not None
    assert retrieve.template == "/v1/responses/{id}"
    assert caps.match_route("GET", "/v1/chat/completions") is None
    assert caps.path_known("/v1/chat/completions")


def test_dialects() -> None:
    assert dialect_for("/v1/messages/count_tokens", {}) == "anthropic"
    assert dialect_for("/v1/models", {"anthropic-version": "2023-06-01"}) == "anthropic"
    assert dialect_for("/v1/models", {}) == "openai"
    assert b'"type": "request_too_large"' in error_body("anthropic", 413, "big")
    assert b'"code": "x"' in error_body("openai", 429, "slow", "x")


def test_secret_extraction_and_credentials(tmp_path: Path) -> None:
    assert extract_secret("Bearer abc", None) == "abc"
    assert extract_secret("bearer  abc ", "zzz") == "abc"
    assert extract_secret("Basic Zm9v", "key") == "key"
    assert extract_secret(None, None) is None
    token = tmp_path / "api.token"
    creds = tmp_path / "creds"
    creds.mkdir()
    (creds / "api-token").write_text("x")
    assert credential_path(token, {"CREDENTIALS_DIRECTORY": str(creds)}) == creds / "api-token"
    assert credential_path(token, {}) == token


def test_rate_limiter_token_bucket() -> None:
    now = [0.0]
    limiter = RateLimiter(60, 2, clock=lambda: now[0])
    assert limiter.acquire("a") == 0
    assert limiter.acquire("a") == 0
    wait = limiter.acquire("a")
    assert wait == pytest.approx(1.0)
    assert retry_after(wait) == "1"
    assert limiter.acquire("b") == 0  # independent bucket
    now[0] = 1.0
    assert limiter.acquire("a") == 0
    assert RateLimiter(0, 1).acquire("a") == 0  # disabled


def test_stream_limiter() -> None:
    limiter = StreamLimiter(2)
    assert limiter.try_acquire("a")
    assert limiter.try_acquire("a")
    assert not limiter.try_acquire("a")
    limiter.release("a")
    assert limiter.active("a") == 1
    assert StreamLimiter(0).try_acquire("a")


def test_usage_tracker_split_chunks_and_formats() -> None:
    tracker = UsageTracker(sse=True)
    blob = b"".join(OPENAI_CHUNKS)
    for i in range(0, len(blob), 7):  # arbitrary TCP-like splits
        tracker.feed(blob[i : i + 7])
    tracker.finish()
    assert (tracker.prompt_tokens, tracker.completion_tokens) == (11, 2)
    anthropic = UsageTracker(sse=True)
    for chunk in ANTHROPIC_CHUNKS:
        anthropic.feed(chunk)
    anthropic.finish()
    assert (anthropic.prompt_tokens, anthropic.completion_tokens) == (21, 3)
    responses = UsageTracker(sse=True)
    responses.feed(b'event: response.completed\ndata: {"type":"response.completed",'
                   b'"response":{"usage":{"input_tokens":5,"output_tokens":8}}}\n\n')  # fmt: skip
    responses.finish()
    assert (responses.prompt_tokens, responses.completion_tokens) == (5, 8)
    plain = UsageTracker(sse=False)
    plain.feed(b'{"usage": {"prompt_tokens": 3}}')
    plain.finish()
    assert (plain.prompt_tokens, plain.completion_tokens) == (3, None)
    count = UsageTracker(sse=False)
    count.feed(b'{"input_tokens": 99}')
    count.finish()
    assert count.prompt_tokens is None  # count_tokens is not token consumption


def test_routing_table_from_runtime_registry(app_ctx: AppContext) -> None:
    ups = upstreams_from_settings(app_ctx, ApiFrontSettings())
    assert [u.name for u in ups] == ["llama.cpp"]  # only enabled runtimes (defaults)
    assert ups[0].base_url == "http://127.0.0.1:9931"
    assert ups[0].key_file == app_ctx.paths.etc / "tokens" / "api.token"
    assert caps.COUNT_TOKENS in ups[0].capabilities
    static = ApiFrontSettings(upstreams=(UpstreamSpec(
        name="tei", base_url="http://127.0.0.1:8090", models=("bge-m3",),
        capabilities=("embeddings",)),))  # fmt: skip
    table = RoutingTable(upstreams_from_settings(app_ctx, static), static)
    entry = table.resolve("bge-m3")
    assert entry is not None
    assert entry[0].upstream.capabilities == {"embeddings"}
    assert not table.ready()  # never polled


def test_caddy_site_block() -> None:
    web = WebSettings(domain="ai.example.org", extra_names=("192.0.2.10",))
    block = render_site_block(web, ApiFrontSettings(), 8443)
    assert block.startswith("# Managed by local-ai-infra")
    assert "https://ai.example.org:8443, https://192.0.2.10:8443 {" in block
    assert "\ttls internal" in block
    assert "reverse_proxy 127.0.0.1:8081 {\n\t\t\tflush_interval -1" in block
    assert "handle /v1/* {" in block
    assert "\tlog" not in block  # Caddy would log x-api-key
    assert "encode" not in block
    acme = WebSettings(domain="ai.example.org", tls_mode="letsencrypt", acme_email="a@b.org")
    assert "disable_tlsalpn_challenge" in render_site_block(acme, ApiFrontSettings(), 8443)
    with pytest.raises(ConfigError, match="collides"):
        render_site_block(web, ApiFrontSettings(), web.public_port)
