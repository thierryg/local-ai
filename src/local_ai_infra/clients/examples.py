"""Generate ``integrations/<client>/`` (README + example configs) from the adapters.

The example files are produced by the same code that ``local-ai clients configure`` runs,
with placeholder values, so the documentation cannot drift from the implementation
(``tests/unit/clients/test_examples.py`` fails when they differ).

Regenerate with::

    python -m local_ai_infra.clients.examples integrations
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

from local_ai_infra.clients.base import (
    SMOKE_PROMPT,
    Api,
    ClientAdapter,
    Endpoint,
    GeneratedFile,
    InstallKind,
    Scope,
    TlsRuntime,
    TokenRef,
    TrustRef,
)
from local_ai_infra.clients.install import eligibility
from local_ai_infra.clients.registry import all_adapters

PLACEHOLDER_ENDPOINT = Endpoint.from_url("https://127.0.0.1:8443", 32768)
PLACEHOLDER_MODEL = "local-model"
PLACEHOLDER_TOKEN = TokenRef(Path("/home/YOUR_USER/.config/local-ai/token"))
PLACEHOLDER_TRUST = TrustRef(
    Path("/home/YOUR_USER/.config/local-ai/ca.pem"),
    Path("/home/YOUR_USER/.config/local-ai/ca-bundle.pem"),
)


def example_files(adapter: ClientAdapter) -> dict[str, str]:
    """``examples/<HOME|PROJECT>/<relpath>`` -> content."""
    files: list[GeneratedFile] = adapter.render(
        PLACEHOLDER_ENDPOINT, PLACEHOLDER_MODEL, PLACEHOLDER_TOKEN, scope=Scope.USER
    )
    if adapter.project_scope:
        seen = {f.relpath for f in files}
        files += [
            f
            for f in adapter.render(
                PLACEHOLDER_ENDPOINT, PLACEHOLDER_MODEL, PLACEHOLDER_TOKEN, scope=Scope.PROJECT
            )
            if f.relpath not in seen
        ]
    return {f"examples/{f.base.value.upper()}/{f.relpath}": f.content for f in files}


def _bullets(items: tuple[str, ...], empty: str = "None.") -> str:
    return "\n".join(f"- {item}" for item in items) if items else empty


def _numbered(items: list[str]) -> str:
    return "\n".join(f"{i}. {item}" for i, item in enumerate(items, 1))


def install_section(adapter: ClientAdapter) -> str:
    """Official command(s) and what ``local-ai clients install NAME`` does."""
    official = "\n".join(adapter.install) or "See the vendor documentation."
    text = "## Install\n\nOfficial (vendor documentation):\n\n```bash\n" + official + "\n```\n\n"
    reason = eligibility(adapter)
    if reason is not None:
        return (
            text
            + f"`local-ai clients install` does not handle this client: {reason.rstrip('.')}.\n\n"
        )
    rows = "\n".join(
        f"| {m.kind.value} | `{_cell(m.display())}` | {m.version or 'latest (cannot pin)'} | "
        f"{', '.join(m.platforms)} | {_prereq(m.kind, m.min_node, m.interpreter)} |"
        for m in adapter.install_methods
    )
    return (
        text
        + "With local-ai (current user, never sudo; prerequisites checked first; vendor scripts "
        "are downloaded, their SHA-256 shown, and run only after confirmation):\n\n"
        f"```bash\nlocal-ai clients install {adapter.name}          # --dry-run to preview\n"
        f"local-ai clients uninstall {adapter.name}        # npm / uv / pipx / brew routes\n```\n\n"
        "Routes tried in this order (the first whose prerequisites are met is used):\n\n"
        "| Route | Equivalent command | Version | Platforms | Prerequisites |\n"
        "|---|---|---|---|---|\n" + rows + "\n\n"
    )


def _cell(text: str) -> str:
    """Escape ``|`` inside a Markdown table cell."""
    return text.replace("|", "\\|")


def _prereq(kind: InstallKind, min_node: int | None, interpreter: str) -> str:
    if kind is InstallKind.NPM:
        return f"Node.js >= {min_node} + npm" if min_node else "Node.js + npm (no minimum declared)"
    if kind is InstallKind.UV_TOOL:
        return "uv"
    if kind is InstallKind.PIPX:
        return "pipx"
    if kind is InstallKind.BREW:
        return "Homebrew"
    return f"{interpreter}, curl"


def tls_section(adapter: ClientAdapter) -> str:
    env = adapter.trust_env(PLACEHOLDER_TRUST)
    if adapter.wrapper_relpath is None and not env:
        return ""
    head = "## Private CA (server TLS mode `internal`)\n\n"
    if not env:
        return (
            head + "No CA variable is known for this client: add the server CA "
            "(`~/.config/local-ai/ca.pem`) to the system trust store. UNVERIFIED.\n\n"
        )
    lines = "\n".join(f"{k}={v}" for k, v in env.items())
    status = (
        "documented by the vendor"
        if adapter.tls_documented
        else "UNVERIFIED for this client (runtime-level behavior of "
        f"{adapter.tls_runtime.value}, not stated in the vendor documentation)"
    )
    note = (
        "\nOn macOS, Go programs ignore `SSL_CERT_FILE` and use the system keychain: add the CA "
        "to the keychain instead.\n"
        if adapter.tls_runtime is TlsRuntime.GO
        else ""
    )
    return (
        head + "After `local-ai clients login --fetch-ca` (or `--ca-file`), the wrapper and "
        "`clients env`/`clients test` also export (runtime "
        f"`{adapter.tls_runtime.value}`, {status}):\n\n```bash\n{lines}\n```\n"
        + note
        + (
            "\n`ca-bundle.pem` is the system roots plus the server CA: this variable REPLACES "
            "the default roots, so other HTTPS destinations keep working only thanks to it.\n\n"
            if "SSL_CERT_FILE" in env
            else "\nThis variable ADDS the server CA to the bundled roots.\n\n"
        )
    )


def run_section(adapter: ClientAdapter) -> str:
    wrapper = adapter.wrapper_relpath
    if wrapper is None:
        return ""
    return (
        "## Run\n\n```bash\n"
        f"~/{wrapper}           # interactive session\n"
        f"~/{wrapper} --help    # the client's own options pass through\n```\n\n"
        f"With `~/.local/bin` on `PATH`, `{wrapper.name}` alone works. "
        f"The wrapper reads the token file, exports the variables above and runs "
        f"`{adapter.binary}`. Running `{adapter.binary}` directly does NOT use the local server "
        'unless you `eval "$(local-ai clients env ' + adapter.name + ')"` first.\n\n'
    )


def readme(adapter: ClientAdapter) -> str:
    support_rows = "\n".join(
        f"| {api.value} | {adapter.support.get(api, '-')}"
        f"{' (used by local-ai)' if api is adapter.required_api and adapter.supported else ''} |"
        for api in Api
    )
    files = adapter.render(PLACEHOLDER_ENDPOINT, PLACEHOLDER_MODEL, PLACEHOLDER_TOKEN)
    if adapter.project_scope:
        files += [
            f
            for f in adapter.render(
                PLACEHOLDER_ENDPOINT, PLACEHOLDER_MODEL, PLACEHOLDER_TOKEN, scope=Scope.PROJECT
            )
            if f.base.value == "project"
        ]
    file_rows = "\n".join(
        f"| `{'~' if f.base.value == 'home' else '<project>'}/{f.relpath}` | "
        f"{f.mode:o} | {f.merge.value} | {f.description} |"
        for f in files
    )
    env = adapter.env_lines(PLACEHOLDER_ENDPOINT, PLACEHOLDER_MODEL, PLACEHOLDER_TOKEN)
    smoke = adapter.smoke_argv(SMOKE_PROMPT, PLACEHOLDER_MODEL)
    title = f"# {adapter.display_name} with the local AI server\n\n"
    header = (
        f"> Generated by `python -m local_ai_infra.clients.examples integrations` from\n"
        f"> `src/local_ai_infra/clients/adapters.py`. Facts verified 2026-12-15 against\n"
        f"> official sources (`docs/research/clients.md` and the Sources below).\n"
        f"> Do not edit by hand.\n\n"
        f"- **Support level (model API):** **{adapter.support_level.value.upper()}**"
        + (f" (protocol `{adapter.required_api.value}`)" if adapter.supported else "")
        + "\n"
        f"- **MCP tools (client side):** "
        f"{adapter.mcp_support.value if adapter.mcp_support else 'not researched'}\n"
        f"- **Homepage:** {adapter.homepage}\n"
        f"- **Category:** {adapter.category}"
        f"{f' (binary `{adapter.binary}`)' if adapter.binary else ''}\n"
        f"- **Version recorded on 2026-12-15:** {adapter.version_checked or 'n/a'}"
        " (not a compatibility promise)\n"
        f"- **License:** {adapter.license or 'n/a'}\n\n"
        "| Protocol | Client support |\n|---|---|\n"
        f"{support_rows}\n\n"
    )
    if not adapter.supported:
        return (
            title
            + header
            + "## Not supported\n\n"
            + adapter.explain()
            + "\n\n`local-ai clients configure "
            + adapter.name
            + "` refuses to generate anything (exit code 3).\n\n"
            + install_section(adapter)
            + "## Setup steps\n\n"
            + _numbered(adapter.setup_steps(PLACEHOLDER_ENDPOINT, PLACEHOLDER_MODEL))
            + "\n\n"
            + "## Limitations\n\n"
            + _bullets(adapter.limitations)
            + "\n\n## Unverified\n\n"
            + _bullets(adapter.unverified)
            + "\n\n## Sources\n\n"
            + _bullets(adapter.sources)
            + "\n"
        )
    verification = (
        f"```bash\nlocal-ai clients test {adapter.name} --model <served-model>\n"
        f"# runs: {shlex.join(smoke)}\n```\n\n"
        "The test passes when the answer contains `LOCAL-AI-OK`. A PASS is a **smoke test**, "
        "not a full client validation (docs/research/clients.md §6)."
        if smoke
        else "Not scriptable: `local-ai clients check-backend` covers the protocol it uses "
        "(API conformance only), then follow the manual steps below. Report the result as "
        "**not client-validated**."
    )
    env_block = "\n".join(env) if env else "# (no environment variable needed)"
    return (
        title + header + install_section(adapter) + "## Adaptation steps\n\n"
        "1. `local-ai clients login --server https://<host>:8443` stores your personal token "
        "in `~/.config/local-ai/token` (mode 0600; or pass `--token-file`).\n"
        "2. `local-ai clients check-backend` must show the "
        f"`{adapter.required_api.value}` protocol as served.\n"
        f"3. `local-ai clients configure {adapter.name} --model <served-model> --print` to "
        "review, then without `--print` to write (diff shown, confirmation asked, backup "
        "kept).\n"
        + (
            f"4. Run the client through `~/{adapter.wrapper_relpath}`: it reads the token file "
            "and execs the client, so the token is never stored in a dotfile.\n"
            if adapter.wrapper_relpath
            else "4. No wrapper script: see the manual steps.\n"
        )
        + (
            f"5. `local-ai clients test {adapter.name}`; revert with "
            if smoke
            else "5. Verify by hand (see Verification); revert with "
        )
        + f"`local-ai clients unconfigure {adapter.name}`.\n\n"
        "### Manual steps\n\n"
        + _bullets(adapter.manual_steps)
        + "\n\n### Setup steps as shown by the web console\n\n"
        + _numbered(adapter.setup_steps(PLACEHOLDER_ENDPOINT, PLACEHOLDER_MODEL))
        + "\n\n## Generated files\n\n"
        + (
            "| Path | Mode | Existing file | Purpose |\n|---|---|---|---|\n" + file_rows
            if files
            else f"None. No settings file possible: {adapter.no_settings_reason()}."
        )
        + "\n\nExamples with placeholder values (`https://127.0.0.1:8443`, model "
        "`local-model`, token file `/home/YOUR_USER/.config/local-ai/token`) are in "
        "[`examples/`](examples/).\n\n"
        "## Environment (`local-ai clients env "
        + adapter.name
        + "`)\n\n```bash\n"
        + env_block
        + "\n```\n\n"
        + run_section(adapter)
        + tls_section(adapter)
        + "## Verification\n\n"
        + verification
        + "\n\n## Limitations\n\n"
        + _bullets(adapter.limitations)
        + "\n\n## Unverified (check before relying on it)\n\n"
        + _bullets(adapter.unverified)
        + "\n\n## Sources (accessed 2026-12-15)\n\n"
        + _bullets(adapter.sources)
        + "\n"
    )


def index() -> str:
    rows = "\n".join(
        f"| [{a.name}]({a.name}/README.md) | {a.category} | "
        f"{a.required_api.value if a.supported else '-'} | "
        f"**{a.support_level.value}** | {'yes' if a.smoke_argv(SMOKE_PROMPT, 'm') else 'no'} |"
        for a in all_adapters()
    )
    return (
        "# Client integrations\n\n"
        "> Generated by `python -m local_ai_infra.clients.examples integrations`; facts verified\n"
        "> 2026-12-15 in `docs/research/clients.md`. Procedure: `docs/clients/README.md`.\n\n"
        "| Client | Category | Protocol used | Support level (model API) | Smoke test |\n"
        "|---|---|---|---|---|\n"
        f"{rows}\n\n"
        "`local-ai clients install --all` installs every terminal CLI client whose support level "
        "is native or experimental with its official method; the others are listed as skipped "
        "with the reason. End-user workflow: `docs/users/cli-quickstart.md`.\n\n"
        "Roo Code is not listed: the project was archived and shut down on 2026-05-15.\n"
    )


def expected_tree() -> dict[str, str]:
    """Every file under ``integrations/`` keyed by relative path."""
    tree: dict[str, str] = {"README.md": index()}
    for adapter in all_adapters():
        tree[f"{adapter.name}/README.md"] = readme(adapter)
        for rel, content in example_files(adapter).items():
            tree[f"{adapter.name}/{rel}"] = content
    return tree


def write_tree(dest: Path) -> list[Path]:
    written = []
    for rel, content in expected_tree().items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":  # pragma: no cover
    for written_path in write_tree(Path(sys.argv[1] if len(sys.argv) > 1 else "integrations")):
        sys.stdout.write(f"{written_path}\n")
