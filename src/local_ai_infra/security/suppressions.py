"""Suppressions (VEX-like analysis states) in ``/etc/local-ai/security/suppressions.yaml``.

Every entry needs a justification and an expiry date (at most one year ahead); expired
entries stop applying automatically and are listed as such. States follow CycloneDX VEX
``analysis.state`` (``not_affected``, ``false_positive``, ``resolved``, ``in_triage``,
``exploitable``) and, for ``not_affected``, the CycloneDX justification vocabulary
(``code_not_reachable``, ``requires_configuration``, ``protected_by_mitigating_control``...).
Every change is appended to the audit log ``/var/log/local-ai/security-audit.log``.
"""

from __future__ import annotations

import datetime as dt
import fnmatch
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.core.paths import Paths
from local_ai_infra.core.transaction import Transaction
from local_ai_infra.security.findings import Finding

STATES = ("not_affected", "false_positive", "resolved", "in_triage", "exploitable")
VEX_JUSTIFICATIONS = (
    "code_not_present",
    "code_not_reachable",
    "requires_configuration",
    "requires_dependency",
    "requires_environment",
    "protected_by_compiler",
    "protected_at_runtime",
    "protected_at_perimeter",
    "protected_by_mitigating_control",
)
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,80}$")
MAX_DAYS = 366
MIN_JUSTIFICATION = 20


@dataclass(frozen=True)
class Suppression:
    id: str
    component: str
    justification: str
    expires: str
    state: str = "not_affected"
    vex_justification: str | None = None
    created_at: str = ""
    created_by: str = ""

    def expired(self, today: dt.date) -> bool:
        return dt.date.fromisoformat(self.expires) < today

    def applies(self, finding: Finding, today: dt.date) -> bool:
        if self.expired(today):
            return False
        ids = {finding.id.upper(), *(a.upper() for a in finding.aliases)}
        if self.id.upper() not in ids:
            return False
        pattern = self.component.lower()
        return (
            pattern in ("*", "")
            or fnmatch.fnmatchcase(finding.component.lower(), pattern)
            or (fnmatch.fnmatchcase(finding.component_ref.lower(), pattern))
        )

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in (None, "")}


def path_for(paths: Paths) -> Path:
    return paths.etc / "security" / "suppressions.yaml"


def audit_path(paths: Paths) -> Path:
    return paths.logs / "security-audit.log"


def load(paths: Paths) -> list[Suppression]:
    path = path_for(paths)
    if not path.exists():
        return []
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: unreadable suppressions: {exc}") from exc
    out = []
    for index, raw in enumerate(data.get("suppressions", []) or []):
        try:
            out.append(validate(Suppression(**raw), today=None))
        except (TypeError, UsageError) as exc:
            raise ConfigError(f"{path}: suppressions[{index}]: {exc}") from exc
    return out


def validate(entry: Suppression, today: dt.date | None) -> Suppression:
    if not ID_RE.match(entry.id):
        raise UsageError(f"invalid vulnerability id {entry.id!r}")
    if len(" ".join(entry.justification.split())) < MIN_JUSTIFICATION:
        raise UsageError(f"a justification of at least {MIN_JUSTIFICATION} characters is mandatory")
    if entry.state not in STATES:
        raise UsageError(f"state must be one of {', '.join(STATES)}")
    if entry.vex_justification and entry.vex_justification not in VEX_JUSTIFICATIONS:
        raise UsageError(f"VEX justification must be one of {', '.join(VEX_JUSTIFICATIONS)}")
    try:
        expires = dt.date.fromisoformat(entry.expires)
    except ValueError as exc:
        raise UsageError("expiry date must be YYYY-MM-DD") from exc
    if today is not None and not today < expires <= today + dt.timedelta(days=MAX_DAYS):
        raise UsageError("the expiry must be in the future and at most one year ahead")
    return entry


def apply(findings: list[Finding], entries: list[Suppression], today: dt.date) -> None:
    for finding in findings:
        for entry in entries:
            if entry.applies(finding, today):
                finding.suppression = entry.to_dict()
                break


def _dump(entries: list[Suppression]) -> bytes:
    header = (
        "# Managed by 'local-ai security suppress' and the web console. Each entry needs a\n"
        "# justification and an expiry date (VEX-like states, see docs/security/).\n"
    )
    body = yaml.safe_dump({"suppressions": [e.to_dict() for e in entries]}, sort_keys=False)
    return (header + body).encode()


def add_suppression(
    ctx: AppContext,
    *,
    tx: Transaction | None = None,
    vuln_id: str,
    component: str,
    justification: str,
    expires: str,
    actor: str = "cli",
    state: str = "not_affected",
    vex_justification: str | None = None,
    today: dt.date | None = None,
) -> Suppression:
    """Add (or replace) a suppression; written through a transaction and audit-logged."""
    today = today or dt.datetime.now(dt.UTC).date()
    entry = validate(
        Suppression(
            id=vuln_id.strip(),
            component=(component or "*").strip() or "*",
            justification=" ".join(justification.split()),
            expires=expires.strip(),
            state=state,
            vex_justification=vex_justification,
            created_at=dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            created_by=actor,
        ),
        today,
    )
    entries = [
        e for e in load(ctx.paths) if not (e.id == entry.id and e.component == entry.component)
    ]
    entries.append(entry)
    data = _dump(entries)
    if tx is not None:
        tx.write_file(path_for(ctx.paths), data, mode=0o640)
    else:
        ctx.require_root("writing /etc/local-ai/security/suppressions.yaml")
        with ctx.transaction("security-suppress") as own:
            own.write_file(path_for(ctx.paths), data, mode=0o640)
    _audit(ctx, "suppress", entry.to_dict())
    return entry


def list_suppressions(ctx: AppContext, today: dt.date | None = None) -> list[dict[str, Any]]:
    today = today or dt.datetime.now(dt.UTC).date()
    return [{**e.to_dict(), "expired": e.expired(today)} for e in load(ctx.paths)]


def _audit(ctx: AppContext, action: str, details: dict[str, Any]) -> None:
    if ctx.dry_run:
        return
    line = json.dumps(
        {
            "ts": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "action": f"security.{action}",
            **details,
        },
        sort_keys=True,
    )
    path = audit_path(ctx.paths)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        path.chmod(0o640)
    except OSError as exc:
        ctx.console.warn(f"cannot write the audit log {path}: {exc}")
    ctx.console.info(f"audit: security.{action} {details.get('id')} ({details.get('component')})")
