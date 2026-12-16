"""llama.cpp ``llama-server`` in router mode (decision D-01, reference runtime).

Install method ``release-binary``: the official GitHub release tarball for the detected
backend, pinned (version, build, SHA-256) in ``config/runtime-versions.toml``.

Layout::

    /opt/local-ai/llama.cpp/<version>-<backend>/   extracted release (+ .local-ai-release.json)
    /opt/local-ai/llama.cpp/current -> <version>-<backend>   (atomic switch; rollback = previous)
    /etc/local-ai/llama.cpp/models.ini              router presets (one section per model)
    /etc/systemd/system/local-ai-llama.service      hardened unit, 127.0.0.1:9931, --metrics

The API key is passed with ``--api-key-file`` (flag verified in the v1.1.1 build) through
systemd ``LoadCredential=``: the token file stays ``0600 root`` and only the service sees a
private copy under ``$CREDENTIALS_DIRECTORY`` (``%d``).
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import tarfile
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

import httpx

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConfigError,
    ConflictError,
    IntegrityError,
    NetworkError,
    UnsupportedError,
)
from local_ai_infra.core.transaction import Transaction, sha256_file
from local_ai_infra.models.adapters import AdapterMount, lora_ini_lines
from local_ai_infra.models.adapters import mounts as adapter_mounts
from local_ai_infra.runtimes import base as rt_base
from local_ai_infra.runtimes import devices, systemd
from local_ai_infra.runtimes.base import (
    Endpoint,
    PlannedStep,
    Runtime,
    RuntimeStatus,
    ServedModel,
    is_loopback,
)
from local_ai_infra.runtimes.versions import AssetFile, LlamaCppAsset
from local_ai_infra.settings import Settings
from local_ai_infra.settings.runtimes import LlamaCppSettings

UNIT = "local-ai-llama.service"
MARKER = ".local-ai-release.json"

# Options an operator may add through runtimes.llama_cpp.extra_args. Anything touching the
# network binding, authentication, RPC offload or the web UI is refused (D-02, ai-security §7.4).
# Verified against common/arg.cpp of the pinned build b12977 on 2026-12-15: --mlock/--no-mmap
# no longer exist (replaced by --load-mode mmap|mlock|mmap+mlock|none); --numa exists.
ALLOWED_EXTRA_FLAGS = frozenset(
    {
        "--ctx-size", "-c", "--n-gpu-layers", "-ngl", "--threads", "-t", "--threads-batch",
        "--parallel", "-np", "--batch-size", "-b", "--ubatch-size", "-ub", "--flash-attn", "-fa",
        "--cache-type-k", "-ctk", "--cache-type-v", "-ctv", "--models-memory-margin",
        "--no-models-autoload", "--jinja", "--load-mode", "-lm", "--numa", "--cache-ram",
        "--split-mode", "-sm", "--tensor-split", "-ts", "--main-gpu", "-mg", "--timeout",
        "--threads-http", "--no-slots", "--kv-unified", "--cont-batching", "--no-cont-batching",
        # Console parameter editor (runtimes/params.py), verified against tools/server/README.md
        # and common/arg.cpp of b12977 on 2026-12-15 (--draft-max/--draft-min were removed
        # upstream: --spec-draft-n-max/--spec-draft-n-min).
        "--cache-reuse", "--chat-template", "--context-shift", "--no-context-shift",
        "--draft-p-min", "--embedding", "--embeddings", "--fit", "-fit", "--fit-target", "-fitt",
        "--gpu-layers", "--gpu-layers-draft", "--n-gpu-layers-draft", "-ngld", "--model-draft",
        "-md", "--spec-draft-model", "--spec-draft-n-max", "--spec-draft-n-min",
        "--spec-draft-ngl", "--spec-draft-p-min", "--spec-type", "--n-predict", "--predict", "-n",
        "--no-jinja", "--no-kv-unified", "-kvu", "--pooling", "--reasoning", "-rea",
        "--reasoning-budget", "--reasoning-effort", "--reasoning-format", "--rerank",
        "--reranking", "--rope-freq-base", "--rope-freq-scale", "--rope-scale", "--rope-scaling",
        "--yarn-orig-ctx", "--slot-prompt-similarity", "-sps", "--swa-full", "-cb", "-tb", "-to",
        # Model configuration parameters, verified against tools/server/README.md of b12977
        # on 2026-12-16 (MoE/FFN offload to CPU, tensor buffer overrides, --keep, warmup).
        "--cpu-moe", "-cmoe", "--n-cpu-moe", "-ncmoe", "--n-cpu-ffn", "-ncffn",
        "--override-tensor", "-ot", "--keep", "--warmup", "--no-warmup",
    }
)  # fmt: skip


class LlamaCpp(Runtime):
    name: ClassVar[str] = "llama.cpp"
    settings_key: ClassVar[str] = "llama_cpp"
    description: ClassVar[str] = "llama.cpp llama-server (router mode, GGUF, every GPU vendor)"

    def __init__(self, versions: Any = None) -> None:
        super().__init__(versions)
        self.allow_unverified_download = False
        self.backend_override: str | None = None
        self._binary_changed = False

    # -- facts ---------------------------------------------------------------------------
    @property
    def min_version(self) -> str:
        return self.versions.llama_cpp.min_version

    @property
    def pinned_version(self) -> str:
        return self.versions.llama_cpp.version

    def cfg(self, settings: Settings) -> LlamaCppSettings:
        return settings.runtimes.llama_cpp

    def base_dir(self, ctx: AppContext) -> Path:
        return ctx.paths.opt / "llama.cpp"

    def current_link(self, ctx: AppContext) -> Path:
        return self.base_dir(ctx) / "current"

    def preset_file(self, ctx: AppContext) -> Path:
        return ctx.paths.etc / "llama.cpp" / "models.ini"

    def cache_dir(self, ctx: AppContext) -> Path:
        return ctx.paths.state / "runtime-cache" / "llama.cpp"

    def units(self, ctx: AppContext) -> list[str]:
        return [UNIT]

    def backend(self, ctx: AppContext) -> str:
        configured = self.backend_override or self.cfg(ctx.settings).backend
        return devices.detect_backend(ctx) if configured == "auto" else configured

    def release_dir(self, ctx: AppContext, backend: str) -> Path:
        return self.base_dir(ctx) / f"{self.pinned_version}-{backend}"

    def asset(self, ctx: AppContext, backend: str) -> LlamaCppAsset:
        arch = devices.machine_arch()
        asset = self.versions.llama_cpp.asset_for(arch, backend)
        if asset is None:
            available = sorted(a.backend for a in self.versions.llama_cpp.assets if a.arch == arch)
            raise UnsupportedError(
                f"no pinned llama.cpp {self.pinned_version} release asset for {arch}/{backend}",
                hint=f"available backends for {arch}: {', '.join(available) or 'none'}; set "
                "runtimes.llama_cpp.backend, or add the asset (with its sha256) to "
                "config/runtime-versions.toml",
            )
        return asset

    def required_packages(self, ctx: AppContext) -> list[str]:
        packages = ["ca-certificates", "libgomp"]
        if self.backend(ctx) == "vulkan":
            packages.append("vulkan-runtime")
        return packages

    def endpoints(self, ctx: AppContext) -> list[Endpoint]:
        cfg = self.cfg(ctx.settings)
        token = self.token_file(ctx) if ctx.settings.security.require_token else None
        return [Endpoint(UNIT, cfg.host, cfg.port, "/health", token_file=token)]

    # -- detect / plan ---------------------------------------------------------------------
    def installed_release(self, ctx: AppContext) -> dict[str, Any] | None:
        marker = self.current_link(ctx) / MARKER
        try:
            data: dict[str, Any] = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data

    def detect(self, ctx: AppContext) -> RuntimeStatus:
        release = self.installed_release(ctx)
        cfg = self.cfg(ctx.settings)
        unit_exists = systemd.unit_path(ctx, UNIT).exists()
        running = unit_exists and self._units_running(ctx, [UNIT])
        detail = f"backend {release.get('backend')}" if release else "not installed"
        return RuntimeStatus(
            name=self.name,
            installed=release is not None,
            version=str(release["version"]) if release else None,
            running=running,
            port=cfg.port,
            listening=self._listening(ctx, cfg.port),
            units=(UNIT,) if unit_exists else (),
            detail=detail,
        )

    def plan(
        self, ctx: AppContext, settings: Settings, inventory: dict[str, Any] | None
    ) -> list[PlannedStep]:
        cfg = self.cfg(settings)
        backend = self.backend(ctx)
        asset = self.asset(ctx, backend)
        target = self.release_dir(ctx, backend)
        installed = self._release_matches(target, asset)
        verified = all(f.verified for f in asset.files)
        size = sum(f.size or 0 for f in asset.files)
        steps = [
            PlannedStep(
                "runtime",
                f"llama.cpp {self.pinned_version} ({self.versions.llama_cpp.build}, {backend})",
                "unchanged" if installed else "install",
                f"{target} ({size / 2**20:.0f} MiB, "
                f"{'sha256 pinned' if verified else 'UNVERIFIED download'})",
            ),
            PlannedStep("file", str(self.preset_file(ctx)), "write", "router presets (0640)"),
            PlannedStep("unit", UNIT, "write+start", f"hardened, DeviceAllow for {backend} nodes"),
            PlannedStep(
                "port",
                f"{cfg.host}:{cfg.port}",
                "listen",
                "OpenAI + Anthropic API, /metrics (loopback only)",
            ),
        ]
        return steps

    # -- install ----------------------------------------------------------------------------
    def _release_matches(self, target: Path, asset: LlamaCppAsset) -> bool:
        try:
            data = json.loads((target / MARKER).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return bool(data.get("files") == {f.name: f.sha256 for f in asset.files})

    def _check_integrity_policy(self, asset: LlamaCppAsset) -> None:
        unverified = [f.name for f in asset.files if not f.verified]
        if unverified and not self.allow_unverified_download:
            raise IntegrityError(
                f"no pinned sha256 for {', '.join(unverified)}: refusing an unverified download",
                hint="add the digest to config/runtime-versions.toml (GitHub releases API "
                "'assets[].digest'), or re-run with --allow-unverified-download",
            )

    def install(self, ctx: AppContext, tx: Transaction) -> None:
        cfg = self.cfg(ctx.settings)
        if cfg.install_method != "release-binary":
            raise UnsupportedError(
                f"llama.cpp install method {cfg.install_method!r} is not implemented",
                hint="use runtimes.llama_cpp.install_method: release-binary",
            )
        backend = self.backend(ctx)
        asset = self.asset(ctx, backend)
        self._check_integrity_policy(asset)
        target = self.release_dir(ctx, backend)
        pin = self.versions.llama_cpp
        if self._release_matches(target, asset):
            ctx.console.verbose(f"unchanged: llama.cpp release {target}")
        elif ctx.dry_run:
            for f in asset.files:
                ctx.console.dry(f"would download {pin.url(f)} (sha256 {f.sha256 or 'UNPINNED'})")
            ctx.console.dry(f"would extract to {target}")
        else:
            if target.exists():
                raise ConflictError(
                    f"{target} exists but does not match the pinned release",
                    hint=f"remove or rename {target}, then re-run",
                )
            self._download_and_extract(ctx, tx, asset, target)
        self._switch_current(ctx, tx, target)

    def _download(self, ctx: AppContext, asset_file: AssetFile, dest: Path) -> None:
        url = self.versions.llama_cpp.url(asset_file)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and asset_file.verified and sha256_file(dest) == asset_file.sha256:
            ctx.console.verbose(f"cached download reused: {dest}")
            return
        part = dest.with_name(dest.name + ".part")
        ctx.console.step(f"downloading {url}")
        try:
            with (
                rt_base.http_client(timeout=60.0) as client,
                client.stream("GET", url, follow_redirects=True) as response,
            ):
                response.raise_for_status()
                total = int(response.headers.get("content-length", "0")) or asset_file.size
                with part.open("wb") as handle, ctx.console.progress(transfer=True) as bar:
                    task = bar.add_task(asset_file.name, total=total)
                    for chunk in response.iter_bytes(1 << 20):
                        handle.write(chunk)
                        bar.advance(task, len(chunk))
        except httpx.HTTPError as exc:
            part.unlink(missing_ok=True)
            raise NetworkError(
                f"download failed: {url}: {exc}",
                hint="check network access to github.com / objects.githubusercontent.com",
            ) from exc
        actual = sha256_file(part)
        if asset_file.verified and actual != asset_file.sha256:
            part.unlink(missing_ok=True)
            raise IntegrityError(
                f"sha256 mismatch for {asset_file.name}: expected {asset_file.sha256}, "
                f"got {actual}",
                hint="the download was corrupted or the release asset changed upstream; "
                "do not override this check",
            )
        if not asset_file.verified:
            ctx.console.warn(f"UNVERIFIED download {asset_file.name} sha256={actual}")
        os.replace(part, dest)

    def _download_and_extract(
        self, ctx: AppContext, tx: Transaction, asset: LlamaCppAsset, target: Path
    ) -> None:
        pin = self.versions.llama_cpp
        downloads = ctx.paths.cache / "downloads"
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=target.parent))
        try:
            for asset_file in asset.files:
                archive = downloads / asset_file.name
                self._download(ctx, asset_file, archive)
                with tarfile.open(archive, "r:gz") as tar:
                    # filter="data": refuses absolute paths, '..', device files and links
                    # pointing outside the destination (PEP 706).
                    tar.extractall(staging, filter="data")
            root = staging / pin.root_dir
            source = root if root.is_dir() else staging
            # Companion archives (cudart-*) have their own top-level directory; their
            # libraries must sit next to llama-server, whose RUNPATH is $ORIGIN.
            for extra in sorted(p for p in staging.iterdir() if p.is_dir() and p != source):
                for item in extra.iterdir():
                    if not (source / item.name).exists():
                        os.replace(item, source / item.name)
            binary = source / pin.server_binary
            if not binary.is_file():
                raise IntegrityError(
                    f"{pin.server_binary} not found in the release archive",
                    hint="the archive layout changed upstream: update archive_root/server_binary "
                    "in config/runtime-versions.toml",
                )
            marker = {
                "version": pin.version,
                "build": pin.build,
                "commit": pin.commit,
                "backend": asset.backend,
                "arch": asset.arch,
                "files": {f.name: f.sha256 for f in asset.files},
            }
            (source / MARKER).write_text(json.dumps(marker, indent=2), encoding="utf-8")
            os.chmod(source, 0o755)  # noqa: S103 - binaries must be executable by the service user
            os.replace(source, target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        tx.on_rollback(f"remove {target}", lambda: shutil.rmtree(target, ignore_errors=True))
        ctx.console.ok(f"installed llama.cpp {pin.version} ({asset.backend}) in {target}")

    def _switch_current(self, ctx: AppContext, tx: Transaction, target: Path) -> None:
        link = self.current_link(ctx)
        previous = os.readlink(link) if link.is_symlink() else None
        if previous == target.name:
            return
        if link.exists() and not link.is_symlink():
            raise ConflictError(f"{link} exists and is not a symlink", hint=f"move {link} away")
        if ctx.dry_run:
            ctx.console.dry(f"would point {link} -> {target.name} (was {previous or 'unset'})")
            self._binary_changed = True
            return

        def point(name: str | None) -> None:
            if name is None:
                link.unlink(missing_ok=True)
                return
            tmp = link.with_name(".current.tmp")
            tmp.unlink(missing_ok=True)
            os.symlink(name, tmp)
            os.replace(tmp, link)

        point(target.name)
        self._binary_changed = True
        tx.on_rollback(f"point {link} back to {previous or 'nothing'}", lambda: point(previous))
        ctx.console.ok(f"{link} -> {target.name}" + (f" (was {previous})" if previous else ""))

    # -- configure ----------------------------------------------------------------------------
    def render_presets(
        self,
        models: Sequence[ServedModel],
        adapters: Mapping[str, Sequence[AdapterMount]] | None = None,
    ) -> str:
        """``models.ini``; ``adapters`` (served name -> LoRA mounts, ``models.adapters``)
        adds ``lora`` + ``lora-init-without-apply`` to the base model's section."""
        lines = [
            "; Managed by local-ai: router-mode presets for llama-server (--models-preset).",
            "; One section per model name exposed by the API; keys are llama-server long",
            "; options without the leading dashes (runtimes.md §4; re-check on upgrade).",
        ]
        for model in models:
            gguf = _main_gguf(model.paths)
            if gguf is None:
                raise ConfigError(
                    f"model {model.alias}: no GGUF file among the installed files",
                    hint="llama.cpp serves GGUF only; choose a GGUF quantization or another "
                    "runtime (vllm for safetensors)",
                )
            lines += ["", f"[{systemd.safe_token(model.alias, 'model alias')}]"]
            lines.append(f"model = {systemd.safe_token(str(gguf), 'model path')}")
            mmproj = next((p for p in model.paths if "mmproj" in p.name.lower()), None)
            if mmproj is not None:
                lines.append(f"mmproj = {systemd.safe_token(str(mmproj), 'mmproj path')}")
            if model.context_length:
                lines.append(f"ctx-size = {int(model.context_length)}")
            if adapters and adapters.get(model.alias):
                lines += lora_ini_lines(adapters[model.alias])
        return "\n".join(lines) + "\n"

    def exec_start(self, ctx: AppContext) -> list[str]:
        cfg = self.cfg(ctx.settings)
        if not is_loopback(cfg.host):
            raise ConfigError(
                f"runtimes.llama_cpp.host={cfg.host} is not a loopback address",
                hint="runtimes are never exposed directly (decision D-02); expose the API "
                "front instead (local-ai install --expose-lan)",
            )
        binary = self.current_link(ctx) / self.versions.llama_cpp.server_binary
        argv = [
            str(binary),
            "--host", cfg.host,
            "--port", str(cfg.port),
            "--metrics",
            "--no-webui",
            "--models-preset", str(self.preset_file(ctx)),
            "--models-max", str(cfg.models_max),
        ]  # fmt: skip
        if ctx.settings.security.require_token:
            argv += ["--api-key-file", "%d/api-key"]
        argv += self.profile_args
        argv += validate_extra_args(cfg.extra_args)
        return [systemd.safe_token(a, "ExecStart argument") for a in argv]

    def render_unit(self, ctx: AppContext) -> str:
        server = ctx.settings.server
        backend = self.backend(ctx)
        nodes = devices.device_nodes(ctx, backend)
        groups = devices.supplementary_groups(backend)
        credentials = ""
        if ctx.settings.security.require_token:
            token = systemd.safe_token(str(self.token_file(ctx)), "token file")
            credentials = f"LoadCredential=api-key:{token}"
        values = {
            "version": systemd.safe_token(self.pinned_version, "version"),
            "backend": backend,
            "user": server.service_user,
            "group": server.service_group,
            "supplementary_groups": f"SupplementaryGroups={' '.join(groups)}" if groups else "",
            "credentials": credentials,
            "exec_start": " ".join(self.exec_start(ctx)),
            "cache_dir": systemd.safe_token(str(self.cache_dir(ctx)), "cache dir"),
            "models_dir": systemd.safe_token(str(ctx.paths.models), "models dir"),
            "device_allow": systemd.directive_block("DeviceAllow", [f"{n} rw" for n in nodes]),
            "environment": systemd.directive_block(
                "Environment", [f"{k}={v}" for k, v in sorted(self.profile_env.items())]
            ),
        }
        return systemd.render_template(
            "local-ai-llama.service", values, block_keys=("device_allow", "environment")
        )

    def configure(
        self,
        ctx: AppContext,
        tx: Transaction,
        models: Sequence[ServedModel],
        *,
        hooks: systemd.UnitRollback | None = None,
    ) -> None:
        systemd.require_systemd(ctx, "llama.cpp service")
        tx.mkdir(self.cache_dir(ctx), mode=0o750)
        preset = self.preset_file(ctx)
        tx.mkdir(preset.parent, mode=0o750)
        lora = adapter_mounts(ctx.settings, self.name)
        presets_changed = tx.write_file(
            preset, self.render_presets(models, lora).encode(), mode=0o640
        )
        # The unit runs as the service account: the router reads models.ini at start
        # ("Permission denied" and a restart loop when both stay root:root). Rewrites (model
        # switch, adapters) keep the owner, so fixing it here is enough.
        group = ctx.settings.server.service_group
        for path in (preset.parent, preset):
            _ensure_group(ctx, tx, path, group)
        unit_changed = tx.write_file(
            systemd.unit_path(ctx, UNIT), self.render_unit(ctx).encode(), mode=0o644
        )
        if unit_changed:
            systemd.daemon_reload(tx)
        changed = presets_changed or unit_changed or self._binary_changed
        result = systemd.activate(ctx, tx, UNIT, changed=changed, hooks=hooks)
        systemd.report(ctx, UNIT, result)

    def uninstall(self, ctx: AppContext, tx: Transaction) -> None:
        systemd.require_systemd(ctx, "llama.cpp service")
        unit = systemd.unit_path(ctx, UNIT)
        if unit.exists():
            tx.run(
                ["systemctl", "disable", "--now", UNIT],
                undo=["systemctl", "enable", "--now", UNIT],
            )
        tx.remove_file(unit)
        tx.remove_file(self.preset_file(ctx))
        systemd.daemon_reload(tx)
        ctx.console.info(
            f"release binaries kept in {self.base_dir(ctx)} (remove manually when no longer needed)"
        )


def _ensure_group(ctx: AppContext, tx: Transaction, path: Path, group: str) -> None:
    """``root:<group>`` on ``path`` (journaled, undoable); only as root on the real tree."""
    if ctx.dry_run or ctx.paths.root != Path("/") or not ctx.is_root() or not path.exists():
        return
    import grp  # noqa: PLC0415 - POSIX only, like the root check above

    st = path.stat()
    try:
        current = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        current = str(st.st_gid)
    if st.st_uid == 0 and current == group:
        return
    tx.run(
        ["chown", f"root:{group}", str(path)],
        undo=["chown", f"{st.st_uid}:{st.st_gid}", str(path)],
        description=f"{path} readable by the service group",
    )


def _main_gguf(paths: Sequence[Path]) -> Path | None:
    """First shard of the main GGUF file (``-00001-of-000NN``), excluding projectors."""
    ggufs = sorted(p for p in paths if p.suffix == ".gguf" and "mmproj" not in p.name.lower())
    for candidate in ggufs:
        if "-of-" not in candidate.name or "-00001-of-" in candidate.name:
            return candidate
    return ggufs[0] if ggufs else None


def validate_extra_args(args: Sequence[str]) -> list[str]:
    """Check ``extra_args`` against :data:`ALLOWED_EXTRA_FLAGS` (values pass through)."""
    result: list[str] = []
    for arg in args:
        if arg.startswith("-") and not _is_number(arg):
            flag = arg.split("=", 1)[0]
            if flag not in ALLOWED_EXTRA_FLAGS:
                raise ConfigError(
                    f"llama.cpp extra argument {flag!r} is not allowed",
                    hint="binding, authentication, RPC and web UI flags are managed by local-ai; "
                    f"allowed: {', '.join(sorted(ALLOWED_EXTRA_FLAGS))}",
                )
        result.append(arg)
    return result


def _is_number(text: str) -> bool:
    with contextlib.suppress(ValueError):
        float(text)
        return True
    return False
