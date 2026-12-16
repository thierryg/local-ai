"""Client configuration service: plan, apply, revert and smoke-test client setups.

Runs as the invoking user (never root) and writes only under ``$HOME`` or a project
directory. Writes go through :class:`~local_ai_infra.core.transaction.Transaction` with a
**user-scoped** :class:`UserPaths` (journal, backups and managed-file registry under
``~/.local/state/local-ai``), so every change is backed up, journaled and rolled back on
failure exactly like system changes, without needing write access to ``/var``.

Conflict policy (CONTRIBUTING.md): an existing user file is never overwritten silently.
Mergeable configs (JSON, YAML, Codex TOML) are merged (unrelated keys preserved) after the
operator saw the diff and confirmed; a file local-ai owns (wrapper, snippet) is replaced only
if local-ai wrote it and nobody edited it since, otherwise ``--force`` is required. A backup
is always kept and ``local-ai clients unconfigure`` restores it.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from ipaddress import ip_address
from pathlib import Path
from typing import Any

from local_ai_infra.clients.base import (
    SMOKE_MARKER,
    ClientAdapter,
    Endpoint,
    GeneratedFile,
    MergeMode,
    Scope,
    TokenRef,
    TrustRef,
)
from local_ai_infra.clients.merge import MergeError, merge_text, unified_diff
from local_ai_infra.clients.probe import BackendCapabilities, Status, derive_compatibility
from local_ai_infra.clients.profile import (
    ClientProfile,
    ProfilePaths,
    load_profile,
    write_private,
)
from local_ai_infra.clients.registry import all_adapters
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    CommandError,
    ConfigError,
    ConflictError,
    PrecheckError,
    UnsupportedError,
    UsageError,
)
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import ManagedFiles, Transaction, sha256_bytes, sha256_file
from local_ai_infra.settings import Settings, load_settings

TOKEN_FILE_ENV = "LOCAL_AI_TOKEN_FILE"  # noqa: S105 - a variable NAME, not a secret
DEFAULT_SMOKE_TIMEOUT = 300.0


@dataclass(frozen=True)
class UserPaths(Paths):
    """Paths for per-user operations: state, journal and backups under ``$HOME``."""

    home: Path = Path("/")

    @property
    def state(self) -> Path:
        return self.home / ".local" / "state" / "local-ai"

    @property
    def backups(self) -> Path:
        return self.state / "backups"


def default_token_file(home: Path, environ: Mapping[str, str]) -> Path:
    """``$LOCAL_AI_TOKEN_FILE`` or ``~/.config/local-ai/token`` (mode 0600, one line)."""
    value = environ.get(TOKEN_FILE_ENV)
    return Path(value) if value else home / ".config" / "local-ai" / "token"


def endpoint_from_settings(settings: Settings, url: str | None = None) -> Endpoint:
    """``clients.base_url`` (or ``url``) else ``http(s)://<bind>:<api_port>``."""
    max_ctx = settings.clients.max_context_tokens
    chosen = url or settings.clients.base_url
    if not chosen:
        address = ip_address(settings.server.bind_address)
        if address.is_unspecified:
            host = "127.0.0.1" if address.version == 4 else "[::1]"
        else:
            host = str(address) if address.version == 4 else f"[{address}]"
        scheme = "https" if settings.server.tls else "http"
        chosen = f"{scheme}://{host}:{settings.server.api_port}"
    try:
        return Endpoint.from_url(chosen, max_ctx)
    except ValueError as exc:
        raise ConfigError(str(exc), hint="set clients.base_url to http(s)://host:port") from exc


@dataclass
class PlannedFile:
    generated: GeneratedFile
    path: Path
    old: str | None
    new: str
    old_mode: int | None = None
    note: str = ""

    @property
    def action(self) -> str:
        if self.old is None:
            return "create"
        return "unchanged" if self.old == self.new else "update"

    def diff(self) -> str:
        return unified_diff(self.old, self.new, str(self.path))


@dataclass
class SmokeResult:
    client: str
    status: Status
    detail: str
    argv: list[str] = field(default_factory=list)
    returncode: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "client": self.client,
            "status": self.status.value,
            "detail": self.detail,
            "argv": self.argv,
            "returncode": self.returncode,
            "note": "smoke test only, not a full client validation",
        }


class ClientService:
    def __init__(
        self,
        ctx: AppContext,
        *,
        home: Path,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.ctx = ctx
        self.home = home
        self.environ = dict(os.environ if environ is None else environ)
        self.user_paths = UserPaths(Path("/"), home)
        self.managed = ManagedFiles(self.user_paths)
        self.profile_paths = ProfilePaths(home)

    # -- workstation profile (``local-ai clients login``) -----------------------------------
    @cached_property
    def profile(self) -> ClientProfile | None:
        return load_profile(self.profile_paths)

    def save_default_model(self, model: str) -> None:
        """Remember the model chosen by ``setup`` / ``configure`` in ``client.toml``."""
        profile = self.profile
        if profile is None or profile.default_model == model or self.ctx.dry_run:
            return
        profile.default_model = model
        write_private(self.profile_paths.profile, profile.to_toml().encode())

    def trust(self, ca_file: Path | None = None) -> TrustRef | None:
        """``--ca-file`` (alone), else the CA stored by ``login``, else ``None``."""
        if ca_file is not None:
            return TrustRef(ca_file.expanduser().resolve())
        profile = self.profile
        if profile is not None and profile.ca_file:
            bundle = Path(profile.ca_bundle) if profile.ca_bundle else None
            return TrustRef(Path(profile.ca_file), bundle)
        return None

    # -- configuration inputs ------------------------------------------------------------
    @cached_property
    def settings(self) -> Settings:
        try:
            return self.ctx.settings
        except PermissionError:
            self.ctx.console.warn(
                f"cannot read {self.ctx.paths.config_file}: using defaults and environment"
            )
            return load_settings(Path("/nonexistent"), environ=self.environ)

    def endpoint(self, url: str | None = None) -> Endpoint:
        """``--url``, else the server stored by ``login``, else the settings."""
        profile = self.profile
        if url is None and profile is not None and profile.server:
            url = profile.server
        return endpoint_from_settings(self.settings, url)

    def token_ref(self, token_file: Path | None = None) -> TokenRef:
        """``--token-file``, ``$LOCAL_AI_TOKEN_FILE``, the login profile, the default file."""
        if token_file is not None:
            return TokenRef(token_file)
        profile = self.profile
        if TOKEN_FILE_ENV not in self.environ and profile is not None and profile.token_file:
            return TokenRef(Path(profile.token_file))
        return TokenRef(default_token_file(self.home, self.environ))

    def read_token(self, ref: TokenRef) -> str:
        try:
            token = ref.path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise PrecheckError(
                f"cannot read token file {ref.path}: {exc.strerror}",
                hint=f"store your API token in {ref.path} (mode 0600) or pass --token-file",
            ) from exc
        if not token:
            raise PrecheckError(f"token file {ref.path} is empty")
        return token

    def resolve_model(self, model: str | None) -> str:
        if model:
            return model
        if self.profile is not None and self.profile.default_model:
            return self.profile.default_model
        if self.settings.clients.default_model:
            return self.settings.clients.default_model
        caps = self.load_capabilities()
        if caps is not None and caps.model:
            return caps.model
        raise UsageError(
            "no model given",
            hint="pass --model (`local-ai clients login` lists the models of your account), "
            "or run `local-ai clients setup` to choose one",
        )

    # -- capability cache --------------------------------------------------------------
    @property
    def capabilities_file(self) -> Path:
        return self.user_paths.state / "clients" / "backend-capabilities.json"

    def load_capabilities(self) -> BackendCapabilities | None:
        try:
            data = json.loads(self.capabilities_file.read_text(encoding="utf-8"))
            return BackendCapabilities.from_json(data)
        except FileNotFoundError:
            return None
        except (OSError, json.JSONDecodeError, KeyError, ValueError) as exc:
            self.ctx.console.warn(f"ignoring unreadable {self.capabilities_file}: {exc}")
            return None

    def save_capabilities(self, caps: BackendCapabilities) -> Path | None:
        if self.ctx.dry_run:
            return None
        path = self.capabilities_file
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps(caps.to_json(), indent=2) + "\n", encoding="utf-8")
        return path

    # -- inventory ------------------------------------------------------------------------
    def inventory(self) -> list[dict[str, Any]]:
        caps = self.load_capabilities()
        rows = []
        for adapter in all_adapters():
            detection = adapter.detect(self.ctx.cmd)
            compat, reasons = derive_compatibility(adapter, caps)
            rows.append(
                {
                    "client": adapter.name,
                    "category": adapter.category,
                    "binary": adapter.binary,
                    "installed": detection.installed,
                    "path": detection.path,
                    "version": detection.version,
                    "protocol": adapter.required_api.value,
                    "support_level": adapter.support_level.value,
                    "support": {k.value: v.value for k, v in adapter.support.items()},
                    "backend_compatibility": compat.value,
                    "reasons": reasons,
                    "configured": self.state_file(adapter).exists(),
                }
            )
        return rows

    # -- configure ------------------------------------------------------------------------
    def state_file(self, adapter: ClientAdapter) -> Path:
        return self.user_paths.state / "clients" / f"{adapter.name}.json"

    def _require_supported(self, adapter: ClientAdapter) -> None:
        if not adapter.supported:
            raise UnsupportedError(adapter.explain())

    def render(
        self,
        adapter: ClientAdapter,
        model: str,
        *,
        scope: Scope = Scope.USER,
        endpoint: Endpoint | None = None,
        token_ref: TokenRef | None = None,
        trust: TrustRef | None = None,
    ) -> list[GeneratedFile]:
        self._require_supported(adapter)
        if scope is Scope.PROJECT and not adapter.project_scope:
            self.ctx.console.warn(
                f"{adapter.name} has no documented project-level config: using user scope"
            )
            scope = Scope.USER
        return adapter.render(
            endpoint or self.endpoint(),
            model,
            token_ref or self.token_ref(),
            scope=scope,
            trust=trust if trust is not None else self.trust(),
        )

    def plan(
        self, files: list[GeneratedFile], project_dir: Path | None = None
    ) -> list[PlannedFile]:
        planned = []
        for generated in files:
            path = generated.resolve(self.home, project_dir or Path.cwd())
            if not path.exists():
                planned.append(PlannedFile(generated, path, None, generated.content))
                continue
            old = path.read_text(encoding="utf-8")
            mode = path.stat().st_mode & 0o777
            if generated.merge is MergeMode.REPLACE:
                current = sha256_file(path)
                owned = self.managed.digest(path) == current
                if old != generated.content and not owned and not self.ctx.force:
                    raise ConflictError(
                        f"refusing to overwrite {path} (not created by local-ai, or edited since)",
                        hint="review the file; re-run with --force to replace it (a backup "
                        "is kept and `local-ai clients unconfigure` restores it)",
                    )
                planned.append(PlannedFile(generated, path, old, generated.content, mode))
                continue
            try:
                new = merge_text(generated, old)
                note = "merged (other keys preserved)"
            except MergeError as exc:
                if not self.ctx.force:
                    raise ConflictError(
                        f"cannot merge into {path}: {exc}",
                        hint="fix the file, merge the snippet from `local-ai clients configure "
                        "--print` by hand, or use --force to replace it (backup kept)",
                    ) from exc
                new, note = generated.content, "replaced (--force; backup kept)"
            planned.append(PlannedFile(generated, path, old, new, mode, note))
        return planned

    def apply(self, adapter: ClientAdapter, planned: list[PlannedFile]) -> list[PlannedFile]:
        """Write the planned files in one user-scoped transaction; record how to undo it."""
        changes = [p for p in planned if p.action != "unchanged"]
        if not changes:
            return []
        state = self._load_state(adapter)
        with Transaction(
            self.user_paths,
            self.ctx.console,
            self.ctx.cmd,
            name=f"clients-configure-{adapter.name}",
            dry_run=self.ctx.dry_run,
            overwrite=True,  # conflicts were decided by plan() and confirmed by the operator
            rollback_on_error=self.ctx.rollback,
        ) as tx:
            for item in changes:
                tx.write_file(item.path, item.new.encode("utf-8"), mode=item.generated.mode)
        if self.ctx.dry_run:
            return changes
        backups = {
            a.details["path"]: a.details.get("backup") for a in tx.actions if a.kind == "write_file"
        }
        for item in changes:
            key = str(item.path)
            previous = state["files"].get(key)
            state["files"][key] = {
                # Keep the ORIGINAL pre-local-ai file across repeated configure runs.
                "existed": previous["existed"] if previous else item.old is not None,
                "backup": previous["backup"] if previous else backups.get(key),
                "mode": previous["mode"] if previous else item.old_mode,
                "digest": sha256_bytes(item.new.encode("utf-8")),
                "op_id": tx.op_id,
            }
        self._save_state(adapter, state)
        return changes

    def configured_files(self, adapter: ClientAdapter) -> list[str]:
        """Paths written by ``configure`` for ``adapter`` (sorted)."""
        return sorted(self._load_state(adapter)["files"])

    def _load_state(self, adapter: ClientAdapter) -> dict[str, Any]:
        path = self.state_file(adapter)
        if not path.exists():
            return {"client": adapter.name, "files": {}}
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        return data

    def _save_state(self, adapter: ClientAdapter, state: dict[str, Any]) -> None:
        path = self.state_file(adapter)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(path, 0o600)

    # -- unconfigure --------------------------------------------------------------------
    def unconfigure(self, adapter: ClientAdapter) -> list[str]:
        """Restore backups / remove generated files. Returns the actions performed."""
        state = self._load_state(adapter)
        files: dict[str, Any] = state["files"]
        if not files:
            self.ctx.console.info(f"{adapter.name}: nothing configured by local-ai")
            return []
        edited = [
            p
            for p, rec in files.items()
            if Path(p).exists() and sha256_file(Path(p)) != rec["digest"]
        ]
        if edited and not self.ctx.force:
            raise ConflictError(
                "edited since `clients configure`: " + ", ".join(edited),
                hint="review the changes; re-run with --force to restore anyway (a backup of "
                "the current content is kept)",
            )
        done: list[str] = []
        with Transaction(
            self.user_paths,
            self.ctx.console,
            self.ctx.cmd,
            name=f"clients-unconfigure-{adapter.name}",
            dry_run=self.ctx.dry_run,
            overwrite=True,
            rollback_on_error=self.ctx.rollback,
        ) as tx:
            for key, rec in sorted(files.items()):
                path = Path(key)
                backup = Path(rec["backup"]) if rec.get("backup") else None
                if rec["existed"] and backup is not None and backup.exists():
                    tx.write_file(path, backup.read_bytes(), mode=rec.get("mode") or 0o600)
                    done.append(f"restored {path}")
                elif rec["existed"]:
                    self.ctx.console.warn(f"backup of {path} missing: file left in place")
                    done.append(f"kept {path}")
                elif tx.remove_file(path):
                    done.append(f"removed {path}")
        if not self.ctx.dry_run:
            for key in files:
                self.managed.record(Path(key), None)
            self.state_file(adapter).unlink(missing_ok=True)
        return done

    # -- smoke test ---------------------------------------------------------------------
    def smoke_test(
        self,
        adapter: ClientAdapter,
        model: str,
        *,
        prompt: str,
        endpoint: Endpoint,
        token_ref: TokenRef,
        timeout: float = DEFAULT_SMOKE_TIMEOUT,
        expect: str = SMOKE_MARKER,
        trust: TrustRef | None = None,
    ) -> SmokeResult:
        if not adapter.supported:
            return SmokeResult(adapter.name, Status.SKIP, adapter.explain())
        argv = adapter.smoke_argv(prompt, model)
        if argv is None:
            return SmokeResult(
                adapter.name,
                Status.SKIP,
                f"{adapter.display_name} is not scriptable: use the manual checklist in "
                f"integrations/{adapter.name}/README.md",
            )
        detection = adapter.detect(self.ctx.cmd)
        if not detection.installed:
            return SmokeResult(
                adapter.name, Status.SKIP, f"not installed ({adapter.binary} not on PATH)", argv
            )
        token = self.read_token(token_ref)
        env = {"HOME": str(self.home), **adapter.env(endpoint, model), **adapter.trust_env(trust)}
        env.update({var: "" for var in adapter.unset_env})
        secret = {var: token for var in adapter.token_env}
        try:
            result = self.ctx.cmd.run(
                argv, mutating=False, check=False, timeout=timeout, env=env, secret_env=secret
            )
        except CommandError as exc:
            return SmokeResult(adapter.name, Status.FAIL, exc.message, argv, exc.returncode)
        output = f"{result.stdout}\n{result.stderr}"
        tail = output.strip()[-300:]
        if result.returncode != 0:
            return SmokeResult(
                adapter.name,
                Status.FAIL,
                f"exit {result.returncode}: {tail}",
                argv,
                result.returncode,
            )
        if expect not in output:
            return SmokeResult(
                adapter.name, Status.FAIL, f"{expect!r} not found in output: {tail}", argv, 0
            )
        return SmokeResult(adapter.name, Status.PASS, f"answer contains {expect!r}", argv, 0)
