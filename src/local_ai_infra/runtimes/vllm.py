"""vLLM from the official container image, one systemd unit (and container) per model.

* Image pinned by digest (``config/runtime-versions.toml``); a tag-only reference is refused
  unless ``--allow-unverified-download``.
* Engine: Podman (preferred, CDI ``--device nvidia.com/gpu=all``) or Docker (``--gpus all``).
* Network: the container's port 8000 is published on ``127.0.0.1:<port>`` only (D-02). Inside
  its own network namespace vLLM listens on 0.0.0.0, which is reachable only through that
  loopback publication.
* Offline: ``HF_HUB_OFFLINE=1`` / ``TRANSFORMERS_OFFLINE=1``; the model directory is mounted
  read-only; ``--trust-remote-code`` is never passed (D-09).
* Sandbox: ``--read-only``, ``--cap-drop=ALL``, ``no-new-privileges``, tmpfs for caches
  (ai-security.md §7.5).
* API key: ``VLLM_API_KEY`` from an env file ``0600 root`` read by the engine CLI.

Only NVIDIA hosts are supported: the ROCm image is not pinned (refused, not guessed).
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConfigError,
    IntegrityError,
    PrecheckError,
    UnsupportedError,
)
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.models.adapters import mounts as adapter_mounts
from local_ai_infra.models.adapters import vllm_args
from local_ai_infra.runtimes import devices, systemd
from local_ai_infra.runtimes.base import (
    Endpoint,
    PlannedStep,
    Runtime,
    RuntimeStatus,
    ServedModel,
    is_loopback,
    read_token,
)
from local_ai_infra.settings import Settings
from local_ai_infra.settings.runtimes import VllmSettings

UNIT_PREFIX = "local-ai-vllm-"

ALLOWED_EXTRA_FLAGS = frozenset(
    {
        "--max-model-len", "--max-num-seqs", "--max-num-batched-tokens", "--tensor-parallel-size",
        "--pipeline-parallel-size", "--dtype", "--quantization", "--kv-cache-dtype",
        "--enable-prefix-caching", "--no-enable-prefix-caching", "--enable-chunked-prefill",
        "--enforce-eager", "--swap-space", "--cpu-offload-gb", "--enable-auto-tool-choice",
        "--tool-call-parser", "--reasoning-parser", "--chat-template", "--seed",
        # Console parameter editor (runtimes/params.py), verified against the v0.35.0 serve
        # docs and engine/arg_utils.py on 2026-12-15 (dotted --speculative-config.<key>).
        "--async-scheduling", "--no-async-scheduling", "--block-size", "--data-parallel-size",
        "-dp", "-tp", "-pp", "-q", "--disable-chunked-prefill", "--disable-prefix-caching",
        "--enable-expert-parallel", "-ep", "--kv-offloading-size",
        "--long-prefill-token-threshold", "--max-logprobs", "--optimization-level",
        "--speculative-config.method", "--speculative-config.num_speculative_tokens",
        # Model configuration parameters, verified against engine/arg_utils.py and
        # config/{lora,model,structured_outputs}.py of v0.35.0 on 2026-12-16 (LoRA flags
        # are added by models.adapters; these only size the LoRA slots).
        "--max-loras", "--max-lora-rank", "--max-cpu-loras", "--generation-config",
        "--structured-outputs-config.backend",
    }
)  # fmt: skip


class Vllm(Runtime):
    name: ClassVar[str] = "vllm"
    settings_key: ClassVar[str] = "vllm"
    description: ClassVar[str] = "vLLM (official container, one unit per model, NVIDIA)"

    def __init__(self, versions: Any = None) -> None:
        super().__init__(versions)
        self.allow_unverified_download = False

    @property
    def min_version(self) -> str:
        return self.versions.vllm.min_version

    @property
    def pinned_version(self) -> str:
        return self.versions.vllm.version

    def cfg(self, settings: Settings) -> VllmSettings:
        return settings.runtimes.vllm

    def state_file(self, ctx: AppContext) -> Path:
        return ctx.paths.state / "runtimes" / "vllm.json"

    def env_file(self, ctx: AppContext) -> Path:
        return ctx.paths.etc / "tokens" / "vllm.env"

    def engine(self, ctx: AppContext) -> str:
        for program in ("podman", "docker"):
            path = ctx.cmd.which(program)
            if path:
                return path
        raise PrecheckError(
            "vLLM needs a container engine (podman or docker): none found",
            hint="install podman (recommended) and the NVIDIA Container Toolkit, then re-run",
        )

    def _state(self, ctx: AppContext) -> dict[str, Any]:
        try:
            data: dict[str, Any] = json.loads(self.state_file(ctx).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"units": []}
        return data

    def units(self, ctx: AppContext) -> list[str]:
        return [str(u["unit"]) for u in self._state(ctx).get("units", [])]

    def recorded_profile(self, ctx: AppContext) -> dict[str, Any] | None:
        """Tuning profile recorded by the last :meth:`configure` (``args``/``env``)."""
        profile = self._state(ctx).get("profile")
        return profile if isinstance(profile, dict) else None

    def endpoints(self, ctx: AppContext) -> list[Endpoint]:
        token = self.token_file(ctx) if ctx.settings.security.require_token else None
        return [
            Endpoint(str(u["unit"]), "127.0.0.1", int(u["port"]), "/health", token_file=token,
                     model=str(u["model"]))
            for u in self._state(ctx).get("units", [])
        ]  # fmt: skip

    # -- detect / plan --------------------------------------------------------------------
    def detect(self, ctx: AppContext) -> RuntimeStatus:
        units = self.units(ctx)
        engine = next((p for p in ("podman", "docker") if ctx.cmd.which(p)), None)
        installed = False
        if engine:
            installed = ctx.cmd.run(
                [engine, "image", "inspect", self.versions.vllm.reference],
                mutating=False,
                check=False,
            ).ok
        ports = [int(u["port"]) for u in self._state(ctx).get("units", [])]
        return RuntimeStatus(
            name=self.name,
            installed=installed,
            version=self.pinned_version if installed else None,
            running=self._units_running(ctx, units),
            port=ports[0] if ports else self.cfg(ctx.settings).port,
            listening=any(self._listening(ctx, p) for p in ports),
            units=tuple(units),
            detail=f"engine {engine or 'none'}, {len(units)} model unit(s)",
        )

    def plan(
        self, ctx: AppContext, settings: Settings, inventory: dict[str, Any] | None
    ) -> list[PlannedStep]:
        pin = self.versions.vllm
        cfg = self.cfg(settings)
        return [
            PlannedStep(
                "runtime",
                f"vllm {pin.version} (container)",
                "pull",
                f"{pin.reference}" + ("" if pin.digest else " (UNVERIFIED: no digest)"),
            ),
            PlannedStep("unit", f"{UNIT_PREFIX}<model>.service", "write+start", "one per model"),
            PlannedStep(
                "port", f"127.0.0.1:{cfg.port}+", "listen", "OpenAI + Anthropic API, /metrics"
            ),
        ]

    # -- install ------------------------------------------------------------------------------
    def install(self, ctx: AppContext, tx: Transaction) -> None:
        cfg = self.cfg(ctx.settings)
        if cfg.install_method != "container":
            raise UnsupportedError(
                f"vLLM install method {cfg.install_method!r} is not implemented",
                hint="use runtimes.vllm.install_method: container",
            )
        backend = devices.detect_backend(ctx)
        if backend != "cuda":
            raise UnsupportedError(
                f"vLLM is managed on NVIDIA hosts only (detected backend: {backend})",
                hint="use llama.cpp on this host; the vLLM ROCm image is not pinned yet",
            )
        engine = self.engine(ctx)
        if Path(engine).name == "podman" and not devices.cdi_spec_present(ctx):
            raise PrecheckError(
                "NVIDIA CDI specification not found (/var/run/cdi/nvidia.yaml)",
                hint="install nvidia-container-toolkit >= 1.18 (nvidia-cdi-refresh) or run "
                "'nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml'",
            )
        pin = self.versions.vllm
        if not pin.digest and not self.allow_unverified_download:
            raise IntegrityError(
                "the vLLM image is not pinned by digest: refusing an unverified pull",
                hint="set vllm.digest in config/runtime-versions.toml, or re-run with "
                "--allow-unverified-download",
            )
        present = ctx.cmd.run(
            [engine, "image", "inspect", pin.reference], mutating=False, check=False
        ).ok
        if present:
            ctx.console.verbose(f"unchanged: image {pin.reference}")
            return
        # No undo: removing a shared image could break other workloads; documented.
        tx.run(
            [engine, "pull", pin.reference],
            description=f"pull {pin.reference}",
            timeout=3600,
            hint="check registry access (docker.io) and disk space in the container storage",
        )

    # -- configure ------------------------------------------------------------------------------
    def container_argv(
        self, ctx: AppContext, engine: str, model: ServedModel, port: int
    ) -> list[str]:
        cfg = self.cfg(ctx.settings)
        pin = self.versions.vllm
        model_dir = _model_dir(model)
        name = f"local-ai-vllm-{model.alias}"
        argv = [
            engine, "run", "--rm", "--name", name,
            "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=4096", "--shm-size=8g", "--ipc=private",
            "--tmpfs=/tmp:rw,nosuid,nodev,size=4g", "--tmpfs=/root/.cache:rw,nosuid,nodev,size=8g",
            f"--publish=127.0.0.1:{port}:{pin.container_port}",
            "--env=HF_HUB_OFFLINE=1", "--env=TRANSFORMERS_OFFLINE=1",
            "--env=VLLM_NO_USAGE_STATS=1", "--env=DO_NOT_TRACK=1",
            f"--volume={model_dir}:/models/{model.alias}:ro",
        ]  # fmt: skip
        if ctx.settings.security.require_token:
            argv.append(f"--env-file={self.env_file(ctx)}")
        argv += [f"--env={k}={v}" for k, v in sorted(self.profile_env.items())]
        lora = adapter_mounts(ctx.settings, self.name).get(model.alias, [])
        volumes, lora_args = vllm_args(lora, cfg.extra_args) if lora else ([], [])
        argv += volumes
        if Path(engine).name == "podman":
            argv.append("--device=nvidia.com/gpu=all")
        else:
            argv.append("--gpus=all")
        argv += [
            pin.reference,
            "--model", f"/models/{model.alias}",
            "--served-model-name", model.alias,
            "--host", "0.0.0.0",  # noqa: S104 - inside the container netns, published on 127.0.0.1
            "--port", str(pin.container_port),
            "--gpu-memory-utilization", f"{cfg.gpu_memory_utilization:.2f}",
        ]  # fmt: skip
        if model.context_length:
            argv += ["--max-model-len", str(model.context_length)]
        argv += self.profile_args
        argv += lora_args  # before extra_args: the operator tail stays last (swap_exec_args)
        argv += validate_extra_args(cfg.extra_args)
        return [systemd.safe_token(a, "vLLM argument") for a in argv]

    def render_unit(self, ctx: AppContext, engine: str, model: ServedModel, port: int) -> str:
        argv = self.container_argv(ctx, engine, model, port)
        values = {
            "version": self.pinned_version,
            "model": model.alias,
            "port": str(port),
            "engine": engine,
            "container": f"local-ai-vllm-{model.alias}",
            "exec_start": " \\\n    ".join(argv),
        }
        return systemd.render_template("local-ai-vllm.service", values, block_keys=("exec_start",))

    def configure(
        self,
        ctx: AppContext,
        tx: Transaction,
        models: Sequence[ServedModel],
        *,
        hooks: systemd.UnitRollback | None = None,
    ) -> None:
        systemd.require_systemd(ctx, "vLLM services")
        cfg = self.cfg(ctx.settings)
        if not is_loopback(cfg.host):
            raise ConfigError(
                f"runtimes.vllm.host={cfg.host} is not loopback", hint="decision D-02"
            )
        if not models:
            ctx.console.warn("vLLM: no model selected, no unit created")
            return
        engine = self.engine(ctx)
        if ctx.settings.security.require_token:
            token = read_token(self.token_file(ctx))
            if token is None and not ctx.dry_run:
                raise ConfigError(f"API token missing: {self.token_file(ctx)}")
            tx.write_file(self.env_file(ctx), f"VLLM_API_KEY={token or ''}\n".encode(), mode=0o600)
        entries: list[dict[str, Any]] = []
        written: list[tuple[str, bool]] = []
        for index, model in enumerate(models):
            port = cfg.port + index
            unit = f"{UNIT_PREFIX}{model.alias}.service"
            changed = tx.write_file(
                systemd.unit_path(ctx, unit),
                self.render_unit(ctx, engine, model, port).encode(),
                mode=0o644,
            )
            written.append((unit, changed))
            entries.append({"unit": unit, "port": port, "model": model.alias})
        tx.mkdir(self.state_file(ctx).parent, mode=0o750)
        # The tuning profile is recorded so 'local-ai models switch' re-renders identical units.
        state: dict[str, Any] = {"units": entries}
        if self.profile_args or self.profile_env:
            state["profile"] = {"args": self.profile_args, "env": self.profile_env}
        tx.write_file(
            self.state_file(ctx),
            json.dumps(state, indent=2, sort_keys=True).encode(),
            mode=0o640,
        )
        if any(changed for _, changed in written):
            systemd.daemon_reload(tx)
        for unit, changed in written:
            result = systemd.activate(ctx, tx, unit, changed=changed, hooks=hooks)
            systemd.report(ctx, unit, result)

    def uninstall(self, ctx: AppContext, tx: Transaction) -> None:
        systemd.require_systemd(ctx, "vLLM services")
        for unit in self.units(ctx):
            tx.run(
                ["systemctl", "disable", "--now", unit], undo=["systemctl", "enable", "--now", unit]
            )
            tx.remove_file(systemd.unit_path(ctx, unit))
        tx.remove_file(self.state_file(ctx))
        tx.remove_file(self.env_file(ctx))
        systemd.daemon_reload(tx)
        ctx.console.info(f"image {self.versions.vllm.reference} kept (remove it with your engine)")


def _model_dir(model: ServedModel) -> Path:
    if not model.paths:
        raise ConfigError(f"model {model.alias}: no installed files")
    return Path(os.path.commonpath([str(p.parent) for p in model.paths]))


def validate_extra_args(args: Sequence[str]) -> list[str]:
    for arg in args:
        if arg.startswith("--") and arg.split("=", 1)[0] not in ALLOWED_EXTRA_FLAGS:
            raise ConfigError(
                f"vLLM extra argument {arg.split('=', 1)[0]!r} is not allowed",
                hint="--host/--port/--api-key/--trust-remote-code are managed or forbidden; "
                f"allowed: {', '.join(sorted(ALLOWED_EXTRA_FLAGS))}",
            )
    return list(args)
