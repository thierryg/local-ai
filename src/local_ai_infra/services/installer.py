"""``local-ai install``: the installation pipeline (Template Method).

:meth:`Installer.run` fixes the order of named, timed stages; each stage is one method that
subclasses or tests can override::

    0 start      operation log + header
    1 preflight  distribution tier, root, systemd, system check (readiness), inventory
    2 questions  model selection, web console answers, tuning choices (all asked up front)
    2 plan       full plan table + confirmation (--expose-lan is a critical confirmation)
    3 apply      ONE transaction: packages, service account, directories, config, token,
                 API front unit (+ Caddy site), host optimizations, runtime install, models,
                 runtime units, monitoring, web console (then Caddy reload for the API site)
    4 verify     runtime health (retries + backoff), API smoke test, loopback-only check;
                 failure -> VerificationError (exit 8) and rollback of stage 3
                 (unless --no-rollback). API front / monitoring / web console / tuning
                 checks only warn (exit 14): the runtimes are verified and usable locally.
    5 summary    components, endpoints, token path, log, op-id, next steps

Every host change of stage 3 goes through the transaction, so a failure, SIGINT or SIGTERM
undoes it (exit 6 / 130). A second run on an installed host changes nothing and reports
``unchanged``.

Modules owned by other packages (hardware, models, monitoring, webadmin, tuning) are imported
lazily inside the stages, so this module imports (and its tests run) on its own.
"""

from __future__ import annotations

import importlib
import os
import secrets
import shutil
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
from local_ai_infra.settings.models import ModelSelection

_T = TypeVar("_T")

BASE_PACKAGES = ("ca-certificates", "tar")
TOKEN_PREFIX = "lai_"  # noqa: S105 - prefix only (lets the console redact tokens)
TLS_MODES = ("letsencrypt", "internal", "provided")
TUNING_PROFILES = ("safe", "balanced", "max")
API_UNIT = "local-ai-api.service"


# --------------------------------------------------------------------------------------------
# Options, state and report
# --------------------------------------------------------------------------------------------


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
    # monitoring stack
    no_monitoring: bool = False
    monitoring_components: tuple[str, ...] = ()
    # web console
    no_web: bool = False
    # authenticated API front (local-ai-api.service + Caddy site on server.api_port)
    no_api_front: bool = False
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
    # host firewall (docs/administration/firewall.md)
    no_firewall: bool = False
    firewall_sources: tuple[str, ...] = ()
    # post-checks
    health_timeout: float = 300.0

    def __post_init__(self) -> None:
        if self.tls_mode is not None and self.tls_mode not in TLS_MODES:
            raise UsageError(f"--tls-mode must be one of {', '.join(TLS_MODES)}")
        if self.tuning_profile not in TUNING_PROFILES:
            raise UsageError(f"--tuning-profile must be one of {', '.join(TUNING_PROFILES)}")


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
    api_front: bool = False
    api_site: Path | None = None
    api_site_changed: bool = False
    firewall_plan: Any = None
    firewall_result: Any = None
    profiles: dict[str, Any] = field(default_factory=dict)
    packages: list[str] = field(default_factory=list)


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
    ) -> None:
        self.ctx = ctx
        self.options = options
        self.sleep = sleep
        self.clock = clock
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
        self._stage("summary", self.stage_summary)
        return self.report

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
        verdict = str(getattr(readiness, "verdict", "NOT_READY"))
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
        self._tuning_questions()
        self._web_questions()
        self._api_front_question()
        self._monitoring_plan()
        self._firewall_plan()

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
            self.state.firewall_plan = plan_firewall(
                self.ctx,
                sources=self.options.firewall_sources or None,
                enable_manager=bool(self.ctx.interactive),
                web_settings=web,
                timeout=min(timeout, 3600),
            )
        except ImportError as exc:
            self._warn(f"firewall module unavailable ({exc}); no firewall rules", degrade=False)
        except LocalAIError as exc:  # several managers, invalid firewall settings...
            self._warn(f"firewall rules not planned: {exc.message}")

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
        body = yaml.safe_dump(
            desired.model_dump(mode="json", exclude_defaults=True), sort_keys=True
        )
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
        ctx.confirm("Apply this installation plan?")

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
            (p.etc, 0o750),
            # 0750 root:<service group>: the API front and the console (service account) read
            # api-tokens.json and api.token (0640); other secrets stay 0600 root-only.
            (p.etc / "tokens", 0o750),
            (p.state, 0o750),
            (p.models, 0o750),
            (p.logs, 0o750),
            (p.cache, 0o750),
            (p.opt, 0o755),
        ]
        dirs += [(p.state / "runtime-cache" / r.name, 0o750) for r in self.state.runtimes]
        return dirs

    # -- stage 3: apply -------------------------------------------------------------------------
    def stage_apply(self) -> None:
        ctx, tx = self.ctx, _required(self.tx, "transaction")
        hooks = systemd.UnitRollback(ctx, tx)
        self._apply_packages()
        self._apply_account(tx)
        self._apply_directories(tx)
        self._apply_config(tx)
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
        self._reload_caddy_for_api(tx)
        hooks.discard_if_alone()
        self._apply_firewall()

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

    def _apply_directories(self, tx: Transaction) -> None:
        server = self.ctx.settings.server
        tokens = self.ctx.paths.etc / "tokens"
        for path, mode in self._directories():
            created = tx.mkdir(path, mode=mode)
            owner = server.service_user if "runtime-cache" in path.parts else "root"
            group = server.service_group if mode & 0o070 else "root"
            if created and not self.ctx.dry_run:
                self._chown(path, owner, group)
            elif path == tokens and path.is_dir():
                self._fix_mode(tx, path, mode, group)

    def _fix_mode(self, tx: Transaction, path: Path, mode: int, group: str) -> None:
        """Upgrade path: an existing directory gets ``mode`` (journaled, undoable)."""
        current = path.stat().st_mode & 0o7777
        if current == mode:
            return
        if self.ctx.dry_run:
            self.ctx.console.dry(f"would chmod {mode:o} {path} (was {current:o})")
            return
        os.chmod(path, mode)
        tx.on_rollback(f"chmod {current:o} {path}", lambda: os.chmod(path, current))
        self._chown(path, "root", group)
        self.ctx.console.ok(f"{path}: mode {current:o} -> {mode:o}")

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
            installed = _installed_view(
                install_model(
                    self.ctx,
                    selection.id,
                    quantization=getattr(selection, "quantization", None),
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
        checks: list[Any] = []
        if self.state.monitoring_api is not None and self.state.monitoring:
            checks += list(self.state.monitoring_api[2](self.ctx, self.state.monitoring))
        if self.state.web_api is not None:
            checks += list(self.state.web_api[3](self.ctx, self.state.web_answers))
        if self.state.tuning_api is not None and self.state.tuning_selected:
            checks += list(self.state.tuning_api[3](self.ctx, self.state.tuning_selected))
        for check in checks:
            name = _label(check, "name", "id")
            if getattr(check, "ok", False):
                self.ctx.console.ok(f"{name}: {getattr(check, 'detail', 'ok')}")
            else:
                self._warn(f"{name}: {getattr(check, 'detail', 'failed')}")

    # -- stage 5: summary -------------------------------------------------------------------------
    def stage_summary(self) -> None:
        ctx, report = self.ctx, self.report
        for runtime in self.state.runtimes:
            report.components[runtime.name] = runtime.pinned_version
        for comp in self.state.monitoring:
            report.components[str(comp.name)] = str(getattr(comp, "version", None) or "")
        report.requires_reboot = [
            _label(t, "id", "name") for t in self.state.tuning_selected
            if getattr(t, "requires_reboot", False)
        ]  # fmt: skip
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
                "operation log": report.log_file,
                "journal op-id": report.op_id if report.changed else None,
                "warnings": len(report.warnings),
                "firewall": self.state.firewall_plan.summary()
                if self.state.firewall_plan is not None
                else "not managed (--no-firewall)",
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
        ctx.console.info("next steps: local-ai runtime status; local-ai clients configure <client>")
        ctx.console.result(report.to_dict())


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
