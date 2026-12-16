"""Ollama as a hardened compatibility target (decision D-01).

local-ai does **not** install Ollama: the upstream method is ``curl ... | sh`` (an unpinned
script run as root), which this tool never executes. Instead it

* detects an existing installation (``ollama --version``, ``ollama.service``);
* refuses versions below the security floor (0.35.0, CVE-2026-103663, ai-security.md §5.1)
  unless ``security.enforce_min_versions`` is false;
* hardens it with a systemd drop-in: loopback binding, strict CORS origins, no cloud
  features, keep-alive and max-loaded models from the settings, and a modest sandbox.

Ollama has no API authentication and no ``/metrics`` endpoint (runtimes.md §3): it must only
be reached through the authenticating API front.
"""

from __future__ import annotations

import string
from collections.abc import Sequence
from pathlib import Path
from typing import Any, ClassVar

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, PrecheckError, UnsupportedError
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.runtimes import systemd
from local_ai_infra.runtimes.base import (
    Endpoint,
    PlannedStep,
    Runtime,
    RuntimeStatus,
    ServedModel,
    is_loopback,
)
from local_ai_infra.runtimes.versions import parse_version, version_at_least
from local_ai_infra.settings import Settings
from local_ai_infra.settings.runtimes import OllamaSettings

UNIT = "ollama.service"
DROPIN_NAME = "50-local-ai.conf"
# A distinct drop-in name (not override.conf) so 'systemctl edit ollama' keeps working for the
# operator and both files coexist; ours sorts after 10-*/20-* vendor drop-ins.

# Environment variables verified in envconfig/config.go and the FAQ (runtimes.md §3,
# 2026-12-15). OLLAMA_NO_CLOUD=1 disables remote inference and web search.
DROPIN_TEMPLATE = string.Template(
    """\
# Managed by local-ai: hardening of the existing Ollama service. Do not edit; put local
# changes in override.conf ('systemctl edit ollama').
[Service]
Environment="OLLAMA_HOST=$host:$port"
Environment="OLLAMA_ORIGINS=$origins"
Environment="OLLAMA_KEEP_ALIVE=$keep_alive"
Environment="OLLAMA_MAX_LOADED_MODELS=$max_loaded"
Environment="OLLAMA_NO_CLOUD=1"
NoNewPrivileges=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
"""
)

MANUAL_INSTALL_HINT = (
    "local-ai never runs 'curl | sh'. Install Ollama >= {min} yourself: from your distribution "
    "package if it provides a recent enough version, or from the release tarball on "
    "https://github.com/ollama/ollama/releases after checking its sha256 against the release "
    "page, with the ollama.service unit from the upstream Linux docs; then re-run "
    "'local-ai install --runtime ollama'. See docs/administration/runtimes.md."
)


class Ollama(Runtime):
    name: ClassVar[str] = "ollama"
    settings_key: ClassVar[str] = "ollama"
    description: ClassVar[str] = "Ollama (existing installation, detected and hardened)"

    @property
    def min_version(self) -> str:
        return self.versions.ollama.min_version

    @property
    def pinned_version(self) -> str:
        return self.versions.ollama.version

    def cfg(self, settings: Settings) -> OllamaSettings:
        return settings.runtimes.ollama

    def dropin_path(self, ctx: AppContext) -> Path:
        return ctx.paths.systemd_units / f"{UNIT}.d" / DROPIN_NAME

    def units(self, ctx: AppContext) -> list[str]:
        return [UNIT]

    def endpoints(self, ctx: AppContext) -> list[Endpoint]:
        cfg = self.cfg(ctx.settings)
        # Ollama has no authentication: no token on direct probes.
        return [Endpoint(UNIT, cfg.host, cfg.port, "/api/version")]

    def installed_version(self, ctx: AppContext) -> str | None:
        if ctx.cmd.which("ollama") is None:
            return None
        result = ctx.cmd.run(["ollama", "--version"], mutating=False, check=False, timeout=15)
        for line in (result.stdout + "\n" + result.stderr).splitlines():
            if "version" in line.lower():
                try:
                    major, minor, patch = parse_version(
                        line.split("version", 1)[1].replace("is", "")
                    )
                except ValueError:
                    continue
                return f"{major}.{minor}.{patch}"
        return None

    def detect(self, ctx: AppContext) -> RuntimeStatus:
        version = self.installed_version(ctx)
        cfg = self.cfg(ctx.settings)
        detail = "not installed"
        if version:
            ok = version_at_least(version, self.min_version)
            detail = "hardened" if self.dropin_path(ctx).exists() else "not hardened"
            if not ok:
                detail += f"; BELOW minimum {self.min_version}"
        return RuntimeStatus(
            name=self.name,
            installed=version is not None,
            version=version,
            running=version is not None and self._units_running(ctx, [UNIT]),
            port=cfg.port,
            listening=self._listening(ctx, cfg.port),
            units=(UNIT,) if version else (),
            detail=detail,
        )

    def plan(
        self, ctx: AppContext, settings: Settings, inventory: dict[str, Any] | None
    ) -> list[PlannedStep]:
        cfg = self.cfg(settings)
        version = self.installed_version(ctx)
        return [
            PlannedStep(
                "runtime",
                f"ollama {version or '(missing)'}",
                "detect" if version else "REFUSE (manual install)",
                f"minimum {self.min_version}; local-ai never runs curl | sh",
            ),
            PlannedStep("unit", f"{UNIT} drop-in {DROPIN_NAME}", "write+restart", "hardening"),
            PlannedStep("port", f"{cfg.host}:{cfg.port}", "listen", "no auth: front only"),
        ]

    def install(self, ctx: AppContext, tx: Transaction) -> None:
        cfg = self.cfg(ctx.settings)
        hint = MANUAL_INSTALL_HINT.format(min=self.min_version)
        if cfg.install_method == "container":
            raise UnsupportedError(
                "Ollama install method 'container' is not implemented", hint=hint
            )
        version = self.installed_version(ctx)
        if version is None:
            if cfg.install_method == "official-script":
                raise UnsupportedError(
                    "refusing to run the Ollama install script (curl | sh)", hint=hint
                )
            raise PrecheckError("Ollama is not installed", hint=hint)
        if not version_at_least(version, self.min_version):
            message = (
                f"Ollama {version} is below the security minimum {self.min_version} "
                "(CVE-2026-103663: /api/pull path traversal -> root RCE)"
            )
            if ctx.settings.security.enforce_min_versions:
                raise PrecheckError(
                    message, hint=f"upgrade Ollama to >= {self.min_version}; {hint}"
                )
            ctx.console.warn(message + " (security.enforce_min_versions=false)")
        expected = self.cfg(ctx.settings).version
        if expected and version != self.pinned_version:
            ctx.console.warn(
                f"Ollama {version} is installed but runtimes.ollama.version expects "
                f"{self.pinned_version}: upgrade or downgrade it yourself (never curl | sh)"
            )
        ctx.console.ok(f"Ollama {version} detected (minimum {self.min_version})")

    def render_dropin(self, ctx: AppContext) -> str:
        cfg = self.cfg(ctx.settings)
        if not is_loopback(cfg.host):
            raise ConfigError(
                f"runtimes.ollama.host={cfg.host} is not loopback",
                hint="Ollama has no authentication; it is only reachable through the front (D-02)",
            )
        keep_alive = systemd.safe_token(cfg.keep_alive, "ollama keep_alive")
        host = f"[{cfg.host}]" if ":" in cfg.host else cfg.host
        origins = f"http://127.0.0.1:{cfg.port},http://localhost:{cfg.port}"
        text = DROPIN_TEMPLATE.substitute(
            host=host,
            port=cfg.port,
            origins=origins,
            keep_alive=keep_alive,
            max_loaded=cfg.max_loaded_models,
        )
        # Tuning profile (OLLAMA_NUM_PARALLEL, OLLAMA_FLASH_ATTENTION, OLLAMA_KV_CACHE_TYPE...);
        # validated by check_profile, which forbids the binding/CORS/cloud variables.
        overridden = {"OLLAMA_KEEP_ALIVE", "OLLAMA_MAX_LOADED_MODELS"}
        # Operator variables (runtimes.ollama.env, console parameter editor) win over the
        # tuning profile.
        merged = {**self.profile_env, **cfg.env}
        extra = [f'Environment="{k}={v}"' for k, v in sorted(merged.items()) if k not in overridden]
        if extra:
            text = text.replace(
                "NoNewPrivileges=yes\n", "\n".join(extra) + "\nNoNewPrivileges=yes\n"
            )
        return text

    def configure(
        self,
        ctx: AppContext,
        tx: Transaction,
        models: Sequence[ServedModel],
        *,
        hooks: systemd.UnitRollback | None = None,
    ) -> None:
        systemd.require_systemd(ctx, "Ollama hardening")
        if (
            not ctx.dry_run
            and not ctx.cmd.run(["systemctl", "cat", UNIT], mutating=False, check=False).ok
        ):
            raise PrecheckError(
                f"{UNIT} not found: the Ollama installation has no systemd unit",
                hint=MANUAL_INSTALL_HINT.format(min=self.min_version),
            )
        path = self.dropin_path(ctx)
        tx.mkdir(path.parent, mode=0o755)
        changed = tx.write_file(path, self.render_dropin(ctx).encode(), mode=0o644)
        if changed:
            systemd.daemon_reload(tx)
        result = systemd.activate(ctx, tx, UNIT, changed=changed, hooks=hooks)
        systemd.report(ctx, UNIT, result)
        if models:
            ctx.console.info(
                "Ollama serves models from its own store (ollama pull); "
                f"{len(models)} selection(s) handled by the model installer"
            )

    def uninstall(self, ctx: AppContext, tx: Transaction) -> None:
        systemd.require_systemd(ctx, "Ollama hardening")
        if tx.remove_file(self.dropin_path(ctx)):
            systemd.daemon_reload(tx)
            tx.run(["systemctl", "try-restart", UNIT])
        ctx.console.info("Ollama itself was not installed by local-ai and is left in place")
