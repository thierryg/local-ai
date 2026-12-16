"""Official sources (GitHub releases, OCI registries, PyPI, Hugging Face commits), no network."""

from __future__ import annotations

import json

import httpx
import pytest

from local_ai_infra.components.sources import (
    Sources,
    analyze_notes,
    newer,
    parse_checksums,
    parse_release,
    render_changelog,
    split_image,
    version_key,
)
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import IntegrityError, NetworkError
from tests.unit.components.conftest import Routes, release_json, sha256_digest

API = "api.github.com"


def test_notes_analysis_and_escaped_changelog() -> None:
    notes = (
        "## Security\n* Fix CVE-2026-12345 and GHSA-4c2h-67qx-vhxm in the parser\n"
        "* BREAKING: the `--foo` flag was removed\n"
        "[docs](https://example.org/x) [evil](javascript:alert(1)) <script>alert(1)</script>"
    )
    result = analyze_notes(notes)
    assert result.security
    assert "CVE-2026-12345" in result.cves
    assert any(c.upper().startswith("GHSA-") for c in result.cves)
    assert result.breaking
    html = render_changelog(notes)
    assert "<script>" not in html
    assert 'href="javascript' not in html  # left as inert text
    assert 'href="https://example.org/x"' in html
    assert not analyze_notes("* faster startup\n* new option").security


def test_versions() -> None:
    assert version_key("1.10.0") > version_key("1.9.3")
    assert version_key("2.0.0") > version_key("2.0.0-rc1")
    assert newer("0.40.22", "0.40.3")
    assert not newer("1.0.0", "1.0.0")
    assert newer("1.0.0", None)


def test_parse_release_skips_drafts_and_reads_digests() -> None:
    repo = "caddyserver/caddy"
    assert parse_release(repo, release_json(repo, "v9.0.0", draft=True)) is None
    release = parse_release(
        repo,
        release_json(repo, "v9.0.0", assets={"a.tar.gz": "sha256:" + "a" * 64, "b.tar.gz": None}),
    )
    assert release is not None
    assert release.version == "9.0.0"
    assert release.assets["a.tar.gz"].sha256 == "a" * 64
    assert release.assets["b.tar.gz"].sha256 is None
    assert release.url.startswith("https://github.com/")


def test_github_rate_limit_is_a_clear_network_error(app_ctx: AppContext, routes: Routes) -> None:
    routes.json(
        API, "/repos/acme/x/releases", {"message": "rate"}, 403, **{"x-ratelimit-remaining": "0"}
    )
    with pytest.raises(NetworkError, match="rate limit") as exc:
        routes.sources(app_ctx).github.releases("acme/x")
    assert exc.value.hint is not None
    assert "GITHUB_TOKEN" in exc.value.hint


def test_github_token_only_sent_to_api_github(app_ctx: AppContext, routes: Routes) -> None:

    routes.json(API, "/repos/acme/x/releases", [])
    src = Sources(app_ctx.console, transport=httpx.MockTransport(routes), github_token="ghp_x")  # noqa: S106 - test value
    src.github.releases("acme/x")
    src.plain.request("GET", "https://registry-1.docker.io/v2/")
    by_host = {r.url.host: r.headers.get("authorization") for r in routes.requests}
    assert by_host[API] == "Bearer ghp_x"
    assert by_host["registry-1.docker.io"] is None


def test_small_asset_checked_against_its_digest(app_ctx: AppContext, routes: Routes) -> None:
    repo = "ggml-org/llama.cpp"
    body = b"b9999\n"
    good = parse_release(
        repo, release_json(repo, "v1.2.0", assets={"nightly-tag.txt": sha256_digest(body)})
    )
    bad = parse_release(
        repo, release_json(repo, "v1.2.0", assets={"nightly-tag.txt": "sha256:" + "f" * 64})
    )
    assert good is not None
    assert bad is not None
    routes.add(
        "github.com",
        f"/{repo}/releases/download/v1.2.0/nightly-tag.txt",
        httpx.Response(200, content=body),
    )
    github = routes.sources(app_ctx).github
    assert github.small_asset(good.assets["nightly-tag.txt"]) == body
    with pytest.raises(IntegrityError):
        github.small_asset(bad.assets["nightly-tag.txt"])


def test_checksum_file_parsing() -> None:
    text = f"{'a' * 64}  prometheus-3.0.0.linux-amd64.tar.gz\n{'B' * 64} *dist/x.tar.gz\nnoise\n"
    assert parse_checksums(text) == {
        "prometheus-3.0.0.linux-amd64.tar.gz": "a" * 64,
        "x.tar.gz": "b" * 64,
    }


def test_split_image() -> None:
    assert split_image("mongo") == ("registry-1.docker.io", "library/mongo")
    assert split_image("docker.io/vllm/vllm-openai") == ("registry-1.docker.io", "vllm/vllm-openai")
    assert split_image("ghcr.io/open-webui/open-webui") == ("ghcr.io", "open-webui/open-webui")
    assert split_image("quay.io/prometheus/node-exporter") == (
        "quay.io",
        "prometheus/node-exporter",
    )


def _index_body() -> bytes:
    return json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {
                    "digest": "sha256:" + "1" * 64,
                    "platform": {"os": "linux", "architecture": "amd64"},
                },
                {
                    "digest": "sha256:" + "2" * 64,
                    "platform": {"os": "linux", "architecture": "arm64"},
                },
                {
                    "digest": "sha256:" + "3" * 64,
                    "platform": {"os": "unknown", "architecture": "unknown"},
                },
            ],
        }
    ).encode()


def test_registry_multi_arch_digest_with_token_handshake(
    app_ctx: AppContext, routes: Routes
) -> None:
    body = _index_body()
    host, path = "ghcr.io", "/v2/open-webui/open-webui/manifests/v1.0.0-slim"

    def manifest(request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != "Bearer anon":
            return httpx.Response(
                401,
                headers={
                    "www-authenticate": 'Bearer realm="https://ghcr.io/token",service="ghcr.io",'
                    'scope="repository:open-webui/open-webui:pull"'
                },
            )
        return httpx.Response(
            200,
            content=body,
            headers={
                "content-type": "application/vnd.oci.image.index.v1+json",
                "docker-content-digest": sha256_digest(body),
            },
        )

    routes.add(host, path, manifest)
    routes.json(host, "/token", {"token": "anon"})
    result = routes.sources(app_ctx).registry.resolve(
        "ghcr.io/open-webui/open-webui", "v1.0.0-slim"
    )
    assert result.digest == sha256_digest(body)
    assert result.multi_arch
    assert result.platforms == ("linux/amd64", "linux/arm64")
    token_request = next(r for r in routes.requests if r.url.path == "/token")
    assert token_request.url.params["scope"] == "repository:open-webui/open-webui:pull"


def test_registry_digest_header_mismatch_is_refused(app_ctx: AppContext, routes: Routes) -> None:
    body = _index_body()
    routes.add(
        "registry-1.docker.io",
        "/v2/library/mongo/manifests/8.0.9",
        httpx.Response(200, content=body, headers={"docker-content-digest": "sha256:" + "9" * 64}),
    )
    with pytest.raises(IntegrityError, match="does not match"):
        routes.sources(app_ctx).registry.resolve("mongo", "8.0.9")


def test_pypi_latest(app_ctx: AppContext, routes: Routes) -> None:
    routes.json(
        "pypi.org",
        "/pypi/vllm/json",
        {
            "info": {"version": "0.36.0", "yanked": False},
            "urls": [
                {
                    "filename": "vllm-0.36.0-cp38-abi3-manylinux_2_31_x86_64.whl",
                    "digests": {"sha256": "c" * 64},
                    "upload_time_iso_8601": "2026-12-10T00:00:00Z",
                },
                {"filename": "vllm-0.36.0.tar.gz", "digests": {"sha256": "not-hex"}},
            ],
            "releases": {"0.35.0": [], "0.36.0": []},
        },
    )
    release, versions = routes.sources(app_ctx).pypi().latest("vllm")
    assert release.version == "0.36.0"
    assert release.files == {"vllm-0.36.0-cp38-abi3-manylinux_2_31_x86_64.whl": "c" * 64}
    assert release.published == "2026-12-10T00:00:00Z"
    assert versions == ["0.35.0", "0.36.0"]


def test_hub_commits_after_pinned_sha(app_ctx: AppContext, routes: Routes) -> None:
    pinned = "a" * 40

    def commits(request: httpx.Request) -> httpx.Response:
        page = request.url.params.get("p")
        data = {
            "0": [
                {"id": "c" * 40, "title": "Fix template", "date": "2026-12-10"},
                {"id": "b" * 40, "title": "Update README", "date": "2026-12-01"},
            ],
            "1": [{"id": pinned, "title": "initial", "date": "2026-01-01"}],
        }.get(page or "0", [])
        return httpx.Response(200, json=data)

    routes.add("huggingface.co", "/api/models/acme/tiny/commits/main", commits)
    found = routes.sources(app_ctx).hub.since("acme/tiny", pinned)
    assert [c.sha for c in found] == ["c" * 40, "b" * 40]
    assert found[0].title == "Fix template"
