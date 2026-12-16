# ruff: noqa: PLC0415 - the clients subsystem is imported lazily (Ports & Adapters)
"""Clients section of the console: support matrix, per-client setup, generated files.

Data comes from :mod:`local_ai_infra.clients` (adapters registry, backend probe) through
:class:`ClientsAdapter`. Hosted assistants (ChatGPT, Gemini app, ...) are not configurable
clients, but operators ask about them: :data:`HOSTED_ASSISTANTS` lists them explicitly as
*not supported* with the reason, so the matrix answers the question instead of omitting it.

Everything crossing the port is plain data (dicts/lists/str), rendered by Jinja with
autoescaping; setup steps go through :func:`safe_markdown` (escape first, then a tiny
whitelist: inline code, bold, http(s) links).
"""

from __future__ import annotations

import builtins
import html
import importlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Protocol

from markupsafe import Markup

from local_ai_infra.core.errors import UsageError
from local_ai_infra.i18n import N_, gettext

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.webadmin.jobs import JobHandle

APIS: tuple[tuple[str, str], ...] = (
    ("openai-chat", "OpenAI Chat Completions"),
    ("openai-responses", "OpenAI Responses"),
    ("anthropic-messages", "Anthropic Messages"),
)
# Labels are translated where they are shown (templates: ``_(label)``).
CATEGORIES: tuple[tuple[str, str], ...] = (
    ("cli", N_("CLI agents")),
    ("ide", N_("IDE extensions")),
    ("desktop", N_("Desktop apps")),
    ("web", N_("Web UIs (self-hosted)")),
    ("hosted", N_("Hosted assistants")),
)
# Support level -> (status class of macros.status, label). Text + icon, never color only.
LEVELS: Mapping[str, tuple[str, str]] = {
    "native": ("ok", N_("Native")),
    "via-adapter": ("info", N_("Via adapter")),
    "experimental": ("warn", N_("Experimental")),
    "unverified": ("unknown", N_("Unverified")),
    "not-supported": ("crit", N_("Not supported")),
}
DEFAULT_TOKEN_PATH = PurePosixPath(".config/local-ai/token")
CLIENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


# -- safe Markdown -----------------------------------------------------------------------
_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s\"'<>]+)\)")


def safe_markdown(text: str) -> Markup:
    """Render a one-paragraph Markdown subset. HTML in the input is always escaped."""
    escaped = html.escape(str(text), quote=True)
    out = _CODE.sub(r"<code>\1</code>", escaped)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    out = _LINK.sub(r'<a href="\2" rel="noopener noreferrer" target="_blank">\1</a>', out)
    return Markup(out)  # noqa: S704 - built from escaped text and fixed tags


# -- hosted assistants -------------------------------------------------------------------
@dataclass(frozen=True)
class HostedAssistant:
    """A vendor-hosted assistant: listed for completeness, never configurable."""

    name: str
    display_name: str
    homepage: str
    reason: str
    alternative: str
    sources: tuple[str, ...] = ()
    kind: str = "hosted"

    def to_row(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": gettext(self.display_name),
            "category": "hosted",
            "homepage": self.homepage,
            "support": {api: "not-supported" for api, _ in APIS},
            "support_level": "not-supported",
            "required_api": None,
            "supported": False,
            "version_checked": "",
            "license": gettext("proprietary service"),
            "explain": gettext(self.reason),
        }


# Reviewed 2026-12-15 against each vendor's public product documentation: none documents a
# setting that points the hosted assistant at a self-hosted inference endpoint. Remote MCP
# "connectors" add tools to these assistants; they do not change the model they run.
HOSTED_ASSISTANTS: tuple[HostedAssistant, ...] = (
    HostedAssistant(
        "chatgpt",
        N_("ChatGPT (web, desktop and mobile apps)"),
        "https://chatgpt.com",
        N_(
            "ChatGPT runs only OpenAI-hosted models; it has no setting to use another inference "
            "endpoint. Connectors (remote MCP) add tools, not models."
        ),
        N_("Use a self-hosted web UI (Open WebUI, LibreChat) or a CLI agent listed here."),
        ("https://help.openai.com",),
    ),
    HostedAssistant(
        "gemini-app",
        N_("Google Gemini (web and mobile apps)"),
        "https://gemini.google.com",
        N_(
            "The Gemini app runs only Google-hosted models; no custom model endpoint exists. "
            "Gemini CLI is listed separately (also not supported)."
        ),
        N_("Use Open WebUI or LibreChat for a browser chat on the local models."),
        ("https://support.google.com/gemini",),
    ),
    HostedAssistant(
        "claude-ai",
        N_("Claude.ai and Claude desktop/mobile apps"),
        "https://claude.ai",
        N_(
            "The Claude apps run only Anthropic-hosted models; no custom endpoint exists. "
            "Claude Code (CLI) is configurable and listed under CLI agents."
        ),
        N_("Use Claude Code with ANTHROPIC_BASE_URL (experimental with non-Claude models)."),
        ("https://support.anthropic.com",),
    ),
    HostedAssistant(
        "microsoft-copilot",
        N_("Microsoft Copilot (consumer and Microsoft 365)"),
        "https://copilot.microsoft.com",
        N_("Copilot runs only Microsoft-hosted models; no custom model endpoint is documented."),
        N_("Use a self-hosted web UI or an IDE extension listed here."),
        ("https://learn.microsoft.com/copilot/",),
    ),
)


# -- port --------------------------------------------------------------------------------
class ClientsPort(Protocol):
    def list(self) -> list[dict[str, Any]]: ...

    def detail(self, name: str, base_url: str, model: str) -> dict[str, Any]: ...

    def files(
        self, name: str, base_url: str, model: str, token_path: str
    ) -> builtins.list[dict[str, Any]]: ...

    def check_backend(
        self, name: str, base_url: str, token: str, model: str, job: JobHandle, *, verify: bool
    ) -> dict[str, Any]: ...


def _value(obj: Any) -> Any:
    return getattr(obj, "value", obj)


def _kind(adapter: Any) -> str:
    category = getattr(adapter, "category", None) or getattr(adapter, "kind", "cli")
    category = str(_value(category)).lower()
    return category if category in dict(CATEGORIES) else "cli"


class ClientsAdapter:
    """Adapter over ``local_ai_infra.clients`` tolerant of small API differences."""

    def __init__(self, ctx: AppContext | None = None) -> None:
        self.ctx = ctx

    # registry ---------------------------------------------------------------------------
    def _module(self) -> Any:
        from local_ai_infra.webadmin.services import ServiceUnavailable

        try:
            return importlib.import_module("local_ai_infra.clients")
        except ImportError as exc:
            raise ServiceUnavailable(f"clients module not available: {exc}") from exc

    def _adapters(self) -> list[Any]:
        from local_ai_infra.webadmin.services import ServiceUnavailable

        mod = self._module()
        for fn_name in ("all_adapters", "list_clients"):
            fn = getattr(mod, fn_name, None)
            if callable(fn):
                return list(fn())
        raise ServiceUnavailable("clients module exposes no adapter list")

    def _adapter(self, name: str) -> Any:
        if not CLIENT_NAME_RE.match(name):
            raise UsageError(f"invalid client name: {name!r}")
        for adapter in self._adapters():
            if adapter.name == name:
                return adapter
        raise UsageError(f"unknown client: {name!r}")

    def _endpoint(self, base_url: str) -> Any:
        mod = self._module()
        max_ctx = 32768
        if self.ctx is not None:
            max_ctx = self.ctx.settings.clients.max_context_tokens
        try:
            return mod.Endpoint.from_url(base_url, max_ctx)
        except ValueError as exc:
            raise UsageError(f"invalid endpoint URL {base_url!r}: {exc}") from exc

    # views ------------------------------------------------------------------------------
    def _row(self, adapter: Any) -> dict[str, Any]:
        support = {str(_value(k)): str(_value(v)) for k, v in dict(adapter.support).items()}
        level = str(_value(adapter.support_level))
        return {
            "name": adapter.name,
            "display_name": adapter.display_name,
            "category": _kind(adapter),
            "homepage": getattr(adapter, "homepage", None)
            or next(iter(getattr(adapter, "sources", ()) or ()), None),
            "support": support,
            "support_level": level,
            "required_api": str(_value(adapter.required_api)),
            "supported": bool(getattr(adapter, "supported", level != "not-supported")),
            "version_checked": getattr(adapter, "version_checked", ""),
            "license": getattr(adapter, "license", ""),
            "explain": adapter.explain() if callable(getattr(adapter, "explain", None)) else "",
        }

    def list(self) -> list[dict[str, Any]]:
        rows = [self._row(a) for a in self._adapters()]
        known = {r["name"] for r in rows}
        rows += [h.to_row() for h in HOSTED_ASSISTANTS if h.name not in known]
        return rows

    def detail(self, name: str, base_url: str, model: str) -> dict[str, Any]:
        hosted = next((h for h in HOSTED_ASSISTANTS if h.name == name), None)
        if hosted is not None and name not in {a.name for a in self._adapters()}:
            row = hosted.to_row()
            row.update(
                steps=[gettext(hosted.reason), gettext(hosted.alternative)],
                env={},
                limitations=[gettext(hosted.reason)],
                unverified=[],
                sources=list(hosted.sources),
                install=[],
                token_env=[],
                files=[],
                files_reason=gettext(hosted.reason),
                wrapper=None,
            )
            return row
        adapter = self._adapter(name)
        endpoint = self._endpoint(base_url)
        row = self._row(adapter)
        files = self.files(name, base_url, model, str(DEFAULT_TOKEN_PATH))
        reason = None
        if not row["supported"]:
            reason = row["explain"] or gettext(
                "this client cannot use the local server's protocols"
            )
        elif not files:
            reason = gettext(
                "this client is configured in its own user interface: follow the steps "
                "(no file can be generated)"
            )
        env: dict[str, str] = {}
        if row["supported"]:
            env = {str(k): str(v) for k, v in adapter.env(endpoint, model).items()}
        row.update(
            steps=self._steps(adapter, endpoint, model, files),
            env=env,
            token_env=list(getattr(adapter, "token_env", ())),
            limitations=list(getattr(adapter, "limitations", ())),
            unverified=list(getattr(adapter, "unverified", ())),
            sources=list(getattr(adapter, "sources", ())),
            install=list(getattr(adapter, "install", ())),
            files=[{k: v for k, v in f.items() if k != "content"} for f in files],
            files_reason=reason,
            wrapper=getattr(adapter, "wrapper_name", None),
        )
        return row

    def _steps(
        self, adapter: Any, endpoint: Any, model: str, files: builtins.list[dict[str, Any]]
    ) -> builtins.list[str]:
        custom = getattr(adapter, "setup_steps", None)
        if callable(custom):
            return [str(s) for s in custom(endpoint, model)]
        if not getattr(adapter, "supported", True):
            return [adapter.explain()] if callable(getattr(adapter, "explain", None)) else []
        # Setup steps shown on the client page (Markdown subset, see safe_markdown); the
        # commands, file names and paths inside them stay as they are.
        steps = [
            gettext("Install: `%(command)s`", command=cmd)
            for cmd in getattr(adapter, "install", ())
        ]
        steps.append(
            gettext(
                "Create a token for this client below, and save it on the workstation in "
                "`%(path)s` (one line, `chmod 600`).",
                path=f"~/{DEFAULT_TOKEN_PATH}",
            )
        )
        for item in files:
            steps.append(
                gettext(
                    "Download `%(name)s` and place it at `%(target)s` (mode %(mode)s): "
                    "%(purpose)s.",
                    name=item["name"],
                    target=item["target"],
                    mode=item["mode"],
                    purpose=item["description"] or gettext("configuration"),
                )
            )
        steps += [str(s) for s in getattr(adapter, "manual_steps", ())]
        wrapper = getattr(adapter, "wrapper_name", None)
        if wrapper:
            steps.append(
                gettext(
                    "Run `%(command)s` (make sure `~/.local/bin` is in your PATH).",
                    command=wrapper,
                )
            )
        steps.append(
            gettext(
                "Optional: click **Test backend compatibility** to check the protocols this "
                "client needs (API conformance only, not a client validation)."
            )
        )
        return steps

    def files(
        self, name: str, base_url: str, model: str, token_path: str
    ) -> builtins.list[dict[str, Any]]:
        if any(h.name == name for h in HOSTED_ASSISTANTS) and name not in {
            a.name for a in self._adapters()
        }:
            return []
        adapter = self._adapter(name)
        mod = self._module()
        token_ref = mod.TokenRef(Path(token_path))
        rendered = adapter.render(self._endpoint(base_url), model, token_ref)
        result = []
        for index, item in enumerate(rendered):
            rel = PurePosixPath(str(getattr(item, "relpath", getattr(item, "path", "file"))))
            base = str(_value(getattr(item, "base", "home")))
            target = f"~/{rel}" if base == "home" else f"<project>/{rel}"
            result.append(
                {
                    "index": index,
                    "name": rel.name,
                    "relpath": str(rel),
                    "target": target,
                    "mode": f"{int(getattr(item, 'mode', 0o600)):o}",
                    "description": str(getattr(item, "description", "")),
                    "format": str(_value(getattr(item, "fmt", ""))),
                    "content": str(item.content),
                }
            )
        return result

    def check_backend(
        self, name: str, base_url: str, token: str, model: str, job: JobHandle, *, verify: bool
    ) -> dict[str, Any]:
        from local_ai_infra.webadmin.services import ServiceUnavailable

        adapter = self._adapter(name)
        try:
            probe_mod = importlib.import_module("local_ai_infra.clients.probe")
        except ImportError as exc:
            raise ServiceUnavailable(f"backend probe not available: {exc}") from exc
        probe_cls = getattr(probe_mod, "BackendProbe", None)
        derive: Callable[..., Any] | None = getattr(probe_mod, "derive_compatibility", None)
        if probe_cls is None or derive is None:
            raise ServiceUnavailable("clients.probe lacks BackendProbe/derive_compatibility")
        job.log(f"probing {base_url} with model {model}")

        def progress(result: Any) -> None:
            job.check()
            job.log(f"{result.name}: {_value(result.status)} {result.detail}".strip())

        with probe_cls(base_url, token, model=model, verify=verify) as probe:
            caps = probe.run(progress)
        compat, notes = derive(adapter, caps)
        disclaimer = getattr(caps, "disclaimer", "API conformance only - not a client validation")
        outcome = {
            "client": name,
            "compatibility": str(_value(compat)),
            "notes": [str(n) for n in notes],
            "disclaimer": disclaimer,
            "checks": [
                {"name": c.name, "status": str(_value(c.status)), "detail": c.detail}
                for c in caps.checks
            ],
        }
        job.set_result(**outcome)
        job.log(f"compatibility: {outcome['compatibility']} ({disclaimer})")
        return outcome


@dataclass
class ClientEndpoints:
    """Public base URLs shown to operators and written into generated files."""

    base: str
    probe_url: str
    probe_verify: bool
    models: list[str] = field(default_factory=list)

    @property
    def openai(self) -> str:
        return self.base.rstrip("/") + "/v1"


def client_endpoints(ctx: AppContext, web: Any, served: list[str]) -> ClientEndpoints:
    """Public API URL: ``clients.base_url``, else the API published by Caddy under /v1 on
    the console port, else the API front port on the console's host name."""
    server = ctx.settings.server
    host = web.server_names()[0]
    if ctx.settings.clients.base_url:
        base = ctx.settings.clients.base_url.rstrip("/").removesuffix("/v1")
    elif web.api_upstream:
        port = "" if web.public_port == 443 else f":{web.public_port}"
        base = f"https://{host}{port}"
    else:
        base = f"{'https' if server.tls else 'http'}://{host}:{server.api_port}"
    if web.api_upstream:
        # Probe the API front directly on loopback (the token check is upstream of Caddy).
        probe_url, verify = f"http://{web.api_upstream}", True
    else:
        probe_url = f"{'https' if server.tls else 'http'}://127.0.0.1:{server.api_port}"
        verify = False  # loopback: the public certificate does not name 127.0.0.1
    return ClientEndpoints(base, probe_url, verify, served)


def level_of(code: str) -> tuple[str, str]:
    """(status class, label in the current language) of a support level."""
    kind, label = LEVELS.get(code, ("unknown", code))
    return kind, gettext(label) if code in LEVELS else label


__all__ = [
    "APIS",
    "CATEGORIES",
    "HOSTED_ASSISTANTS",
    "ClientsAdapter",
    "ClientsPort",
    "client_endpoints",
    "level_of",
    "safe_markdown",
]
