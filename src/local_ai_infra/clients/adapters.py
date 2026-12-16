"""One adapter per client. Every key written below is quoted in docs/research/clients.md
(verified 2026-12-15); anything not confirmed there is listed in ``unverified`` and shown to
the operator (``local-ai clients configure --print``, integrations/<client>/README.md).

Source numbers in comments refer to the Sources table of docs/research/clients.md.
"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
from typing import Any, ClassVar

import yaml

from local_ai_infra.clients.base import (
    TOKEN_ENV,
    Api,
    Base,
    ClientAdapter,
    Endpoint,
    FileFormat,
    GeneratedFile,
    InstallKind,
    InstallMethod,
    MergeMode,
    Scope,
    SupportLevel,
    TlsRuntime,
    TokenRef,
)

N = SupportLevel.NATIVE
V = SupportLevel.VIA_ADAPTER
X = SupportLevel.EXPERIMENTAL
U = SupportLevel.UNVERIFIED
NS = SupportLevel.NOT_SUPPORTED

#: Provider/endpoint identifier used in generated configs.
PROVIDER_ID = "local-ai"

#: Snippet directory for clients whose config is not file-driven or not auto-loaded.
SNIPPETS = PurePosixPath(".config/local-ai/clients")


def npm(
    package: str, version: str, *, min_node: int | None = None, docs: str = ""
) -> InstallMethod:
    """``npm install -g`` (user prefix); ``min_node`` from npm ``engines.node`` (2026-12-15)."""
    return InstallMethod(InstallKind.NPM, package, version, min_node=min_node, docs=docs)


def dump_json(data: Any) -> str:
    return json.dumps(data, indent=2) + "\n"


def dump_yaml(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, default_flow_style=False)


def toml_str(value: str) -> str:
    """TOML basic string (JSON escaping is a valid subset for our values)."""
    return json.dumps(value)


def output_limit(endpoint: Endpoint) -> int:
    return max(1024, endpoint.max_context_tokens // 4)


# ---------------------------------------------------------------------------------------
class ClaudeCode(ClientAdapter):
    name = "claude-code"
    display_name = "Claude Code"
    homepage = "https://code.claude.com/docs"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "claude"
    required_api = Api.ANTHROPIC_MESSAGES
    # [1][2]: OpenAI only through a translating gateway; Anthropic native, but Anthropic
    # "doesn't support routing Claude Code to non-Claude models" -> experimental.
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.ANTHROPIC_MESSAGES: X,
        Api.OPENAI_CHAT: V,
        Api.OPENAI_RESPONSES: V,
    }
    token_env = ("ANTHROPIC_AUTH_TOKEN",)  # sent as "Authorization: Bearer" [2-ev]
    unset_env = ("ANTHROPIC_API_KEY",)  # never send a cloud key to the local server
    project_scope = True
    version_checked = "2.1.347"
    license = "Proprietary (Anthropic Commercial Terms)"
    install = ("curl -fsSL https://claude.ai/install.sh | bash  # npm install is deprecated",)
    # The script takes "[stable|latest|VERSION]" as $1 and installs ~/.local/bin/claude
    # (script read 2026-12-15). Uninstall steps: code.claude.com/docs/en/setup.
    install_methods = (
        InstallMethod(
            InstallKind.SCRIPT,
            version="2.1.347",
            script_url="https://claude.ai/install.sh",
            script_args=("{version}",),
            bin_dirs=(".local/bin",),
            docs="https://code.claude.com/docs/en/setup",
            uninstall_steps=(
                "rm -f ~/.local/bin/claude && rm -rf ~/.local/share/claude "
                "(native install, see the vendor setup page)",
            ),
        ),
    )
    tls_runtime = TlsRuntime.NODE
    tls_documented = True  # NODE_EXTRA_CA_CERTS, code.claude.com/docs/en/network-config
    limitations = (
        "Anthropic does not support routing Claude Code to non-Claude models through any "
        "gateway: this setup is EXPERIMENTAL and documented by backend vendors only [1].",
        "Requires Anthropic Messages with full SSE event sequence and working tool use [2].",
        "Unknown model IDs are assumed to have a 1M-token window: "
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS is always set [2].",
        "Settings-file env values win over shell exports [1c]: an ANTHROPIC_BASE_URL in "
        "~/.claude/settings.json overrides the wrapper.",
        "--scope user does NOT write ~/.claude/settings.json on purpose (it would redirect "
        "every Claude Code session); use the claude-local wrapper or --scope project.",
        "Model IDs containing '/' break with vLLM: use --served-model-name [6].",
        "Pin the Claude Code version in tests: releases regularly add request fields [2].",
    )
    sources = (
        "https://code.claude.com/docs/en/llm-gateway",
        "https://code.claude.com/docs/en/llm-gateway-connect",
        "https://code.claude.com/docs/en/llm-gateway-protocol",
        "https://code.claude.com/docs/en/env-vars",
        "https://code.claude.com/docs/en/headless",
    )

    def env(self, endpoint: Endpoint, model: str) -> dict[str, str]:
        # Variable names from clients.md §3.1 (source [2-ev], High).
        return {
            "ANTHROPIC_BASE_URL": endpoint.anthropic_base,
            "ANTHROPIC_MODEL": model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
            "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(endpoint.max_context_tokens),
            "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        }

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        if scope is not Scope.PROJECT:
            return []
        # .claude/settings.local.json: not committed, so it is the right place for a
        # per-developer endpoint [2-ev]. The token is NOT written: the wrapper exports it.
        return [
            GeneratedFile(
                PurePosixPath(".claude/settings.local.json"),
                dump_json({"env": self.env(endpoint, model)}),
                FileFormat.JSON,
                base=Base.PROJECT,
                merge=MergeMode.JSON,
                description="Claude Code project settings (env block, no token)",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["claude", "-p", prompt, *(["--model", model] if model else [])]  # [10]


# ---------------------------------------------------------------------------------------
class OpenCode(ClientAdapter):
    name = "opencode"
    display_name = "OpenCode v2 (anomalyco/opencode)"
    homepage = "https://opencode.ai"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "opencode"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: N,
        Api.OPENAI_RESPONSES: N,
        Api.ANTHROPIC_MESSAGES: N,
    }
    token_env = (TOKEN_ENV,)
    project_scope = True
    version_checked = "2.5.1"
    license = "MIT"
    install = ("curl -fsSL https://opencode.ai/v2/install | bash",)
    # Script options "--version <v>" and "--no-modify-path"; binary in ~/.opencode/bin
    # (script read 2026-12-15). npm "@opencode/cli" 2.5.1 and Homebrew are also official.
    install_methods = (
        InstallMethod(
            InstallKind.SCRIPT,
            version="2.5.1",
            script_url="https://opencode.ai/v2/install",
            script_args=("--version", "{version}"),
            bin_dirs=(".opencode/bin",),
            docs="https://opencode.ai/docs",
            uninstall_steps=("rm -rf ~/.opencode (script install; see opencode.ai/docs)",),
        ),
        npm("@opencode/cli", "2.5.1", docs="https://opencode.ai/docs"),
        InstallMethod(
            InstallKind.BREW,
            "anomalyco/tap/opencode-v2",
            platforms=("darwin",),
            docs="https://opencode.ai/docs",
        ),
    )
    tls_runtime = TlsRuntime.NODE
    tls_documented = True  # NODE_EXTRA_CA_CERTS, opencode.ai/docs/network
    limitations = (
        "v2 changed the config schema (providers, package, settings); v1 configs differ [12].",
        "Tools are disabled for unknown local models unless capabilities.tools is set [12].",
        "JSONC files with comments cannot be merged automatically (conflict, --force).",
    )
    unverified = (
        "Exact shape of providers.<id>.models.<model> (capabilities.tools and limit.context "
        "are documented; the map layout is medium confidence) [12].",
        "No documented v2 key to select the default model: pick it in OpenCode (/model).",
    )
    sources = (
        "https://opencode.ai/docs/providers",
        "https://opencode.ai/docs/config",
        "https://opencode.ai/docs/cli",
    )

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = {
            "$schema": "https://opencode.ai/config.json",
            "providers": {
                PROVIDER_ID: {
                    "name": "local-ai",
                    "env": [TOKEN_ENV],
                    "package": "@opencode/ai/providers/openai-compatible",
                    "settings": {"baseURL": endpoint.openai_base},
                    "models": {
                        model: {
                            "capabilities": {"tools": True},
                            "limit": {"context": endpoint.max_context_tokens},
                        }
                    },
                }
            },
        }
        project = scope is Scope.PROJECT
        return [
            GeneratedFile(
                PurePosixPath("opencode.json" if project else ".config/opencode/opencode.json"),
                dump_json(doc),
                FileFormat.JSON,
                base=Base.PROJECT if project else Base.HOME,
                merge=MergeMode.JSON,
                preserve_keys=("$schema",),
                description="OpenCode provider (token via $" + TOKEN_ENV + ")",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["opencode", "run", prompt]  # [13c]


# ---------------------------------------------------------------------------------------
class Aider(ClientAdapter):
    name = "aider"
    display_name = "Aider"
    homepage = "https://aider.chat"
    mcp_support = U  # clients.md §1 "MCP (client)" column
    binary = "aider"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {Api.OPENAI_CHAT: N, Api.ANTHROPIC_MESSAGES: U}
    needs_tools = False  # text edit formats, not tool calling [18]
    token_env = ("OPENAI_API_KEY",)
    version_checked = "0.86.2"
    license = "Apache-2.0"
    install = ("python -m pip install aider-install && aider-install",)
    # aider.chat/docs/install.html (read 2026-12-15): aider-install runs
    # "uv tool install --force --python python3.12 --with pip aider-chat@latest";
    # "pipx install aider-chat" is documented for Python 3.9-3.12.
    install_methods = (
        InstallMethod(
            InstallKind.UV_TOOL,
            "aider-chat",
            "0.86.2",
            python="3.12",
            docs="https://aider.chat/docs/install.html",
        ),
        InstallMethod(
            InstallKind.PIPX, "aider-chat", "0.86.2", docs="https://aider.chat/docs/install.html"
        ),
    )
    tls_runtime = TlsRuntime.PYTHON
    limitations = (
        "Aider uses text edit formats, not agent tool calling [18].",
        "Configuration is environment-only (OPENAI_API_BASE/OPENAI_API_KEY): no file written.",
    )
    unverified = ("--no-git (used by the smoke test so it never creates a repository).",)
    sources = (
        "https://aider.chat/docs/llms/openai-compat.html",
        "https://aider.chat/docs/scripting.html",
    )

    def env(self, endpoint: Endpoint, model: str) -> dict[str, str]:
        return {"OPENAI_API_BASE": endpoint.openai_base}  # [15]

    def wrapper_args(self, model: str) -> list[str]:
        return ["--model", f"openai/{model}"]  # [15]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return [
            "aider",
            *(["--model", f"openai/{model}"] if model else []),
            "--message",
            prompt,
            "--yes-always",
            "--no-auto-commits",
            "--no-git",
        ]  # [17]


# ---------------------------------------------------------------------------------------
class Codex(ClientAdapter):
    name = "codex"
    display_name = "OpenAI Codex CLI"
    homepage = "https://github.com/openai/codex"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "codex"
    required_api = Api.OPENAI_RESPONSES
    # [33]: wire_api "responses" is the only supported value.
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_RESPONSES: N,
        Api.OPENAI_CHAT: NS,
        Api.ANTHROPIC_MESSAGES: NS,
    }
    token_env = (TOKEN_ENV,)
    version_checked = "0.177.4"
    license = "Apache-2.0"
    install = ("npm install -g @openai/codex",)
    install_methods = (
        npm("@openai/codex", "0.177.4", min_node=16, docs="https://github.com/openai/codex"),
        InstallMethod(
            InstallKind.SCRIPT,
            version="0.177.4",
            script_url="https://chatgpt.com/codex/install.sh",
            interpreter="sh",
            script_args=("--release", "{version}"),
            bin_dirs=(".local/bin",),
            docs="https://github.com/openai/codex",
            uninstall_steps=("rm -f ~/.local/bin/codex && rm -rf ~/.codex/packages",),
        ),
        InstallMethod(
            InstallKind.BREW,
            "--cask codex",
            platforms=("darwin",),
            docs="https://github.com/openai/codex",
        ),
    )
    tls_runtime = TlsRuntime.RUST  # the npm package launches a native (Rust) binary
    limitations = (
        "The backend MUST serve POST /v1/responses: Chat Completions is no longer a "
        "selectable wire API [33].",
        "Provider IDs openai, ollama, lmstudio, amazon-bedrock(-runtime), gcp are reserved; "
        "local-ai uses 'local_ai' [32].",
        "codex exec runs in a read-only sandbox by default [36].",
    )
    unverified = ("Whether codex exec requires a git repository in the working directory.",)
    sources = (
        "https://learn.chatgpt.com/docs/config-file/config-advanced",
        "https://learn.chatgpt.com/docs/config-file/config-reference",
        "https://learn.chatgpt.com/docs/non-interactive-mode",
        "https://docs.ollama.com/integrations/codex",
    )
    provider_id: ClassVar[str] = "local_ai"

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        pid = self.provider_id
        text = (
            "# Generated by local-ai-infra (local-ai clients configure codex).\n"
            f"model = {toml_str(model)}\n"
            f"model_provider = {toml_str(pid)}\n"
            "\n"
            f"[model_providers.{pid}]\n"
            f"name = {toml_str('local-ai')}\n"
            f"base_url = {toml_str(endpoint.openai_base)}\n"
            f"env_key = {toml_str(TOKEN_ENV)}\n"
            'wire_api = "responses"\n'
        )
        return [
            GeneratedFile(
                PurePosixPath(".codex/config.toml"),
                text,
                FileFormat.TOML,
                merge=MergeMode.CODEX_TOML,
                description="Codex provider (wire_api=responses, token via $" + TOKEN_ENV + ")",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["codex", "exec", "--json", prompt]  # [36]


# ---------------------------------------------------------------------------------------
class QwenCode(ClientAdapter):
    name = "qwen-code"
    display_name = "Qwen Code"
    homepage = "https://github.com/QwenLM/qwen-code"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "qwen"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: N,
        Api.OPENAI_RESPONSES: N,
        Api.ANTHROPIC_MESSAGES: N,
    }
    token_env = (TOKEN_ENV, "OPENAI_API_KEY")
    version_checked = "0.30.1"
    license = "Apache-2.0"
    install = ("npm install -g @qwen-code/qwen-code@latest",)
    install_methods = (
        npm(
            "@qwen-code/qwen-code",
            "0.30.1",
            min_node=22,
            docs="https://github.com/QwenLM/qwen-code",
        ),
    )
    tls_runtime = TlsRuntime.NODE
    limitations = (
        "A model served under a custom name loses inferred thinking/context settings: "
        "contextWindowSize is declared explicitly [44].",
    )
    unverified = (
        "How Qwen Code picks a modelProviders entry at start-up: the wrapper also exports "
        "OPENAI_BASE_URL/OPENAI_MODEL/OPENAI_API_KEY (documented in [43]).",
    )
    sources = (
        "https://github.com/QwenLM/qwen-code/blob/main/docs/users/configuration/auth.md",
        "https://qwenlm.github.io/qwen-code-docs/en/users/configuration/model-providers/",
        "https://github.com/QwenLM/qwen-code/blob/main/docs/users/features/headless.md",
    )

    def env(self, endpoint: Endpoint, model: str) -> dict[str, str]:
        return {"OPENAI_BASE_URL": endpoint.openai_base, "OPENAI_MODEL": model}  # [43]

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = {
            "modelProviders": {
                "openai": [
                    {
                        "id": model,
                        "name": f"{model} (local-ai)",
                        "envKey": TOKEN_ENV,
                        "baseUrl": endpoint.openai_base,
                        "generationConfig": {
                            "contextWindowSize": endpoint.max_context_tokens,
                        },
                    }
                ]
            }
        }
        return [
            GeneratedFile(
                PurePosixPath(".qwen/settings.json"),
                dump_json(doc),
                FileFormat.JSON,
                merge=MergeMode.JSON,
                description="Qwen Code modelProviders entry (token via $" + TOKEN_ENV + ")",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["qwen", "-p", prompt]  # [47]


# ---------------------------------------------------------------------------------------
class Goose(ClientAdapter):
    name = "goose"
    display_name = "Goose (aaif-goose/goose)"
    homepage = "https://goose-docs.ai"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "goose"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {Api.OPENAI_CHAT: N, Api.ANTHROPIC_MESSAGES: N}
    token_env = (TOKEN_ENV,)
    version_checked = "1.63.0"
    license = "Apache-2.0"
    install = (
        "curl -fsSL https://github.com/aaif-goose/goose/releases/download/stable/"
        "download_cli.sh | bash",
    )
    # Script variables GOOSE_VERSION, GOOSE_BIN_DIR (default ~/.local/bin) and CONFIGURE=false
    # (no interactive "goose configure"), read in the script header on 2026-12-15.
    install_methods = (
        InstallMethod(
            InstallKind.SCRIPT,
            version="1.63.0",
            script_url=(
                "https://github.com/aaif-goose/goose/releases/download/stable/download_cli.sh"
            ),
            script_env=(("GOOSE_VERSION", "v{version}"), ("CONFIGURE", "false")),
            bin_dirs=(".local/bin",),
            docs="https://goose-docs.ai/docs/getting-started/installation",
            uninstall_steps=("rm -f ~/.local/bin/goose (script install)",),
        ),
    )
    tls_runtime = TlsRuntime.RUST
    limitations = ("Tool calling is required: models without it can only do chat completion [29].",)
    unverified = ("Selecting a custom provider with GOOSE_PROVIDER / --provider by its file name.",)
    sources = (
        "https://goose-docs.ai/docs/getting-started/providers",
        "https://goose-docs.ai/docs/guides/goose-cli-commands",
    )
    provider_id: ClassVar[str] = "local_ai"

    def env(self, endpoint: Endpoint, model: str) -> dict[str, str]:
        return {"GOOSE_PROVIDER": self.provider_id, "GOOSE_MODEL": model}  # [29]

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        # Field set verbatim from goose-docs.ai custom providers [29].
        doc = {
            "name": self.provider_id,
            "engine": "openai",
            "display_name": "local-ai",
            "description": "Local AI server (local-ai-infra)",
            "api_key_env": TOKEN_ENV,
            "base_url": f"{endpoint.openai_base}/chat/completions",
            "models": [{"name": model, "context_limit": endpoint.max_context_tokens}],
            "supports_streaming": True,
            "requires_auth": True,
        }
        return [
            GeneratedFile(
                PurePosixPath(f".config/goose/custom_providers/{self.provider_id}.json"),
                dump_json(doc),
                FileFormat.JSON,
                description="Goose custom provider (token via $" + TOKEN_ENV + ")",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return [
            "goose",
            "run",
            "-t",
            prompt,
            "--no-session",
            "-q",
            "--provider",
            self.provider_id,
            *(["--model", model] if model else []),
        ]  # [30]


# ---------------------------------------------------------------------------------------
class Crush(ClientAdapter):
    name = "crush"
    display_name = "Crush (charmbracelet/crush)"
    homepage = "https://github.com/charmbracelet/crush"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "crush"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: N,
        Api.OPENAI_RESPONSES: N,
        Api.ANTHROPIC_MESSAGES: N,
    }
    token_env = (TOKEN_ENV,)
    version_checked = "1.0.0"
    license = "FSL-1.1-MIT (source-available, not OSI-approved)"
    install = ("npm install -g @charmland/crush",)
    install_methods = (
        npm("@charmland/crush", "1.0.0", docs="https://github.com/charmbracelet/crush"),
        InstallMethod(
            InstallKind.BREW,
            "charmbracelet/tap/crush",
            platforms=("darwin",),
            docs="https://github.com/charmbracelet/crush",
        ),
    )
    tls_runtime = TlsRuntime.GO
    limitations = (
        "Crush 1.0 configuration is a Bash crushrc (~/.config/crush/crushrc); JSON state "
        "lives in ~/.local/share/crush/crush.json [51][56].",
        "local-ai writes a provider SNIPPET only (not auto-loaded): merge it by hand.",
    )
    unverified = (
        "Which file Crush 1.0 reads the 'providers' JSON block from.",
        "The provider key carrying the API key (not shown in the fetched docs).",
        "Whether base_url for type 'completions' must include /v1.",
        "crush run flags (output format, auto-approve) [55].",
    )
    manual_steps = (
        "Merge ~/.config/local-ai/clients/crush/providers.json into your Crush configuration "
        "and reference $LOCAL_AI_API_KEY for the API key as Crush documents it.",
    )
    sources = (
        "https://crush.charm.land/providers/custom",
        "https://crush.charm.land/configuration",
        "https://crush.charm.land/reference/cli",
    )

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = {
            "providers": {
                PROVIDER_ID: {
                    "name": "local-ai",
                    "type": "completions",  # [52]
                    "base_url": endpoint.openai_base,
                }
            }
        }
        return [
            GeneratedFile(
                SNIPPETS / "crush/providers.json",
                dump_json(doc),
                FileFormat.JSON,
                description="Crush provider snippet (merge by hand; location unverified)",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["crush", "run", prompt]  # [55]


# ---------------------------------------------------------------------------------------
class Cline(ClientAdapter):
    name = "cline"
    display_name = "Cline CLI"
    homepage = "https://docs.cline.bot"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "cline"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {Api.OPENAI_CHAT: N, Api.ANTHROPIC_MESSAGES: N}
    use_wrapper = False
    version_checked = "CLI 3.0.76 / extension 4.1.28"
    license = "Apache-2.0"
    install = ("npm i -g cline",)
    install_methods = (npm("cline", "3.0.76", docs="https://github.com/cline/cline"),)
    tls_runtime = TlsRuntime.NODE
    limitations = (
        "Provider configuration is done in the UI: no file-based format is documented, so "
        "local-ai generates nothing for Cline [19][23].",
    )
    unverified = ("Tool-call format (native vs prompt-based) with OpenAI-compatible servers.",)
    manual_steps = (
        "Provider: 'OpenAI Compatible'.",
        "Base URL: the OpenAI base URL printed by `local-ai clients env cline`.",
        "API Key: the content of your token file.",
        "Model ID: the served model name; set Context Window to the server's value.",
        "Enable 'Use Compact Prompt' for local models [20].",
    )
    sources = (
        "https://docs.cline.bot/provider-config/openai-compatible",
        "https://docs.cline.bot/cli/overview",
    )

    def env(self, endpoint: Endpoint, model: str) -> dict[str, str]:
        return {}

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["cline", "-y", prompt]  # [23]


# ---------------------------------------------------------------------------------------
class Continue(ClientAdapter):
    name = "continue"
    display_name = "Continue (cn CLI)"
    homepage = "https://docs.continue.dev"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "cn"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: N,
        Api.OPENAI_RESPONSES: N,
        Api.ANTHROPIC_MESSAGES: U,
    }
    use_wrapper = False
    version_checked = "cn 1.5.47 / extension 2.0.0"
    license = "Apache-2.0"
    install = ("npm i -g @continuedev/cli",)
    install_methods = (
        npm("@continuedev/cli", "1.5.47", docs="https://docs.continue.dev/cli/install"),
    )
    tls_runtime = TlsRuntime.NODE
    limitations = (
        "YAML comments in an existing config.yaml are lost when merging (a backup is kept).",
        "useResponsesApi: false forces /chat/completions [25].",
    )
    unverified = (
        "A documented way to reference the API key from an environment variable or secret: "
        "apiKey is NOT written; add it yourself (the file is mode 0600).",
        "Whether `cn` reads ~/.continue/config.yaml without --config.",
        "Exact shape of 'capabilities' (list form used) [26].",
    )
    manual_steps = ("Add `apiKey: <token>` to the local-ai model entry in config.yaml.",)
    sources = (
        "https://docs.continue.dev/customize/model-providers/top-level/openai",
        "https://github.com/continuedev/continue/tree/main/docs/cli",
    )

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = {
            "name": "local-ai",
            "version": "0.0.1",
            "schema": "v1",
            "models": [
                {
                    "name": f"{PROVIDER_ID}/{model}",
                    "provider": "openai",
                    "model": model,
                    "apiBase": endpoint.openai_base,
                    "useResponsesApi": False,
                    "capabilities": ["tool_use"],
                }
            ],
        }
        return [
            GeneratedFile(
                PurePosixPath(".continue/config.yaml"),
                dump_yaml(doc),
                FileFormat.YAML,
                merge=MergeMode.YAML,
                preserve_keys=("name", "version", "schema"),
                description="Continue model entry (apiKey to add by hand)",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["cn", "-p", prompt]  # [28]


# ---------------------------------------------------------------------------------------
class Kilo(ClientAdapter):
    name = "kilo"
    display_name = "Kilo Code CLI"
    homepage = "https://kilo.ai"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "kilo"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {Api.OPENAI_CHAT: N, Api.ANTHROPIC_MESSAGES: U}
    token_env = (TOKEN_ENV,)
    version_checked = "7.8.40"
    license = "MIT"
    install = ("npm install -g @kilocode/cli",)
    install_methods = (
        npm("@kilocode/cli", "7.8.40", docs="https://kilo.ai/docs/cli"),
        InstallMethod(
            InstallKind.BREW,
            "Kilo-Org/tap/kilo",
            platforms=("darwin",),
            docs="https://kilo.ai/docs/cli",
        ),
    )
    tls_runtime = TlsRuntime.NODE  # fork of OpenCode
    limitations = (
        "{env:VAR} is ignored in project-level config, so only the global file is written "
        "[48][49].",
        "limit.context and limit.output are required for automatic context management [48].",
        "JSONC files with comments cannot be merged automatically (conflict, --force).",
    )
    sources = (
        "https://kilo.ai/docs/code-with-ai/agents/custom-models",
        "https://github.com/Kilo-Org/kilocode",
    )

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = {
            "$schema": "https://app.kilo.ai/config.json",
            "model": f"openai-compatible/{model}",
            "provider": {
                "openai-compatible": {
                    "options": {
                        "apiKey": "{env:" + TOKEN_ENV + "}",
                        "baseURL": endpoint.openai_base,
                    },
                    "models": {
                        model: {
                            "name": f"{model} (local-ai)",
                            "tool_call": True,
                            "limit": {
                                "context": endpoint.max_context_tokens,
                                "output": output_limit(endpoint),
                            },
                        }
                    },
                }
            },
        }
        return [
            GeneratedFile(
                PurePosixPath(".config/kilo/kilo.jsonc"),
                dump_json(doc),
                FileFormat.JSON,
                merge=MergeMode.JSON,
                preserve_keys=("$schema",),
                description="Kilo provider (token via {env:" + TOKEN_ENV + "})",
            )
        ]

    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        return ["kilo", "run", "--auto", prompt]  # [49]


# ---------------------------------------------------------------------------------------
class OpenWebUI(ClientAdapter):
    name = "open-webui"
    display_name = "Open WebUI"
    homepage = "https://docs.openwebui.com"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "open-webui"
    category = "web-ui"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: N,
        Api.ANTHROPIC_MESSAGES: NS,
    }
    use_wrapper = False
    needs_tools = False
    version_checked = "0.14.0"
    license = "Open WebUI License (BSD-3 + branding clause), not OSI-approved"
    install = ("pip install open-webui   # or the official Docker image",)
    tls_runtime = TlsRuntime.PYTHON
    limitations = (
        "OPENAI_API_BASE_URL(S) are ConfigVars, read once then persisted: set "
        "RESET_CONFIG_ON_START=true or ENABLE_PERSISTENT_CONFIG=false to keep env values "
        "authoritative [57].",
        "In Docker, 127.0.0.1 is the container itself: use the host address.",
        "Web UI: not scriptable; covered by API conformance + a manual checklist.",
    )
    unverified = ("The environment variable carrying the API key (enter it in the UI).",)
    manual_steps = (
        "Admin Settings > Connections > 'OpenAI-Compatible (Chat Completions)': "
        "URL = the OpenAI base URL, key = the content of your token file [58].",
        "Send 'Reply with exactly: LOCAL-AI-OK' in a new chat (not client-validated).",
    )
    sources = (
        "https://docs.openwebui.com/reference/env-configuration/",
        "https://docs.openwebui.com/getting-started/quick-start/connect-a-provider/"
        "starting-with-openai-compatible/",
    )

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        text = (
            "# Open WebUI environment snippet generated by local-ai-infra.\n"
            "# Enter the API key in Admin Settings > Connections (key variable unverified).\n"
            f"OPENAI_API_BASE_URL={endpoint.openai_base}\n"
            "RESET_CONFIG_ON_START=true\n"
        )
        return [
            GeneratedFile(
                SNIPPETS / "open-webui/open-webui.env",
                text,
                FileFormat.ENV,
                description="Open WebUI env snippet",
            )
        ]


# ---------------------------------------------------------------------------------------
class LibreChat(ClientAdapter):
    name = "librechat"
    display_name = "LibreChat"
    homepage = "https://www.librechat.ai"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    category = "web-ui"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {Api.OPENAI_CHAT: N, Api.ANTHROPIC_MESSAGES: N}
    needs_tools = False
    version_checked = "0.8.9"
    license = "MIT"
    install = ("Docker Compose (see librechat.ai)",)
    limitations = (
        "Snippet only: merge it under endpoints.custom of your librechat.yaml.",
        "Web UI: not scriptable; covered by API conformance + a manual checklist.",
    )
    unverified = (
        "'${LOCAL_AI_API_KEY}' environment substitution in apiKey (the docs example uses a "
        "literal value).",
    )
    manual_steps = (
        "Append the snippet entry to endpoints.custom in librechat.yaml, export "
        "LOCAL_AI_API_KEY in the LibreChat environment, restart LibreChat.",
    )
    sources = ("https://www.librechat.ai/docs/quick_start/custom_endpoints",)

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = {
            "endpoints": {
                "custom": [
                    {
                        "name": PROVIDER_ID,
                        "apiKey": "${" + TOKEN_ENV + "}",
                        "baseURL": endpoint.openai_base,
                        "models": {"default": [model], "fetch": True},
                        "titleConvo": True,
                        "titleModel": "current_model",
                    }
                ]
            }
        }
        return [
            GeneratedFile(
                SNIPPETS / "librechat/librechat.custom-endpoint.yaml",
                dump_yaml(doc),
                FileFormat.YAML,
                description="LibreChat custom endpoint snippet",
            )
        ]


# ---------------------------------------------------------------------------------------
class GeminiCli(ClientAdapter):
    name = "gemini-cli"
    display_name = "Gemini CLI"
    homepage = "https://github.com/google-gemini/gemini-cli"
    mcp_support = N  # clients.md §1 "MCP (client)" column
    binary = "gemini"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: NS,
        Api.OPENAI_RESPONSES: NS,
        Api.ANTHROPIC_MESSAGES: NS,
    }
    version_checked = "0.73.0"
    license = "Apache-2.0"
    install = ("npm install -g @google/gemini-cli",)
    limitations = (
        "Only GOOGLE_GEMINI_BASE_URL / GOOGLE_VERTEX_BASE_URL can be overridden: no OpenAI or "
        "Anthropic provider is documented [37].",
        "Local Gemma support is an experimental *router* over the Gemini API, not the agent "
        "model [41].",
    )
    unverified = ("A Gemini-API translating gateway in front of the local server.",)
    manual_steps = (
        "Tools only (optional): Gemini CLI is an MCP client. Add a streamable-HTTP MCP server "
        "to ~/.gemini/settings.json: "
        '`{"mcpServers": {"<name>": {"httpUrl": "https://<host>/mcp", '
        '"headers": {"Authorization": "Bearer <token>"}}}}` (keys from docs/tools/'
        "mcp-server.md; use `url` for SSE). This gives Gemini TOOLS; the model stays Gemini.",
    )
    sources = (
        "https://github.com/google-gemini/gemini-cli/blob/main/docs/reference/configuration.md",
        "https://github.com/google-gemini/gemini-cli/blob/main/docs/core/local-model-routing.md",
        "https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md",
    )

    def explain(self) -> str:
        return (
            "Gemini CLI is NOT SUPPORTED: it only accepts a Gemini-API-compatible base URL "
            "(GOOGLE_GEMINI_BASE_URL / GOOGLE_VERTEX_BASE_URL) and cannot target the "
            "OpenAI or Anthropic endpoints served by local-ai. Nothing is generated "
            "(docs/research/clients.md §4.8, verified 2026-12-15)."
        )


# ---------------------------------------------------------------------------------------
# Products researched 2026-12-15 for the web console (official docs only; see sources).
MCP_NOTE = (
    "local-ai does not ship an MCP server: MCP integration applies only if you expose your "
    "own MCP server; it gives the product TOOLS, it does not make it use the local model."
)


class ChatGPT(ClientAdapter):
    name = "chatgpt"
    display_name = "ChatGPT (web / desktop)"
    homepage = "https://chatgpt.com"
    category = "hosted-assistant"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: NS,
        Api.OPENAI_RESPONSES: NS,
        Api.ANTHROPIC_MESSAGES: NS,
    }
    mcp_support = N  # developer mode, beta, Business/Enterprise/Edu, web only
    license = "Proprietary (OpenAI service)"
    limitations = (
        "ChatGPT only uses OpenAI-hosted models: no setting points it at another model "
        "endpoint (absence verified in the official docs; no page states it in words).",
        "MCP 'developer mode' (beta): custom MCP servers for ChatGPT Business and "
        "Enterprise/Edu; web only (not mobile); transports SSE and streaming HTTP.",
        "The MCP server must be reachable at a PUBLIC HTTPS URL from OpenAI (or through "
        "OpenAI's Secure MCP Tunnel); auth is OAuth or none.",
        MCP_NOTE,
    )
    unverified = (
        "Developer mode on Plus/Pro plans and in the desktop apps.",
        "A static bearer-token header for custom MCP servers (only OAuth / none documented).",
    )
    manual_steps = (
        "Tools only (optional): chatgpt.com/plugins > '+' > 'Add custom MCP server' > name, "
        "description, public HTTPS endpoint URL > authentication > accept the warning > "
        "Create (an admin may have to enable developer mode / publish the app).",
    )
    sources = (
        "https://help.openai.com/en/articles/12584461-developer-mode-and-mcp-connectors",
        "https://developers.openai.com/api/docs/guides/developer-mode.md",
    )

    def explain(self) -> str:
        return (
            "ChatGPT is NOT SUPPORTED as a client of the local model: it only uses "
            "OpenAI-hosted models. It can call TOOLS of a public HTTPS MCP server (developer "
            "mode, beta, Business/Enterprise/Edu), which does not involve the local model."
        )


class GeminiApp(ClientAdapter):
    name = "gemini-app"
    display_name = "Gemini app (gemini.google.com / mobile)"
    homepage = "https://gemini.google.com"
    category = "hosted-assistant"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: NS,
        Api.OPENAI_RESPONSES: NS,
        Api.ANTHROPIC_MESSAGES: NS,
    }
    mcp_support = N  # "Custom apps", personal accounts
    license = "Proprietary (Google service)"
    limitations = (
        "The Gemini app only uses Google-hosted models: no custom model endpoint setting "
        "(absence verified in the official docs).",
        "'Custom apps' (MCP): set up on a computer, personal Google Account only (not work or "
        "school), 18+, US and English only for now, Gemini Apps Activity on.",
        "Auth via Dynamic Client Registration (OAuth) or credentials under Advanced features.",
        MCP_NOTE,
    )
    unverified = (
        "MCP transport (streamable HTTP vs SSE) and whether a public HTTPS URL is required.",
        "Bearer-header or no-auth MCP servers.",
    )
    manual_steps = (
        "Tools only (optional): gemini.google.com > Settings > Connected Apps > 'Custom apps' "
        "> 'Add a custom app' > MCP server URL > Next > follow the on-screen steps.",
    )
    sources = ("https://support.google.com/gemini/answer/17209137",)

    def explain(self) -> str:
        return (
            "The Gemini app is NOT SUPPORTED as a client of the local model: it only uses "
            "Google-hosted models. It can call TOOLS of an MCP server through 'Custom apps' "
            "(personal accounts, US/English), which does not involve the local model."
        )


class VSCodeCopilot(ClientAdapter):
    name = "vscode-copilot"
    display_name = "GitHub Copilot Chat in VS Code (BYOK Custom Endpoint)"
    homepage = "https://code.visualstudio.com/docs/agent-customization/model-providers"
    category = "ide-extension"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: N,
        Api.OPENAI_RESPONSES: N,
        Api.ANTHROPIC_MESSAGES: N,
    }
    license = "Proprietary (GitHub Copilot) / MIT (VS Code OSS)"
    install = ("Install VS Code and the GitHub Copilot Chat extension",)
    limitations = (
        "The 'Custom Endpoint' provider replaces the deprecated 'OpenAI Compatible' provider; "
        "github.copilot.chat.customOAIModels is deprecated and not generated.",
        "Business/Enterprise admins can disable the 'Bring Your Own Language Model Key in VS "
        "Code' policy.",
        "No BYOK for inline code completions; semantic search/embeddings still need GitHub.",
        "Models without toolCalling: true are not offered to agents.",
        "Snippet only: the on-disk location of chatLanguageModels.json is not documented.",
    )
    unverified = (
        "Location of chatLanguageModels.json (paste the snippet in the file VS Code opens).",
        "Exact field set (built from the reference tables, medium confidence).",
        "Whether the BYOK policy is on or off by default for organizations.",
    )
    manual_steps = (
        "Command Palette > 'Chat: Manage Language Models' > Add Models > Custom Endpoint; "
        "VS Code opens chatLanguageModels.json: merge the generated snippet into it.",
        "Enter the content of your token file when VS Code prompts for the API key "
        "(${input:localAiApiKey}).",
    )
    sources = (
        "https://code.visualstudio.com/docs/agent-customization/model-providers",
        "https://docs.github.com/en/copilot/concepts/models/bring-your-own-key",
    )

    def no_settings_reason(self) -> str:
        return "the chatLanguageModels.json location is not documented (snippet only)"

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = [
            {
                "name": "local-ai",
                "vendor": "customendpoint",
                "apiKey": "${input:localAiApiKey}",
                "apiType": "chat-completions",
                "models": [
                    {
                        "id": model,
                        "name": f"{model} (local-ai)",
                        "url": f"{endpoint.openai_base}/chat/completions",
                        "toolCalling": True,
                        "vision": False,
                        "maxInputTokens": endpoint.max_context_tokens,
                        "maxOutputTokens": output_limit(endpoint),
                    }
                ],
            }
        ]
        return [
            GeneratedFile(
                SNIPPETS / "vscode-copilot/chatLanguageModels.json",
                dump_json(doc),
                FileFormat.JSON,
                description="VS Code Custom Endpoint snippet (key prompted, never stored here)",
            )
        ]


class Zed(ClientAdapter):
    name = "zed"
    display_name = "Zed editor (Zed Agent)"
    binary = "zed"
    homepage = "https://zed.dev/docs/ai/llm-providers"
    category = "desktop-app"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: N,
        Api.OPENAI_RESPONSES: N,  # per-model capabilities.chat_completions = false
        Api.ANTHROPIC_MESSAGES: N,  # language_models.anthropic_compatible (X-Api-Key)
    }
    # Zed reads <PROVIDER_ID upper snake>_API_KEY: provider "local-ai" -> LOCAL_AI_API_KEY,
    # and env vars take precedence over the keychain (zed.dev/docs/ai/use-api-access).
    token_env = (TOKEN_ENV,)
    version_checked = "1.32.0"
    license = "GPL-3.0 / AGPL-3.0 / Apache-2.0 (per component)"
    install = ("curl -f https://zed.dev/install.sh | sh",)
    tls_runtime = TlsRuntime.RUST
    limitations = (
        "Providers drive Zed Agent, Inline Assistant, commit messages and summaries only; "
        "External (ACP) agents such as Claude Agent bring their own model configuration.",
        "Zed docs: 'Do not put API keys in settings.json' - the key comes from "
        "$LOCAL_AI_API_KEY (zed-local wrapper) or the keychain (Agent Settings UI).",
        "settings.json with comments (JSONC) cannot be merged automatically (conflict).",
    )
    unverified = (
        "~/.config/zed/settings.json as the Linux path (standard, not on the pages read).",
        "Pointing an ACP agent (Claude Agent) at the local server through agent_servers env.",
    )
    sources = (
        "https://zed.dev/docs/ai/use-api-access",
        "https://zed.dev/docs/ai/llm-providers",
        "https://zed.dev/docs/ai/external-agents",
    )

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        doc = {
            "language_models": {
                "openai_compatible": {
                    PROVIDER_ID: {
                        "api_url": endpoint.openai_base,
                        "available_models": [
                            {
                                "name": model,
                                "display_name": f"{model} (local-ai)",
                                "max_tokens": endpoint.max_context_tokens,
                            }
                        ],
                    }
                }
            }
        }
        return [
            GeneratedFile(
                PurePosixPath(".config/zed/settings.json"),
                dump_json(doc),
                FileFormat.JSON,
                merge=MergeMode.JSON,
                description="Zed openai_compatible provider (key via $LOCAL_AI_API_KEY)",
            )
        ]


class JetBrainsAI(ClientAdapter):
    name = "jetbrains-ai"
    display_name = "JetBrains AI Assistant"
    homepage = "https://www.jetbrains.com/help/ai-assistant/use-custom-models.html"
    category = "ide-extension"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {Api.OPENAI_CHAT: N}
    needs_tools = False
    license = "Proprietary (JetBrains)"
    install = ("Install the 'JetBrains AI Assistant' plugin in a JetBrains IDE (2026.3 docs)",)
    limitations = (
        "OpenAI-compatible models appear only in AI Chat until assigned to features under "
        "Models Assignment; agents and MCP tool calls are not supported with local models.",
        "'Some features may be unavailable with models from third-party AI providers.'",
        "Junie CLI supports custom profiles ($JUNIE_HOME/models/*.json, apiType "
        "OpenAICompletion, full baseUrl incl. /chat/completions, apiKey '${ENV_VAR}'); the "
        "Junie IDE plugin does not support custom models.",
    )
    unverified = (
        "Use without a JetBrains AI subscription (BYOK/local said to work: medium confidence).",
        "Where the API key is stored (IDE password safe).",
    )
    manual_steps = (
        "Settings | Tools | AI Assistant | Providers & API keys > Third-party AI providers > "
        "'OpenAI-compatible': URL = the OpenAI base URL, API Key = the content of your token "
        "file, enable Tool calling if the model supports it > Test Connection > Apply.",
        "Assign the model to features under Models Assignment.",
    )
    sources = (
        "https://www.jetbrains.com/help/ai-assistant/use-custom-models.html",
        "https://junie.jetbrains.com/docs/custom-llm-models.html",
    )


class Cursor(ClientAdapter):
    name = "cursor"
    display_name = "Cursor"
    homepage = "https://docs.grok.com/build/agents-window/help/models-and-usage/api-keys"
    category = "desktop-app"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: NS,
        Api.ANTHROPIC_MESSAGES: NS,
    }
    license = "Proprietary"
    limitations = (
        "Documentation moved: cursor.com/docs redirects to docs.grok.com/build (pages titled "
        "'Grok Build'); the cursor.com home page is still branded Cursor (checked 2026-12-15).",
        "'All requests are routed through Grok Build's servers for final prompt building': a "
        "localhost/LAN endpoint is unreachable from them.",
        "'Custom API keys only work with chat models'; Tab completion keeps built-in models.",
        "The separate Grok Build CLI has ~/.grok/config.toml model entries (base_url, "
        "env_key, api_backend) - medium confidence, not covered here.",
    )
    unverified = (
        "Use with a PUBLICLY reachable endpoint (would be experimental at best).",
        "The historical 'Override OpenAI Base URL' toggle (forum reports only).",
    )
    sources = ("https://docs.grok.com/build/agents-window/help/models-and-usage/api-keys",)

    def explain(self) -> str:
        return (
            "Cursor is NOT SUPPORTED with a private local server: requests are "
            "routed through the vendor's servers, which cannot reach localhost or your LAN; "
            "custom keys cover chat models only."
        )


class Windsurf(ClientAdapter):
    name = "windsurf"
    display_name = "Windsurf (now 'Devin Desktop')"
    homepage = "https://docs.devin.ai/desktop/models"
    category = "desktop-app"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: NS,
        Api.ANTHROPIC_MESSAGES: NS,
    }
    license = "Proprietary (Cognition)"
    limitations = (
        "Windsurf became Devin Desktop on 2026-06-02 (official FAQ); docs.windsurf.com "
        "redirects to docs.devin.ai.",
        "No BYOK, custom endpoint, base URL or local model option in the official docs.",
    )
    unverified = ("Using a VS Code-compatible extension (e.g. Cline) inside it as a workaround.",)
    sources = (
        "https://docs.devin.ai/desktop/devin-desktop-faq",
        "https://docs.devin.ai/desktop/models",
    )

    def explain(self) -> str:
        return (
            "Windsurf / Devin Desktop is NOT SUPPORTED: its official documentation offers no "
            "custom endpoint, base URL or local model option."
        )


class LMStudioClient(ClientAdapter):
    name = "lm-studio"
    display_name = "LM Studio (as a chat client)"
    homepage = "https://lmstudio.ai/docs/app"
    category = "desktop-app"
    required_api = Api.OPENAI_CHAT
    support: ClassVar[dict[Api, SupportLevel]] = {
        Api.OPENAI_CHAT: X,
        Api.ANTHROPIC_MESSAGES: X,
    }
    needs_tools = False
    version_checked = "0.4.26"
    license = "Proprietary (free)"
    install = ("Download from https://lmstudio.ai",)
    limitations = (
        "LM Studio is documented as a SERVER; LM Link (preview) only connects your own LM "
        "Studio instances over Tailscale, not an arbitrary OpenAI-compatible server.",
        "Client use relies on the 'lmstudio/openai-compat-endpoint' plugin (overrideBaseUrl "
        "+ API key in the plugin UI), whose model list is hard-coded: local model IDs are not "
        "selectable without forking it (last updated 2025-09).",
    )
    unverified = ("Whether the plugin is an officially supported LM Studio component.",)
    manual_steps = (
        "Install the plugin (lmstudio://plugin?owner=lmstudio&name=openai-compat-endpoint), "
        "set 'Override Base URL' to the OpenAI base URL and the API key to your token.",
    )
    sources = (
        "https://lmstudio.ai/docs/lmlink",
        "https://lmstudio.ai/lmstudio/openai-compat-endpoint",
    )


ALL_ADAPTERS: tuple[type[ClientAdapter], ...] = (
    ClaudeCode,
    OpenCode,
    Aider,
    Codex,
    QwenCode,
    Goose,
    Crush,
    Cline,
    Continue,
    Kilo,
    OpenWebUI,
    LibreChat,
    GeminiCli,
    VSCodeCopilot,
    Zed,
    JetBrainsAI,
    LMStudioClient,
    Cursor,
    Windsurf,
    ChatGPT,
    GeminiApp,
)
