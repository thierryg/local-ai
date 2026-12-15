# ruff: noqa: PLC0415 - Starlette/uvicorn (web extra) are imported only by `serve`
"""`local-ai api` commands: the authenticated API front (serve, status, test, models)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Annotated, Any

import httpx
import typer

from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, NetworkError, UsageError

app = typer.Typer(
    help="Authenticated API front (port server.api_port, via Caddy).", no_args_is_help=True
)

UNIT = "local-ai-api.service"
ANTHROPIC_VERSION = "2023-06-01"  # the only GA version (docs.anthropic.com, 2026-12-15)
ANTHROPIC_EVENTS = ("message_start", "content_block_start", "content_block_delta",
                    "content_block_stop", "message_delta", "message_stop")  # fmt: skip


def http_client(verify: bool | str = True, timeout: float = 60.0) -> httpx.Client:
    """HTTP client of the CLI checks (tests replace it with a MockTransport client)."""
    return httpx.Client(timeout=timeout, verify=verify, trust_env=False, follow_redirects=False)


def _internal_url(app_ctx: AppContext) -> str:
    from local_ai_infra.apifront.server import front_settings_for

    cfg = front_settings_for(app_ctx)
    host = f"[{cfg.bind}]" if ":" in cfg.bind else cfg.bind
    return f"http://{host}:{cfg.internal_port}"


def _read_token(app_ctx: AppContext, token_file: Path | None) -> str:
    from local_ai_infra.apifront.auth import read_secret_file

    candidates: list[Path] = []
    if token_file is not None:
        candidates.append(token_file)
    else:
        env = os.environ.get("LOCAL_AI_TOKEN_FILE")
        if env:
            candidates.append(Path(env))
        candidates.append(Path.home() / ".config" / "local-ai" / "token")
        candidates.append(app_ctx.paths.etc / "tokens" / "api.token")
    for path in candidates:
        token = read_secret_file(path)
        if token:
            app_ctx.console.verbose(f"token read from {path} (value not shown)")
            return token
    raise UsageError(
        "no readable API token",
        hint="pass --token-file FILE (a console token or, as root, /etc/local-ai/tokens/api.token)",
    )


@app.command("serve")
def serve_cmd(
    ctx: typer.Context,
    port: Annotated[int | None, typer.Option("--port", help="Override the internal port.")] = None,
) -> None:
    """Run the API front on loopback (what local-ai-api.service executes)."""
    from local_ai_infra.apifront.server import serve

    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        serve(app_ctx, port=port)


@app.command("status")
def status_cmd(ctx: typer.Context) -> None:
    """Service state, liveness and readiness of the API front (exit 14 when not ready)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        base = _internal_url(app_ctx)
        state = "unknown"
        if app_ctx.cmd.which("systemctl"):
            res = app_ctx.cmd.run(["systemctl", "is-active", UNIT], mutating=False, check=False)
            state = res.stdout.strip() or "unknown"
        data: dict[str, Any] = {
            "service": state,
            "internal": base,
            "public_port": app_ctx.settings.server.api_port,
            "alive": False,
            "ready": False,
            "models": 0,
        }
        try:
            with http_client(timeout=5.0) as client:
                data["alive"] = client.get(base + "/healthz").status_code == 200
                ready = client.get(base + "/readyz")
                data["ready"] = ready.status_code == 200
                data["models"] = int(ready.json().get("models", 0))
        except (httpx.HTTPError, ValueError) as exc:
            data["error"] = type(exc).__name__
        app_ctx.console.kv("API front", data)
        app_ctx.console.result(data)
        if not data["ready"]:
            raise typer.Exit(int(ExitCode.DEGRADED))


@app.command("models")
def models_cmd(ctx: typer.Context) -> None:
    """Routing table of the running front: model -> upstream runtime."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        base = _internal_url(app_ctx)
        try:
            with http_client(timeout=5.0) as client:
                response = client.get(base + "/internal/routes")
                response.raise_for_status()
                snapshot: dict[str, Any] = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise NetworkError(
                f"API front not reachable on {base}: {type(exc).__name__}",
                hint="systemctl status local-ai-api; local-ai api status",
            ) from exc
        upstreams = {u["name"]: u for u in snapshot.get("upstreams", [])}
        rows = []
        for route in snapshot.get("routes", []):
            upstream = upstreams.get(route["upstream"], {})
            rows.append(
                (
                    route["model"],
                    route["upstream"],
                    upstream.get("runtime", "?"),
                    "up" if upstream.get("up") else "down",
                    ", ".join(route.get("shadowed", [])) or "-",
                )
            )
        for alias, target in snapshot.get("aliases", {}).items():
            rows.append((alias, f"alias -> {target}", "-", "-", "-"))
        app_ctx.console.table(
            "API routing table", ("Model", "Upstream", "Runtime", "State", "Shadowed"), rows
        )
        app_ctx.console.result(snapshot)
        if not snapshot.get("ready"):
            raise typer.Exit(int(ExitCode.DEGRADED))


# -- smoke test -----------------------------------------------------------------------------
def _sse_events(response: httpx.Response) -> tuple[list[str], list[str], float | None]:
    """(event names, data payloads, seconds to the first line)."""
    started = time.perf_counter()
    first: float | None = None
    events: list[str] = []
    data: list[str] = []
    for line in response.iter_lines():
        if first is None:
            first = time.perf_counter() - started
        if line.startswith("event:"):
            events.append(line[6:].strip())
        elif line.startswith("data:"):
            data.append(line[5:].strip())
    return events, data, first


def run_smoke(
    client: httpx.Client, base: str, token: str, model: str | None
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"check": name, "status": status, "detail": detail})

    bearer = {"Authorization": f"Bearer {token}"}
    bad = client.get(base + "/v1/models", headers={"Authorization": "Bearer lai_invalid-token-x"})
    add(
        "auth rejects unknown token",
        "ok" if bad.status_code == 401 else "fail",
        f"HTTP {bad.status_code}",
    )

    listing = client.get(base + "/v1/models", headers=bearer)
    ids = (
        [m.get("id") for m in listing.json().get("data", [])] if listing.status_code == 200 else []
    )
    if listing.status_code != 200 or not ids:
        add("GET /v1/models", "fail", f"HTTP {listing.status_code}, {len(ids)} model(s)")
        return checks
    add("GET /v1/models", "ok", f"{len(ids)} model(s)")
    model = model or str(ids[0])

    body = {"model": model, "stream": True, "max_tokens": 16,
            "messages": [{"role": "user", "content": "Reply with the word OK."}]}  # fmt: skip
    with client.stream("POST", base + "/v1/chat/completions", headers=bearer, json=body) as resp:
        if resp.status_code != 200:
            resp.read()
            add("OpenAI chat stream", "fail", f"HTTP {resp.status_code}")
        else:
            _, data, first = _sse_events(resp)
            done = bool(data) and data[-1] == "[DONE]"
            detail = f"{len(data)} chunk(s), first line after {first or 0:.2f}s"
            add("OpenAI chat stream", "ok" if done else "fail",
                detail + ("" if done else ", [DONE] missing"))  # fmt: skip

    anthropic = {"x-api-key": token, "anthropic-version": ANTHROPIC_VERSION}
    body = {"model": model, "stream": True, "max_tokens": 16,
            "messages": [{"role": "user", "content": "Reply with the word OK."}]}  # fmt: skip
    url = base + "/v1/messages?beta=true"
    with client.stream("POST", url, headers=anthropic, json=body) as resp:
        if resp.status_code != 200:
            resp.read()
            add("Anthropic messages stream", "fail", f"HTTP {resp.status_code}")
        else:
            events, _, _ = _sse_events(resp)
            seen = [e for e in events if e != "ping"]
            missing = [
                e for e in ("message_start", "message_delta", "message_stop") if e not in seen
            ]
            ordered = not missing and seen[0] == "message_start" and seen[-1] == "message_stop"
            detail = f"{len(events)} event(s)"
            if missing:
                detail += ", missing " + ", ".join(missing)
            add("Anthropic messages stream", "ok" if ordered else "fail", detail)

    count = client.post(
        base + "/v1/messages/count_tokens",
        headers=anthropic,
        json={"model": model, "messages": [{"role": "user", "content": "hello"}]},
    )
    if count.status_code == 200:
        try:
            value = count.json().get("input_tokens")
        except (ValueError, AttributeError):
            value = None
        ok = isinstance(value, int)
        add("Anthropic count_tokens", "ok" if ok else "fail", f"input_tokens={value}")
    elif count.status_code in (404, 501):
        add("Anthropic count_tokens", "absent", "optional: Claude Code estimates instead")
    else:
        add("Anthropic count_tokens", "fail", f"HTTP {count.status_code}")
    return checks


@app.command("test")
def smoke_cmd(
    ctx: typer.Context,
    url: Annotated[
        str | None, typer.Option("--url", help="Front URL (default: the internal loopback port).")
    ] = None,
    token_file: Annotated[
        Path | None, typer.Option("--token-file", help="File holding a client API token.")
    ] = None,
    model: Annotated[
        str | None, typer.Option("--model", help="Model to test (default: first).")
    ] = None,
    ca_file: Annotated[
        Path | None, typer.Option("--ca-file", help="CA bundle for https URLs (tls internal).")
    ] = None,
) -> None:
    """OpenAI + Anthropic smoke test through the front (exit 8 on failure)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        base = (url or _internal_url(app_ctx)).rstrip("/")
        token = _read_token(app_ctx, token_file)
        verify: bool | str = str(ca_file) if ca_file else True
        try:
            with http_client(verify=verify) as client:
                checks = run_smoke(client, base, token, model)
        except (httpx.HTTPError, ValueError) as exc:
            raise NetworkError(f"{base}: {type(exc).__name__}", hint="local-ai api status") from exc
        app_ctx.console.table(
            f"API front smoke test ({base})",
            ("Check", "Status", "Detail"),
            [(c["check"], c["status"], c["detail"]) for c in checks],
        )
        failed = [c for c in checks if c["status"] == "fail"]
        app_ctx.console.result({"ok": not failed, "url": base, "checks": checks})
        if failed:
            app_ctx.console.fail(f"{len(failed)} check(s) failed")
            raise typer.Exit(int(ExitCode.VERIFY))
        app_ctx.console.ok("API front answers OpenAI and Anthropic clients")
