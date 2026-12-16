"""Backup scope of the time and updates subsystems: update reports and state in, caches,
console request queues and the host's /etc/localtime out."""

from __future__ import annotations

from local_ai_infra.core.context import AppContext
from tests.unit.services.test_backup import ctx, make, members

__all__ = ["ctx"]  # pytest fixture re-exported


def test_update_reports_in_caches_and_requests_out(ctx: AppContext) -> None:
    root = ctx.paths.root
    files = {
        "var/lib/local-ai/updates/state.json": "{}\n",
        "var/lib/local-ai/updates/history/20261215T030000Z-ab.json": "{}\n",
        "var/lib/local-ai/updates/changelogs/openssl.json": "{}\n",
        "var/lib/local-ai/updates/requests/r1.json": "{}\n",
        "var/lib/local-ai/web/time-requests/request.json": "{}\n",
        "var/lib/local-ai/web/update-requests/u1.json": "{}\n",
        "var/lib/local-ai-time/result.json": "{}\n",
        "etc/localtime": "TZif2\n",
        "etc/local-ai/updates.yaml": "updates:\n  mode: notify\n",
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    names = members(make(ctx))
    for kept in (
        "var/lib/local-ai/updates/state.json",
        "var/lib/local-ai/updates/history/20261215T030000Z-ab.json",
        "etc/local-ai/updates.yaml",
    ):
        assert kept in names
    for absent in (
        "var/lib/local-ai/updates/changelogs/openssl.json",
        "var/lib/local-ai/updates/requests/r1.json",
        "var/lib/local-ai/web/time-requests/request.json",
        "var/lib/local-ai/web/update-requests/u1.json",
        "var/lib/local-ai-time/result.json",
        "etc/localtime",
    ):
        assert absent not in names
