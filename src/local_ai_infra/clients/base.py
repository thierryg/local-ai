"""Building blocks of client adapters (Strategy pattern).

One :class:`ClientAdapter` subclass per client (Claude Code, OpenCode, Codex CLI, ...) knows:

* which wire protocol it uses against the local server (:class:`Api`) and how well the
  client supports it (:class:`SupportLevel`, per protocol, from ``docs/research/clients.md``);
* how to detect the installed binary and its version;
* which configuration files to generate (:class:`GeneratedFile`), which environment
  variables to export, and how to run it non-interactively for a smoke test.

Secret handling rule: adapters never receive the token **value**, only a :class:`TokenRef`
(the path of the token file). Generated files reference the token through an environment
variable name; the per-client wrapper script ``~/.local/bin/<binary>-local`` reads the token
file at run time and execs the client, so the token is never written into a dotfile.

Facts verified 2026-12-15 against docs/research/clients.md.
"""

from __future__ import annotations

import shlex
from abc import ABC
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import ClassVar
from urllib.parse import urlsplit

from local_ai_infra.core.runner import CommandRunner

#: Environment variable name used by generated configs to carry the API token.
TOKEN_ENV = "LOCAL_AI_API_KEY"  # noqa: S105 - a variable NAME, not a secret

#: Deterministic answer expected from every smoke test.
SMOKE_MARKER = "LOCAL-AI-OK"
SMOKE_PROMPT = f"Reply with exactly: {SMOKE_MARKER}"


class Api(StrEnum):
    """Wire protocols a client may use against the local server."""

    OPENAI_CHAT = "openai-chat"
    """``POST /v1/chat/completions``"""
    OPENAI_RESPONSES = "openai-responses"
    """``POST /v1/responses``"""
    ANTHROPIC_MESSAGES = "anthropic-messages"
    """``POST /v1/messages``"""


class SupportLevel(StrEnum):
    """How a client supports a protocol (legend of clients.md §1)."""

    NATIVE = "native"
    VIA_ADAPTER = "via-adapter"
    EXPERIMENTAL = "experimental"
    UNVERIFIED = "unverified"
    NOT_SUPPORTED = "not-supported"


class Scope(StrEnum):
    USER = "user"
    PROJECT = "project"


class Base(StrEnum):
    """Directory a :class:`GeneratedFile` path is relative to."""

    HOME = "home"
    PROJECT = "project"


class FileFormat(StrEnum):
    JSON = "json"
    YAML = "yaml"
    TOML = "toml"
    SHELL = "shell"
    ENV = "env"


class MergeMode(StrEnum):
    """What to do when the target file already exists."""

    REPLACE = "replace"
    """The file is owned by local-ai; an unmanaged existing file is a conflict."""
    JSON = "json"
    """Deep-merge our keys into the existing JSON document (other keys preserved)."""
    YAML = "yaml"
    """Deep-merge our keys into the existing YAML document (comments are lost)."""
    CODEX_TOML = "codex-toml"
    """Replace our provider table and top-level keys in a Codex ``config.toml``."""


@dataclass(frozen=True)
class Endpoint:
    """Public URL of the local AI server, with per-protocol base URLs.

    ``base_url`` is the server root without ``/v1``: Anthropic clients append
    ``/v1/messages`` themselves while OpenAI clients expect a base ending in ``/v1``.
    """

    base_url: str
    max_context_tokens: int = 32768

    @classmethod
    def from_url(cls, url: str, max_context_tokens: int = 32768) -> Endpoint:
        cleaned = url.strip().rstrip("/")
        if cleaned.endswith("/v1"):
            cleaned = cleaned[: -len("/v1")]
        parts = urlsplit(cleaned)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"not an http(s) URL: {url!r}")
        return cls(cleaned, max_context_tokens)

    @property
    def openai_base(self) -> str:
        return f"{self.base_url}/v1"

    @property
    def anthropic_base(self) -> str:
        return self.base_url

    @property
    def is_https(self) -> bool:
        return self.base_url.startswith("https://")


@dataclass(frozen=True)
class TokenRef:
    """Reference to the API token: a file path, never the value."""

    path: Path

    def shell_expr(self) -> str:
        """Shell expression that expands to the token at run time."""
        return f'"$(cat {shlex.quote(str(self.path))})"'


@dataclass(frozen=True)
class TrustRef:
    """Private CA trusted for the local server (``local-ai clients login --ca-file/--fetch-ca``).

    ``ca_file`` holds only the server's CA certificate(s); ``bundle`` is the system roots
    plus that CA (built by ``login``), for runtimes whose variable REPLACES the default trust
    store (``SSL_CERT_FILE``). Like :class:`TokenRef`, only paths are carried around.
    """

    ca_file: Path
    bundle: Path | None = None


class TlsRuntime(StrEnum):
    """TLS stack of a client, which decides how a private CA is made trusted."""

    NODE = "node"
    """Node.js / Bun: ``NODE_EXTRA_CA_CERTS`` is ADDED to the bundled roots."""
    PYTHON = "python"
    """Python: ``SSL_CERT_FILE`` (OpenSSL, httpx) and ``REQUESTS_CA_BUNDLE`` (requests)
    REPLACE the default roots, so they point at the combined bundle."""
    GO = "go"
    """Go: ``SSL_CERT_FILE`` replaces the system roots on Linux/BSD (ignored on macOS)."""
    RUST = "rust"
    """Rust (rustls-native-certs / native-tls): ``SSL_CERT_FILE``, combined bundle."""
    UNKNOWN = "unknown"


class InstallKind(StrEnum):
    """Official installation routes ``local-ai clients install`` can drive (never sudo)."""

    NPM = "npm"
    """``npm install -g`` into a user-writable prefix (``~/.local`` when the global prefix is
    not writable)."""
    UV_TOOL = "uv-tool"
    PIPX = "pipx"
    SCRIPT = "script"
    """Vendor install script: downloaded, SHA-256 shown, executed only after confirmation."""
    BREW = "brew"


@dataclass(frozen=True)
class InstallMethod:
    """One official way to install a client, as documented by its vendor.

    ``{version}`` in ``script_args`` / ``script_env`` is replaced by :attr:`version`. A
    method without ``version`` installs the latest release (reported as such).
    """

    kind: InstallKind
    package: str = ""
    """npm package, PyPI distribution or Homebrew formula/cask (``--cask NAME``)."""
    version: str | None = None
    script_url: str = ""
    script_args: tuple[str, ...] = ()
    script_env: tuple[tuple[str, str], ...] = ()
    interpreter: str = "bash"
    platforms: tuple[str, ...] = ("linux", "darwin")
    """``platform.system().lower()`` values the vendor documents the method for."""
    bin_dirs: tuple[str, ...] = ()
    """Directories (relative to ``$HOME``) where the binary lands besides ``PATH``."""
    python: str | None = None
    """Python version for ``uv tool install --python`` (vendor recommendation)."""
    min_node: int | None = None
    """Lowest Node.js major version (npm ``engines.node`` of the pinned version)."""
    docs: str = ""
    uninstall_steps: tuple[str, ...] = ()
    """Manual removal steps when the route has no uninstall command (scripts)."""

    def display(self) -> str:
        """Equivalent shell command, for plans and documentation (not executed as text)."""
        pinned = self.version or "latest"
        if self.kind is InstallKind.NPM:
            return f"npm install -g {self.package}@{pinned}"
        if self.kind is InstallKind.UV_TOOL:
            py = f" --python python{self.python}" if self.python else ""
            spec = f"{self.package}=={self.version}" if self.version else self.package
            return f"uv tool install{py} {spec}"
        if self.kind is InstallKind.PIPX:
            spec = f"{self.package}=={self.version}" if self.version else self.package
            return f"pipx install {spec}"
        if self.kind is InstallKind.BREW:
            return f"brew install {self.package}"
        env = " ".join(f"{k}={self.expand(v)}" for k, v in self.script_env)
        args = " ".join(self.expand(a) for a in self.script_args)
        runner = f"{env + ' ' if env else ''}{self.interpreter}"
        if args:
            return f"curl -fsSL {self.script_url} | {runner} -s -- {args}"
        return f"curl -fsSL {self.script_url} | {runner}"

    def expand(self, value: str) -> str:
        return value.replace("{version}", self.version or "")


@dataclass(frozen=True)
class GeneratedFile:
    """A file an adapter wants written, relative to ``$HOME`` or the project directory."""

    relpath: PurePosixPath
    content: str
    fmt: FileFormat
    mode: int = 0o600
    base: Base = Base.HOME
    merge: MergeMode = MergeMode.REPLACE
    preserve_keys: tuple[str, ...] = ()
    """Top-level keys whose existing value wins over ours during a merge."""
    description: str = ""

    def resolve(self, home: Path, project_dir: Path | None) -> Path:
        if self.base is Base.PROJECT:
            if project_dir is None:
                raise ValueError(f"{self.relpath}: project directory required")
            return project_dir / self.relpath
        return home / self.relpath


@dataclass(frozen=True)
class Detection:
    installed: bool
    path: str | None = None
    version: str | None = None


#: Product categories exposed to the web console.
CATEGORIES = ("cli-agent", "ide-extension", "desktop-app", "web-ui", "hosted-assistant")


def _sq(value: str) -> str:
    return shlex.quote(value)


class ClientAdapter(ABC):
    """Strategy describing one client. Subclasses only set class attributes and override
    :meth:`config_files`, :meth:`env`, :meth:`wrapper_args` and :meth:`smoke_argv`."""

    name: ClassVar[str]
    display_name: ClassVar[str]
    binary: ClassVar[str | None] = None
    category: ClassVar[str] = "cli-agent"
    """One of :data:`CATEGORIES`."""
    homepage: ClassVar[str] = ""
    mcp_support: ClassVar[SupportLevel | None] = None
    """Can the product consume TOOLS from an MCP server (independent of the model API)?
    ``None`` = not researched for this product."""
    required_api: ClassVar[Api]
    """Protocol the generated configuration uses."""
    support: ClassVar[Mapping[Api, SupportLevel]]
    needs_tools: ClassVar[bool] = True
    needs_streaming: ClassVar[bool] = True
    token_env: ClassVar[tuple[str, ...]] = ()
    """Environment variables filled with the token (by the wrapper or ``clients env``)."""
    unset_env: ClassVar[tuple[str, ...]] = ()
    """Variables cleared so cloud credentials never reach the local server."""
    use_wrapper: ClassVar[bool] = True
    """Generate ``~/.local/bin/<binary>-local`` (needs something to inject)."""
    project_scope: ClassVar[bool] = False
    version_checked: ClassVar[str] = ""
    """Latest version recorded in clients.md (2026-12-15); not a compatibility promise."""
    license: ClassVar[str] = ""
    install: ClassVar[tuple[str, ...]] = ()
    install_methods: ClassVar[tuple[InstallMethod, ...]] = ()
    """Official routes ``local-ai clients install`` may use, in order of preference."""
    tls_runtime: ClassVar[TlsRuntime] = TlsRuntime.UNKNOWN
    tls_documented: ClassVar[bool] = False
    """``True`` when the vendor documents the CA variable for this client (else it is a
    runtime-level behavior, reported as UNVERIFIED)."""
    limitations: ClassVar[tuple[str, ...]] = ()
    unverified: ClassVar[tuple[str, ...]] = ()
    manual_steps: ClassVar[tuple[str, ...]] = ()
    sources: ClassVar[tuple[str, ...]] = ()
    """URLs from the Sources section of docs/research/clients.md."""

    # -- classification -----------------------------------------------------------------
    @property
    def support_level(self) -> SupportLevel:
        return self.support.get(self.required_api, SupportLevel.UNVERIFIED)

    @property
    def supported(self) -> bool:
        return self.support_level is not SupportLevel.NOT_SUPPORTED

    @property
    def terminal_cli(self) -> bool:
        """A command-line client (not an IDE, desktop, web or hosted product)."""
        return self.category == "cli-agent" and self.binary is not None

    @property
    def wrapper_name(self) -> str | None:
        if self.binary is None or not self.supported:
            return None
        if not self.use_wrapper:
            return None
        return f"{self.binary}-local"

    @property
    def wrapper_relpath(self) -> PurePosixPath | None:
        name = self.wrapper_name
        return PurePosixPath(".local/bin") / name if name else None

    def explain(self) -> str:
        """One-paragraph explanation of the support level (used for NOT_SUPPORTED)."""
        return f"{self.display_name}: {self.support_level.value} via {self.required_api.value}."

    # -- detection ----------------------------------------------------------------------
    def version_argv(self) -> list[str]:
        if self.binary is None:
            raise ValueError(f"{self.name} has no binary")
        return [self.binary, "--version"]

    def detect(self, runner: CommandRunner) -> Detection:
        if self.binary is None:
            return Detection(False)
        path = runner.which(self.binary)
        if path is None:
            return Detection(False)
        result = runner.run(self.version_argv(), mutating=False, check=False, timeout=15)
        lines = (result.stdout or result.stderr).strip().splitlines()
        version = lines[0].strip() if result.ok and lines else None
        return Detection(True, path, version)

    # -- configuration ------------------------------------------------------------------
    def env(self, endpoint: Endpoint, model: str) -> dict[str, str]:
        """Non-secret variables to export (the token goes in :attr:`token_env`)."""
        return {}

    def wrapper_args(self, model: str) -> list[str]:
        """Arguments the wrapper passes before the user's own arguments."""
        return []

    def config_files(
        self, endpoint: Endpoint, model: str, token_ref: TokenRef, scope: Scope
    ) -> list[GeneratedFile]:
        return []

    def render(
        self,
        endpoint: Endpoint,
        model: str,
        token_ref: TokenRef,
        *,
        scope: Scope = Scope.USER,
        trust: TrustRef | None = None,
    ) -> list[GeneratedFile]:
        """Every file to write for this client (empty when the client is unsupported)."""
        if not self.supported:
            return []
        files = self.config_files(endpoint, model, token_ref, scope)
        wrapper = self.wrapper(endpoint, model, token_ref, trust)
        if wrapper is not None:
            files.append(wrapper)
        return files

    def trust_env(self, trust: TrustRef | None) -> dict[str, str]:
        """Variables that make the client trust a private CA (empty without one).

        Additive variables get the CA alone; variables that replace the default roots get
        the combined bundle so other HTTPS destinations keep working."""
        if trust is None:
            return {}
        bundle = str(trust.bundle or trust.ca_file)
        if self.tls_runtime is TlsRuntime.NODE:
            return {"NODE_EXTRA_CA_CERTS": str(trust.ca_file)}
        if self.tls_runtime is TlsRuntime.PYTHON:
            return {"SSL_CERT_FILE": bundle, "REQUESTS_CA_BUNDLE": bundle}
        if self.tls_runtime in (TlsRuntime.GO, TlsRuntime.RUST):
            return {"SSL_CERT_FILE": bundle}
        return {}

    def wrapper(
        self,
        endpoint: Endpoint,
        model: str,
        token_ref: TokenRef,
        trust: TrustRef | None = None,
    ) -> GeneratedFile | None:
        relpath = self.wrapper_relpath
        if relpath is None or self.binary is None:
            return None
        lines = [
            "#!/bin/sh",
            f"# {relpath.name}: run {self.display_name} against the local AI server.",
            "# Generated by local-ai-infra (local-ai clients configure "
            f"{self.name}); support level: {self.support_level.value}.",
            "# The API token is read from a file at run time and never stored here.",
            "set -eu",
            f"token_file={_sq(str(token_ref.path))}",
            'if [ ! -r "$token_file" ]; then',
            f'    echo "{relpath.name}: cannot read token file $token_file" >&2',
            "    exit 1",
            "fi",
        ]
        if self.token_env:
            lines.append('local_ai_token="$(cat "$token_file")"')
            for var in self.token_env:
                lines.append(f'{var}="$local_ai_token"; export {var}')
            lines.append("unset local_ai_token")
        for var in self.unset_env:
            lines.append(f"unset {var}")
        for key, value in {**self.env(endpoint, model), **self.trust_env(trust)}.items():
            lines.append(f"{key}={_sq(value)}; export {key}")
        args = " ".join(_sq(a) for a in self.wrapper_args(model))
        lines.append(f'exec {self.binary} {args + " " if args else ""}"$@"')
        return GeneratedFile(
            relpath,
            "\n".join(lines) + "\n",
            FileFormat.SHELL,
            mode=0o700,
            description="wrapper script (reads the token file, execs the client)",
        )

    def env_lines(
        self,
        endpoint: Endpoint,
        model: str,
        token_ref: TokenRef,
        trust: TrustRef | None = None,
    ) -> list[str]:
        """POSIX shell lines for ``eval "$(local-ai clients env NAME)"``; no secret values."""
        lines = [f"unset {var}" for var in self.unset_env]
        env = {**self.env(endpoint, model), **self.trust_env(trust)}
        lines += [f"export {k}={_sq(v)}" for k, v in env.items()]
        lines += [f"export {var}={token_ref.shell_expr()}" for var in self.token_env]
        return lines

    # -- verification -------------------------------------------------------------------
    def smoke_argv(self, prompt: str, model: str | None = None) -> list[str] | None:
        """Non-interactive invocation documented by the client, or ``None``.

        ``model`` adds the client's model flag when it has one; without it the model comes
        from the generated configuration / environment."""
        return None

    # -- documentation (pure: no I/O) -----------------------------------------------------
    def no_settings_reason(self) -> str:
        """Why no settings file can be generated (meaningful when :meth:`render` is empty)."""
        if not self.supported:
            return "the product cannot use the local server's model API"
        return "configuration is done in the application UI; no documented file format"

    def setup_steps(self, endpoint: Endpoint, model: str) -> list[str]:
        """Ordered, human-readable Markdown steps (install -> configure -> verify).

        Pure function (no I/O): safe to call from the web console."""
        if not self.supported:
            return [f"**Not supported.** {self.explain()}", *self.manual_steps]
        steps: list[str] = []
        if self.install:
            steps.append("Install (official): " + "; ".join(f"`{c}`" for c in self.install))
        if self.install_methods and self.terminal_cli:
            steps.append(
                f"Or let local-ai install it for your user (no sudo): "
                f"`local-ai clients install {self.name}`."
            )
        steps.append(
            "Sign in: `local-ai clients login --server <server URL>` stores your personal API "
            "token in `~/.config/local-ai/token` (one line, mode 0600). It is never written "
            "into the generated files."
        )
        steps.append(
            f"Check the server: `local-ai clients check-backend` must report "
            f"`{self.required_api.value}` as served (API conformance only)."
        )
        base = (
            endpoint.anthropic_base
            if self.required_api is Api.ANTHROPIC_MESSAGES
            else endpoint.openai_base
        )
        files = self.render(endpoint, model, TokenRef(Path("~/.config/local-ai/token")))
        if files:
            steps.append(
                f"Generate the configuration: `local-ai clients configure {self.name} "
                f"--model {model}` (review with `--print`; existing files are merged with a "
                "backup, never overwritten silently)."
            )
        else:
            steps.append(f"No settings file possible: {self.no_settings_reason()}.")
        steps.append(f"Endpoint to use: `{base}` - model `{model}`.")
        steps += list(self.manual_steps)
        wrapper = self.wrapper_relpath
        if wrapper is not None:
            steps.append(
                f"Run the client through `~/{wrapper}` (reads the token file, then execs "
                f"`{self.binary}`)."
            )
        if self.smoke_argv(SMOKE_PROMPT) is not None:
            steps.append(
                f"Verify: `local-ai clients test {self.name} --model {model}` must print PASS "
                f"(smoke test: the answer contains `{SMOKE_MARKER}`; not a full validation)."
            )
        else:
            steps.append(
                f"Verify by hand: ask `{SMOKE_PROMPT}` and expect `{SMOKE_MARKER}` "
                "(report as not client-validated)."
            )
        for item in self.unverified:
            steps.append(f"UNVERIFIED: {item}")
        return steps
