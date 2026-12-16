"""``local-ai config``: the managed configuration, as the console and Ansible see it.

Every value editable in the web console (runtime parameters, presets, aliases, routing,
limits) lives in typed, validated YAML under ``/etc/local-ai``: ``config.yaml``,
``ai-policy.yaml`` and ``api-front.yaml``. These commands read and change them with the
same safe-apply workflow as the console (diff, transaction, restart, health check +
``/v1/models`` probe, automatic rollback) and record every change in the shared
configuration history with an actor, a source and a reason.

* ``show``      current managed files (``--json``: parsed).
* ``get``       one value: ``[file:]dotted.key`` (``config.yaml`` by default).
* ``set``       set one value (YAML syntax) and apply.          (root)
* ``unset``     remove one value (the default applies) and apply. (root)
* ``apply``     apply an export bundle or one managed file; idempotent. (root)
* ``validate``  validate a bundle or a file without applying.
* ``export``    export bundle (secrets redacted) -- the format ``apply`` and Ansible use.
* ``history``   versions (who, when, source, reason, status).
* ``diff``      diff of a version against the current files.
* ``rollback``  restore a version (applied like any change).    (root)
* ``record``    record files written by an external tool (IaC) as a new version.
* ``drift``     files changed outside a recorded change; IaC-managed keys.
* ``params``    typed runtime parameters (same catalog as the console): show, or
                ``--set key=value`` (validated, compiled into ``runtimes.<rt>``) and apply.

Global ``--dry-run`` prints the diff and the services that would restart, changes nothing.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from local_ai_infra import configstore as cs
from local_ai_infra.cli.common import get_ctx, handle_errors
from local_ai_infra.cli.ops_common import JsonOpt, apply_local_flags
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import UsageError

app = typer.Typer(
    help="Managed configuration: get/set/apply, history, rollback, drift (console & IaC).",
    no_args_is_help=True,
)

ActorOpt = Annotated[
    str | None, typer.Option("--actor", help="Who makes the change (default: the login name).")
]
ReasonOpt = Annotated[str, typer.Option("--reason", "-m", help="Why (kept in the history).")]
SourceOpt = Annotated[
    str, typer.Option("--source", help="cli, ansible (or another IaC tool name), external.")
]
NoRestartOpt = Annotated[
    bool,
    typer.Option(
        "--no-restart",
        help="Write and record only; restart later (the change applies at the next restart).",
    ),
]
TimeoutOpt = Annotated[
    float, typer.Option("--health-timeout", min=5, max=3600, help="Seconds to wait for health.")
]
_SOURCE = r"^[a-z][a-z0-9_-]{0,31}$"


def _actor(actor: str | None) -> str:
    if actor:
        return actor[:64]
    import getpass  # noqa: PLC0415

    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "root"


def _source(source: str) -> str:
    import re  # noqa: PLC0415

    if not re.match(_SOURCE, source):
        raise UsageError("--source: lowercase letters, digits, '-' or '_' (e.g. ansible)")
    return source


def _read(path: str) -> str:
    try:
        if path == "-":
            return sys.stdin.read()
        return Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(f"cannot read {path}: {exc}") from exc


def _parse_value(raw: str) -> Any:
    try:
        return yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise UsageError(f"value is not valid YAML: {exc}") from exc


class _NoRestart:
    """Backend for ``--no-restart``: nothing to restart, nothing to check."""

    def apply(self, tx: Any, target: str, before: Any, after: Any) -> None:
        return None

    def healthy(self, target: str) -> bool:
        return True

    def restore(self, targets: Any) -> None:
        return None


def run_change(
    app_ctx: AppContext,
    kind: str,
    summary: str,
    files: dict[str, str | None],
    *,
    actor: str | None,
    reason: str,
    source: str,
    no_restart: bool = False,
    health_timeout: float = 180.0,
) -> dict[str, Any]:
    """Validate, show the diff and apply ``files`` (shared by every mutating command)."""
    change = cs.propose(
        app_ctx, kind, summary, files, reason=reason, actor=_actor(actor), source=_source(source)
    )
    result: dict[str, Any] = {"changed": change.changed, "change": change.to_dict()}
    if not change.changed:
        app_ctx.console.ok("no change: the configuration already has these values")
        return result
    console = app_ctx.console
    if not console.json_mode:
        console.print(change.diff())
    if change.iac and source == "cli":
        console.warn(
            "these keys are managed by IaC (iac.yaml) and the next run will revert them: "
            + ", ".join(change.iac)
        )
    restart = [] if no_restart else change.restart
    console.info("restart: " + (", ".join(restart) if restart else "nothing"))
    if app_ctx.dry_run:
        console.dry("nothing written (dry run)")
        result["dry_run"] = True
        return result
    app_ctx.require_root("config change")
    app_ctx.start_operation_log("config")
    if no_restart:
        change.restart = []
        backend: Any = _NoRestart()
    else:
        backend = cs.HostApplyBackend(app_ctx)
    job = cs.CliJob(app_ctx)
    workflow = cs.ApplyWorkflow(
        app_ctx, backend, cs.history_for(app_ctx), health_timeout=health_timeout
    )
    entry = workflow.run(change, job)
    console.ok(f"applied as configuration version {entry['version']}")
    result["version"] = entry["version"]
    return result


@app.command()
def show(
    ctx: typer.Context,
    file: Annotated[str | None, typer.Option("--file", help="Only this managed file.")] = None,
    json_out: JsonOpt = False,
) -> None:
    """Print the managed files (as stored; defaults are not expanded)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        files = cs.read_managed(app_ctx)
        if file is not None and file not in files:
            raise UsageError(f"unknown file {file!r} (one of: {', '.join(cs.MANAGED)})")
        names = [file] if file else list(files)
        if not app_ctx.console.json_mode:
            for name in names:
                app_ctx.console.heading(name)
                app_ctx.console.print(files.get(name) or "(absent: defaults apply)")
        app_ctx.console.result({n: cs.load_yaml_mapping(files.get(n), n) for n in names})


@app.command()
def get(
    ctx: typer.Context,
    key: Annotated[str, typer.Argument(help="[file:]dotted.key, e.g. runtimes.vllm.enabled")],
    json_out: JsonOpt = False,
) -> None:
    """Print one stored value (YAML)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        value = cs.get_key(app_ctx, key)
        if not app_ctx.console.json_mode:
            app_ctx.console.print(yaml.safe_dump(value, sort_keys=True).rstrip())
        app_ctx.console.result({"key": key, "value": value})


@app.command("set")
def set_(  # noqa: PLR0917
    ctx: typer.Context,
    key: Annotated[str, typer.Argument(help="[file:]dotted.key ('\\.' escapes a dot).")],
    value: Annotated[str, typer.Argument(help="YAML value: 8192, true, [a, b], {k: v}.")],
    actor: ActorOpt = None,
    reason: ReasonOpt = "",
    source: SourceOpt = "cli",
    no_restart: NoRestartOpt = False,
    health_timeout: TimeoutOpt = 180.0,
    json_out: JsonOpt = False,
) -> None:
    """Set one value, validate the whole configuration and apply it safely (root)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        files = cs.with_key(app_ctx, key, _parse_value(value))
        app_ctx.console.result(
            run_change(
                app_ctx,
                "set",
                f"set {key}",
                files,
                actor=actor,
                reason=reason,
                source=source,
                no_restart=no_restart,
                health_timeout=health_timeout,
            )
        )


@app.command()
def unset(  # noqa: PLR0917
    ctx: typer.Context,
    key: Annotated[str, typer.Argument(help="[file:]dotted.key")],
    actor: ActorOpt = None,
    reason: ReasonOpt = "",
    source: SourceOpt = "cli",
    no_restart: NoRestartOpt = False,
    health_timeout: TimeoutOpt = 180.0,
    json_out: JsonOpt = False,
) -> None:
    """Remove one value (its default applies) and apply safely (root)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        files = cs.with_key(app_ctx, key)
        app_ctx.console.result(
            run_change(
                app_ctx,
                "unset",
                f"unset {key}",
                files,
                actor=actor,
                reason=reason,
                source=source,
                no_restart=no_restart,
                health_timeout=health_timeout,
            )
        )


FileArg = Annotated[str, typer.Option("--file", "-f", help="Bundle or managed file ('-': stdin).")]
TargetOpt = Annotated[
    str | None,
    typer.Option(
        "--target",
        help="Managed file name when --file is not a bundle (default: the file's base name).",
    ),
]


def _document(
    path: str, target: str | None, current: dict[str, str | None]
) -> dict[str, str | None]:
    name = target or (Path(path).name if path != "-" else None)
    return cs.files_from_document(_read(path), name, current)


@app.command()
def apply(  # noqa: PLR0917
    ctx: typer.Context,
    file: FileArg,
    target: TargetOpt = None,
    actor: ActorOpt = None,
    reason: ReasonOpt = "",
    source: SourceOpt = "cli",
    no_restart: NoRestartOpt = False,
    health_timeout: TimeoutOpt = 180.0,
    json_out: JsonOpt = False,
) -> None:
    """Apply an export bundle (``local_ai_config_export: 1``) or one managed file.

    Idempotent: no change -> nothing written, nothing restarted, ``"changed": false``.
    Ansible: ``local-ai config apply --file bundle.yaml --source ansible --json``."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        files = _document(file, target, cs.read_managed(app_ctx))
        app_ctx.console.result(
            run_change(
                app_ctx,
                "apply",
                f"apply {Path(file).name if file != '-' else 'stdin'}",
                files,
                actor=actor,
                reason=reason,
                source=source,
                no_restart=no_restart,
                health_timeout=health_timeout,
            )
        )


@app.command()
def validate(
    ctx: typer.Context,
    file: FileArg,
    target: TargetOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Validate a bundle or a managed file against the current host (nothing written)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        current = cs.read_managed(app_ctx)
        files = _document(file, target, current)
        cs.validate_files({**current, **files})
        changed = sorted(n for n, t in files.items() if current.get(n) != t)
        app_ctx.console.ok(
            "valid"
            + (
                f"; would change {', '.join(changed)}"
                if changed
                else "; identical to the current files"
            )
        )
        app_ctx.console.result({"valid": True, "would_change": changed})


@app.command()
def export(
    ctx: typer.Context,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="File (default: stdout).")
    ] = None,
) -> None:
    """Export bundle; secrets are ``<redacted>`` (``apply`` keeps the target's values)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        text = cs.export_bundle(app_ctx)
        if output is None:
            sys.stdout.write(text)
            return
        output.write_text(text, encoding="utf-8")
        output.chmod(0o600)
        app_ctx.console.ok(f"exported to {output}")


@app.command()
def history(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 30,
    json_out: JsonOpt = False,
) -> None:
    """Configuration versions (console, CLI, Ansible...), newest first."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        items = cs.history_for(app_ctx).list()[:limit]
        app_ctx.console.table(
            "Configuration history",
            ["version", "when", "status", "source", "actor", "kind", "summary", "reason"],
            [
                [
                    str(i.get("version")),
                    str(i.get("time", "")),
                    str(i.get("status", "")),
                    str(i.get("source", "-")),
                    str(i.get("actor", "")),
                    str(i.get("kind", "")),
                    str(i.get("summary", "")),
                    str(i.get("reason") or ""),
                ]
                for i in items
            ],
        )
        app_ctx.console.result({"versions": items})


@app.command()
def diff(
    ctx: typer.Context,
    version: Annotated[int, typer.Argument(min=1)],
    json_out: JsonOpt = False,
) -> None:
    """Diff from the current files to a version (what a rollback would change)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        entry = cs.history_for(app_ctx).get(version)
        files = entry.get("files") or {}
        now = cs.read_managed(app_ctx)
        text = "".join(
            cs.unified_diff(n, now.get(n), files.get(n))
            for n in cs.MANAGED
            if n in files and now.get(n) != files.get(n)
        )
        if not app_ctx.console.json_mode:
            app_ctx.console.print(text or "(identical)")
        app_ctx.console.result({"version": version, "diff": text})


@app.command()
def rollback(  # noqa: PLR0917
    ctx: typer.Context,
    version: Annotated[int, typer.Argument(min=1)],
    actor: ActorOpt = None,
    reason: ReasonOpt = "",
    source: SourceOpt = "cli",
    health_timeout: TimeoutOpt = 180.0,
    json_out: JsonOpt = False,
) -> None:
    """Restore every managed file to a version, with the safe-apply workflow (root)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        entry = cs.history_for(app_ctx).get(version)
        target = {
            n: (entry.get("files") or {}).get(n)
            for n in cs.MANAGED
            if n in (entry.get("files") or {})
        }
        app_ctx.console.result(
            run_change(
                app_ctx,
                "rollback",
                f"roll back to configuration version {version}",
                target,
                actor=actor,
                reason=reason or f"rollback to v{version}",
                source=source,
                health_timeout=health_timeout,
            )
        )


@app.command()
def record(
    ctx: typer.Context,
    actor: ActorOpt = None,
    reason: ReasonOpt = "",
    source: SourceOpt = "external",
    json_out: JsonOpt = False,
) -> None:
    """Record files written by another tool (e.g. an Ansible template task) as a version.

    Validates them first; idempotent (nothing recorded when they did not change)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        if app_ctx.dry_run:
            app_ctx.console.dry("nothing recorded (dry run)")
            app_ctx.console.result({"changed": False, "dry_run": True})
            return
        entry = cs.record_external(
            app_ctx,
            cs.history_for(app_ctx),
            actor=_actor(actor),
            reason=reason,
            source=_source(source),
        )
        if entry is None:
            app_ctx.console.ok("nothing to record: the files match the latest version")
            app_ctx.console.result({"changed": False})
            return
        app_ctx.console.ok(f"recorded as configuration version {entry['version']}")
        app_ctx.console.result({"changed": True, "version": entry["version"]})


@app.command()
def drift(ctx: typer.Context, json_out: JsonOpt = False) -> None:
    """Files changed outside a recorded change, and the keys managed by IaC (iac.yaml)."""
    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        drifted = cs.drift(app_ctx, cs.history_for(app_ctx))
        markers = cs.load_iac(app_ctx)
        if drifted:
            app_ctx.console.warn("changed outside a recorded change: " + ", ".join(drifted))
        else:
            app_ctx.console.ok("no drift: the files match the latest recorded version")
        if markers.owner:
            app_ctx.console.info(f"managed by {markers.owner}: " + ", ".join(markers.patterns))
        app_ctx.console.result({"drifted": drifted, "iac": markers.to_dict()})


@app.command()
def params(  # noqa: PLR0917
    ctx: typer.Context,
    runtime: Annotated[str, typer.Argument(help="llama.cpp, vllm or ollama")],
    set_: Annotated[
        list[str] | None,
        typer.Option("--set", help="key=value (repeat); empty value = engine default"),
    ] = None,
    raw_args: Annotated[
        str | None,
        typer.Option(
            "--raw-args", help="Allow-listed extra arguments (replaces the current ones)."
        ),
    ] = None,
    compile_only: Annotated[
        bool,
        typer.Option("--compile", help="Print the compiled runtimes.<rt> section; change nothing."),
    ] = False,
    actor: ActorOpt = None,
    reason: ReasonOpt = "",
    source: SourceOpt = "cli",
    no_restart: NoRestartOpt = False,
    health_timeout: TimeoutOpt = 180.0,
    json_out: JsonOpt = False,
) -> None:
    """Typed runtime parameters: the console's catalog, validation and compilation.

    Without --set: current values and the catalog (``--json``: machine-readable, used to
    generate IaC variables). With --set: merged over the current values, validated, then
    applied like ``config set`` (or printed with --compile, e.g. for an Ansible lookup)."""
    from local_ai_infra.runtimes import params as rp  # noqa: PLC0415

    app_ctx = get_ctx(ctx)
    apply_local_flags(app_ctx, json_out=json_out)
    with handle_errors(app_ctx):
        catalog = rp.runtime_params(runtime)
        files = cs.read_managed(app_ctx)
        settings = cs.settings_from_text(files.get(cs.CONFIG))
        section = getattr(settings.runtimes, rp.SETTINGS_KEY[runtime])
        values, raw = rp.current_values(runtime, section)
        if not set_ and raw_args is None:
            app_ctx.console.table(
                f"{runtime} parameters",
                ["key", "value", "flag", "range", "restart"],
                [
                    [
                        sp.key,
                        "" if values.get(sp.key) is None else str(values[sp.key]),
                        sp.flag,
                        _range(sp.ge, sp.le),
                        sp.restart,
                    ]
                    for sp in catalog.specs
                ],
            )
            app_ctx.console.result(
                {"values": values, "raw_args": raw, "catalog": rp.to_json(runtime)}
            )
            return
        for item in set_ or []:
            key, eq, value = item.partition("=")
            if not eq:
                raise UsageError(f"--set {item!r}: expected key=value")
            if key not in catalog.by_key:
                raise UsageError(f"unknown parameter {key!r} for {runtime}")
            values[key] = value
        try:
            cleaned = rp.validate_params(runtime, values)
            new_raw = rp.split_raw_args(raw_args) if raw_args is not None else raw
        except rp.ParamErrors as exc:
            raise UsageError("; ".join(f"{k}: {v}" for k, v in exc.errors.items())) from None
        data = cs.load_yaml_mapping(files.get(cs.CONFIG), cs.CONFIG)
        runtimes = data.setdefault("runtimes", {})
        key = rp.SETTINGS_KEY[runtime]
        runtimes[key] = rp.build_section(runtime, cleaned, new_raw, dict(runtimes.get(key) or {}))
        if compile_only:
            if not app_ctx.console.json_mode:
                app_ctx.console.print(yaml.safe_dump({key: runtimes[key]}, sort_keys=True))
            app_ctx.console.result({"section": key, "value": runtimes[key]})
            return
        app_ctx.console.result(
            run_change(
                app_ctx,
                "runtime-params",
                f"{runtime} runtime parameters",
                {cs.CONFIG: cs.dump_config(data)},
                actor=actor,
                reason=reason,
                source=source,
                no_restart=no_restart,
                health_timeout=health_timeout,
            )
        )


def _range(low: float | None, high: float | None) -> str:
    return f"{'' if low is None else low}..{'' if high is None else high}"


__all__ = ["app", "run_change"]
