"""Read-only adapters to the official release sources (no download of release payloads).

==========================  ==============================================================
Source                      Used for
==========================  ==============================================================
GitHub releases API         llama.cpp, Ollama, Caddy, Prometheus family, Loki, Alloy,
                            Grafana, Open WebUI, LibreChat, vLLM (release notes, asset
                            ``digest`` = SHA-256 computed by GitHub, checksum files)
OCI distribution API        container images (ghcr.io, docker.io, quay.io, nvcr.io): tag
                            -> manifest digest (multi-arch index digest), tag lists
PyPI JSON API               the local-ai tool (configurable), vLLM wheel digests
Hugging Face Hub API        model repo commits after the pinned SHA, README at both SHAs
Ollama registry             manifest digest of a tag (see :mod:`local_ai_infra.models`)
==========================  ==============================================================

Every adapter goes through :class:`~local_ai_infra.models.http.HttpClient`: retries with
backoff on 429/5xx, ``User-Agent: local-ai-infra/<version>``, proxies from the environment
(``HTTPS_PROXY``/``NO_PROXY``, honored by httpx), tests inject ``httpx.MockTransport``. A
GitHub token (``GITHUB_TOKEN`` or ``/etc/local-ai/tokens/github_token``) is optional; it
raises the API rate limit (60 -> 5000 requests/hour) and is sent to api.github.com only.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from local_ai_infra.core.console import Console
from local_ai_infra.core.errors import IntegrityError, NetworkError
from local_ai_infra.core.markdown import render_markdown
from local_ai_infra.models.http import HttpClient

GITHUB_API = "https://api.github.com"
GITHUB_HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
MAX_NOTES_CHARS = 20_000
MAX_SMALL_FILE = 1 << 20
REGISTRY_HOSTS = {"docker.io": "registry-1.docker.io"}
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
MANIFEST_ACCEPT = ", ".join(
    (
        *INDEX_TYPES,
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)

CVE_RE = re.compile(r"\b(CVE-\d{4}-\d{4,7}|GHSA(?:-[23456789cfghjmpqrvwx]{4}){3})\b", re.IGNORECASE)
_SECURITY_WORDS = re.compile(
    r"\b(security (fix|issue|update|advisory|release)|vulnerabilit(y|ies)|"
    r"remote code execution|\bRCE\b|privilege escalation|denial of service|"
    r"path traversal|auth(entication)? bypass|XSS|SSRF)\b",
    re.IGNORECASE,
)
_BREAKING = re.compile(
    r"^.{0,40}\b(breaking( change)?s?|backwards?[- ]incompatible|no longer support(ed|s)?|"
    r"removed|deprecat(ed|ion)|migration (required|needed)|requires? (a )?manual)\b.{0,160}$",
    re.IGNORECASE | re.MULTILINE,
)
_MD_LINK = re.compile(r"\[([^\[\]\n]{1,200})\]\(([^()\s]{1,500})\)")
_VERSION_PARTS = re.compile(r"\d+")
_PRE = re.compile(r"(?i)(rc|alpha|beta|dev|pre|preview)\.?\d*")


# -- text analysis ----------------------------------------------------------------------------
@dataclass(frozen=True)
class NotesAnalysis:
    security: bool
    cves: tuple[str, ...]
    breaking: tuple[str, ...]


def analyze_notes(text: str) -> NotesAnalysis:
    """Security relevance (CVE/GHSA ids or security wording) and breaking-change hints."""
    cves = tuple(dict.fromkeys(m.group(1).upper() for m in CVE_RE.finditer(text)))
    security = bool(cves) or bool(_SECURITY_WORDS.search(text))
    breaking = tuple(dict.fromkeys(m.group(0).strip()[:200] for m in _BREAKING.finditer(text)))
    return NotesAnalysis(security, cves[:30], breaking[:10])


def https_only_links(text: str) -> str:
    """Keep Markdown links whose target is ``https://``; others become their plain text."""

    def keep(match: re.Match[str]) -> str:
        label, target = match.group(1), match.group(2)
        return match.group(0) if target.lower().startswith("https://") else label

    return _MD_LINK.sub(keep, text)


def render_changelog(text: str) -> str:
    """Escaped HTML of release notes: links allowed only to https (``core.markdown``)."""
    clipped = text[:MAX_NOTES_CHARS]
    # Bare http:// URLs are not links in core.markdown; links to http/relative are dropped.
    return render_markdown(https_only_links(clipped), heading_ids=False)


def version_key(text: str) -> tuple[tuple[int, ...], int]:
    """Sortable key of ``v1.2.3``, ``0.8.9``, ``b12977``, ``v1.5.4``; releases sort after
    their pre-releases (``1.0.0-rc1`` < ``1.0.0``)."""
    core = text.strip().lstrip("vVb")
    numbers = tuple(int(n) for n in _VERSION_PARTS.findall(core.split("-")[0].split("+")[0])[:4])
    pre = 0 if _PRE.search(core) else 1
    return (numbers or (0,), pre)


def is_prerelease_tag(text: str) -> bool:
    return bool(_PRE.search(text))


def newer(candidate: str, current: str | None) -> bool:
    if current is None:
        return True
    return version_key(candidate) > version_key(current)


# -- GitHub ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Asset:
    name: str
    size: int
    digest: str | None
    """``sha256:<hex>`` computed by GitHub (API field ``digest``), or ``None``."""
    url: str

    @property
    def sha256(self) -> str | None:
        if self.digest and self.digest.startswith("sha256:") and len(self.digest) == 71:
            return self.digest[7:].lower()
        return None


@dataclass(frozen=True)
class Release:
    repo: str
    tag: str
    name: str
    published: str | None
    body: str
    url: str
    prerelease: bool
    assets: dict[str, Asset] = field(default_factory=dict)

    @property
    def version(self) -> str:
        return self.tag.lstrip("v")

    @property
    def api_url(self) -> str:
        return f"{GITHUB_API}/repos/{self.repo}/releases/tags/{self.tag}"


def parse_release(repo: str, data: Mapping[str, Any]) -> Release | None:
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag or data.get("draft"):
        return None
    assets: dict[str, Asset] = {}
    for raw in data.get("assets") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
            continue
        digest = raw.get("digest")
        assets[raw["name"]] = Asset(
            name=raw["name"],
            size=int(raw.get("size") or 0),
            digest=digest if isinstance(digest, str) and digest else None,
            url=str(raw.get("browser_download_url") or ""),
        )
    url = data.get("html_url")
    return Release(
        repo=repo,
        tag=tag,
        name=str(data.get("name") or tag),
        published=data.get("published_at") if isinstance(data.get("published_at"), str) else None,
        body=str(data.get("body") or "")[:MAX_NOTES_CHARS],
        url=url
        if isinstance(url, str) and url.startswith("https://")
        else f"https://github.com/{repo}/releases/tag/{tag}",
        prerelease=bool(data.get("prerelease")),
        assets=assets,
    )


def load_github_token(etc: Path, environ: Mapping[str, str]) -> str | None:
    token = environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return token
    try:
        return (etc / "tokens" / "github_token").read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


class GitHubReleases:
    def __init__(self, client: HttpClient, api: str = GITHUB_API) -> None:
        self.client = client
        self.api = api.rstrip("/")

    def _get(self, url: str, params: Mapping[str, str] | None = None) -> Any:
        response = self.client.request("GET", url, params=params, headers=GITHUB_HEADERS)
        if response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0":
            raise NetworkError(
                "GitHub API rate limit reached",
                hint="set GITHUB_TOKEN or /etc/local-ai/tokens/github_token, or retry later",
            )
        if response.status_code == 404:
            raise NetworkError(f"not found (404): {url}")
        if response.status_code >= 400:
            raise NetworkError(f"HTTP {response.status_code} for {url}")
        try:
            return response.json()
        except ValueError as exc:
            raise NetworkError(f"{url}: not JSON") from exc

    def releases(self, repo: str, per_page: int = 30) -> list[Release]:
        data = self._get(f"{self.api}/repos/{repo}/releases", {"per_page": str(per_page)})
        if not isinstance(data, list):
            raise NetworkError(f"unexpected releases response for {repo}")
        out = [parse_release(repo, item) for item in data if isinstance(item, dict)]
        return [r for r in out if r is not None]

    def release(self, repo: str, tag: str) -> Release:
        data = self._get(f"{self.api}/repos/{repo}/releases/tags/{tag}")
        release = parse_release(repo, data) if isinstance(data, dict) else None
        if release is None:
            raise NetworkError(f"{repo}: release {tag} not found")
        return release

    def small_asset(self, asset: Asset, limit: int = MAX_SMALL_FILE) -> bytes:
        """Download a small asset (checksum file, nightly-tag.txt), verified against its
        API digest when one is published."""
        if asset.size > limit:
            raise NetworkError(f"{asset.name}: {asset.size} bytes, larger than {limit}")
        if not asset.url.startswith("https://"):
            raise NetworkError(f"{asset.name}: no https download URL")
        response = self.client.request("GET", asset.url)
        if response.status_code >= 400:
            raise NetworkError(f"HTTP {response.status_code} for {asset.url}")
        data = response.content[: limit + 1]
        if len(data) > limit:
            raise NetworkError(f"{asset.name}: larger than {limit} bytes")
        if asset.sha256 and hashlib.sha256(data).hexdigest() != asset.sha256:
            raise IntegrityError(f"{asset.name}: content does not match its GitHub digest")
        return data


def parse_checksums(text: str) -> dict[str, str]:
    """``<hex>  <name>`` lines (sha256sum / SHA256SUMS format) -> name -> hex."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            out[parts[1].lstrip("*").split("/")[-1]] = parts[0].lower()
    return out


# -- OCI registries --------------------------------------------------------------------------
@dataclass(frozen=True)
class ImageDigest:
    image: str
    tag: str
    digest: str
    media_type: str
    platforms: tuple[str, ...] = ()

    @property
    def multi_arch(self) -> bool:
        return self.media_type in INDEX_TYPES


def split_image(image: str) -> tuple[str, str]:
    """``ghcr.io/open-webui/open-webui`` -> (registry host, repository path)."""
    host, _, path = image.partition("/")
    if "." not in host and ":" not in host:
        host, path = "docker.io", image
    if host == "docker.io" and "/" not in path:
        path = f"library/{path}"
    return REGISTRY_HOSTS.get(host, host), path


_AUTH_PARAM = re.compile(r'(\w+)="([^"]*)"')


class OciRegistry:
    """Anonymous OCI distribution client (bearer token handshake per repository)."""

    def __init__(self, client: HttpClient) -> None:
        self.client = client
        self._tokens: dict[tuple[str, str], str] = {}

    def _auth(self, host: str, path: str, challenge: str) -> str | None:
        if not challenge.lower().startswith("bearer "):
            return None
        params = dict(_AUTH_PARAM.findall(challenge))
        realm = params.get("realm", "")
        if not realm.startswith("https://"):
            return None
        query = {"scope": params.get("scope") or f"repository:{path}:pull"}
        if params.get("service"):
            query["service"] = params["service"]
        response = self.client.request("GET", realm, params=query)
        if response.status_code >= 400:
            raise NetworkError(f"registry token request failed: HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as exc:
            raise NetworkError("registry token response is not JSON") from exc
        token = data.get("token") or data.get("access_token") if isinstance(data, dict) else None
        return str(token) if token else None

    def _get(self, host: str, path: str, url: str, accept: str | None = None) -> httpx.Response:
        headers = {"Accept": accept} if accept else {}
        token = self._tokens.get((host, path))
        if token:
            headers["Authorization"] = f"Bearer {token}"
        response = self.client.request("GET", url, headers=headers)
        if response.status_code == 401 and not token:
            new = self._auth(host, path, response.headers.get("www-authenticate", ""))
            if new:
                self._tokens[(host, path)] = new
                headers["Authorization"] = f"Bearer {new}"
                response = self.client.request("GET", url, headers=headers)
        if response.status_code == 404:
            raise NetworkError(f"not found (404): {url}")
        if response.status_code >= 400:
            raise NetworkError(f"HTTP {response.status_code} for {url}")
        return response

    def resolve(self, image: str, tag: str) -> ImageDigest:
        """Manifest digest of ``image:tag`` (the index digest for a multi-arch tag)."""
        host, path = split_image(image)
        url = f"https://{host}/v2/{path}/manifests/{tag}"
        response = self._get(host, path, url, MANIFEST_ACCEPT)
        computed = "sha256:" + hashlib.sha256(response.content).hexdigest()
        header = response.headers.get("docker-content-digest")
        if header and header != computed:
            raise IntegrityError(
                f"{image}:{tag}: Docker-Content-Digest {header} does not match the manifest "
                f"bytes ({computed})"
            )
        media = response.headers.get("content-type", "").split(";")[0].strip()
        platforms: list[str] = []
        try:
            body = response.json()
        except ValueError:
            body = {}
        if isinstance(body, dict):
            media = str(body.get("mediaType") or media)
            for item in body.get("manifests") or []:
                plat = item.get("platform") if isinstance(item, dict) else None
                if isinstance(plat, dict) and plat.get("os") != "unknown":
                    platforms.append(f"{plat.get('os')}/{plat.get('architecture')}")
        return ImageDigest(image, tag, computed, media, tuple(platforms))

    def tags(self, image: str, limit: int = 2000) -> list[str]:
        host, path = split_image(image)
        url: str | None = f"https://{host}/v2/{path}/tags/list?n=1000"
        out: list[str] = []
        for _ in range(10):
            if url is None or len(out) >= limit:
                break
            response = self._get(host, path, url)
            data = response.json()
            out.extend(t for t in (data.get("tags") or []) if isinstance(t, str))
            nxt = response.links.get("next", {}).get("url")
            url = f"https://{host}{nxt}" if nxt and nxt.startswith("/") else nxt
        return out


# -- PyPI ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class PypiRelease:
    package: str
    version: str
    published: str | None
    files: dict[str, str]
    """File name -> SHA-256 (``digests.sha256``)."""
    url: str
    yanked: bool = False


class PyPI:
    def __init__(self, client: HttpClient, index: str = "https://pypi.org/pypi") -> None:
        self.client = client
        self.index = index.rstrip("/")

    def latest(self, package: str) -> tuple[PypiRelease, list[str]]:
        """Latest release and every published version."""
        url = f"{self.index}/{package}/json"
        data = self.client.get_json(url)
        if not isinstance(data, dict) or not isinstance(data.get("info"), dict):
            raise NetworkError(f"unexpected PyPI response for {package}")
        info = data["info"]
        files = {}
        published = None
        for item in data.get("urls") or []:
            if isinstance(item, dict) and isinstance(item.get("digests"), dict):
                sha = item["digests"].get("sha256")
                if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha):
                    files[str(item.get("filename"))] = sha
                published = published or item.get("upload_time_iso_8601")
        versions = [v for v in (data.get("releases") or {}) if isinstance(v, str)]
        release = PypiRelease(
            package=package,
            version=str(info.get("version")),
            published=published if isinstance(published, str) else None,
            files=files,
            url=f"{self.index}/{package}/{info.get('version')}/json",
            yanked=bool(info.get("yanked")),
        )
        return release, versions


# -- Hugging Face ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Commit:
    sha: str
    title: str
    date: str | None


class HubCommits:
    def __init__(self, client: HttpClient, endpoint: str) -> None:
        self.client = client
        self.endpoint = endpoint.rstrip("/")

    def since(
        self, repo: str, pinned: str, *, branch: str = "main", limit: int = 200
    ) -> list[Commit]:
        """Commits of ``branch`` newer than ``pinned`` (newest first). When the pinned SHA
        is not found in the first ``limit`` commits, every commit read is returned."""
        out: list[Commit] = []
        for page in range(10):
            data = self.client.get_json(
                f"{self.endpoint}/api/models/{repo}/commits/{branch}", params={"p": str(page)}
            )
            if not isinstance(data, list) or not data:
                break
            for item in data:
                if not isinstance(item, dict):
                    continue
                sha = str(item.get("id") or "")
                if sha == pinned or (len(pinned) >= 12 and sha.startswith(pinned)):
                    return out
                out.append(Commit(sha, str(item.get("title") or "")[:300], item.get("date")))
                if len(out) >= limit:
                    return out
        return out

    def text_file(
        self, repo: str, sha: str, path: str = "README.md", limit: int = 256_000
    ) -> str | None:
        response = self.client.request("GET", f"{self.endpoint}/{repo}/resolve/{sha}/{path}")
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise NetworkError(f"HTTP {response.status_code} for {path} of {repo}@{sha[:12]}")
        return response.content[:limit].decode("utf-8", errors="replace")


class Sources:
    """Lazily created HTTP clients of one check run (closed by :meth:`close`)."""

    def __init__(
        self,
        console: Console,
        *,
        hf_client: HttpClient | None = None,
        github_token: str | None = None,
        hf_endpoint: str = "https://huggingface.co",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.console = console
        self._transport = transport
        self._plain: HttpClient | None = None
        self._github: HttpClient | None = None
        self._hf = hf_client
        self._owns_hf = hf_client is None
        self._github_token = github_token
        self.hf_endpoint = hf_endpoint

    def _client(self, **kwargs: Any) -> HttpClient:
        return HttpClient(self.console, retries=2, backoff=1.0, transport=self._transport, **kwargs)

    @property
    def plain(self) -> HttpClient:
        if self._plain is None:
            self._plain = self._client()
        return self._plain

    @property
    def github(self) -> GitHubReleases:
        if self._github is None:
            self._github = self._client(token=self._github_token, token_host="api.github.com")  # noqa: S106
        return GitHubReleases(self._github)

    @property
    def registry(self) -> OciRegistry:
        return OciRegistry(self.plain)

    def pypi(self, index: str = "https://pypi.org/pypi") -> PyPI:
        return PyPI(self.plain, index)

    @property
    def hf(self) -> HttpClient:
        if self._hf is None:
            self._hf = self._client()
        return self._hf

    @property
    def hub(self) -> HubCommits:
        return HubCommits(self.hf, self.hf_endpoint)

    def close(self) -> None:
        for client in (self._plain, self._github):
            if client is not None:
                client.close()
        if self._owns_hf and self._hf is not None:
            self._hf.close()


__all__ = [
    "GITHUB_API",
    "Asset",
    "Commit",
    "GitHubReleases",
    "HubCommits",
    "ImageDigest",
    "NotesAnalysis",
    "OciRegistry",
    "PyPI",
    "PypiRelease",
    "Release",
    "Sources",
    "analyze_notes",
    "https_only_links",
    "is_prerelease_tag",
    "load_github_token",
    "newer",
    "parse_checksums",
    "parse_release",
    "render_changelog",
    "split_image",
    "version_key",
]
