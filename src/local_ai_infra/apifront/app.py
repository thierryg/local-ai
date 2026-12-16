"""ASGI application of the API front (Starlette, no FastAPI layer).

Why plain Starlette: every proxied body is opaque bytes passed through unchanged, so
FastAPI's request models, validation and OpenAPI generation add nothing; they would also
publish ``/docs`` and ``/openapi.json``. Starlette is already installed by the ``web`` extra
(FastAPI is built on it) and uvicorn serves it. One catch-all endpoint dispatches by path.

Request flow for ``/v1/*``: Host allowlist -> token -> (gateway token: chat-user identity
header) -> route match -> rate limit -> body size and content type -> ``model`` -> routing
table (+ explicit ``model_map``) -> per-token and per-chat-user model allowlist -> runtime
capability -> stream cap -> upstream with the runtime's own key.

Identity headers (``X-Local-AI-*`` and a gateway token's ``user_header``) are read only for
a ``chat-gateway`` token and are never forwarded to a runtime.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from ipaddress import ip_address
from typing import Any

import anyio
import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route as StarletteRoute
from starlette.types import Receive, Scope, Send

from local_ai_infra import __version__
from local_ai_infra.apifront.ai_policy import AiPolicy, PolicyRejected, _groups_of
from local_ai_infra.apifront.audit import AccessLog, AccessRecord
from local_ai_infra.apifront.auth import (
    ChatGatewayUsers,
    ClientIdentity,
    GatewayDenied,
    TokenAuthenticator,
    extract_secret,
)
from local_ai_infra.apifront.capabilities import Route, match_route, path_known
from local_ai_infra.apifront.config import ApiFrontSettings
from local_ai_infra.apifront.dialects import Dialect, dialect_for, error_body
from local_ai_infra.apifront.metrics import ApiMetrics
from local_ai_infra.apifront.policy import RateLimiter, StreamLimiter, retry_after
from local_ai_infra.apifront.routing import RoutingTable, Upstream
from local_ai_infra.apifront.usage import UsageTracker
from local_ai_infra.models.adapters import AdapterRoute
from local_ai_infra.monitoring.prometheus import CONTENT_TYPE, MetricFamily

log = logging.getLogger("local_ai.apifront")

# RFC 9110 §7.6.1 hop-by-hop fields, plus credentials and addressing the front owns.
HOP_BY_HOP = frozenset(
    {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection",
     "te", "trailer", "transfer-encoding", "upgrade"}
)  # fmt: skip
DROP_REQUEST = HOP_BY_HOP | {
    "host", "content-length", "authorization", "x-api-key", "cookie", "accept-encoding",
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip",
    "origin", "referer",
}  # fmt: skip
DROP_RESPONSE = HOP_BY_HOP | {"server", "date", "set-cookie", "www-authenticate"}
IDENTITY_PREFIX = "x-local-ai-"
"""Identity headers of the web chat: consumed by the front, never sent to a runtime."""
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
MAX_MODEL_NAME = 256
HOSTS_RELOAD_INTERVAL = 10.0


@dataclass
class FrontState:
    cfg: ApiFrontSettings
    auth: TokenAuthenticator
    routes: RoutingTable
    client: httpx.AsyncClient
    access: AccessLog
    allowed_hosts: frozenset[str] = LOOPBACK_HOSTS
    metrics: ApiMetrics = field(default_factory=ApiMetrics)
    rate: RateLimiter | None = None
    streams: StreamLimiter | None = None
    refresh_task: asyncio.Task[None] | None = None
    chat_users: ChatGatewayUsers | None = None
    """Chat user store of gateway requests; ``None`` refuses every gateway token."""
    policy: AiPolicy | None = None
    """Presets, routing switches and limits (ai-policy.yaml, apifront.ai_policy)."""
    adapters: dict[str, AdapterRoute] = field(default_factory=dict)
    """Attached LoRA adapters by public name (``models.adapters``, models.adapters.routes)."""
    hosts_loader: Callable[[], frozenset[str]] | None = None
    """Re-reads the allowed names (web.yaml may be written or changed after the start)."""
    hosts_checked: float = 0.0

    def host_allowed(self, host: str, *, now: float | None = None) -> bool:
        """``host`` is allowed; an unknown name re-reads the list at most every 10 s.

        The API front starts before the console exists (installer order) and the console
        can change its domain later: a name learned once at start answered 400 "invalid
        Host header" to every LAN client of https://<domain>:8443."""
        if "*" in self.allowed_hosts or host in self.allowed_hosts:
            return True
        clock = time.monotonic() if now is None else now
        if self.hosts_loader is None or clock - self.hosts_checked < HOSTS_RELOAD_INTERVAL:
            return False
        self.hosts_checked = clock
        try:
            self.allowed_hosts = self.hosts_loader()
        except Exception:  # noqa: BLE001 - keep the known names on any read error
            return False
        return "*" in self.allowed_hosts or host in self.allowed_hosts

    def __post_init__(self) -> None:
        if self.rate is None:
            self.rate = RateLimiter(self.cfg.rate_per_minute, self.cfg.rate_burst)
        if self.streams is None:
            self.streams = StreamLimiter(self.cfg.max_concurrent_streams)
        self.metrics.add_upstream_callback(self._upstream_families)
        if self.policy is not None and self.policy.on_clamp is None:
            clamps = self.metrics.preset_clamps
            self.policy.on_clamp = lambda model, key: clamps.inc({"model": model, "key": key})

    def _upstream_families(self) -> Iterable[MetricFamily]:
        up = MetricFamily("local_ai_api_upstream_up", "gauge", "Upstream answered /v1/models")
        models = MetricFamily(
            "local_ai_api_routable_models", "gauge", "Models routable through the front"
        )
        for upstream in self.routes.upstreams:
            labels = {"upstream": upstream.name, "runtime": upstream.runtime}
            up.add(labels, 1.0 if upstream.up else 0.0)
        models.add({}, float(len(self.routes.entries())))
        return [up, models]

    async def refresh_loop(self) -> None:
        while True:
            try:
                await self.routes.refresh(self.client)
            except httpx.HTTPError as exc:  # pragma: no cover - refresh catches per upstream
                log.warning("routing refresh failed: %s", type(exc).__name__)
            await asyncio.sleep(self.cfg.refresh_seconds)


# -- responses -------------------------------------------------------------------------------
def _error(dialect: Dialect, status: int, message: str, **headers: str) -> Response:
    return Response(
        error_body(dialect, status, message),
        status_code=status,
        media_type="application/json",
        headers=headers or None,
    )


class ProxyStreamResponse(StreamingResponse):
    """Pass-through body that always watches for client disconnects.

    Starlette only does so for ASGI spec < 2.4; here it is unconditional, so a client that
    goes away cancels the body iterator, whose ``finally`` closes the upstream response (the
    runtime then aborts the generation). ``send`` awaits the transport (uvicorn pauses when
    its write buffer is full), so a slow client slows the upstream read: backpressure, no
    buffering.
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            async with anyio.create_task_group() as group:

                async def run_stream() -> None:
                    with contextlib.suppress(OSError):  # client socket gone mid-write
                        await self.stream_response(send)
                    group.cancel_scope.cancel()

                group.start_soon(run_stream)
                await self.listen_for_disconnect(receive)
                group.cancel_scope.cancel()
        finally:
            aclose = getattr(self.body_iterator, "aclose", None)
            if aclose is not None:
                with anyio.CancelScope(shield=True):
                    await aclose()


# -- helpers -------------------------------------------------------------------------------
def _host_name(value: str) -> str:
    host = value.strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host.rstrip(".")


def _forwarded(request: Request) -> bool:
    return "x-forwarded-for" in request.headers or "forwarded" in request.headers


def _client_ip(request: Request) -> str | None:
    peer = request.client.host if request.client else None
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and peer:
        with contextlib.suppress(ValueError):
            if ip_address(peer).is_loopback:  # set by Caddy on this host
                return forwarded.split(",")[0].strip()[:64]
    return peer


def upstream_headers(
    request: Request, key: str | None, request_id: str, *, drop: frozenset[str] = frozenset()
) -> dict[str, str]:
    """Client headers minus hop-by-hop, credentials, addressing and identity headers
    (``X-Local-AI-*`` and ``drop``), plus the runtime's key.

    ``anthropic-version``/``anthropic-beta``/``openai-beta`` and the SDK headers pass
    unchanged (Claude Code needs them, clients.md §2)."""
    listed = {
        name.strip().lower()
        for name in request.headers.get("connection", "").split(",")
        if name.strip()
    }
    headers = {
        name: value
        for name, value in request.headers.items()
        if name not in DROP_REQUEST
        and name not in listed
        and name not in drop
        and not name.startswith(IDENTITY_PREFIX)
    }
    headers["accept-encoding"] = "identity"  # usage parsing reads plain bytes
    headers["x-request-id"] = request_id
    if key:
        headers["authorization"] = f"Bearer {key}"
    return headers


def response_headers(upstream: httpx.Response, request_id: str) -> dict[str, str]:
    listed = {
        name.strip().lower()
        for name in upstream.headers.get("connection", "").split(",")
        if name.strip()
    }
    headers = {
        name: value
        for name, value in upstream.headers.items()
        if name.lower() not in DROP_RESPONSE and name.lower() not in listed
    }
    headers["x-request-id"] = request_id
    if upstream.headers.get("content-type", "").startswith("text/event-stream"):
        headers["cache-control"] = "no-cache"
        headers["x-accel-buffering"] = "no"
    return headers


async def read_limited(request: Request, limit: int) -> bytes | None:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > limit:
                return None
        except ValueError:
            return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            return None
    return bytes(body)


async def multipart_model(request: Request, body: bytes) -> str | None:
    sent = False

    async def replay() -> dict[str, Any]:
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    form = await Request(request.scope, replay).form(max_files=4, max_fields=64)
    try:
        value = form.get("model")
        return value if isinstance(value, str) else None
    finally:
        await form.close()


# -- the application ---------------------------------------------------------------------------
class Rejected(Exception):
    """A request refused by the front (answered in the client's dialect)."""

    def __init__(self, status: int, message: str, **headers: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = {name.replace("_", "-"): value for name, value in headers.items()}


@dataclass
class Call:
    """Per-request context of a ``/v1`` call."""

    request: Request
    path: str
    dialect: Dialect
    route: Route | None
    record: AccessRecord
    started: float = field(default_factory=time.perf_counter)
    identity: ClientIdentity | None = None
    body: bytes = b""
    payload: dict[str, Any] | None = None
    requested: str | None = None
    target: str | None = None

    @property
    def model_label(self) -> str:
        return self.target or "unknown"


class Front:
    def __init__(self, state: FrontState) -> None:
        self.state = state

    async def handle(self, request: Request) -> Response:
        state = self.state
        path = request.url.path
        host = _host_name(request.headers.get("host", ""))
        if not state.host_allowed(host):
            return _error("openai", 400, "invalid Host header")
        if path == "/healthz":
            return JSONResponse({"status": "ok", "version": __version__})
        if path == "/readyz":
            ready = state.routes.ready()
            body = {"ready": ready, "models": len(state.routes.entries())}
            return JSONResponse(body, status_code=200 if ready else 503)
        if path in ("/metrics", "/internal/routes"):
            # Internal port only: anything that went through Caddy carries X-Forwarded-For.
            if _forwarded(request) or request.method != "GET":
                return _error("openai", 404, "not found")
            if path == "/metrics":
                return Response(state.metrics.render(), media_type=CONTENT_TYPE)
            return JSONResponse(state.routes.snapshot())
        if not path.startswith("/v1/"):
            return _error("openai", 404, "not found")
        return await self.v1(request, path)

    async def v1(self, request: Request, path: str) -> Response:
        route = match_route(request.method, path)
        endpoint = route.template if route else "other"
        if path == "/v1/models" or path.startswith("/v1/models/"):
            endpoint = "/v1/models"
        record = AccessRecord(
            request_id="req_" + secrets.token_hex(8), client="anonymous", token_id="-",  # noqa: S106
            method=request.method, endpoint=endpoint, model=None, upstream=None, status=0,
            latency_s=0.0, ip=_client_ip(request),
        )  # fmt: skip
        call = Call(request, path, dialect_for(path, request.headers), route, record)
        try:
            return await self._dispatch(call)
        except Rejected as exc:
            record.status = exc.status
            record.outcome = "rejected"
            self._finish(call)
            return _error(call.dialect, exc.status, exc.message, **exc.headers)

    async def _dispatch(self, call: Call) -> Response:
        state = self.state
        request = call.request
        secret = extract_secret(
            request.headers.get("authorization"), request.headers.get("x-api-key")
        )
        identity = state.auth.authenticate(secret)
        if identity is None:
            message = "missing API token" if secret is None else "invalid or revoked API token"
            raise Rejected(401, message, **{"www-authenticate": 'Bearer realm="local-ai"'})
        if identity.gateway or identity.owner:
            identity = self._chat_identity(call, identity)
        call.identity = identity
        call.record.client, call.record.token_id = identity.label, identity.id

        if call.record.endpoint == "/v1/models":
            if request.method not in ("GET", "HEAD"):
                raise Rejected(405, "method not allowed")
            return self._models(call, identity)
        route = call.route
        if route is None:
            if path_known(call.path):
                raise Rejected(405, "method not allowed")
            raise Rejected(404, f"unknown endpoint {call.path}")

        wait = state.rate.acquire(identity.bucket) if state.rate else 0.0
        if wait > 0:
            raise Rejected(429, "rate limit exceeded for this token", retry_after=retry_after(wait))
        await self._read_body(call, route)
        upstream = self._select_upstream(call, route, identity)
        call.record.upstream = upstream.name
        if state.policy is not None:  # presets, routing switches, limits (ai_policy)
            try:
                await state.policy.admit(call, upstream.runtime, state.chat_users)
            except PolicyRejected as exc:
                raise Rejected(exc.status, exc.message, **exc.headers) from None
        stream = bool(call.payload.get("stream")) if call.payload else False
        call.record.stream = stream
        if stream and state.streams is not None and not state.streams.try_acquire(identity.bucket):
            call.record.stream = False  # nothing to release
            raise Rejected(429, "too many concurrent streams for this token", retry_after="1")
        return await self._forward(call, route, upstream)

    def _chat_identity(self, call: Call, token: ClientIdentity) -> ClientIdentity:
        """Gateway token: the chat user named by the identity header; personal token: its
        owner. Either must be an enabled chat user, else 403."""
        call.record.client, call.record.token_id = token.label, token.id
        users = self.state.chat_users
        if users is None:
            raise Rejected(403, "chat accounts are not enabled on this API front")
        try:
            if not token.gateway:
                return users.resolve_owner(token)
            header = (token.user_header or "").lower()
            return users.resolve(token, call.request.headers.getlist(header) if header else [])
        except GatewayDenied as exc:
            log.warning("chat gateway request refused (%s), token %s", exc.reason, token.id)
            raise Rejected(403, exc.message) from None

    async def _read_body(self, call: Call, route: Route) -> None:
        request = call.request
        if route.body != "none" or request.method == "POST":
            body = await read_limited(request, self.state.cfg.max_body_bytes)
            if body is None:
                raise Rejected(
                    413, f"request body larger than {self.state.cfg.max_body_bytes} bytes"
                )
            call.body = body
        media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if route.body == "json":
            if media != "application/json":
                raise Rejected(415, "Content-Type must be application/json")
            try:
                parsed = json.loads(call.body)
            except ValueError:
                raise Rejected(400, "request body is not valid JSON") from None
            if not isinstance(parsed, dict):
                raise Rejected(400, "request body must be a JSON object")
            call.payload = parsed
            model = parsed.get("model")
            call.requested = model if isinstance(model, str) else None
        elif route.body == "multipart":
            if media != "multipart/form-data":
                raise Rejected(415, "Content-Type must be multipart/form-data")
            try:
                call.requested = await multipart_model(request, call.body)
            except (ValueError, AssertionError) as exc:
                raise Rejected(400, f"invalid multipart body: {type(exc).__name__}") from None

    def _select_upstream(self, call: Call, route: Route, identity: ClientIdentity) -> Upstream:
        routes = self.state.routes
        if route.body == "none":
            capable = [u for u in routes.capable(route.capability) if u.up]
            if len(capable) != 1:
                raise Rejected(501, f"{route.template} is not supported by the configured runtimes")
            return capable[0]
        requested = call.requested
        if not requested or len(requested) > MAX_MODEL_NAME:
            raise Rejected(400, "the 'model' field is required")
        rewrite = False
        if call.payload is not None and "lora" in call.payload:
            call.payload.pop("lora")  # adapters are chosen by model name only (models.adapters)
            rewrite = True
        adapter = self.state.adapters.get(requested)
        if adapter is not None:
            self._check_adapter(adapter, identity)
        resolved = routes.resolve(requested)
        if resolved is None and adapter is not None and adapter.lora:
            resolved = routes.resolve(adapter.base)
            if resolved is not None and call.payload is not None:
                call.payload["lora"] = adapter.lora_field()
                call.payload["model"] = requested  # replaced by the base name below
                rewrite = True
        if resolved is None:
            raise Rejected(
                404, f"model '{requested[:80]}' is not served here; GET /v1/models lists them"
            )
        entry, target = resolved
        if not (identity.may_use(target) or identity.may_use(requested)):
            who = f"chat user '{identity.user}'" if identity.user else "this token"
            raise Rejected(403, f"{who} may not use model '{target}'")
        call.target = call.record.model = target
        upstream = entry.upstream
        if route.capability not in upstream.capabilities:
            call.record.upstream = upstream.name
            raise Rejected(
                501,
                f"{route.template} is not supported by runtime {upstream.runtime} "
                f"(model '{target}')",
            )
        if target != requested:
            if call.payload is None:
                raise Rejected(400, "model aliases are not supported on multipart endpoints")
            call.payload["model"] = target
            rewrite = True
        if rewrite and call.payload is not None:
            call.body = json.dumps(call.payload).encode("utf-8")
        return upstream

    def _check_adapter(self, adapter: AdapterRoute, identity: ClientIdentity) -> None:
        """An adapter needs its own name in the allow-lists, plus its user/group list."""
        if not identity.may_use(adapter.public):
            who = f"chat user '{identity.user}'" if identity.user else "this token"
            raise Rejected(403, f"{who} may not use model '{adapter.public}'")
        user = identity.user or identity.owner
        groups: tuple[str, ...] = ()
        if user and self.state.chat_users is not None:
            groups = _groups_of(self.state.chat_users, user)
        if not adapter.permits(user, groups):
            raise Rejected(403, f"model '{adapter.public}' is restricted to other users")

    def _models(self, call: Call, identity: ClientIdentity) -> Response:
        table = self.state.routes
        items: dict[str, tuple[str, int, str | None]] = {}
        for entry in table.entries():
            if self.state.policy is not None and not self.state.policy.visible(entry.model):
                continue
            if identity.may_use(entry.model):
                created = entry.upstream.created.get(entry.model, 0)
                items[entry.model] = (entry.upstream.runtime, created, None)
        for alias, target in table.aliases().items():
            if any(c in alias for c in "*?[") or alias in items or target not in items:
                continue
            items[alias] = (items[target][0], 0, target)
        for name, adapter in self.state.adapters.items():
            # llama.cpp adapters are not listed by the runtime (vLLM lists its own)
            listed = adapter.lora and name not in items and adapter.base in items
            if listed and identity.may_use(name):
                items[name] = (items[adapter.base][0], 0, adapter.base)
        single = call.path != "/v1/models"
        if single:
            wanted = call.path[len("/v1/models/") :]
            if wanted not in items:
                raise Rejected(404, f"model '{wanted[:80]}' is not served here")
            items = {wanted: items[wanted]}
        call.record.status = 200
        self._finish(call)
        if call.dialect == "anthropic":
            data: list[dict[str, Any]] = [
                {"type": "model", "id": m, "display_name": m, "created_at": _iso(c)}
                for m, (_, c, _) in items.items()
            ]
        else:
            data = []
            for model, (runtime, created, alias_of) in items.items():
                obj: dict[str, Any] = {
                    "id": model, "object": "model", "created": created, "owned_by": runtime
                }  # fmt: skip
                if alias_of:
                    obj["alias_of"] = alias_of
                data.append(obj)
        if single:
            return JSONResponse(data[0])
        if call.dialect == "anthropic":
            first = data[0]["id"] if data else None
            last = data[-1]["id"] if data else None
            return JSONResponse(
                {"data": data, "has_more": False, "first_id": first, "last_id": last}
            )
        return JSONResponse({"object": "list", "data": data})

    async def _forward(self, call: Call, route: Route, upstream: Upstream) -> Response:
        state = self.state
        request, record = call.request, call.record
        url = upstream.base_url + call.path
        if request.url.query:
            url += "?" + request.url.query
        identity = call.identity
        drop: frozenset[str] = frozenset()
        if identity is not None and identity.user_header:
            drop = frozenset({identity.user_header.lower()})
        headers = upstream_headers(request, upstream.api_key(), record.request_id, drop=drop)
        upstream_request = state.client.build_request(
            request.method, url, headers=headers, content=call.body or None
        )
        state.metrics.begin(route.template)
        try:
            response = await state.client.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            timeout = isinstance(exc, httpx.TimeoutException)
            log.warning("upstream %s: %s", upstream.name, type(exc).__name__)
            record.status, record.outcome = (504 if timeout else 502), "upstream_error"
            self._release(call)
            self._finish(call, in_flight=route.template)
            detail = "did not answer in time" if timeout else "is unreachable"
            return _error(call.dialect, record.status, f"runtime {upstream.runtime} {detail}")

        record.status = response.status_code
        sse = response.headers.get("content-type", "").startswith("text/event-stream")
        return ProxyStreamResponse(
            self._relay(call, route, upstream, response, sse),
            status_code=response.status_code,
            headers=response_headers(response, record.request_id),
        )

    async def _relay(
        self, call: Call, route: Route, upstream: Upstream, response: httpx.Response, sse: bool
    ) -> AsyncIterator[bytes]:
        record = call.record
        usage = UsageTracker(sse=sse)
        try:
            async for chunk in response.aiter_raw():
                if record.ttft_s is None:
                    record.ttft_s = time.perf_counter() - call.started
                usage.feed(chunk)
                yield chunk
        except (anyio.get_cancelled_exc_class(), GeneratorExit):
            record.outcome = "client_closed"
            raise
        except httpx.HTTPError as exc:
            record.outcome = "upstream_error"
            log.warning("upstream %s: stream interrupted: %s", upstream.name, type(exc).__name__)
        finally:
            with anyio.CancelScope(shield=True):
                await response.aclose()
            usage.finish()
            record.prompt_tokens = usage.prompt_tokens
            record.completion_tokens = usage.completion_tokens
            if sse and record.ttft_s is not None:
                labels = {"model": call.model_label, "endpoint": route.template}
                self.state.metrics.ttft.observe(labels, record.ttft_s)
            self._release(call)
            self._finish(call, in_flight=route.template)

    def _release(self, call: Call) -> None:
        if call.record.stream and self.state.streams is not None:
            key = call.identity.bucket if call.identity is not None else call.record.token_id
            self.state.streams.release(key)

    def _finish(self, call: Call, *, in_flight: str | None = None) -> None:
        if self.state.policy is not None:
            self.state.policy.finish(call)
        record, metrics, model = call.record, self.state.metrics, call.model_label
        record.latency_s = max(time.perf_counter() - call.started, 1e-9)
        if in_flight is not None:
            metrics.end(in_flight)
            metrics.duration.observe(
                {"model": model, "endpoint": record.endpoint}, record.latency_s
            )
        status = str(record.status)
        metrics.requests.inc(
            {"client": record.client, "model": model, "endpoint": record.endpoint, "status": status}
        )
        for kind, count in (
            ("prompt", record.prompt_tokens),
            ("completion", record.completion_tokens),
        ):
            if count:
                metrics.tokens.inc({"client": record.client, "model": model, "type": kind}, count)
        self.state.access.write(record)


def _iso(stamp: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def create_app(state: FrontState, *, refresh: bool = True) -> Starlette:
    front = Front(state)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncIterator[None]:
        if refresh:
            state.refresh_task = asyncio.create_task(state.refresh_loop())
        try:
            yield
        finally:
            if state.refresh_task is not None:
                state.refresh_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await state.refresh_task
            await state.client.aclose()

    methods = ["GET", "POST", "DELETE", "HEAD", "OPTIONS", "PUT", "PATCH"]
    return Starlette(
        routes=[StarletteRoute("/{path:path}", front.handle, methods=methods)],
        lifespan=lifespan,
    )
