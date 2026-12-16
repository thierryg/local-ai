"""`local-ai security` commands: SBOM, vulnerability (CVE) scan, AI model checks.

Exit codes (``core.errors.ExitCode``):

* ``0`` (OK): no open finding at or above ``--fail-on`` (default ``high``).
* ``14`` (DEGRADED): at least one open, confirmed finding at or above ``--fail-on``.
* ``9`` (NETWORK): no source reachable and nothing cached.
* ``2`` (USAGE), ``4`` (PRECHECK: external engine missing), ``12`` (PERMISSION).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from local_ai_infra.cli import alerts as alerts_cli
from local_ai_infra.cli.common import exit_with, get_ctx, handle_errors
from local_ai_infra.core.errors import ExitCode, UsageError
from local_ai_infra.security import (
    add_suppression,
    generate_sbom,
    latest_results,
    list_suppressions,
    scan_models,
    scan_vulnerabilities,
)
from local_ai_infra.security import advisories as curated
from local_ai_infra.security.config import load_sources
from local_ai_infra.security.net import FeedClient
from local_ai_infra.security.report import render_markdown
from local_ai_infra.security.sources.cveorg import CveOrgClient

app = typer.Typer(
    help="SBOM, vulnerability (CVE) checks of every component, AI model checks.",
    no_args_is_help=True,
)

app.add_typer(alerts_cli.app, name="alerts")

FAIL_ON = ("critical", "high", "medium", "low", "none")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _show_findings(console: Any, report: dict[str, Any], limit: int = 40) -> None:
    rows = [
        (
            f["severity"],
            f.get("score") or "-",
            f["id"] + (" (suppressed)" if f.get("suppression") else ""),
            f["component"],
            f.get("version") or "-",
            f.get("fixed") or "-",
            "KEV" if f.get("kev") else "",
            f.get("cna") or "-",
        )
        for f in report["findings"][:limit]
    ]
    console.table(
        "Findings (sources of record)",
        ("Severity", "Score", "ID", "Component", "Version", "Fixed", "KEV", "CNA"),
        rows,
    )
    if len(report["findings"]) > limit:
        console.info(f"{len(report['findings']) - limit} more: 'local-ai security report'")


@app.command("sbom")
def sbom(  # noqa: PLR0917 - one parameter per CLI option (Typer)
    ctx: typer.Context,
    fmt: Annotated[
        str, typer.Option("--format", "-f", help="cyclonedx (1.7 JSON) or spdx (2.3 JSON).")
    ] = "cyclonedx",
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Also copy the SBOM to FILE.")
    ] = None,
    no_os_packages: Annotated[
        bool, typer.Option("--no-os-packages", help="Skip dpkg/rpm packages.")
    ] = False,
    engine: Annotated[
        str, typer.Option("--engine", help="builtin, or syft (if installed) merged in.")
    ] = "builtin",
    plain_hostname: Annotated[
        bool, typer.Option("--plain-hostname", help="Record the host name instead of its hash.")
    ] = False,
) -> None:
    """Generate an SBOM of this server (stored under /var/lib/local-ai/security)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        result = generate_sbom(
            app_ctx,
            fmt,
            include_os_packages=not no_os_packages,
            engine=engine,
            output=output,
            hash_hostname=not plain_hostname,
        )
        app_ctx.console.result(result.to_dict())


@app.command("scan")
def scan(  # noqa: PLR0917 - one parameter per CLI option (Typer)
    ctx: typer.Context,
    offline: Annotated[
        bool, typer.Option("--offline", help="Use cached feeds only (labeled with their age).")
    ] = False,
    engine: Annotated[
        str,
        typer.Option("--engine", help="builtin (official sources), grype or osv-scanner."),
    ] = "builtin",
    fail_on: Annotated[
        str, typer.Option("--fail-on", help="Exit 14 at/above: critical|high|medium|low|none.")
    ] = "high",
    use_osv: Annotated[
        bool, typer.Option("--use-osv", help="Also discover candidates on OSV.dev (third-party).")
    ] = False,
    include_unfixed: Annotated[
        bool, typer.Option("--include-unfixed", help="List OS CVEs without a published fix.")
    ] = False,
    no_os_packages: Annotated[bool, typer.Option("--no-os-packages")] = False,
    no_models: Annotated[
        bool, typer.Option("--no-models", help="Skip the AI model checks.")
    ] = False,
    markdown: Annotated[
        Path | None, typer.Option("--markdown", help="Also write the Markdown report to FILE.")
    ] = None,
) -> None:
    """Check every component against the official CVE publishers."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        if fail_on not in FAIL_ON:
            raise UsageError(f"--fail-on must be one of {', '.join(FAIL_ON)}")
        report = scan_vulnerabilities(
            app_ctx,
            offline=offline,
            engine=engine,
            use_osv=use_osv,
            include_unfixed=include_unfixed,
            include_os_packages=not no_os_packages,
            include_models=not no_models,
            fail_on=fail_on,
        )
        data = report.to_dict()
        console = app_ctx.console
        _show_findings(console, data)
        for src in data["sources"].values():
            age = src.get("age_seconds")
            label = f"{src.get('label')}: {src.get('status')}"
            when = f"data age {age // 3600} h" if age is not None else "no data"
            line = f"{label} ({when}{', cache' if src.get('from_cache') else ''})"
            (console.ok if src.get("status") == "ok" else console.warn)(line)
        if data["unconfirmed"]:
            console.warn(f"{len(data['unconfirmed'])} unconfirmed third-party candidate(s)")
        for note in data["notes"]:
            console.info(note)
        totals = ", ".join(f"{k} {v}" for k, v in data["totals"].items())
        summary = f"status {data['status'].upper()}: {totals}; report {report.path}"
        {"ok": console.ok, "warn": console.warn}.get(data["status"], console.fail)(summary)
        if markdown is not None:
            _write(markdown, render_markdown(data))
        console.result(data)
        exit_with(ExitCode.DEGRADED if report.exceeds(fail_on) else ExitCode.OK)


@app.command("models")
def models(
    ctx: typer.Context,
    offline: Annotated[
        bool, typer.Option("--offline", help="No network (HF status unknown).")
    ] = False,
    no_rehash: Annotated[
        bool, typer.Option("--no-rehash", help="Compare sizes only (fast).")
    ] = False,
) -> None:
    """Model-focused report: formats, HF scan status, custom code, integrity, parsers."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        reports = scan_models(app_ctx, offline=offline, rehash=not no_rehash)
        rows = [
            (
                r.id,
                r.revision[:12],
                r.risk,
                ",".join(sorted({f.magic for f in r.files})) or "-",
                r.hf_scan,
                r.integrity,
                "yes" if r.remote_code else "no",
                len(r.parser_findings),
            )
            for r in reports
        ]
        app_ctx.console.table(
            "AI models (models rarely have CVE ids: see docs/security/)",
            ("Model", "Revision", "Risk", "Formats", "HF scan", "Integrity", "Code", "Parser CVEs"),
            rows,
        )
        if not reports:
            app_ctx.console.info("no installed model (models.lock is empty)")
        app_ctx.console.result([r.to_dict() for r in reports])
        worst = {r.risk for r in reports}
        exit_with(ExitCode.DEGRADED if worst & {"high", "critical"} else ExitCode.OK)


@app.command("report")
def report_cmd(
    ctx: typer.Context,
    fmt: Annotated[str, typer.Option("--format", "-f", help="md or json.")] = "md",
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """Print the latest scan report (Markdown or JSON)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        latest = latest_results(app_ctx)
        report = latest.get("report") or {}
        if not report:
            raise UsageError("no scan yet", hint="run 'local-ai security scan' first")
        if fmt == "json":
            text = json.dumps(report, indent=2)
        elif fmt == "md":
            text = render_markdown(report)
        else:
            raise UsageError("--format must be md or json")
        if output is not None:
            _write(output, text)
            app_ctx.console.ok(f"report written to {output}")
        elif app_ctx.console.json_mode:
            app_ctx.console.result(report)
        else:
            typer.echo(text)


@app.command("suppress")
def suppress(  # noqa: PLR0917 - one parameter per CLI option (Typer)
    ctx: typer.Context,
    vuln_id: Annotated[str, typer.Argument(help="CVE-... or GHSA-...")],
    component: Annotated[str, typer.Option("--component", "-C", help="Name or glob; '*' = all.")],
    justification: Annotated[str, typer.Option("--justification", "-j", help="Why (>= 20 chars).")],
    until: Annotated[str, typer.Option("--until", help="Expiry date YYYY-MM-DD (<= 1 year).")],
    state: Annotated[
        str, typer.Option("--state", help="VEX state (not_affected, false_positive...).")
    ] = "not_affected",
    vex_justification: Annotated[
        str | None,
        typer.Option("--vex-justification", help="e.g. code_not_reachable."),
    ] = None,
) -> None:
    """Suppress a finding with a mandatory justification and expiry (audit-logged)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        entry = add_suppression(
            app_ctx,
            vuln_id=vuln_id,
            component=component,
            justification=justification,
            expires=until,
            actor="cli",
            state=state,
            vex_justification=vex_justification,
        )
        app_ctx.console.ok(f"suppressed {entry.id} on {entry.component} until {entry.expires}")
        app_ctx.console.result(entry.to_dict())


@app.command("suppressions")
def suppressions_cmd(ctx: typer.Context) -> None:
    """List suppressions (expired ones no longer apply)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        items = list_suppressions(app_ctx)
        app_ctx.console.table(
            "Suppressions",
            ("ID", "Component", "State", "Expires", "Expired", "Justification"),
            [
                (
                    s["id"],
                    s["component"],
                    s.get("state"),
                    s["expires"],
                    s["expired"],
                    s["justification"][:60],
                )
                for s in items
            ],
        )
        app_ctx.console.result(items)


@app.command("advisories")
def advisories_cmd(
    ctx: typer.Context,
    verify: Annotated[
        bool, typer.Option("--verify", help="Re-check every entry against CVE.org.")
    ] = False,
) -> None:
    """List the curated AI-runtime advisories (optionally re-verified on CVE.org)."""
    app_ctx = get_ctx(ctx)
    with handle_errors(app_ctx):
        entries = curated.load_advisories()
        if not verify:
            rows = [
                (a.id, a.component, a.affected or "-", a.fixed or "-", a.verification.get("status"))
                for a in entries
            ]
            app_ctx.console.table(
                "Curated advisories", ("ID", "Component", "Affected", "Fixed", "Status"), rows
            )
            app_ctx.console.result([vars(a) for a in entries])
            return
        config = load_sources(app_ctx.paths.etc)
        with FeedClient(app_ctx.console, app_ctx.paths.cache / "security") as feed:
            client = CveOrgClient(feed, config["cve_org"], None)
            results = curated.verify(entries, client)
        app_ctx.console.table(
            "CVE.org verification",
            ("ID", "Component", "CVE.org", "File", "Consistent", "Detail"),
            [
                (
                    r["id"],
                    r["component"],
                    r["status"],
                    r["file_status"],
                    r["consistent"],
                    r["detail"],
                )
                for r in results
            ],
        )
        app_ctx.console.result(results)
        exit_with(ExitCode.OK if all(r["consistent"] for r in results) else ExitCode.DEGRADED)
