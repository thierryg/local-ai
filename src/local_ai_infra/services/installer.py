"""``local-ai install``: the installation pipeline (Template Method).

:meth:`Installer.run` fixes the order of named, timed stages; each stage is one method that
subclasses or tests can override::

    0 start      operation log + header
    1 preflight  distribution tier, root, systemd, system check (readiness), inventory
    2 questions  model selection, web console answers, tuning choices, web chat front end
                 (all asked up front)
    2 plan       full plan table + confirmation (--expose-lan is a critical confirmation)
    3 apply      ONE transaction: packages, service account, directories, config, time zone
                 and NTP (before any service starts: logs and certificates get the right
                 time), token, API front unit (+ Caddy site), host optimizations, runtime
                 install, models, runtime units, monitoring, web console, web chat (needs the
                 console's Caddy; then Caddy reload for the API site), scan timer, automatic
                 OS updates, firewall (own timed operation)
    4 verify     runtime health (retries + backoff), API smoke test, loopback-only check;
                 failure -> VerificationError (exit 8) and rollback of stage 3
                 (unless --no-rollback). API front / monitoring / web console / web chat /
                 tuning checks only warn (exit 14): the runtimes are verified and usable.
    5 summary    components, endpoints, token path, chat URL, log, op-id, next steps

Every host change of stage 3 goes through the transaction, so a failure, SIGINT or SIGTERM
undoes it (exit 6 / 130). A second run on an installed host changes nothing and reports
``unchanged``.

Modules owned by other packages (hardware, models, monitoring, webadmin, webchat, tuning) are
imported lazily inside the stages, so this module imports (and its tests run) on its own.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import ValidationError

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import (
    ConfigError,
    ConflictError,
    ExitCode,
    LocalAIError,
    PrecheckError,
    UsageError,
    VerificationError,
)
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.distributions import Distribution, detect_distribution, package_manager_for
from local_ai_infra.runtimes import Runtime, ServedModel, get_runtime, runtime_names, systemd
from local_ai_infra.runtimes.base import (
    PlannedStep,
    http_get,
    is_loopback,
    listening_addresses,
    read_token,
)
from local_ai_infra.settings import Settings, load_settings
from local_ai_infra.settings.chat import CHAT_FRONTENDS
from local_ai_infra.settings.models import ModelSelection

_T = TypeVar("_T")

BASE_PACKAGES = ("ca-certificates", "tar")
TOKEN_PREFIX = "lai_"  # noqa: S105 - prefix only (lets the console redact tokens)
TLS_MODES = ("letsencrypt", "internal", "provided")
TUNING_PROFILES = ("safe", "balanced", "max")
API_UNIT = "local-ai-api.service"
CHAT_MODULE = "local_ai_infra.webchat.deploy"
SMTP_MODULE = "local_ai_infra.notify.settings"
SCAN_TIMER_MODULE = "local_ai_infra.services.scantimer"
LOCAL_CA_MODULE = "local_ai_infra.services.localca"
COMPONENTS_TIMER_MODULE = "local_ai_infra.components.timer"
TIME_MODULE = "local_ai_infra.timesync.service"
UPDATES_MODULE = "local_ai_infra.updates.config"
GPU_DRIVER_MODULE = "local_ai_infra.services.gpu_driver"
# State files written by root (CLI, installer) that the console reads (paths under state/).
CONSOLE_READABLE = ("catalog/catalog.json", "tuning/applied.json")
UPDATE_MODES = ("security", "all", "notify", "off")
REBOOT_POLICIES = ("never", "when-required")
MFA_POLICIES = ("off", "optional", "required")
SMTP_SECURITY = ("starttls", "tls", "none")
CHAT_CHOICES: tuple[tuple[str, str], ...] = (
    ("builtin", "local-ai's own chat UI (default; nothing else to install)"),
    (
        "openwebui",
        "Open WebUI in a container (needs podman or docker; its license requires keeping "
        "the Open WebUI branding)",
    ),
    ("librechat", "LibreChat + MongoDB in containers (needs podman or docker; MIT license)"),
    ("none", "no web chat (add it later with 'local-ai chat setup')"),
)


# --------------------------------------------------------------------------------------------
# Options, state and report
# --------------------------------------------------------------------------------------------


TOOL_UNITS = (
    "local-ai-api.service",
    "local-ai-web.service",
    "local-ai-chat.service",
    "local-ai-agent.service",
)
"""Long-running services executing the local-ai package itself (restarted on a new build)."""


def tool_build() -> dict[str, str]:
    """Version and fingerprint of the installed local-ai package (RECORD digest)."""
    import hashlib  # noqa: PLC0415
    from importlib import metadata  # noqa: PLC0415

    from local_ai_infra import __version__  # noqa: PLC0415

    try:
        record = metadata.distribution("local-ai-infra").read_text("RECORD") or ""
    except metadata.PackageNotFoundError:
        record = ""
    digest = hashlib.sha256(record.encode()).hexdigest() if record else f"version:{__version__}"
    from local_ai_infra.buildinfo import build_info  # noqa: PLC0415

    result = {"version": __version__, "build": digest}
    result.update({f"git_{k}": v for k, v in build_info().items()})
    return result


LOGS_MODE = 0o1770
"""``/var/log/local-ai``: root:<service group>, group-writable so the console and the chat
write their audit trails (web-audit.log, chat-audit.log), sticky so the service account
cannot delete or replace root's files (install logs, 0640 root). The operation log creates
the directory before the transaction (root:root 0750): the directory step upgrades it."""

JOURNAL_MODE = 0o1770
"""``/var/lib/local-ai/journal``: root:<service group>, like the backups directory: the
console (service account) persists the journal of its own transactions there, the sticky
bit keeps it from removing or replacing root's records."""

ETC_MODE = 0o751
"""Mode of ``/etc/local-ai`` (see :meth:`Installer._directories`)."""


@dataclass(frozen=True)
class InstallOptions:
    runtimes: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    select_models: bool = False
    skip_check: bool = False
    check_only: bool = False
    skip_packages: bool = False
    allow_unsupported: bool = False
    allow_unverified_download: bool = False
    expose_lan: bool = False
    # model catalog: refresh the packaged seed from the model hubs after the install
    catalog_refresh: bool = True
    # monitoring stack
    no_monitoring: bool = False
    monitoring_components: tuple[str, ...] = ()
    # web console
    no_web: bool = False
    # authenticated API front (local-ai-api.service + Caddy site on server.api_port)
    no_api_front: bool = False
    # web chat (docs/architecture/web-chat.md): None = ask (interactive) or default
    chat: str | None = None
    no_chat: bool = False
    chat_port: int | None = None
    chat_mfa: str | None = None
    admin_mfa: str | None = None
    # default UI language of the console and the chat (each user can change it)
    language: str | None = None
    chat_language: str | None = None
    # outgoing mail of the console (invitation / reset links), notify.settings
    smtp_host: str | None = None
    smtp_port: int | None = None
    smtp_security: str | None = None
    smtp_user: str | None = None
    smtp_password_file: Path | None = None
    smtp_from: str | None = None
    web_port: int | None = None
    web_domain: str | None = None
    tls_mode: str | None = None
    acme_email: str | None = None
    tls_cert: Path | None = None
    tls_key: Path | None = None
    admin_user: str | None = None
    admin_password_file: Path | None = None
    # tuning
    no_tuning: bool = False
    tuning_profile: str = "balanced"
    tune_include: tuple[str, ...] = ()
    tune_exclude: tuple[str, ...] = ()
    # scheduled vulnerability scan (security.scan_schedule)
    no_security_scan_timer: bool = False
    # time zone and NTP (time:, docs/administration/time.md)
    timezone: str | None = None
    ntp_servers: tuple[str, ...] = ()
    no_ntp: bool = False
    # automatic OS updates (updates:, docs/administration/updates.md)
    updates: str | None = None
    update_time: str | None = None
    reboot_policy: str | None = None
    # GPU driver step (docs/installation/installation.md, stage 3): None = ask (interactive)
    # or "auto"; "none" skips it; any other value is a package name (Debian/Ubuntu).
    gpu_driver: str | None = None
    gpu_driver_replace: bool = False
    # host firewall (docs/administration/firewall.md)
    no_firewall: bool = False
    # SSH brute-force protection (fail2ban sshd jail, firewall.ssh_guard)
    no_ssh_guard: bool = False
    firewall_sources: tuple[str, ...] = ()
    # post-checks
    health_timeout: float = 300.0

    def __post_init__(self) -> None:
        if self.tls_mode is not None and self.tls_mode not in TLS_MODES:
            raise UsageError(f"--tls-mode must be one of {', '.join(TLS_MODES)}")
        if self.tuning_profile not in TUNING_PROFILES:
            raise UsageError(f"--tuning-profile must be one of {', '.join(TUNING_PROFILES)}")
        if self.chat is not None and self.chat not in CHAT_FRONTENDS:
            raise UsageError(f"--chat must be one of {', '.join(CHAT_FRONTENDS)}")
        if self.no_chat and (self.chat is not None or self.chat_port is not None):
            raise UsageError("--no-chat cannot be combined with --chat or --chat-port")
        for flag, value in (("--chat-mfa", self.chat_mfa), ("--admin-mfa", self.admin_mfa)):
            if value is not None and value not in MFA_POLICIES:
                raise UsageError(f"{flag} must be one of {', '.join(MFA_POLICIES)}")
        codes, _names = available_languages()
        for flag, lang in (("--language", self.language), ("--chat-language", self.chat_language)):
            if lang is not None and lang not in codes:
                raise UsageError(f"{flag} must be one of {', '.join(codes)}")
        if self.smtp_security is not None and self.smtp_security not in SMTP_SECURITY:
            raise UsageError(f"--smtp-security must be one of {', '.join(SMTP_SECURITY)}")
        if self.smtp_options and not self.smtp_host:
            raise UsageError("--smtp-host is required with the other --smtp-* options")
        self._check_time_options()
        if self.updates is not None and self.updates not in UPDATE_MODES:
            raise UsageError(f"--updates must be one of {', '.join(UPDATE_MODES)}")
        if self.reboot_policy is not None and self.reboot_policy not in REBOOT_POLICIES:
            raise UsageError(f"--reboot-policy must be one of {', '.join(REBOOT_POLICIES)}")
        if self.update_time is not None and not _HHMM.match(self.update_time):
            raise UsageError("--update-time must be HH:MM (24 h, server local time)")
        self._check_gpu_options()

    def _check_gpu_options(self) -> None:
        if self.gpu_driver is not None:
            from local_ai_infra.services.gpu_driver import validate_choice  # noqa: PLC0415

            validate_choice(self.gpu_driver)
        if self.gpu_driver_replace and self.gpu_driver == "none":
            raise UsageError("--gpu-driver-replace cannot be combined with --gpu-driver none")

    def _check_time_options(self) -> None:
        if self.no_ntp and self.ntp_servers:
            raise UsageError("--no-ntp cannot be combined with --ntp-server")
        if self.timezone is None and not self.ntp_servers:
            return
        try:
            module = importlib.import_module("local_ai_infra.settings.time")
        except ImportError:  # pragma: no cover - time settings absent: checked at apply
            return
        try:
            if self.timezone is not None:
                module.validate_zone(self.timezone)
            if self.ntp_servers:
                module.validate_servers(list(self.ntp_servers))
        except ValueError as exc:
            flag = "--timezone" if "zone" in str(exc) else "--ntp-server"
            raise UsageError(f"{flag}: {exc}") from exc

    @property
    def smtp_options(self) -> bool:
        return any(
            v is not None
            for v in (self.smtp_host, self.smtp_port, self.smtp_security, self.smtp_user,
                      self.smtp_password_file, self.smtp_from)
        )  # fmt: skip


@dataclass
class StageResult:
    name: str
    status: str
    seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status, "seconds": round(self.seconds, 3)}


@dataclass
class InstallReport:
    exit_code: ExitCode = ExitCode.OK
    op_id: str | None = None
    changed: bool = False
    verdict: str | None = None
    stages: list[StageResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    plan: list[PlannedStep] = field(default_factory=list)
    endpoints: list[str] = field(default_factory=list)
    components: dict[str, str] = field(default_factory=dict)
    requires_reboot: list[str] = field(default_factory=list)
    token_file: str | None = None
    log_file: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.exit_code in (ExitCode.OK, ExitCode.DEGRADED),
            "exit_code": int(self.exit_code),
            "op_id": self.op_id,
            "changed": self.changed,
            "readiness": self.verdict,
            "stages": [s.to_dict() for s in self.stages],
            "warnings": self.warnings,
            "plan": [p.to_dict() for p in self.plan],
            "endpoints": self.endpoints,
            "components": self.components,
            "requires_reboot": self.requires_reboot,
            "token_file": self.token_file,
            "log_file": self.log_file,
        }


@dataclass
class _State:
    distro: Distribution | None = None
    inventory: Any = None
    inventory_dict: dict[str, Any] | None = None
    runtimes: list[Runtime] = field(default_factory=list)
    desired: Settings | None = None
    selections: list[Any] = field(default_factory=list)
    catalog: Any = None
    served: dict[str, list[ServedModel]] = field(default_factory=dict)
    monitoring: list[Any] = field(default_factory=list)
    monitoring_api: tuple[Callable[..., Any], ...] | None = None
    web_answers: Any = None
    web_api: tuple[Callable[..., Any], ...] | None = None
    tuning_selected: list[Any] = field(default_factory=list)
    tuning_api: tuple[Callable[..., Any], ...] | None = None
    chat_api: tuple[Callable[..., Any], ...] | None = None
    chat_plan: Any = None
    chat_web: Any = None
    smtp_api: tuple[Callable[..., Any], ...] | None = None
    smtp_settings: Any = None
    smtp_password: str | None = None
    api_front: bool = False
    api_site: Path | None = None
    api_site_changed: bool = False
    firewall_plan: Any = None
    firewall_result: Any = None
    ssh_guard_plan: Any = None
    time_api: tuple[Callable[..., Any], ...] | None = None
    time_plan: list[Any] = field(default_factory=list)
    updates_api: tuple[Callable[..., Any], ...] | None = None
    updates_policy: Any = None
    updates_plan: list[Any] = field(default_factory=list)
    updates_overlay: bool = False
    local_ca: Any = None
    profiles: dict[str, Any] = field(default_factory=dict)
    packages: list[str] = field(default_factory=list)
    gpu_api: tuple[Callable[..., Any], ...] | None = None
    gpu_plan: Any = None
    gpu_reboot: bool = False


def _lazy(module: str, *names: str) -> tuple[Callable[..., Any], ...]:
    """Import ``names`` from ``module`` at call time (ImportError/AttributeError -> ImportError)."""
    mod = importlib.import_module(module)
    try:
        return tuple(getattr(mod, n) for n in names)
    except AttributeError as exc:
        raise ImportError(f"{module}: {exc}") from exc


def _required(value: _T | None, what: str) -> _T:
    if value is None:  # pragma: no cover - stage ordering bug
        raise RuntimeError(f"installer stage order: {what} not initialized")
    return value


def _label(obj: Any, *attrs: str) -> str:
    for attr in attrs:
        value = getattr(obj, attr, None)
        if value not in (None, ""):
            return str(value)
    return str(obj)


# --------------------------------------------------------------------------------------------
# Pipeline
# --------------------------------------------------------------------------------------------


class Installer:
    """Installation pipeline. ``sleep`` is injectable so tests do not wait on retries."""

    def __init__(
        self,
        ctx: AppContext,
        options: InstallOptions,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        ask: Callable[[str], str] | None = None,
    ) -> None:
        self.ctx = ctx
        self.options = options
        self.sleep = sleep
        self.clock = clock
        self.ask = ask or _ask
        self.report = InstallReport()
        self.state = _State()
        self.tx: Transaction | None = None

    # -- template method --------------------------------------------------------------------
    def run(self) -> InstallReport:
        self._stage("start", self.stage_start)
        self._stage("preflight", self.stage_preflight)
        if self.options.check_only:
            self.ctx.console.result(self.report.to_dict())
            return self.report
        self._stage("questions", self.stage_questions)
        self._stage("plan", self.stage_plan)
        with self.ctx.transaction("install") as tx:
            self.tx = tx
            self.report.op_id = tx.op_id
            self._stage("apply", self.stage_apply)
            self._stage("verify", self.stage_verify)
            self.report.changed = bool(tx.actions)
        self._refresh_catalog()
        self._stage("summary", self.stage_summary)
        return self.report

    def _refresh_catalog(self) -> None:
        """Model catalog ready at deployment: the packaged seed (bootstrap values, already in
        catalog.json) refreshed from the model hubs. Best effort, after the committed
        install (its own journaled transaction): a network failure is a warning and the seed
        stays usable; ``--no-catalog-refresh`` skips it (offline hosts)."""
        ctx = self.ctx
        if not self.options.catalog_refresh or ctx.dry_run:
            return
        try:
            refresh = _lazy("local_ai_infra.models.service", "refresh_catalog")[0]
            ctx.console.step("model catalog: refresh from the model hubs")
            report = refresh(ctx)
        except Exception as exc:  # noqa: BLE001 - never fails an install that succeeded
            self._warn(f"model catalog not refreshed ({exc}); the packaged seed stays in use")
            return
        if report.all_failed:
            self._warn(
                "model catalog not refreshed (model hubs unreachable); the packaged seed "
                "stays in use: run 'local-ai models refresh' or the console's Refresh catalog"
            )
        elif report.failures:
            self._warn(
                f"model catalog: {len(report.refreshed)} entries refreshed, "
                f"{len(report.failures)} failed (kept from the seed)"
            )
        else:
            ctx.console.ok(f"model catalog: {len(report.refreshed)} entries refreshed")

    def _stage(self, name: str, func: Callable[[], None]) -> None:
        start = self.clock()
        self.ctx.console.heading(f"stage: {name}")
        try:
            func()
        except BaseException:
            self.report.stages.append(StageResult(name, "failed", self.clock() - start))
            raise
        elapsed = self.clock() - start
        self.report.stages.append(StageResult(name, "ok", elapsed))
        self.ctx.console.verbose(f"stage {name} done in {elapsed:.2f}s")

    def _warn(self, message: str, *, degrade: bool = True) -> None:
        self.ctx.console.warn(message)
        self.report.warnings.append(message)
        if degrade and self.report.exit_code is ExitCode.OK:
            self.report.exit_code = ExitCode.DEGRADED

    # -- stage 0 ------------------------------------------------------------------------------
    def stage_start(self) -> None:
        self.report.log_file = self.ctx.start_operation_log("install")
        mode = "dry-run (no change)" if self.ctx.dry_run else "apply"
        self.ctx.console.info(f"local-ai install: mode={mode}, root={self.ctx.paths.root}")
        self.state.runtimes = self._select_runtimes()
        for runtime in self.state.runtimes:
            if hasattr(runtime, "allow_unverified_download"):
                runtime.allow_unverified_download = self.options.allow_unverified_download
            # runtimes.<name>.version overrides the pin only with integrity data (I-2).
            runtime.apply_version_override(
                self.ctx.settings,
                allow_unverified=self.options.allow_unverified_download,
                warn=self.ctx.console.warn,
            )
        self.ctx.console.info("runtimes: " + ", ".join(r.name for r in self.state.runtimes))

    def _select_runtimes(self) -> list[Runtime]:
        names = list(self.options.runtimes)
        if not names:
            cfg = self.ctx.settings.runtimes
            names = [n for n in runtime_names() if get_runtime(n).config(self.ctx.settings).enabled]
            names = names or [cfg.default]
        seen: dict[str, Runtime] = {}
        for name in names:
            runtime = get_runtime(name)
            seen.setdefault(runtime.name, runtime)
        return list(seen.values())

    # -- stage 1 ------------------------------------------------------------------------------
    def stage_preflight(self) -> None:
        ctx = self.ctx
        distro = detect_distribution(ctx.paths.os_release)
        self.state.distro = distro
        ctx.console.info(f"distribution: {distro.pretty_name} ({distro.tier.value})")
        if not self.options.check_only:
            distro.require_installable(allow_unsupported=self.options.allow_unsupported)
            if not distro.tier.installable:
                self._warn(f"{distro.pretty_name} is Tier 3: --allow-unsupported, no support claim")
            ctx.require_root("local-ai install")
        if not self.options.skip_check:
            self._system_check()
        else:
            ctx.console.skip("system check skipped (--skip-check)")
        if self.options.check_only:
            return
        systemd.require_systemd(ctx, "local-ai install")
        self._collect_inventory()

    def _system_check(self) -> None:
        try:
            (run_system_check,) = _lazy("local_ai_infra.hardware", "run_system_check")
        except ImportError as exc:
            raise PrecheckError(
                f"system check unavailable ({exc})",
                hint="re-run with --skip-check to install without the readiness check",
            ) from exc
        readiness = run_system_check(self.ctx)
        # readiness.Verdict is a StrEnum with lower-case values ("ready_with_warnings"):
        # compare upper-case names, whatever the value's case.
        verdict = str(getattr(readiness, "verdict", "NOT_READY")).upper()
        self.report.verdict = verdict
        if verdict == "READY":
            self.ctx.console.ok("system check: READY")
        elif verdict == "READY_WITH_WARNINGS":
            self._warn("system check: READY_WITH_WARNINGS", degrade=self.options.check_only)
        else:
            if self.options.check_only:
                self.report.exit_code = ExitCode.PRECHECK
                self.ctx.console.fail("system check: NOT_READY")
                return
            if not self.ctx.force:
                raise PrecheckError(
                    "system check: NOT_READY; nothing was changed",
                    hint="run 'local-ai system check' for details; --force installs anyway",
                )
            self._warn("system check NOT_READY ignored because of --force")

    def _collect_inventory(self) -> None:
        try:
            (collect_inventory,) = _lazy("local_ai_infra.hardware", "collect_inventory")
            inventory = collect_inventory(self.ctx)
            self.state.inventory = inventory
            self.state.inventory_dict = inventory.to_dict()
        except ImportError as exc:
            self._warn(f"hardware inventory unavailable ({exc}); using defaults", degrade=False)

    # -- stage 2a: questions --------------------------------------------------------------
    def stage_questions(self) -> None:
        self._models_selection()
        self.state.desired = self._desired_settings()
        self._gpu_driver_question()
        self._tuning_questions()
        self._web_questions()
        self._api_front_question()
        self._monitoring_plan()
        self._chat_questions()
        self._language_question()
        self._smtp_questions()
        self._time_questions()
        self._updates_questions()
        self._firewall_plan()
        self._ssh_guard_plan()

    def _models_selection(self) -> None:
        ctx = self.ctx
        configured = list(ctx.settings.models.selected)
        try:
            if self.options.models:
                selections = [ModelSelection.model_validate({"id": m}) for m in self.options.models]
            elif self.options.select_models or (ctx.interactive and not configured):
                load_catalog, select = _lazy(
                    "local_ai_infra.models", "load_catalog", "select_models_interactively"
                )
                self.state.catalog = load_catalog(ctx)
                selections = list(select(ctx, self.state.catalog, self.state.inventory_dict))
            else:
                selections = configured
        except ValidationError as exc:
            raise UsageError(f"invalid model id in --models: {exc.errors()[0]['msg']}") from exc
        except ImportError as exc:
            raise UsageError(
                f"model selection unavailable ({exc})",
                hint="install without --select-models, or configure models.selected",
            ) from exc
        self.state.selections = selections
        if not selections:
            self._warn("no model selected: runtimes start without models", degrade=False)

    def _tuning_questions(self) -> None:
        if self.options.no_tuning:
            self.ctx.console.skip("host tuning disabled (--no-tuning)")
            return
        try:
            api = _lazy(
                "local_ai_infra.tuning",
                "evaluate_optimizations",
                "select_optimizations",
                "apply_optimizations",
                "verify_optimizations",
                "recommend_runtime_profile",
                "HostFacts",
            )
        except ImportError as exc:
            self._warn(f"tuning module unavailable ({exc}); runtime defaults used")
            return
        evaluate, select, _apply, _verify, recommend, host_facts = api
        self.state.tuning_api = api
        inventory = self.state.inventory_dict or {}
        proposals = evaluate(self.ctx, inventory, self.ctx.settings, self.state.selections)
        self.state.tuning_selected = list(
            select(
                self.ctx,
                proposals,
                include=list(self.options.tune_include),
                exclude=list(self.options.tune_exclude),
                profile=self.options.tuning_profile,
            )
        )
        facts = host_facts.from_inventory_dict(inventory)  # type: ignore[attr-defined]
        profiles = recommend(facts, self.ctx.settings, self.state.selections) or {}
        for runtime in self.state.runtimes:
            profile = profiles.get(runtime.name)
            if profile is not None:
                runtime.apply_profile(profile)
                self.state.profiles[runtime.name] = profile

    def _web_questions(self) -> None:
        if self.options.no_web:
            self.ctx.console.skip("web console disabled (--no-web)")
            return
        try:
            api = _lazy(
                "local_ai_infra.webadmin.setup",
                "collect_web_setup",
                "plan_web_console",
                "install_web_console",
                "verify_web_console",
            )
        except ImportError as exc:
            self._warn(f"web console module unavailable ({exc}); not installed")
            return
        self.state.web_api = api
        o = self.options
        self.state.web_answers = api[0](
            self.ctx,
            admin_mfa=o.admin_mfa,
            port=o.web_port,
            domain=o.web_domain,
            tls_mode=o.tls_mode,
            acme_email=o.acme_email,
            cert=o.tls_cert,
            key=o.tls_key,
            admin_user=o.admin_user,
            admin_password_file=o.admin_password_file,
        )

    def _firewall_plan(self) -> None:
        if self.options.no_firewall:
            self.ctx.console.skip("host firewall rules disabled (--no-firewall)")
            return
        try:
            plan_firewall, settings_for = _lazy(
                "local_ai_infra.firewall", "plan_firewall", "settings_for"
            )
            timeout = settings_for(self.ctx).confirm_timeout + int(self.options.health_timeout)
            web = self.state.web_answers.settings() if self.state.web_answers else None
            # The rules follow the configuration this run writes (--expose-lan sets
            # server.allow_lan): planned from the current one, the API port stayed closed
            # until a second run.
            current = self.ctx.settings
            if self.state.desired is not None:
                self.ctx.settings = self.state.desired
            try:
                self.state.firewall_plan = plan_firewall(
                    self.ctx,
                    sources=self.options.firewall_sources or None,
                    enable_manager=bool(self.ctx.interactive),
                    web_settings=web,
                    chat_settings=self._chat_settings(),
                    timeout=min(timeout, 3600),
                )
            finally:
                self.ctx.settings = current
        except ImportError as exc:
            self._warn(f"firewall module unavailable ({exc}); no firewall rules", degrade=False)
        except LocalAIError as exc:  # several managers, invalid firewall settings...
            self._warn(f"firewall rules not planned: {exc.message}")

    def _ssh_guard_plan(self) -> None:
        """SSH brute-force protection (``firewall/ssh_guard.py``): fail2ban sshd jail whose
        ban action follows the firewall manager local-ai uses."""
        if self.options.no_ssh_guard:
            self.ctx.console.skip("SSH brute-force protection disabled (--no-ssh-guard)")
            return
        from local_ai_infra.distributions.packages import PACKAGE_MAP  # noqa: PLC0415
        from local_ai_infra.firewall.ssh import detect_ssh  # noqa: PLC0415
        from local_ai_infra.firewall.ssh_guard import (  # noqa: PLC0415
            LOGICAL_PACKAGE,
            plan_ssh_guard,
        )

        distro = _required(self.state.distro, "distribution")
        if distro.family not in PACKAGE_MAP[LOGICAL_PACKAGE]:
            self._warn(f"SSH brute-force protection: no fail2ban package mapping for "
                       f"{distro.pretty_name}; install and configure it manually",
                       degrade=False)  # fmt: skip
            return
        fw = self.state.firewall_plan
        backend = None if fw is None or fw.skipped else fw.backend
        try:
            facts = detect_ssh(self.ctx, self.ctx.settings.firewall.ssh_ports)
            ports, sessions = facts.ports, facts.sessions
        except (OSError, LocalAIError) as exc:
            self.ctx.console.verbose(f"SSH facts unavailable ({exc}); port 22 assumed")
            ports, sessions = (), ()
        plan = plan_ssh_guard(self.ctx, backend=backend, ssh_ports=ports, sessions=sessions)
        if not plan.enabled:
            self.ctx.console.skip(plan.summary())
            return
        self.state.ssh_guard_plan = plan

    def _apply_ssh_guard(self, tx: Transaction) -> None:
        plan = self.state.ssh_guard_plan
        if plan is None:
            return
        from local_ai_infra.firewall.ssh_guard import apply_ssh_guard  # noqa: PLC0415

        self.ctx.console.step("SSH brute-force protection (fail2ban)")
        if apply_ssh_guard(self.ctx, tx, plan):
            self.ctx.console.ok(plan.summary())
        else:
            self.ctx.console.verbose(f"unchanged: {plan.summary()}")
        self.report.components["ssh_guard"] = "fail2ban sshd jail"

    def _api_front_question(self) -> None:
        if self.options.no_api_front or not self.ctx.settings.api_front.enabled:
            self.ctx.console.skip("API front disabled (--no-api-front or api_front.enabled)")
            return
        self.state.api_front = True

    def _api_web_settings(self) -> Any:
        """TLS names/mode for the API site: this run's web answers, else an installed console.

        ``None`` when no Caddy will run (``--no-web`` on a host without the console): the front
        then stays on loopback only (documented in installation.md)."""
        if self.state.web_answers is not None:
            return self.state.web_answers.settings()
        try:
            (existing,) = _lazy("local_ai_infra.webadmin.setup", "_existing")
            (caddy_unit,) = _lazy("local_ai_infra.webadmin.units", "CADDY_UNIT")
        except ImportError:
            return None
        if not systemd.unit_path(self.ctx, str(caddy_unit)).exists():
            return None
        return existing(self.ctx)

    # -- web chat ---------------------------------------------------------------------------
    def _chat_settings(self) -> Any:
        """The chat settings this run installs (``None``: the chat is not installed now)."""
        if self.state.chat_api is None or self.state.desired is None:
            return None
        return self.state.desired.chat

    def _chat_questions(self) -> None:
        """Choose the chat front end (``--chat``/``--no-chat``, a question, or the default).

        The chat is published by the console's Caddy: without the console (installed now or
        before), the default is to skip it, and an explicit ``--chat`` is a usage error."""
        o, ctx = self.options, self.ctx
        current = ctx.settings.chat
        if o.no_chat:
            note = (
                "; the installed chat is left as is ('local-ai uninstall --component chat' "
                "removes it)"
                if current.enabled
                else ""
            )
            ctx.console.skip(f"web chat not installed (--no-chat){note}")
            return
        web = self._api_web_settings()
        explicit = o.chat is not None or o.chat_port is not None
        if web is None:
            if explicit:
                raise UsageError(
                    "the web chat needs the web console: its Caddy publishes the chat with TLS",
                    hint="install without --no-web, or pass --no-chat",
                )
            ctx.console.skip(
                "web chat not installed: it needs the web console (Caddy); install the "
                "console, then run 'local-ai chat setup' or 'local-ai install --chat builtin'"
            )
            return
        frontend = o.chat or (current.frontend if current.enabled else None)
        port = o.chat_port
        if frontend is None and ctx.interactive:
            frontend = self._ask_chat_frontend()
            if frontend is None:
                ctx.console.skip("web chat not installed (operator choice)")
                return
            if port is None:
                port = self._ask_chat_port(current.public_port)
        elif frontend is None:
            frontend = "builtin"
            ctx.console.info(
                "web chat: built-in front end (default; --chat openwebui|librechat to choose, "
                "--no-chat to skip)"
            )
        try:
            api = _lazy(CHAT_MODULE, "plan_chat", "install_chat", "verify_chat")
        except ImportError as exc:
            self._warn(f"web chat module unavailable ({exc}); not installed")
            return
        chat = self._desired_chat(frontend, port or current.public_port, web)
        self.state.chat_web = web
        self.state.chat_plan = api[0](ctx, chat, web)
        self.state.chat_api = api

    def _desired_chat(self, frontend: str, port: int, web: Any) -> Any:
        """Write the choice into the desired ``chat:`` section (validated) and return it."""
        desired = _required(self.state.desired, "desired settings")
        taken = {
            int(desired.server.api_port): "server.api_port (API front)",
            int(web.public_port): "the web console port",
            int(web.http_port): "the HTTP port (redirects, ACME)",
        }
        if port in taken:
            raise UsageError(
                f"chat port {port} is already {taken[port]}", hint="choose another --chat-port"
            )
        data = desired.model_dump(mode="json")
        data["chat"].update({"enabled": True, "frontend": frontend, "public_port": port})
        if self.options.chat_mfa is not None:
            data["chat"]["mfa"] = self.options.chat_mfa
        try:
            self.state.desired = Settings.model_validate(data)
        except ValidationError as exc:
            raise UsageError(f"invalid web chat settings: {exc.errors()[0]['msg']}") from exc
        return self.state.desired.chat

    # -- default UI language -----------------------------------------------------------------
    def _language_question(self) -> None:
        """``web.default_language`` and ``chat.default_language`` (each user can change it).

        ``--language`` sets both, ``--chat-language`` overrides the chat; interactively one
        question (default: the configured value, else the system locale, else English).
        Re-runs keep the configured values (the desired settings start from them)."""
        o, ctx = self.options, self.ctx
        desired = _required(self.state.desired, "desired settings")
        if not _has_language_fields():
            if o.language is not None or o.chat_language is not None:
                self._warn(
                    "--language/--chat-language ignored: this version has no "
                    "web.default_language / chat.default_language setting",
                    degrade=False,
                )
            return
        web_lang = o.language
        if web_lang is None and ctx.interactive:
            web_lang = self._ask_language(str(getattr(desired.web, "default_language", "")))
        chat_lang = o.chat_language or web_lang
        if web_lang is None and chat_lang is None:
            return
        data = desired.model_dump(mode="json")
        if web_lang is not None:
            data["web"]["default_language"] = web_lang
        if chat_lang is not None:
            data["chat"]["default_language"] = chat_lang
        try:
            self.state.desired = Settings.model_validate(data)
        except ValidationError as exc:
            raise UsageError(f"invalid default language: {exc.errors()[0]['msg']}") from exc

    def _ask_language(self, current: str) -> str:
        codes, names = available_languages()
        configured = current if current in codes and current != DEFAULT_LANGUAGE_FALLBACK else None
        default = (
            configured
            or system_language(codes)
            or (current if current in codes else DEFAULT_LANGUAGE_FALLBACK)
        )
        order = [default, *[c for c in codes if c != default]]
        lines = ["Default language of the console and the chat (each user can change it):"]
        lines += [f"  {i}) {names.get(c, c)} ({c})" for i, c in enumerate(order, start=1)]
        self.ctx.console.info("\n".join(lines))
        while True:
            answer = self.ask(f"Default language [{names.get(default, default)}]: ").strip()
            if not answer:
                return default
            if answer.isdigit() and 1 <= int(answer) <= len(order):
                return order[int(answer) - 1]
            lowered = answer.lower()
            for code in order:
                if lowered in (code.lower(), names.get(code, code).lower()):
                    return code
            self.ctx.console.warn(f"answer 1-{len(order)} or one of: {', '.join(order)}")

    def _language_summary(self) -> str | None:
        desired = self.state.desired
        if desired is None or not _has_language_fields():
            return None
        _codes, names = available_languages()
        web = str(getattr(desired.web, "default_language", DEFAULT_LANGUAGE_FALLBACK))
        chat = str(getattr(desired.chat, "default_language", web))
        text = f"Default language: {names.get(web, web)}"
        if chat != web:
            text += f" (chat: {names.get(chat, chat)})"
        return text + " (each user can change it in their account)"

    # -- time zone and NTP ---------------------------------------------------------------------
    def _time_questions(self) -> None:
        """``time.timezone`` and ``time.ntp`` (servers, enabled), applied in stage 3.

        ``--timezone`` / ``--ntp-server`` / ``--no-ntp``, or interactively two questions
        (time zone: Enter keeps the configured or the host's current one; NTP servers: Enter
        keeps the configured list or the distribution's defaults). Re-runs keep the values."""
        o, ctx = self.options, self.ctx
        explicit = o.timezone is not None or bool(o.ntp_servers) or o.no_ntp
        try:
            api = _lazy(TIME_MODULE, "plan_time", "apply_time", "verify_time", "time_status")
        except ImportError as exc:
            if explicit:
                self._warn(f"--timezone/--ntp-server/--no-ntp ignored: time module unavailable "
                           f"({exc})", degrade=False)  # fmt: skip
            return
        desired = _required(self.state.desired, "desired settings")
        data = desired.model_dump(mode="json")
        section = data.setdefault("time", {})
        ntp = section.setdefault("ntp", {})
        if o.timezone is not None:
            section["timezone"] = o.timezone
        if o.ntp_servers:
            ntp.update({"enabled": True, "servers": list(o.ntp_servers)})
        if o.no_ntp:
            ntp["enabled"] = False
        if not explicit and ctx.interactive:
            host_zone = self._host_timezone(api[3])
            zone = self._ask_timezone(section.get("timezone") or host_zone)
            if zone is not None and (zone != host_zone or section.get("timezone")):
                section["timezone"] = zone
            if ntp.get("enabled", True):
                servers = self._ask_ntp_servers(list(ntp.get("servers") or []))
                if servers is not None:
                    ntp["servers"] = servers
        try:
            self.state.desired = Settings.model_validate(data)
        except ValidationError as exc:
            raise UsageError(f"invalid time settings: {exc.errors()[0]['msg']}") from exc
        self.state.time_api = api

    def _host_timezone(self, time_status: Callable[..., Any]) -> str | None:
        try:
            status = time_status(self.ctx)
        except (LocalAIError, OSError) as exc:
            self.ctx.console.verbose(f"time status unavailable: {exc}")
            return None
        zone = (status.get("timezone") or {}).get("name")
        return str(zone) if zone else None

    def _ask_timezone(self, default: str | None) -> str | None:
        """None: keep the host's zone (unknown and nothing typed)."""
        from local_ai_infra.settings.time import validate_zone  # noqa: PLC0415

        shown = default or "unknown: keep"
        while True:
            answer = self.ask(f"Time zone of the server (IANA, e.g. Europe/Paris) [{shown}]: ")
            answer = answer.strip()
            if not answer:
                return default
            try:
                return validate_zone(answer)
            except ValueError as exc:
                self.ctx.console.warn(str(exc))

    def _ask_ntp_servers(self, current: list[str]) -> list[str] | None:
        """None: keep the current list (configured, else the distribution's defaults)."""
        from local_ai_infra.settings.time import validate_servers  # noqa: PLC0415

        shown = " ".join(current) or "distribution defaults"
        while True:
            answer = self.ask(f"NTP servers (space-separated) [{shown}]: ").strip()
            if not answer:
                return None
            try:
                return list(validate_servers([v for v in answer.replace(",", " ").split() if v]))
            except ValueError as exc:
                self.ctx.console.warn(str(exc))

    def _plan_time(self) -> list[PlannedStep]:
        api = self.state.time_api
        if api is None:
            return []
        desired = _required(self.state.desired, "desired settings")
        try:
            self.state.time_plan = list(api[0](self.ctx, desired.time))
        except ConflictError:
            raise  # another NTP client is active (exit 13): --force or --no-ntp
        except LocalAIError as exc:
            self._warn(f"time: not configured ({exc.message})", degrade=False)
            self.state.time_api = None
            return []
        return [
            PlannedStep("time", str(step.kind), "apply" if step.changes else "keep",
                        str(step.description))
            for step in self.state.time_plan
        ]  # fmt: skip

    def _apply_time(self, tx: Transaction) -> None:
        api, plan = self.state.time_api, self.state.time_plan
        if api is None or not any(getattr(step, "changes", False) for step in plan):
            return
        self.ctx.console.step("time zone and NTP")
        api[1](self.ctx, tx, plan, sleep=self.sleep, clock=self.clock)

    def _verify_time(self) -> None:
        api, desired = self.state.time_api, self.state.desired
        if api is None or desired is None:
            return
        try:
            checks = list(api[2](self.ctx, settings=desired.time))
        except LocalAIError as exc:
            self._warn(f"time: {exc.message}", degrade=False)
            return
        for check in checks:
            text = f"time {check.name}: {check.message}"
            if check.status == "ok":
                self.ctx.console.ok(text)
            elif check.status == "info":
                self.ctx.console.verbose(text)
            else:  # not synchronized yet, offset, RTC in local time: warnings
                self._warn(text + (f" ({check.hint})" if check.hint else ""),
                           degrade=check.status == "fail")  # fmt: skip

    def _time_summary(self) -> str | None:
        api = self.state.time_api
        if api is None:
            return None
        try:
            status = api[3](self.ctx)
        except (LocalAIError, OSError):
            return None
        zone = status.get("timezone") or {}
        ntp = status.get("ntp") or {}
        text = f"Time zone: {zone.get('name') or 'unknown'} (UTC{zone.get('utc_offset', '')})"
        if not ntp.get("managed", True):
            return text + "; NTP: not managed (--no-ntp)"
        client = ntp.get("client_label") or ntp.get("client") or "no client"
        state = "synchronized" if ntp.get("synchronized") else "not synchronized yet"
        return f"{text}; NTP: {client}, {state}"

    # -- GPU driver -------------------------------------------------------------------------------
    def _gpu_driver_question(self) -> None:
        """Decide the GPU driver step (``services/gpu_driver.py``): flag, question or auto.

        Interactively, the question is asked only when ``auto`` would install a driver or a
        GPU is unsupported (the legacy driver can still be requested by package name)."""
        o, ctx = self.options, self.ctx
        explicit = o.gpu_driver is not None
        try:
            api = _lazy(GPU_DRIVER_MODULE, "plan_gpu_driver", "apply_gpu_driver",
                        "smallest_model_bytes", "gpu_entries")  # fmt: skip
        except ImportError as exc:
            if explicit:
                self._warn(f"--gpu-driver ignored: GPU driver module unavailable ({exc})",
                           degrade=False)  # fmt: skip
            return
        distro = _required(self.state.distro, "distribution")
        inventory = self.state.inventory_dict
        choice = o.gpu_driver
        if o.skip_packages and choice in (None, "auto"):
            ctx.console.skip("GPU driver not installed (--skip-packages)")
            choice = "none"
        # The catalog is read only when there is a GPU to judge (VRAM vs smallest model).
        min_bytes = api[2](ctx) if api[3](inventory) else None
        plan = None
        if choice is None and ctx.interactive and not ctx.assume_yes:
            plan = api[0](ctx, distro, inventory, "auto", replace=o.gpu_driver_replace,
                          min_model_bytes=min_bytes)  # fmt: skip
            if plan.installs or any(g.status == "unsupported" for g in plan.gpus):
                choice = self._ask_gpu_driver(plan)
                if choice != "auto":
                    plan = None
        if plan is None:
            plan = api[0](ctx, distro, inventory, choice or "auto",
                          replace=o.gpu_driver_replace, min_model_bytes=min_bytes)  # fmt: skip
        self.state.gpu_api = api
        self.state.gpu_plan = plan
        self._gpu_backend_guard(plan)

    def _ask_gpu_driver(self, plan: Any) -> str:
        lines = ["GPU driver:"]
        lines += [f"  {g.label}: {g.reason}" for g in plan.gpus]
        if plan.installs:
            lines.append(f"  auto  install {', '.join(plan.packages)} (reboot required)")
        else:
            lines.append("  auto  nothing to install for inference")
        lines.append("  none  leave the GPU driver alone")
        lines.append("  or a package name (e.g. a legacy branch for monitoring only)")
        self.ctx.console.info("\n".join(lines))
        while True:
            answer = self.ask("GPU driver [auto]: ").strip()
            if not answer:
                return "auto"
            if answer in ("auto", "none") or re.match(r"^[a-z0-9][a-z0-9+.-]{1,99}$", answer):
                return answer
            self.ctx.console.warn("answer auto, none or a package name")

    def _gpu_backend_guard(self, plan: Any) -> None:
        """Never run a CUDA build on a GPU it does not support (llama.cpp ``backend: auto``).

        The pinned llama.cpp CUDA asset is a CUDA 13.5 build (compute capability >= 7.5):
        older NVIDIA GPUs get the Vulkan backend (>= 5.0) or the CPU (< 5.0)."""
        from local_ai_infra.hardware.gpu_support import (  # noqa: PLC0415
            CUDA13_MIN_CC,
            INFERENCE_MIN_CC,
            parse_cc,
        )

        ccs = [parse_cc(g.compute_capability) for g in plan.gpus if g.vendor == "nvidia"]
        known = [c for c in ccs if c is not None]
        if not known or len(known) != len(ccs) or max(known) >= CUDA13_MIN_CC:
            return
        fallback = "vulkan" if max(known) >= INFERENCE_MIN_CC else "cpu"
        for runtime in self.state.runtimes:
            backend = getattr(runtime, "backend", None)
            cfg = getattr(runtime, "cfg", None)
            if not callable(backend) or not callable(cfg):
                continue
            if getattr(runtime, "backend_override", "") is not None:
                continue
            if cfg(self.ctx.settings).backend == "auto" and backend(self.ctx) == "cuda":
                setattr(runtime, "backend_override", fallback)  # noqa: B010 - llama.cpp only
                self._warn(
                    f"{runtime.name}: {fallback} backend instead of CUDA (the NVIDIA GPU is "
                    "older than the CUDA 13.5 build supports)",
                    degrade=False,
                )

    def _plan_gpu_driver(self) -> list[PlannedStep]:
        plan = self.state.gpu_plan
        if plan is None:
            return []
        for line in plan.notes:
            self.ctx.console.info(f"GPU: {line}")
        for line in plan.warnings:
            self._warn(f"GPU: {line}", degrade=False)
        steps: list[PlannedStep] = list(plan.steps())
        if plan.installs:
            desired = self.state.desired or self.ctx.settings
            held = bool(desired.updates.hold_gpu_stack)
            steps.append(PlannedStep(
                "gpu-driver", "updates.hold_gpu_stack", "hold" if held else "not held",
                "GPU driver stack held by the automatic updates" if held else
                "automatic updates may upgrade the driver (reboot needed each time)",
            ))  # fmt: skip
        return steps

    def _apply_gpu_driver(self, tx: Transaction) -> None:
        api, plan = self.state.gpu_api, self.state.gpu_plan
        if api is None or plan is None or not plan.installs:
            return
        self.state.gpu_reboot = bool(api[1](self.ctx, tx, plan))
        if self.state.gpu_reboot:
            self.report.components["gpu-driver"] = " ".join(plan.packages)

    def _gpu_summary(self) -> None:
        plan = self.state.gpu_plan
        if plan is None:
            return
        for gpu in plan.gpus:
            self.ctx.console.info(f"GPU: {gpu.label}: {gpu.reason}")
        if self.state.gpu_reboot:
            self.ctx.console.warn(
                "GPU driver installed: the runtimes use their CPU backend until the reboot; "
                "after it, run 'local-ai install' again to switch them to the GPU backend"
            )

    # -- automatic OS updates -------------------------------------------------------------------
    def _updates_questions(self) -> None:
        """``updates.mode`` / ``schedule`` / ``reboot`` (``local-ai-update.timer``).

        The console's ``/etc/local-ai/updates.yaml`` overrides config.yaml: explicit choices
        (options or the interactive answer) are written there too when it exists."""
        o, ctx = self.options, self.ctx
        explicit = {k: v for k, v in (("mode", o.updates), ("schedule", o.update_time),
                                      ("reboot", o.reboot_policy)) if v is not None}  # fmt: skip
        try:
            api = _lazy(UPDATES_MODULE, "plan_updates", "apply_updates_config", "verify_updates",
                        "save_overlay")  # fmt: skip
            (load_policy,) = _lazy("local_ai_infra.settings.updates", "load_updates_settings")
        except ImportError as exc:
            if explicit:
                self._warn(f"--updates/--update-time/--reboot-policy ignored: updates module "
                           f"unavailable ({exc})", degrade=False)  # fmt: skip
            return
        desired = _required(self.state.desired, "desired settings")
        try:
            current = load_policy(ctx.paths.etc, desired.updates.model_dump(mode="json"),
                                  environ={})  # fmt: skip
        except ConfigError as exc:
            self._warn(f"automatic updates not configured: {exc.message}")
            return
        if not explicit and ctx.interactive:
            mode = self._ask_updates(str(current.mode))
            if mode != current.mode:
                explicit["mode"] = mode
        data = desired.model_dump(mode="json")
        data.setdefault("updates", {}).update(explicit)
        try:
            self.state.desired = Settings.model_validate(data)
            policy = current.model_validate({**current.model_dump(mode="json"), **explicit})
        except ValidationError as exc:
            raise UsageError(f"invalid updates settings: {exc.errors()[0]['msg']}") from exc
        overlay = ctx.paths.etc / "updates.yaml"
        self.state.updates_overlay = bool(explicit) and overlay.exists()
        self.state.updates_policy = policy
        self.state.updates_api = api

    def _ask_updates(self, current: str) -> str:
        lines = [
            "Automatic OS updates (local-ai-update.timer, daily; GPU driver stack held):",
            "  security  security fixes only (recommended)",
            "  all       every update of the distribution's maintenance channels",
            "  notify    check and e-mail the pending updates, install nothing",
            "  off       no automatic updates",
        ]
        self.ctx.console.info("\n".join(lines))
        while True:
            answer = self.ask(f"Automatic updates [{current}]: ").strip().lower()
            if not answer:
                return current
            if answer in UPDATE_MODES:
                return answer
            self.ctx.console.warn(f"answer one of: {', '.join(UPDATE_MODES)}")

    def _plan_updates(self) -> list[PlannedStep]:
        api, policy = self.state.updates_api, self.state.updates_policy
        if api is None:
            return []
        try:
            self.state.updates_plan = list(
                api[0](self.ctx, policy, packages=not self.options.skip_packages)
            )
        except LocalAIError as exc:
            self._warn(f"automatic updates not configured: {exc.message}")
            self.state.updates_api = None
            return []
        steps = [PlannedStep("updates", str(c.target), str(c.kind), str(c.description))
                 for c in self.state.updates_plan]  # fmt: skip
        if self.state.updates_overlay:
            detail = "console settings updated with the explicit choices"
            steps.insert(0, PlannedStep("updates", "/etc/local-ai/updates.yaml", "write", detail))
        return steps

    def _apply_updates(self, tx: Transaction) -> None:
        api, policy = self.state.updates_api, self.state.updates_policy
        if api is None:
            return
        self.ctx.console.step(f"automatic OS updates ({policy.mode})")
        if self.state.updates_overlay:
            api[3](self.ctx, tx, policy)
        api[1](self.ctx, tx, self.state.updates_plan)
        self.report.components["updates"] = str(policy.mode)

    def _verify_updates(self) -> None:
        api, policy = self.state.updates_api, self.state.updates_policy
        if api is None:
            return
        try:
            problems = list(api[2](self.ctx, policy))
        except LocalAIError as exc:
            problems = [exc.message]
        for problem in problems:
            self._warn(f"updates: {problem}", degrade=False)
        if not problems:
            self.ctx.console.ok(f"automatic updates: {policy.mode}")

    def _updates_summary(self) -> str | None:
        policy = self.state.updates_policy
        if self.state.updates_api is None or policy is None:
            return None
        if policy.mode == "off":
            return "Automatic updates: off (enable them in the console, /admin/updates)"
        return (f"Automatic updates: {policy.mode}, daily at {policy.schedule} "
                f"(reboot: {policy.reboot})")  # fmt: skip

    # -- outgoing mail (SMTP) ---------------------------------------------------------------
    def _smtp_questions(self) -> None:
        """SMTP relay of the console (e-mailed invitation and reset links); optional.

        Flags (``--smtp-*``) or, interactively, one question; written to
        ``/etc/local-ai/smtp.yaml`` (+ ``secrets/smtp.password`` 0600) by ``notify.settings``.
        """
        o, ctx = self.options, self.ctx
        if o.admin_mfa is not None and self._api_web_settings() is None:
            self._warn("--admin-mfa ignored: the web console is not installed", degrade=False)
        if o.chat_mfa is not None and self._chat_settings() is None:
            self._warn("--chat-mfa ignored: the chat is not installed by this run", degrade=False)
        if not o.smtp_options and not (ctx.interactive and self._chat_settings() is not None):
            return
        if self._api_web_settings() is None:
            if o.smtp_options:
                raise UsageError(
                    "--smtp-* configure the console's outgoing mail: the console is not installed",
                    hint="install without --no-web, or drop the --smtp-* options",
                )
            return
        try:
            api = _lazy(
                SMTP_MODULE,
                "load_smtp_settings",
                "parse_smtp_settings",
                "save_smtp_settings",
                "set_smtp_password",
                "smtp_password_file",
            )
        except ImportError as exc:
            self._warn(f"SMTP settings module unavailable ({exc}); configure it later in the "
                       "console", degrade=o.smtp_options)  # fmt: skip
            return
        current = api[0](ctx.paths.etc)
        values: dict[str, Any] = {}
        if o.smtp_options:
            values = {"host": o.smtp_host, "port": o.smtp_port, "security": o.smtp_security,
                      "username": o.smtp_user, "from_address": o.smtp_from}  # fmt: skip
        elif not current.enabled:
            values = self._ask_smtp()
            if not values:
                ctx.console.skip(
                    "no SMTP relay: invitation and reset links are shown to the admin "
                    "(configure it later in the console, /admin/smtp)"
                )
                return
        else:
            return  # already configured: left as is
        data = current.model_dump(mode="json")
        data.update({k: v for k, v in values.items() if v is not None})
        if o.smtp_port is None and o.smtp_security == "tls" and data["port"] == 587:
            data["port"] = 465
        data["enabled"] = True
        try:
            self.state.smtp_settings = api[1](data, source="--smtp-* options")
        except LocalAIError as exc:
            raise UsageError(exc.message, hint=exc.hint) from exc
        if o.smtp_password_file is not None:
            self.state.smtp_password = _read_secret_file(
                o.smtp_password_file, "--smtp-password-file"
            )
        self.state.smtp_api = api

    def _ask_smtp(self) -> dict[str, Any]:
        host = self.ask(
            "SMTP relay to e-mail chat invitations and password resets (host, empty = none): "
        ).strip()
        if not host:
            return {}
        security = self.ask("Security: starttls | tls | none [starttls]: ").strip() or "starttls"
        if security not in SMTP_SECURITY:
            raise UsageError(f"SMTP security must be one of {', '.join(SMTP_SECURITY)}")
        default_port = 465 if security == "tls" else 587
        port_text = self.ask(f"SMTP port [{default_port}]: ").strip()
        if port_text and not port_text.isdigit():
            raise UsageError(f"invalid SMTP port: {port_text!r}")
        sender = self.ask("Sender address (From): ").strip()
        user = self.ask("SMTP user name (empty = no authentication): ").strip()
        if user:
            self.ctx.console.info(
                "the SMTP password is set in the console (/admin/smtp) or with "
                "--smtp-password-file (never on a command line)"
            )
        return {"host": host, "security": security, "port": int(port_text or default_port),
                "from_address": sender, "username": user}  # fmt: skip

    def _apply_smtp(self, tx: Transaction) -> None:
        api, settings = self.state.smtp_api, self.state.smtp_settings
        if api is None or settings is None:
            return
        ctx, etc = self.ctx, self.ctx.paths.etc
        server = ctx.settings.server
        ctx.console.step("outgoing mail (SMTP)")
        api[2](tx, etc, settings)
        if not ctx.dry_run:
            self._chown(etc / "smtp.yaml", "root", server.service_group)
        if self.state.smtp_password is not None:
            api[3](tx, etc, self.state.smtp_password)
            path = Path(api[4](etc))
            if not ctx.dry_run:
                # Read by the console (service account), which sends the mails.
                self._chown(path.parent, server.service_user, server.service_group)
                self._chown(path, server.service_user, server.service_group)

    def _ask_chat_frontend(self) -> str | None:
        lines = ["Web chat for end users (chat accounts are managed in the web console):"]
        for index, (name, text) in enumerate(CHAT_CHOICES, start=1):
            lines.append(f"  {index}) {name:<10} {text}")
        self.ctx.console.info("\n".join(lines))
        names = [name for name, _ in CHAT_CHOICES]
        while True:
            answer = self.ask("Chat front end [1]: ").strip().lower() or "1"
            if answer.isdigit() and 1 <= int(answer) <= len(names):
                answer = names[int(answer) - 1]
            if answer in names:
                return None if answer == "none" else answer
            self.ctx.console.warn(f"answer 1-{len(names)} or one of: {', '.join(names)}")

    def _ask_chat_port(self, default: int) -> int:
        while True:
            answer = self.ask(f"HTTPS port of the chat [{default}]: ").strip()
            if not answer:
                return default
            if answer.isdigit() and 1 <= int(answer) <= 65535:
                return int(answer)
            self.ctx.console.warn("a TCP port number (1-65535) is expected")

    def _monitoring_plan(self) -> None:
        mon = self.ctx.settings.monitoring
        if self.options.no_monitoring or not mon.enabled or mon.stack == "none":
            self.ctx.console.skip("monitoring stack disabled")
            return
        try:
            api = _lazy(
                "local_ai_infra.monitoring.stack",
                "plan_monitoring_stack",
                "install_monitoring_stack",
                "verify_monitoring_stack",
            )
        except ImportError as exc:
            self._warn(f"monitoring module unavailable ({exc}); not installed")
            return
        self.state.monitoring_api = api
        components = list(api[0](self.ctx, self.state.inventory_dict))
        wanted = self.options.monitoring_components
        if wanted:
            known = {str(c.name) for c in components}
            unknown = sorted(set(wanted) - known)
            if unknown:
                raise UsageError(
                    f"unknown monitoring component(s): {', '.join(unknown)}",
                    hint=f"available: {', '.join(sorted(known))}",
                )
            components = [c for c in components if str(c.name) in wanted]
        self.state.monitoring = components

    # -- desired configuration ------------------------------------------------------------------
    def _desired_settings(self) -> Settings:
        data = self.ctx.settings.model_dump(mode="json")
        active = {r.settings_key for r in self.state.runtimes}
        for runtime in runtime_names():
            key = get_runtime(runtime).settings_key
            data["runtimes"][key]["enabled"] = key in active
        data["runtimes"]["default"] = self.state.runtimes[0].name
        data["models"]["selected"] = [
            s.model_dump(mode="json", exclude_none=True) for s in self.state.selections
        ]
        if self.options.expose_lan:
            data["server"]["allow_lan"] = True
            data["server"]["bind_address"] = "0.0.0.0"  # noqa: S104 - explicit operator opt-in
        try:
            return Settings.model_validate(data)
        except ValidationError as exc:
            raise ConfigError(f"invalid resulting configuration: {exc}") from exc

    def render_config(self, desired: Settings) -> str:
        data = desired.model_dump(mode="json", exclude_defaults=True)
        if desired.chat.enabled:
            # Written even when equal to the defaults: the installer's choice stays explicit
            # (a future default never switches an installed chat to another front end).
            data["chat"].update(
                {"frontend": desired.chat.frontend, "public_port": desired.chat.public_port}
            )
        body = yaml.safe_dump(data, sort_keys=True)
        return (
            "# /etc/local-ai/config.yaml - written by 'local-ai install'.\n"
            "# Values equal to the packaged defaults are omitted. You may edit this file;\n"
            "# 'local-ai install' leaves it alone while its effective settings match.\n" + body
        )

    # -- stage 2b: plan -------------------------------------------------------------------------
    def stage_plan(self) -> None:
        ctx = self.ctx
        steps: list[PlannedStep] = []
        server = ctx.settings.server
        steps += self._plan_packages()
        steps += self._plan_gpu_driver()
        steps.append(
            PlannedStep(
                "user", f"{server.service_user}:{server.service_group}", "ensure", "system account"
            )
        )
        for path, mode in self._directories():
            steps.append(PlannedStep("directory", str(path), "ensure", f"mode {mode:o}"))
        steps.append(PlannedStep("file", str(ctx.paths.config_file), "write", "0640"))
        steps.append(
            PlannedStep("token", str(self.token_file()), "ensure", "0600, value never printed")
        )
        if self.state.api_front:
            api = ctx.settings.api_front
            public = (
                f"TLS {server.api_port} via Caddy"
                if self._api_web_settings() is not None
                else "loopback only (no Caddy: --no-web)"
            )
            steps.append(
                PlannedStep(
                    "unit", API_UNIT, "write+start", f"{api.bind}:{api.internal_port}; {public}"
                )
            )
        for item in self.state.tuning_selected:
            steps.append(
                PlannedStep(
                    "tuning",
                    _label(item, "id", "name", "title"),
                    "apply",
                    _label(item, "title", "description", "detail", "reason")
                    + (" (reboot required)" if getattr(item, "requires_reboot", False) else ""),
                )
            )
        for runtime in self.state.runtimes:
            steps += runtime.plan(
                ctx, self.state.desired or ctx.settings, self.state.inventory_dict
            )
            if runtime.profile_args or runtime.profile_env:
                env = " ".join(f"{k}={v}" for k, v in sorted(runtime.profile_env.items()))
                steps.append(
                    PlannedStep(
                        "profile",
                        runtime.name,
                        "use",
                        f"args: {' '.join(runtime.profile_args) or '-'}; env: {env or '-'}",
                    )
                )
        for selection in self.state.selections:
            steps.append(
                PlannedStep(
                    "model",
                    selection.id,
                    "install",
                    f"runtime {self._runtime_for(selection).name}; {self._model_size(selection)}",
                )
            )
        for comp in self.state.monitoring:
            steps.append(
                PlannedStep(
                    "monitoring",
                    f"{comp.name} {getattr(comp, 'version', None) or ''}".strip(),
                    str(getattr(comp, "method", "install")),
                    f"port {getattr(comp, 'port', '-')}; {getattr(comp, 'reason', '')}".strip("; "),
                )
            )
        if self.state.web_api is not None:
            for item in self.state.web_api[1](ctx, self.state.web_answers):
                steps.append(
                    PlannedStep(
                        "web", _label(item, "name"), "install", str(getattr(item, "detail", ""))
                    )
                )
        steps += self._plan_time()
        steps += self._plan_chat()
        steps += self._plan_scan_timer()
        steps += self._plan_component_units()
        steps += self._plan_updates()
        smtp = self.state.smtp_settings
        if smtp is not None:
            password = "file 0600" if self.state.smtp_password is not None else "unchanged"
            steps.append(PlannedStep("smtp", f"{smtp.host}:{smtp.port}", "configure",
                                     f"{smtp.security}, from {smtp.from_address or '-'}, "
                                     f"password {password}"))  # fmt: skip
        guard = self.state.ssh_guard_plan
        if guard is not None:
            steps.append(PlannedStep("ssh-guard", "fail2ban sshd jail", "configure",
                                     guard.summary()))  # fmt: skip
        firewall = self.state.firewall_plan
        if firewall is not None:
            for port, service, action, sources, reason in firewall.rows():
                steps.append(PlannedStep("firewall", f"{port} {service}", action,
                                         f"{sources}; {reason}"))  # fmt: skip
            steps.append(
                PlannedStep(
                    "firewall",
                    firewall.backend,
                    "skip" if firewall.skipped else "apply",
                    firewall.summary(),
                )
            )
        if self.options.expose_lan:
            steps.append(
                PlannedStep(
                    "exposure",
                    f"0.0.0.0:{server.api_port}",
                    "LAN",
                    "API front only; runtimes stay on loopback",
                )
            )
        self.report.plan = steps
        ctx.console.table(
            "Installation plan",
            ("Category", "Item", "Action", "Detail"),
            [(s.category, s.item, s.action, s.detail) for s in steps],
        )
        if self.options.expose_lan:
            ctx.confirm(
                f"Expose the authenticated API front on all interfaces (port {server.api_port})? "
                "Make sure a firewall restricts who can reach it",
                critical=True,
            )
        gpu = self.state.gpu_plan
        if gpu is not None and gpu.replaces:
            ctx.confirm(
                "Remove the installed NVIDIA driver packages "
                f"{', '.join(gpu.remove_set)} and install {', '.join(gpu.packages)}? "
                "The GPU is unusable until the reboot",
                critical=True,
            )
        ctx.confirm("Apply this installation plan?")

    def _plan_chat(self) -> list[PlannedStep]:
        chat, plan = self._chat_settings(), self.state.chat_plan
        if chat is None or plan is None:
            return []
        steps = [
            PlannedStep(
                "chat",
                str(plan.frontend),
                "install",
                f"https port {chat.public_port} via Caddy; login by local-ai-chat "
                f"({chat.bind}:{chat.internal_port})",
            )
        ]
        for step in plan.steps:
            steps.append(PlannedStep("chat", str(step.description), "ensure", str(step.detail)))
        return steps

    def _scan_schedule(self) -> str | None:
        """Schedule of the vulnerability scan timer; None = leave the timer alone."""
        if self.options.no_security_scan_timer:
            return None
        try:
            (present,) = _lazy(SCAN_TIMER_MODULE, "security_module_present")
        except ImportError:
            return None
        if not present():
            return None
        desired = self.state.desired or self.ctx.settings
        return str(desired.security.scan_schedule)

    def _plan_scan_timer(self) -> list[PlannedStep]:
        schedule = self._scan_schedule()
        if schedule is None:
            return []
        (timer,) = _lazy(SCAN_TIMER_MODULE, "SCAN_TIMER")
        if schedule == "off":
            return [PlannedStep("unit", str(timer), "remove", "security.scan_schedule: off")]
        return [
            PlannedStep(
                "unit",
                str(timer),
                "write+enable",
                f"{schedule} vulnerability scan as {self.ctx.settings.server.service_user} "
                "(CVE alert e-mails when SMTP is configured)",
            )
        ]

    def _apply_scan_timer(self, tx: Transaction) -> None:
        if self.options.no_security_scan_timer:
            self.ctx.console.skip("vulnerability scan timer skipped (--no-security-scan-timer)")
            return
        schedule = self._scan_schedule()
        if schedule is None:
            self.ctx.console.verbose("security module absent: no vulnerability scan timer")
            return
        install, remove = _lazy(SCAN_TIMER_MODULE, "install_scan_timer", "remove_scan_timer")
        if schedule == "off":
            if remove(self.ctx, tx):
                self.ctx.console.ok("vulnerability scan timer removed (scan_schedule: off)")
            return
        self.ctx.console.step(f"vulnerability scan timer ({schedule})")
        install(self.ctx, tx, schedule)
        self.report.components["security-scan"] = schedule

    def _plan_component_units(self) -> list[PlannedStep]:
        """Model/component update units (``components/timer.py``); absent module = none."""
        try:
            check, timer = _lazy(COMPONENTS_TIMER_MODULE, "CHECK_UNIT", "CHECK_TIMER")
        except ImportError:
            return []
        desired = self.state.desired or self.ctx.settings
        enabled = bool(desired.components.check.enabled)
        user = self.ctx.settings.server.service_user
        return [
            PlannedStep(
                "unit",
                f"{timer}, {check}",
                "write+enable" if enabled else "write",
                f"daily read-only update check as {user}"
                + ("" if enabled else " (components.check.enabled: false)"),
            ),
            PlannedStep(
                "unit",
                "local-ai-component-update.service",
                "write",
                "root oneshot started by the console (one reviewed update at a time)",
            ),
        ]

    def _apply_component_units(self, tx: Transaction) -> None:
        try:
            (install,) = _lazy(COMPONENTS_TIMER_MODULE, "install_units")
        except ImportError as exc:
            self.ctx.console.verbose(f"component update units unavailable: {exc}")
            return
        self.ctx.console.step("model and component update units")
        result = install(self.ctx, tx)
        self.report.components["component-check"] = "enabled" if result else "installed"

    def _plan_packages(self) -> list[PlannedStep]:
        if self.options.skip_packages:
            self.ctx.console.skip("system packages skipped (--skip-packages)")
            return []
        distro = _required(self.state.distro, "distribution")
        logical = list(BASE_PACKAGES)
        for runtime in self.state.runtimes:
            logical += [p for p in runtime.required_packages(self.ctx) if p not in logical]
        # Disk-health exporter needs smartctl/nvme from the distribution (dependencies.md §2).
        if any("smartctl" in str(getattr(c, "name", "")) for c in self.state.monitoring or []):
            logical += [p for p in ("smartmontools", "nvme-cli") if p not in logical]
        # SSH brute-force protection (planned in the questions stage, before this list).
        if self.state.ssh_guard_plan is not None and "fail2ban" not in logical:
            logical.append("fail2ban")
        self.state.packages = logical
        manager = package_manager_for(self.ctx.cmd, distro)
        missing = manager.missing(logical)
        return [PlannedStep("package", name, "install", manager.name) for name in missing] or [
            PlannedStep("package", ", ".join(logical), "unchanged", "already installed")
        ]

    def _model_size(self, selection: Any) -> str:
        catalog = self.state.catalog
        entry = None
        getter = getattr(catalog, "get", None)
        if callable(getter):
            entry = getter(selection.id)
        for attr in ("download_size", "size_bytes", "total_size"):
            value = getattr(entry, attr, None)
            if isinstance(value, int) and value > 0:
                return f"{value / 2**30:.1f} GiB"
        return "size: see 'local-ai models show'"

    def _runtime_for(self, selection: Any) -> Runtime:
        wanted = getattr(selection, "runtime", None)
        for runtime in self.state.runtimes:
            if wanted and get_runtime(wanted).name == runtime.name:
                return runtime
        return self.state.runtimes[0]

    def token_file(self) -> Path:
        return self.ctx.paths.etc / "tokens" / "api.token"

    def _directories(self) -> list[tuple[Path, int]]:
        p = self.ctx.paths
        dirs = [
            # 0751 root:<service group>: "others" may traverse (not list) so that the Caddy
            # account (local-ai-caddy, not in the service group: it must not read the tokens)
            # reaches /etc/local-ai/caddy/. Every subdirectory keeps its own mode (tokens 0750,
            # secrets 0750, web 0700) and config.yaml stays 0640.
            (p.etc, ETC_MODE),
            # 0750 root:<service group>: the API front and the console (service account) read
            # api-tokens.json and api.token (0640); other secrets stay 0600 root-only.
            (p.etc / "tokens", 0o750),
            # 0750 <service user>:<service group>: the console writes write-only integration
            # secrets here (SMTP password, NVD key...), each file 0600.
            (p.state, 0o750),
            (p.models, 0o750),
            (p.logs, LOGS_MODE),
            # Console transactions journal their actions next to root's (sticky: no
            # tampering with root's records).
            (p.journal, JOURNAL_MODE),
            # Host tuning state (applied.json): written by root, read by the console.
            (p.state / "tuning", 0o750),
            (p.cache, 0o750),
            *((d, 0o750) for d in self._service_dirs()),
            (p.opt, 0o755),
        ]
        dirs += [(p.state / "runtime-cache" / r.name, 0o750) for r in self.state.runtimes]
        return dirs

    # -- stage 3: apply -------------------------------------------------------------------------
    def stage_apply(self) -> None:
        ctx, tx = self.ctx, _required(self.tx, "transaction")
        hooks = systemd.UnitRollback(ctx, tx)
        self._apply_packages()
        self._apply_gpu_driver(tx)
        self._apply_account(tx)
        self._apply_directories(tx)
        self._apply_config(tx)
        self._apply_time(tx)
        self._apply_token(tx)
        if self.state.api_front:
            self._apply_api_front(tx)
        if self.state.tuning_api is not None and self.state.tuning_selected:
            ctx.console.step("host optimizations")
            self.state.tuning_api[2](ctx, tx, self.state.tuning_selected)
        for runtime in self.state.runtimes:
            ctx.console.step(f"runtime {runtime.name}: install")
            runtime.install(ctx, tx)
        self._apply_models()
        for runtime in self.state.runtimes:
            ctx.console.step(f"runtime {runtime.name}: configure and start")
            runtime.configure(ctx, tx, self.state.served.get(runtime.name, []), hooks=hooks)
        if self.state.monitoring_api is not None and self.state.monitoring:
            ctx.console.step("monitoring and logging stack")
            self.state.monitoring_api[1](
                ctx,
                tx,
                self.state.monitoring,
                allow_unverified=self.options.allow_unverified_download,
            )
        if self.state.web_api is not None:
            ctx.console.step("web administration console")
            self.state.web_api[2](ctx, tx, self.state.web_answers)
        chat = self._chat_settings()
        if self.state.chat_api is not None and chat is not None:
            # After the console (Caddy exists), before the firewall (last step).
            ctx.console.step(f"web chat ({chat.frontend})")
            self.state.chat_api[1](ctx, tx, self.state.chat_plan, chat, self.state.chat_web)
        self._apply_smtp(tx)
        self._apply_scan_timer(tx)
        self._apply_component_units(tx)
        self._apply_updates(tx)
        self._restart_on_new_code(tx)
        self._reload_caddy_for_api(tx)
        self._apply_ssh_guard(tx)
        hooks.discard_if_alone()
        self._apply_firewall()

    def _restart_on_new_code(self, tx: Transaction) -> None:
        """Restart local-ai's own Python services when the installed wheel changed.

        The documented upgrade is ``pip install`` of the new wheel, then ``local-ai install``.
        A unit whose file is unchanged is not restarted by its step, so the chat service
        (or the API front, the console, the metrics agent) kept serving the previous code
        until a reboot. The build fingerprint is the wheel's RECORD (file hashes): it also
        changes between two builds of the same development version."""
        ctx = self.ctx
        marker = ctx.paths.state / "tool-build.json"
        build = tool_build()
        previous: dict[str, Any] = {}
        if marker.exists():
            try:
                previous = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                previous = {}
        if previous.get("build") == build["build"]:
            return
        # No marker: an installation made by an earlier release (or a first install, whose
        # services were just started by their own steps): running ones are restarted too.
        if systemd.systemd_available(ctx):
            for unit in TOOL_UNITS:
                if not (ctx.paths.systemd_units / unit).exists():
                    continue  # not installed (--no-api-front, no chat, ...)
                res = ctx.cmd.run(["systemctl", "is-active", unit], mutating=False, check=False)
                if res.stdout.strip() == "active":
                    tx.run(
                        ["systemctl", "restart", unit],
                        description=f"restart {unit} (local-ai {build['version']} installed)",
                        hint=f"journalctl -u {unit} -e",
                    )
        tx.write_file(marker, (json.dumps(build, indent=2) + "\n").encode(), mode=0o644)

    def _apply_firewall(self) -> None:
        """Last step of stage 3: own operation + timed rollback (never undoes the install)."""
        plan = self.state.firewall_plan
        if plan is None:
            return
        (apply_firewall,) = _lazy("local_ai_infra.firewall", "apply_firewall")
        self.ctx.console.step("host firewall")
        try:
            self.state.firewall_result = apply_firewall(
                self.ctx, plan, enable_manager=bool(self.ctx.interactive), ask=False
            )
        except LocalAIError as exc:
            self._warn(f"firewall rules not applied: {exc.message}")

    def _apply_packages(self) -> None:
        if self.options.skip_packages or not self.state.packages:
            return
        manager = package_manager_for(self.ctx.cmd, _required(self.state.distro, "distribution"))
        installed = manager.install(self.state.packages)
        if installed:
            self.ctx.console.ok(f"packages installed: {', '.join(installed)}")
            # Packages are not removed on rollback (shared with the rest of the system).
            self.report.components["packages"] = ", ".join(installed)

    def _apply_account(self, tx: Transaction) -> None:
        server = self.ctx.settings.server
        user, group = server.service_user, server.service_group
        run = self.ctx.cmd.run
        if not run(["getent", "group", group], mutating=False, check=False).ok and group != user:
            tx.run(["groupadd", "--system", group], undo=["groupdel", group])
        if run(["getent", "passwd", user], mutating=False, check=False).ok:
            self.ctx.console.verbose(f"unchanged: user {user}")
            return
        argv = ["useradd", "--system", "--no-create-home", "--home-dir", str(self.ctx.paths.state),
                "--shell", "/usr/sbin/nologin"]  # fmt: skip
        argv += ["--user-group"] if group == user else ["--gid", group]
        tx.run([*argv, user], undo=["userdel", user], description=f"create system user {user}")

    def _service_dirs(self) -> tuple[Path, ...]:
        """Directories the console (service account) writes into: secrets, and the
        vulnerability scan's reports/alert state and feed cache (console scan and timer)."""
        p = self.ctx.paths
        return (p.etc / "secrets", p.etc / "security", p.state / "security",
                p.cache / "security", p.state / "web",
                # The console's "Refresh catalog" job rewrites catalog.json (temp + rename).
                p.state / "catalog")  # fmt: skip

    def _apply_directories(self, tx: Transaction) -> None:
        server = self.ctx.settings.server
        tokens = self.ctx.paths.etc / "tokens"
        service_dirs = self._service_dirs()
        for path, mode in self._directories():
            created = tx.mkdir(path, mode=mode)
            service = "runtime-cache" in path.parts or path in service_dirs
            owner = server.service_user if service else "root"
            group = server.service_group if mode & 0o070 else "root"
            if created and not self.ctx.dry_run:
                self._chown(path, owner, group)
            elif (
                path
                in (
                    tokens,
                    self.ctx.paths.etc,
                    self.ctx.paths.logs,
                    self.ctx.paths.journal,
                    self.ctx.paths.state / "tuning",
                )
                or path in service_dirs
            ) and path.is_dir():
                self._fix_mode(tx, path, mode, group, owner=owner)
        self._own_scan_dirs(tx)
        for state_file in CONSOLE_READABLE:
            self._console_readable(tx, self.ctx.paths.state / state_file)

    def _console_readable(self, tx: Transaction, path: Path) -> None:
        """A root-written state file the console reads gets the service group (the Models
        and GPU tuning pages answered "Permission denied" when root:root).

        New writes inherit the directory's group (``inherit_owner``); a file written by an
        earlier release is regrouped here (journaled)."""
        group = self.ctx.settings.server.service_group
        if self.ctx.dry_run or not path.is_file():
            return
        if self.ctx.paths.root != Path("/") or not self.ctx.is_root():
            return
        import grp  # noqa: PLC0415 - POSIX only

        st = path.stat()
        try:
            current = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            current = str(st.st_gid)
        if current != group:
            tx.run(
                ["chgrp", group, str(path)],
                undo=["chgrp", str(st.st_gid), str(path)],
                description=f"{path} readable by the console",
            )

    def _own_scan_dirs(self, tx: Transaction) -> None:
        """Upgrade path: scan reports, alert state and feed cache written by a root CLI scan
        become the service account's (the console and the scan timer run as that account)."""
        if self.ctx.dry_run or self.ctx.paths.root != Path("/") or not self.ctx.is_root():
            return
        server = self.ctx.settings.server
        for path in (self.ctx.paths.state / "security", self.ctx.paths.cache / "security"):
            if not path.is_dir():
                continue
            if all(_owner(p) == server.service_user for p in (path, *path.rglob("*"))):
                continue
            tx.run(
                ["chown", "-R", "--no-dereference", f"{server.service_user}:{server.service_group}",
                 str(path)],
                description=f"{path} owned by the service account (vulnerability scans)",
            )  # fmt: skip

    def _fix_mode(
        self, tx: Transaction, path: Path, mode: int, group: str, *, owner: str = "root"
    ) -> None:
        """Upgrade path: an existing directory gets ``mode`` and ``owner:group`` (journaled,
        undoable). The owner is checked even when the mode is right: a directory created
        root:root by an earlier release kept its group (catalog: the console could not read
        it)."""
        st = path.stat()
        current = st.st_mode & 0o7777
        if current == mode:
            if not self._owned_by(st, owner, group):
                if self.ctx.dry_run:
                    self.ctx.console.dry(f"would chown {owner}:{group} {path}")
                    return
                before = (st.st_uid, st.st_gid)
                self._chown(path, owner, group)
                tx.on_rollback(f"chown {path}", lambda: os.chown(path, *before))
                self.ctx.console.ok(f"{path}: owner -> {owner}:{group}")
            return
        if self.ctx.dry_run:
            self.ctx.console.dry(f"would chmod {mode:o} {path} (was {current:o})")
            return
        os.chmod(path, mode)
        tx.on_rollback(f"chmod {current:o} {path}", lambda: os.chmod(path, current))
        self._chown(path, owner, group)
        self.ctx.console.ok(f"{path}: mode {current:o} -> {mode:o}")

    def _owned_by(self, st: os.stat_result, owner: str, group: str) -> bool:
        if self.ctx.paths.root != Path("/") or not self.ctx.is_root():
            return True  # relocated test trees: ownership is not managed
        import grp  # noqa: PLC0415 - POSIX only
        import pwd  # noqa: PLC0415

        try:
            return (
                pwd.getpwuid(st.st_uid).pw_name == owner
                and grp.getgrgid(st.st_gid).gr_name == group
            )
        except KeyError:
            return False

    def _chown(self, path: Path, user: str, group: str) -> None:
        if self.ctx.paths.root != Path("/") or not self.ctx.is_root():
            self.ctx.console.debug(f"chown {user}:{group} {path} skipped (relocated root)")
            return
        shutil.chown(path, user, group)

    def _apply_config(self, tx: Transaction) -> None:
        desired = _required(self.state.desired, "desired settings")
        path = self.ctx.paths.config_file
        if path.exists():
            try:
                current = load_settings(path, environ={})
            except ConfigError as exc:
                raise ConfigError(
                    f"{path} is invalid: {exc.message}", hint="fix it or move it away"
                ) from exc
            if current == desired:
                self.ctx.console.verbose(f"unchanged: {path} (effective settings match)")
                return
        tx.write_file(path, self.render_config(desired).encode(), mode=0o640)
        if not self.ctx.dry_run:
            self._chown(path, "root", self.ctx.settings.server.service_group)

    def _apply_token(self, tx: Transaction) -> None:
        path = self.token_file()
        self.report.token_file = str(path)
        if not self.ctx.settings.security.require_token:
            self._warn("security.require_token is false: runtimes accept unauthenticated calls")
            return
        if path.exists():
            self.ctx.console.verbose(f"unchanged: token {path}")
            return
        token = TOKEN_PREFIX + secrets.token_urlsafe(self.ctx.settings.security.token_bytes)
        # 0640 root:<service group>: read by the console; runtimes and the API front get it
        # through systemd LoadCredential=.
        if tx.write_file(path, (token + "\n").encode(), mode=0o640) and not self.ctx.dry_run:
            self._chown(path, "root", self.ctx.settings.server.service_group)
            self.ctx.console.ok(f"API token written to {path} (value not shown)")

    def render_api_unit(self) -> str:
        """``systemd/local-ai-api.service`` with the configured service account."""
        server = self.ctx.settings.server
        text = (systemd.templates_dir() / API_UNIT).read_text(encoding="utf-8")
        user = systemd.safe_token(server.service_user, "service user")
        group = systemd.safe_token(server.service_group, "service group")
        return text.replace("\nUser=local-ai\n", f"\nUser={user}\n").replace(
            "\nGroup=local-ai\n", f"\nGroup={group}\n"
        )

    def _apply_api_front(self, tx: Transaction) -> None:
        ctx = self.ctx
        ctx.console.step("authenticated API front")
        unit_changed = tx.write_file(
            systemd.unit_path(ctx, API_UNIT), self.render_api_unit().encode(), mode=0o644
        )
        if unit_changed:
            systemd.daemon_reload(tx)
        result = systemd.activate(ctx, tx, API_UNIT, changed=unit_changed)
        systemd.report(ctx, API_UNIT, result)
        web = self._api_web_settings()
        if web is None:
            self._warn(
                f"API front on loopback only ({ctx.settings.api_front.bind}:"
                f"{ctx.settings.api_front.internal_port}): no Caddy to publish port "
                f"{ctx.settings.server.api_port} with TLS (install the console to publish it)",
                degrade=False,
            )
            return
        (layout_cls,) = _lazy("local_ai_infra.webadmin.caddy", "CaddyLayout")
        (render_site,) = _lazy("local_ai_infra.apifront.caddy", "render_site_block")
        site = Path(layout_cls.from_ctx(ctx).confd) / "api-front.caddy"  # type: ignore[attr-defined]
        text = render_site(web, ctx.settings.api_front, ctx.settings.server.api_port)
        tx.mkdir(site.parent, mode=0o755)
        self.state.api_site = site
        self.state.api_site_changed = tx.write_file(site, text.encode(), mode=0o644)

    def _reload_caddy_for_api(self, tx: Transaction) -> None:
        """Caddy picks up a new or changed API site (after the console step created Caddy)."""
        if not self.state.api_site_changed:
            return
        (caddy_unit,) = _lazy("local_ai_infra.webadmin.units", "CADDY_UNIT")
        tx.run(
            ["systemctl", "reload-or-restart", str(caddy_unit)],
            description=f"reload {caddy_unit} (API site)",
            hint=f"journalctl -u {caddy_unit} -e",
        )

    def _apply_models(self) -> None:
        if not self.state.selections:
            return
        try:
            (install_model,) = _lazy("local_ai_infra.models", "install_model")
        except ImportError as exc:
            raise UsageError(f"model installation unavailable ({exc})") from exc
        for selection in self.state.selections:
            runtime = self._runtime_for(selection)
            self.ctx.console.step(f"model {selection.id} -> {runtime.name}")
            extra: dict[str, Any] = {}
            revision = self._model_revision(selection.id)
            if revision:  # reviewed pin (components.model_revisions), set by the console
                extra["revision"] = revision
            installed = _installed_view(
                install_model(
                    self.ctx,
                    selection.id,
                    quantization=getattr(selection, "quantization", None),
                    **extra,
                ),
                selection.id,
            )
            if installed is None:  # dry-run: the models module printed its plan
                continue
            served = ServedModel.from_installed(
                installed,
                getattr(selection, "alias", None),
                getattr(selection, "context_length", None),
            )
            self.state.served.setdefault(runtime.name, []).append(served)

    def _model_revision(self, model_id: str) -> str | None:
        desired = self.state.desired or self.ctx.settings
        components = getattr(desired, "components", None)
        revisions = getattr(components, "model_revisions", None) or {}
        value = revisions.get(model_id)
        return str(value) if value else None

    # -- stage 4: verify ------------------------------------------------------------------------
    def stage_verify(self) -> None:
        ctx = self.ctx
        if ctx.dry_run:
            ctx.console.dry("would verify runtime health, API smoke test and loopback binding")
            return
        failures: list[str] = []
        for runtime in self.state.runtimes:
            failures += self._verify_runtime(runtime)
        if failures:
            raise VerificationError(
                "post-installation checks failed: " + "; ".join(failures),
                hint="see 'journalctl -u <unit> -e' and the operation log; the installation was "
                "rolled back unless --no-rollback was given",
            )
        self._verify_optional()
        self._verify_ssh_guard()

    def _verify_ssh_guard(self) -> None:
        """A jail that did not load is a warning (SSH keeps working, unprotected)."""
        plan = self.state.ssh_guard_plan
        if plan is None:
            return
        from local_ai_infra.firewall.ssh_guard import verify_ssh_guard  # noqa: PLC0415

        for failure in verify_ssh_guard(self.ctx, plan):
            self._warn(f"{failure}: see 'journalctl -u fail2ban -e'")

    def _verify_runtime(self, runtime: Runtime) -> list[str]:
        failures: list[str] = []
        for endpoint in runtime.endpoints(self.ctx):
            url = endpoint.base_url + endpoint.health_path
            health = self._wait_healthy(url)
            if not health.ok:
                failures.append(f"{endpoint.unit}: {url} -> {health.status or health.detail}")
                continue
            self.ctx.console.ok(f"{endpoint.unit}: healthy ({url})")
            token = read_token(endpoint.token_file)
            if endpoint.token_file is not None and token is None:
                failures.append(f"{endpoint.unit}: token file {endpoint.token_file} unreadable")
                continue
            smoke = http_get(endpoint.base_url + endpoint.models_path, token=token, timeout=15.0)
            if not smoke.ok:
                failures.append(f"{endpoint.unit}: GET {endpoint.models_path} -> {smoke.status}")
            else:
                self.ctx.console.ok(f"{endpoint.unit}: API smoke test GET {endpoint.models_path}")
            addresses = listening_addresses(self.ctx, endpoint.port)
            exposed = [a for a in addresses if not is_loopback(a)]
            if not addresses:
                failures.append(f"{endpoint.unit}: nothing listens on port {endpoint.port}")
            elif exposed:
                failures.append(
                    f"{endpoint.unit}: port {endpoint.port} bound to non-loopback {exposed}"
                )
            else:
                self.ctx.console.ok(f"{endpoint.unit}: port {endpoint.port} on loopback only")
            self.report.endpoints.append(endpoint.base_url)
        return failures

    def _wait_healthy(self, url: str) -> Any:
        deadline = self.clock() + self.options.health_timeout
        delay = 1.0
        while True:
            result = http_get(url)
            if result.ok or not result.retryable or self.clock() >= deadline:
                return result
            self.ctx.console.verbose(f"waiting for {url} ({result.status or result.detail})")
            self.sleep(delay)
            delay = min(delay * 2, 15.0)

    def _verify_api_front(self) -> None:
        """``GET /readyz`` on loopback: WARN (exit 14) on failure, never a rollback.

        The runtimes were verified just before; the front only adds authentication and
        routing on top of them, so a front failure must not undo a working runtime and its
        downloaded models. Fix and re-run 'local-ai install' (idempotent)."""
        api = self.ctx.settings.api_front
        host = f"[{api.bind}]" if ":" in api.bind else api.bind
        url = f"http://{host}:{api.internal_port}/readyz"
        result = self._wait_healthy(url)
        if result.ok:
            self.ctx.console.ok(f"{API_UNIT}: ready ({url})")
            self.report.endpoints.append(f"http://{host}:{api.internal_port}")
        else:
            self._warn(f"{API_UNIT}: {url} -> {result.status or result.detail}")

    def _verify_optional(self) -> None:
        """API front, monitoring, web console and tuning checks: WARN (exit 14), no rollback."""
        if self.state.api_front:
            self._verify_api_front()
        self._verify_time()
        self._verify_updates()
        checks: list[Any] = []
        if self.state.monitoring_api is not None and self.state.monitoring:
            # settle: services started seconds ago (Loki 503, targets not scraped yet).
            checks += list(
                self.state.monitoring_api[2](self.ctx, self.state.monitoring, settle=90.0)
            )
        if self.state.web_api is not None:
            checks += list(self.state.web_api[3](self.ctx, self.state.web_answers))
        if self.state.tuning_api is not None and self.state.tuning_selected:
            checks += list(self.state.tuning_api[3](self.ctx, self.state.tuning_selected))
        chat = self._chat_settings()
        if self.state.chat_api is not None and chat is not None:
            for check in self.state.chat_api[2](self.ctx, self.state.chat_plan, chat):
                name = f"chat {_label(check, 'name')}"
                if getattr(check, "ok", False):
                    self.ctx.console.ok(f"{name}: {getattr(check, 'detail', '') or 'ok'}")
                else:  # WARN-level checks are reported without degrading the exit code
                    self._warn(
                        f"{name}: {getattr(check, 'detail', '') or 'failed'}",
                        degrade=not getattr(check, "warning", False),
                    )
        for check in checks:
            name = _label(check, "name", "id")
            if getattr(check, "ok", False):
                self.ctx.console.ok(f"{name}: {getattr(check, 'detail', 'ok')}")
            else:
                self._warn(f"{name}: {getattr(check, 'detail', 'failed')}")
        self._export_local_ca()

    def _export_local_ca(self) -> None:
        """Public copy of Caddy's local CA (``tls_mode: internal``) for the workstations.

        After the console checks (Caddy has created its CA at its first start). Never
        fatal: a missing CA or an error is a warning (the certificate check timer retries)."""
        if self.state.web_api is None or self.ctx.dry_run:
            return
        try:
            (export,) = _lazy(LOCAL_CA_MODULE, "export_for_console")
            result = export(self.ctx)
        except ImportError as exc:
            self.ctx.console.verbose(f"local CA export unavailable: {exc}")
            return
        except (LocalAIError, OSError) as exc:
            self._warn(f"local CA not exported: {exc}", degrade=False)
            return
        if result.status in ("written", "unchanged"):
            self.state.local_ca = result
            self.ctx.console.ok(f"local CA published: {result.path} ({result.fingerprint})")
        elif result.status == "skipped":
            self.ctx.console.verbose(f"local CA not exported: {result.detail}")
        else:  # missing | error
            self._warn(f"local CA not exported ({result.status}): {result.detail}",
                       degrade=False)  # fmt: skip

    # -- stage 5: summary -------------------------------------------------------------------------
    def stage_summary(self) -> None:
        ctx, report = self.ctx, self.report
        for runtime in self.state.runtimes:
            report.components[runtime.name] = runtime.pinned_version
        for comp in self.state.monitoring:
            report.components[str(comp.name)] = str(getattr(comp, "version", None) or "")
        chat_url, users_hint = self._chat_urls()
        if chat_url is not None:
            report.components["chat"] = str(self.state.chat_plan.frontend)
        report.requires_reboot = [
            _label(t, "id", "name") for t in self.state.tuning_selected
            if getattr(t, "requires_reboot", False)
        ]  # fmt: skip
        if self.state.gpu_reboot:
            report.requires_reboot.append("GPU driver")
        if not report.endpoints:
            report.endpoints = [ep.base_url for r in self.state.runtimes for ep in r.endpoints(ctx)]
        ctx.console.kv(
            "Installation summary",
            {
                "result": "dry-run (nothing changed)"
                if ctx.dry_run
                else ("changed" if report.changed else "unchanged"),
                "components": [f"{k} {v}".strip() for k, v in report.components.items()],
                "endpoints (loopback)": report.endpoints,
                "API token file": report.token_file,
                "web chat": chat_url or "not installed",
                "operation log": report.log_file,
                "journal op-id": report.op_id if report.changed else None,
                "warnings": len(report.warnings),
                "local CA (workstations)": (
                    f"{self.state.local_ca.path} SHA-256 {self.state.local_ca.fingerprint}"
                    if self.state.local_ca is not None
                    else None
                ),
                "firewall": self.state.firewall_plan.summary()
                if self.state.firewall_plan is not None
                else "not managed (--no-firewall)",
                "SSH guard": self.state.ssh_guard_plan.summary()
                if self.state.ssh_guard_plan is not None
                else "not managed",
                "reboot required for": report.requires_reboot,
            },
        )
        if report.changed:
            ctx.console.info(f"undo this installation with: local-ai rollback {report.op_id}")
        firewall = self.state.firewall_result
        if firewall is not None and firewall.applied:
            ctx.console.warn(
                f"firewall NOT CONFIRMED: from a NEW SSH connection, before {firewall.deadline}, "
                f"run: {firewall.confirm_command} (otherwise it is rolled back automatically)"
            )
        if report.requires_reboot:
            ctx.console.warn("reboot required to activate: " + ", ".join(report.requires_reboot))
        for line in (self._language_summary(), self._time_summary(), self._updates_summary()):
            if line is not None:
                ctx.console.info(line)
        self._gpu_summary()
        ctx.console.info("next steps: local-ai runtime status; local-ai clients configure <client>")
        if users_hint is not None:
            ctx.console.info(users_hint)
            if self.state.smtp_settings is not None:
                ctx.console.info("SMTP configured: invitations and resets are e-mailed (send a "
                                 "test mail from the console, /admin/smtp)")  # fmt: skip
            else:
                ctx.console.info("no SMTP relay: invitation and reset links are shown to the "
                                 "admin; configure one in the console (/admin/smtp)")  # fmt: skip
            mfa = self._chat_settings().mfa
            ctx.console.info(f"chat two-factor policy: {mfa} (chat.mfa; console: chat users)")
        ctx.console.result(report.to_dict())

    def _chat_urls(self) -> tuple[str | None, str | None]:
        """(chat URL, "create chat users" next step) when the chat is installed by this run."""
        chat, web = self._chat_settings(), self.state.chat_web
        if chat is None or web is None:
            return None, None
        host = web.server_names()[0] if hasattr(web, "server_names") else "localhost"
        console = web.public_url() if hasattr(web, "public_url") else "https://<console>/admin/"
        return chat.public_url(host), (
            f"web chat: create chat users in the console: {console}chat-users "
            "or 'local-ai chat users add'"
        )


def _owner(path: Path) -> str | None:
    try:
        return path.owner()
    except (KeyError, OSError):
        return None


def _read_secret_file(path: Path, flag: str) -> str:
    """First line of a secret file (never printed)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"{flag}: cannot read {path}: {exc.strerror}") from exc
    value = text.splitlines()[0].strip() if text.strip() else ""
    if not value:
        raise UsageError(f"{flag}: {path} is empty")
    return value


_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
DEFAULT_LANGUAGE_FALLBACK = "en"
FALLBACK_LANGUAGES: tuple[str, ...] = (
    "en", "fr", "es", "pt", "it", "nl", "de", "zh-Hant", "ru", "ja", "ko", "id",
)  # fmt: skip
FALLBACK_LANGUAGE_NAMES: dict[str, str] = {
    "en": "English", "fr": "Français", "es": "Español", "pt": "Português",
    "it": "Italiano", "nl": "Nederlands", "de": "Deutsch", "zh-Hant": "繁體中文",
    "ru": "Русский", "ja": "日本語", "ko": "한국어", "id": "Bahasa Indonesia",
}  # fmt: skip


def available_languages() -> tuple[tuple[str, ...], dict[str, str]]:
    """(codes, native names) from :mod:`local_ai_infra.i18n`; FALLBACK_LANGUAGES without it."""
    try:
        module = importlib.import_module("local_ai_infra.i18n")
        codes = tuple(str(c) for c in module.AVAILABLE_LANGUAGES)
        names = {str(k): str(v) for k, v in dict(module.LANGUAGE_NAMES).items()}
    except (ImportError, AttributeError):
        return FALLBACK_LANGUAGES, dict(FALLBACK_LANGUAGE_NAMES)
    return codes or FALLBACK_LANGUAGES, names


def system_language(codes: tuple[str, ...]) -> str | None:
    """Language of the system locale (LC_ALL, LC_MESSAGES, LANG) when it is available."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "")
        if not value or value in ("C", "POSIX") or value.startswith("C."):
            continue
        lang = value.split(".", 1)[0].split("@", 1)[0].replace("-", "_")
        for candidate in (lang, lang.split("_", 1)[0]):
            if candidate in codes:
                return candidate
        return None
    return None


def _has_language_fields() -> bool:
    from local_ai_infra.settings.chat import ChatSettings  # noqa: PLC0415
    from local_ai_infra.settings.web import WebSettings  # noqa: PLC0415

    return (
        "default_language" in WebSettings.model_fields
        and "default_language" in ChatSettings.model_fields
    )


def _ask(label: str) -> str:
    """Question on stderr, answer from stdin (``Installer(ask=...)`` replaces it in tests)."""
    sys.stderr.write(label)
    sys.stderr.flush()
    return sys.stdin.readline()


def run_install(ctx: AppContext, options: InstallOptions) -> InstallReport:
    """Service entry point used by the CLI."""
    return Installer(ctx, options).run()


__all__ = [
    "InstallOptions",
    "InstallReport",
    "Installer",
    "StageResult",
    "run_install",
]


@dataclass
class _InstalledModel:
    """Adapter from the models module's lock entry to what runtimes consume."""

    id: str
    sha: str
    paths: Sequence[Path]


def _installed_view(entry: Any, model_id: str) -> _InstalledModel | None:
    """Translate ``models.install_model``'s result (a ``LockEntry`` or ``None`` in dry-run).

    Runtimes need absolute file paths: ``store_path`` + each locked file's relative path.
    Ollama-sourced entries have no files on our side (Ollama keeps its own blob store), so
    their path list is empty and the Ollama runtime serves them by name.
    """
    if entry is None:
        return None
    if hasattr(entry, "paths"):  # already the runtime-facing shape (tests, future API)
        return _InstalledModel(
            str(entry.id), str(getattr(entry, "sha", "")), tuple(Path(p) for p in entry.paths)
        )
    base = Path(entry.store_path) if getattr(entry, "store_path", None) else None
    files = tuple(
        base / f.path if base is not None else Path(f.path) for f in getattr(entry, "files", [])
    )
    return _InstalledModel(str(getattr(entry, "id", model_id)), str(entry.sha), files)
