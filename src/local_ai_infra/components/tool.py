"""The local-ai tool itself (advisory).

The tool is a wheel installed in ``/opt/local-ai/venv``; ``local-ai-infra`` is not published
on pypi.org (``GET https://pypi.org/pypi/local-ai-infra/json`` returned 404 on 2026-12-15)
and no official release channel is defined yet. The release source is therefore
configurable (``components.check.tool_source``: ``none`` by default, ``pypi`` with
``tool_index`` for a PyPI-compatible index, or ``github`` with ``tool_repo``). The tool never
upgrades itself from the console: replacing the code of the running console and of the
root services in place is not a transaction; the page shows the release, its SHA-256 digests
and the documented procedure (docs/operations/update.md).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from local_ai_infra import __version__
from local_ai_infra.components.base import Component, candidate_from_release, newer_releases
from local_ai_infra.components.model import Candidate, Current, Integrity, UpdatePlan
from local_ai_infra.components.sources import newer

if TYPE_CHECKING:
    from local_ai_infra.components.sources import Sources
    from local_ai_infra.core.context import AppContext


class ToolComponent(Component):
    id = "tool:local-ai"
    name = "local-ai-infra"
    kind = "tool"
    apply_mode = "advisory"
    integrity_note = (
        "PyPI publishes the SHA-256 of every file (digests.sha256); install with "
        "'pip install --require-hashes' from a lock file."
    )

    def current(self, ctx: AppContext) -> Current:
        source = ctx.settings.components.check.tool_source
        return Current(
            self.id,
            __version__,
            True,
            "installed",
            {"version": __version__},
            f"release source: {source}",
        )

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        cfg = ctx.settings.components.check
        if cfg.tool_source == "none":
            return []
        if cfg.tool_source == "github" and cfg.tool_repo:
            releases = newer_releases(
                sources.github.releases(cfg.tool_repo, 20),
                __version__,
                prereleases=cfg.include_prereleases,
            )
            out = []
            for release in releases:
                values = {
                    n: a.sha256
                    for n, a in release.assets.items()
                    if a.sha256 and n.endswith((".whl", ".tar.gz"))
                }
                integrity = Integrity(
                    "github-asset-digest", dict(values), bool(values), [], self.integrity_note
                )
                out.append(candidate_from_release(self.id, release, pin={}, integrity=integrity))
            return out
        latest, _versions = sources.pypi(cfg.tool_index).latest(cfg.tool_package)
        if not newer(latest.version, __version__) or latest.yanked:
            return []
        page = (
            f"{cfg.tool_index.rsplit('/pypi', 1)[0]}/project/{cfg.tool_package}/{latest.version}/"
        )
        integrity = Integrity(
            "pypi-sha256", dict(latest.files), bool(latest.files), [], self.integrity_note
        )
        return [
            Candidate(
                self.id,
                latest.version,
                published=latest.published,
                title=f"{cfg.tool_package} {latest.version}",
                provenance=[latest.url, page],
                integrity=integrity,
                changelog_url=page,
                pin={},
            )
        ]

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        plan.blockers.append(
            "the tool is upgraded by the operator: install the new wheel with its hashes in "
            "/opt/local-ai/venv, then 'sudo local-ai --dry-run install' and 'sudo local-ai "
            "install' (docs/operations/update.md); with Ansible: playbooks/upgrade.yml"
        )


__all__ = ["ToolComponent"]
