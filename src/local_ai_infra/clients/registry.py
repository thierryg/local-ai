"""Client registry (Factory): select an adapter by name or common alias."""

from __future__ import annotations

from local_ai_infra.clients.adapters import ALL_ADAPTERS
from local_ai_infra.clients.base import ClientAdapter
from local_ai_infra.core.errors import UsageError

ALIASES: dict[str, str] = {
    "claude": "claude-code",
    "gemini": "gemini-cli",
    "qwen": "qwen-code",
    "cn": "continue",
    "openwebui": "open-webui",
    "kilocode": "kilo",
    "copilot": "vscode-copilot",
    "jetbrains": "jetbrains-ai",
    "lmstudio": "lm-studio",
    "grok-build": "cursor",
    "devin-desktop": "windsurf",
    "gemini-web": "gemini-app",
}

ROO_CODE = "roo-code"


def all_adapters() -> list[ClientAdapter]:
    return [cls() for cls in ALL_ADAPTERS]


def names() -> list[str]:
    return [cls.name for cls in ALL_ADAPTERS]


def get_adapter(name: str) -> ClientAdapter:
    key = ALIASES.get(name.lower(), name.lower())
    if key in (ROO_CODE, "roo", "roocode"):
        raise UsageError(
            "Roo Code is not supported: the project was archived and shut down on 2026-05-15",
            hint="use Cline instead (docs/research/clients.md §4.4)",
        )
    for cls in ALL_ADAPTERS:
        if cls.name == key:
            return cls()
    raise UsageError(f"unknown client {name!r}", hint="known clients: " + ", ".join(names()))
