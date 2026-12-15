"""Markdown rendering of a scan report (the JSON document is the source)."""

from __future__ import annotations

from typing import Any


def _age(seconds: Any) -> str:
    if seconds is None:
        return "never"
    value = int(seconds)
    if value < 3600:
        return f"{value // 60} min"
    if value < 2 * 86400:
        return f"{value // 3600} h"
    return f"{value // 86400} days"


def _cell(text: Any) -> str:
    return str(text if text not in (None, "") else "-").replace("|", "\\|").replace("\n", " ")


def _links(finding: dict[str, Any]) -> str:
    parts = []
    for src in finding.get("sources", []):
        if src.get("url", "").startswith("https://"):
            parts.append(f"[{src['name']}]({src['url']})")
    return ", ".join(parts)


def render_markdown(report: dict[str, Any]) -> str:
    totals = report.get("totals", {})
    lines = [
        "# local-ai vulnerability report",
        "",
        f"- Created: {report.get('created_at')}  ",
        f"- Status: **{str(report.get('status', 'unknown')).upper()}**  ",
        f"- Components scanned: {report.get('component_count')} (engine {report.get('engine')}"
        f"{', offline: cached data' if report.get('offline') else ''})  ",
        "- Open findings: "
        + ", ".join(
            f"{k} {totals.get(k, 0)}" for k in ("critical", "high", "medium", "low", "unknown")
        ),
        f"- Known exploited (CISA KEV): {report.get('kev_count', 0)}  ",
        f"- OS CVEs without a published fix (not counted): {report.get('unfixed_count', 0)}",
        "",
        "## Sources",
        "",
        "| Source | Official | Data age | From cache | Requests | Status | Detail |",
        "|---|---|---|---|---|---|---|",
    ]
    for name, src in sorted((report.get("sources") or {}).items()):
        lines.append(
            f"| {_cell(src.get('label') or name)} | {'yes' if src.get('official') else 'no'} | "
            f"{_age(src.get('age_seconds'))} | {'yes' if src.get('from_cache') else 'no'} | "
            f"{src.get('requests', 0)} | {_cell(src.get('status'))} | {_cell(src.get('detail'))} |"
        )
    lines += ["", "## Findings", ""]
    findings = report.get("findings") or []
    if not findings:
        lines.append("No open finding.")
    else:
        lines += [
            "| Severity | Score | ID | Kind | Component | Version | Fixed | KEV | CNA | "
            "Record updated | Sources |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for f in findings:
            sid = f["id"] + (" (suppressed)" if f.get("suppression") else "")
            lines.append(
                f"| {f['severity']} | {_cell(f.get('score'))} | {_cell(sid)} | {f['kind']} | "
                f"{_cell(f['component'])} | {_cell(f.get('version'))} | {_cell(f.get('fixed'))} | "
                f"{'yes' if f.get('kev') else ''} | {_cell(f.get('cna'))} | "
                f"{_cell((f.get('record_updated') or '')[:10])} | {_links(f)} |"
            )
    unconfirmed = report.get("unconfirmed") or []
    if unconfirmed:
        lines += [
            "",
            "## Unconfirmed (third-party)",
            "",
            "Candidates from aggregators that no official record confirms:",
            "",
        ]
        lines += [
            f"- {f['id']} on {f['component']} {f.get('version') or ''} "
            f"({', '.join(f.get('matched_by', []))})"
            for f in unconfirmed
        ]
    pins = report.get("pins") or []
    if pins:
        lines += ["", "## Version pins (config/runtime-versions.toml)", ""]
        lines += [
            f"- {f['id']} affects pinned {f['component']} {f.get('version')}: {f.get('advice')}"
            for f in pins
        ]
    models = report.get("models") or []
    lines += [
        "",
        "## AI models",
        "",
        "Models rarely have CVE ids; checked instead: file formats (magic bytes), "
        "Hugging Face scanner status, custom code, integrity vs models.lock, and the "
        "vulnerabilities of the runtime that parses them.",
        "",
    ]
    if not models:
        lines.append("No installed model.")
    for m in models:
        lines.append(
            f"- **{m['id']}** @ {str(m['revision'])[:12]}: risk **{m['risk']}**, formats "
            f"{', '.join(m.get('formats', [])) or '-'}, HF scan {m['hf_scan']}, integrity "
            f"{m['integrity']}, custom code {'yes' if m['remote_code'] else 'no'}, parsers "
            f"{', '.join(m.get('parsers', [])) or '-'}"
        )
        lines += [f"  - {r}" for r in m.get("reasons", [])]
    notes = report.get("notes") or []
    if notes:
        lines += ["", "## Notes", ""] + [f"- {n}" for n in notes]
    return "\n".join(lines) + "\n"
