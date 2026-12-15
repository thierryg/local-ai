"""Model routing table: model name -> upstream runtime (base URL, own API key, capabilities).

Upstreams come from the runtime registry (``Runtime.endpoints()`` of every enabled runtime:
llama.cpp router mode = one upstream serving every preset; vLLM = one upstream per model;
Ollama = one upstream) or from ``api_front.upstreams``. Their ``GET /v1/models`` is polled
every ``refresh_seconds``; a failed poll keeps the last known models (the upstream is marked
down, requests get a 502 rather than a misleading 404) until it answers again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from local_ai_infra.apifront.auth import read_secret_file
from local_ai_infra.apifront.capabilities import capabilities_for
from local_ai_infra.apifront.config import ApiFrontSettings, UpstreamSpec
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError

log = logging.getLogger("local_ai.apifront")


@dataclass
class Upstream:
    name: str
    runtime: str
    base_url: str
    key_file: Path | None = None
    static_models: tuple[str, ...] = ()
    capabilities: frozenset[str] = frozenset()
    models: tuple[str, ...] = ()
    created: dict[str, int] = field(default_factory=dict)
    up: bool = False
    last_error: str = ""
    last_refresh: float = 0.0

    def api_key(self) -> str | None:
        """The runtime's own key (re-read each time: rotation needs no restart)."""
        return read_secret_file(self.key_file) if self.key_file else None

    def served(self) -> tuple[str, ...]:
        seen = dict.fromkeys((*self.static_models, *self.models))
        return tuple(seen)


@dataclass(frozen=True)
class RouteEntry:
    model: str
    upstream: Upstream
    shadowed: tuple[str, ...] = ()
    """Other upstreams also serving this name (the first one wins)."""


def upstreams_from_settings(ctx: AppContext, cfg: ApiFrontSettings) -> list[Upstream]:
    if cfg.upstreams:
        return [_from_spec(spec) for spec in cfg.upstreams]
    from local_ai_infra.runtimes import REGISTRY  # noqa: PLC0415 - heavy import, CLI-only path

    settings = ctx.settings
    default = settings.runtimes.default
    names = sorted(REGISTRY.names(), key=lambda n: (n != default, n))
    result: list[Upstream] = []
    for name in names:
        runtime = REGISTRY.create(name)
        if not runtime.config(settings).enabled:
            continue
        try:
            endpoints = runtime.endpoints(ctx)
        except (LocalAIError, OSError, ValueError) as exc:
            log.warning("runtime %s: no endpoints: %s", name, exc)
            continue
        for ep in endpoints:
            label = f"{name}:{ep.model}" if ep.model else name
            result.append(
                Upstream(
                    name=label,
                    runtime=name,
                    base_url=ep.base_url,
                    key_file=ep.token_file,
                    static_models=(ep.model,) if ep.model else (),
                    capabilities=capabilities_for(name),
                )
            )
    return result


def _from_spec(spec: UpstreamSpec) -> Upstream:
    return Upstream(
        name=spec.name,
        runtime=spec.runtime,
        base_url=spec.base_url,
        key_file=Path(spec.key_file) if spec.key_file else None,
        static_models=spec.models,
        capabilities=capabilities_for(spec.runtime, spec.capabilities),
    )


class RoutingTable:
    def __init__(self, upstreams: Iterable[Upstream], cfg: ApiFrontSettings) -> None:
        self.upstreams = list(upstreams)
        self.cfg = cfg
        self._entries: dict[str, RouteEntry] = {}
        self.refreshed_at = 0.0
        self._rebuild()

    # -- lookup ---------------------------------------------------------------------------
    def resolve(self, requested: str) -> tuple[RouteEntry, str] | None:
        """``(entry, upstream model name)``: a served name wins over ``model_map``."""
        entry = self._entries.get(requested)
        if entry is not None:
            return entry, requested
        target = self.cfg.map_model(requested)
        if target is not None and target in self._entries:
            return self._entries[target], target
        return None

    def entries(self) -> list[RouteEntry]:
        return list(self._entries.values())

    def aliases(self) -> dict[str, str]:
        return dict(self.cfg.model_map)

    def capable(self, capability: str) -> list[Upstream]:
        return [u for u in self.upstreams if capability in u.capabilities]

    def ready(self) -> bool:
        return any(u.up and u.served() for u in self.upstreams)

    # -- refresh --------------------------------------------------------------------------
    def _rebuild(self) -> None:
        entries: dict[str, RouteEntry] = {}
        for upstream in self.upstreams:
            for model in upstream.served():
                existing = entries.get(model)
                if existing is None:
                    entries[model] = RouteEntry(model, upstream)
                else:
                    entries[model] = RouteEntry(
                        model, existing.upstream, (*existing.shadowed, upstream.name)
                    )
        self._entries = entries

    async def refresh(self, client: httpx.AsyncClient) -> None:
        await asyncio.gather(*(self._refresh_one(client, u) for u in self.upstreams))
        self._rebuild()
        self.refreshed_at = time.time()

    async def _refresh_one(self, client: httpx.AsyncClient, upstream: Upstream) -> None:
        headers = {"Accept": "application/json"}
        key = upstream.api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            response = await client.get(
                upstream.base_url + "/v1/models", headers=headers, timeout=5.0
            )
            response.raise_for_status()
            payload: Any = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            if upstream.up or not upstream.last_error:
                log.warning("upstream %s: /v1/models failed: %s", upstream.name, type(exc).__name__)
            upstream.up = False
            upstream.last_error = type(exc).__name__
            return
        models: list[str] = []
        created: dict[str, int] = {}
        items = payload.get("data") if isinstance(payload, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                models.append(item["id"])
                stamp = item.get("created")
                created[item["id"]] = int(stamp) if isinstance(stamp, int | float) else 0
        upstream.models = tuple(dict.fromkeys(models))
        upstream.created = created
        upstream.up = True
        upstream.last_error = ""
        upstream.last_refresh = time.time()

    def snapshot(self) -> dict[str, Any]:
        """JSON view for ``local-ai api models`` (internal endpoint, no secrets)."""
        return {
            "refreshed_at": self.refreshed_at,
            "ready": self.ready(),
            "upstreams": [
                {
                    "name": u.name,
                    "runtime": u.runtime,
                    "base_url": u.base_url,
                    "up": u.up,
                    "error": u.last_error,
                    "models": list(u.served()),
                    "capabilities": sorted(u.capabilities),
                    "authenticated": u.key_file is not None,
                }
                for u in self.upstreams
            ],
            "routes": [
                {"model": e.model, "upstream": e.upstream.name, "shadowed": list(e.shadowed)}
                for e in self.entries()
            ],
            "aliases": self.aliases(),
        }
