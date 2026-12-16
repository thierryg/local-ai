"""Chat front-end images, monitoring stack components and Caddy.

Sources and integrity data (verified 2026-12-15 unless stated):

=====================  ==============================  =====================================
Component              Release notes                   Integrity data pinned
=====================  ==============================  =====================================
Open WebUI             GitHub open-webui/open-webui    ghcr.io manifest digest of
                                                       ``v<version>-slim`` (multi-arch index)
LibreChat              GitHub LibreChat-AI/LibreChat   ghcr.io manifest digest of ``v<version>``
                       (every release is a pre-release)
MongoDB (LibreChat)    MongoDB release notes page      docker.io ``library/mongo`` digest of
                                                       the newest patch of the pinned minor
Prometheus, Alert-     GitHub prometheus/*             GitHub asset ``digest`` (SHA-256) per
manager, exporters                                     architecture, cross-checked with the
                                                       release's ``sha256sums.txt``
Loki, Alloy            GitHub grafana/loki, alloy      asset ``digest``, cross-checked with
                                                       ``SHA256SUMS``
Grafana                GitHub grafana/grafana          asset ``digest`` of the linux tarball;
                                                       downloaded from dl.grafana.com (same
                                                       file name, sha256 verified on download)
DCGM / AMD exporters   GitHub NVIDIA/dcgm-exporter,    registry manifest digest (tag scheme
                       ROCm/device-metrics-exporter    of nvcr.io: unverified)
Caddy                  GitHub caddyserver/caddy        asset ``digest`` per architecture; the
                                                       project also signs its checksum file
                                                       (cosign .sig/.pem, not verified here)
=====================  ==============================  =====================================
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.base import (
    Component,
    candidate_from_release,
    free_bytes,
    newer_releases,
    today,
    unit_active,
    unit_installed,
)
from local_ai_infra.components.model import Candidate, Current, Integrity, UpdatePlan
from local_ai_infra.components.sources import (
    Release,
    analyze_notes,
    newer,
    parse_checksums,
    version_key,
)
from local_ai_infra.core.errors import IntegrityError, LocalAIError

if TYPE_CHECKING:
    from local_ai_infra.components.sources import Sources
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

ARCHES = ("amd64", "arm64")


def _prereleases(ctx: AppContext) -> bool:
    return bool(ctx.settings.components.check.include_prereleases)


# -- chat front-end images ---------------------------------------------------------------------
class ChatImageComponent(Component):
    kind = "chat"

    def __init__(
        self, key: str, name: str, frontend: str, repo: str | None, *, prereleases: bool = False
    ) -> None:
        self.key = key
        self.pin_key = key
        self.id = f"chat:{key}"
        self.name = name
        self.frontend = frontend
        self.repo = repo
        self.allow_prereleases = prereleases
        self.integrity_note = (
            "Pinned by the registry manifest digest (multi-arch OCI index) read from the "
            "registry API; no image signature is verified by local-ai."
        )

    def _spec(self) -> Any:
        from local_ai_infra.webchat.frontends.containers import load_images  # noqa: PLC0415

        return load_images()[self.key]

    def installed(self, ctx: AppContext) -> bool:
        chat = ctx.settings.chat
        return bool(chat.enabled and chat.frontend == self.frontend)

    def current(self, ctx: AppContext) -> Current:
        spec = self._spec()
        source = "config" if self.key in ctx.settings.components.pins else "packaged"
        return Current(
            self.id,
            spec.version,
            self.installed(ctx),
            source,
            {"image": spec.image, "tag": spec.tag, "digest": spec.digest},
            spec.license,
        )

    def _tag_for(self, current_tag: str, current_version: str, version: str) -> str:
        return current_tag.replace(current_version, version, 1)

    def _candidate(  # noqa: PLR0917 - internal helper
        self,
        sources: Sources,
        spec: Any,
        version: str,
        tag: str,
        release: Release | None,
        notes_url: str | None,
    ) -> Candidate:
        resolved = sources.registry.resolve(spec.image, tag)
        notes = [] if resolved.multi_arch else ["single-architecture manifest (not an index)"]
        integrity = Integrity(
            "oci-digest",
            {f"{spec.image}:{tag}": resolved.digest},
            True,
            [],
            self.integrity_note,
            notes,
        )
        source = release.url if release else (notes_url or f"https://{spec.image}")
        pin = {
            "version": version,
            "image": spec.image,
            "tag": tag,
            "digest": resolved.digest,
            "source": source,
            "verified": today(),
        }
        if release is not None:
            candidate = candidate_from_release(self.id, release, pin=pin, integrity=integrity)
        else:
            candidate = Candidate(
                self.id,
                version,
                title=f"{spec.image}:{tag}",
                provenance=[notes_url] if notes_url else [],
                integrity=integrity,
                changelog_url=notes_url,
                pin=pin,
            )
        candidate.extra["platforms"] = list(resolved.platforms)
        return candidate

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        spec = self._spec()
        out = []
        if self.repo is None:  # MongoDB: newest patch releases of the pinned minor
            major_minor = ".".join(spec.version.split(".")[:2])
            pattern = re.compile(rf"^{re.escape(major_minor)}\.\d+$")
            tags = [t for t in sources.registry.tags(spec.image) if pattern.match(t)]
            tags = sorted(
                (t for t in tags if newer(t, spec.version)), key=version_key, reverse=True
            )[:3]
            url = f"https://www.mongodb.com/docs/manual/release-notes/{major_minor}/"
            for tag in tags:
                candidate = self._candidate(sources, spec, tag, tag, None, url)
                candidate.changelog = (
                    f"MongoDB {tag}: see the official release notes ({url}). LibreChat pins "
                    "its MongoDB version in its docker-compose.yml: prefer the version the "
                    "LibreChat release you run was tested with."
                )
                out.append(candidate)
            return out
        allow_pre = self.allow_prereleases or _prereleases(ctx)
        releases = newer_releases(
            sources.github.releases(self.repo, 30), spec.version, prereleases=allow_pre
        )
        for release in releases:
            tag = self._tag_for(spec.tag, spec.version, release.version)
            try:
                out.append(self._candidate(sources, spec, release.version, tag, release, None))
            except LocalAIError as exc:
                integrity = Integrity(
                    "oci-digest", missing=[f"{spec.image}:{tag}"], notes=[exc.message]
                )
                out.append(candidate_from_release(self.id, release, pin={}, integrity=integrity))
        return out

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        if self.installed(ctx):
            unit = f"local-ai-{self.frontend}.service"
            plan.restarts = [unit] + (
                ["local-ai-librechat-mongodb.service"] if self.key == "mongodb" else []
            )
            plan.steps.append(
                f"pull {plan.candidate.pin.get('image')}@"
                f"{plan.candidate.pin.get('digest')} and re-render the unit"
            )
            plan.disk = {"need": None, "note": "the previous image stays in the container storage"}
        else:
            plan.steps.append(f"{self.frontend} is not the active chat front end: pin only")
        plan.rollback = "unit restored to the previous image digest and restarted"
        if self.key == "mongodb":
            plan.warnings.append(
                "a MongoDB update can migrate the LibreChat database: take a "
                "backup first (local-ai backup create)"
            )

    def _frontend(self, ctx: AppContext) -> Any:
        from local_ai_infra.webchat.frontends import get_frontend  # noqa: PLC0415

        return get_frontend(self.frontend)

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        if not self.installed(ctx):
            return
        frontend = self._frontend(ctx)
        frontend.install(ctx, tx, frontend.plan(ctx))

    def healthy(self, ctx: AppContext, plan: UpdatePlan) -> bool:
        if not self.installed(ctx):
            return True
        frontend = self._frontend(ctx)
        checks = frontend.verify(ctx, frontend.plan(ctx))
        return all(c.ok or c.warning for c in checks)


# -- monitoring stack --------------------------------------------------------------------------
MONITORING_REPOS = {
    "node_exporter": "prometheus/node_exporter",
    "smartctl_exporter": "prometheus-community/smartctl_exporter",
    "prometheus": "prometheus/prometheus",
    "alertmanager": "prometheus/alertmanager",
    "loki": "grafana/loki",
    "alloy": "grafana/alloy",
    "grafana": "grafana/grafana",
    "dcgm_exporter": "NVIDIA/dcgm-exporter",
    "amd_device_metrics_exporter": "ROCm/device-metrics-exporter",
}
MONITORING_NAMES = {
    "node_exporter": "Node exporter",
    "smartctl_exporter": "smartctl exporter",
    "prometheus": "Prometheus",
    "alertmanager": "Alertmanager",
    "loki": "Loki",
    "alloy": "Grafana Alloy",
    "grafana": "Grafana",
    "dcgm_exporter": "NVIDIA DCGM exporter",
    "amd_device_metrics_exporter": "AMD device metrics exporter",
}
# Registry tag -> version. The DCGM exporter tag scheme on nvcr.io is unverified.
CONTAINER_TAGS = {
    "dcgm_exporter": re.compile(r"^(\d+\.\d+\.\d+)-\d+\.\d+\.\d+-ubuntu\d+\.\d+$"),
    "amd_device_metrics_exporter": re.compile(r"^(v\d+\.\d+\.\d+)$"),
}
_GRAFANA_BUILD = r"grafana_{v}_(\d+)_linux_{arch}\.tar\.gz"


def _catalog() -> dict[str, Any]:
    from local_ai_infra.monitoring.stack.catalog import load_catalog  # noqa: PLC0415

    return load_catalog()


def _component_name(key: str) -> str:
    from local_ai_infra.monitoring.stack import CATALOG_KEY  # noqa: PLC0415

    return next(name for name, k in CATALOG_KEY.items() if k == key)


class MonitoringComponent(Component):
    kind = "monitoring"

    def __init__(self, key: str) -> None:
        self.key = key
        self.pin_key = key
        self.id = f"monitoring:{key}"
        self.name = MONITORING_NAMES.get(key, key)
        self.repo = MONITORING_REPOS.get(key)
        self.container = key in CONTAINER_TAGS
        self.integrity_note = (
            "Registry manifest digest of the tag."
            if self.container
            else "SHA-256 per architecture from the GitHub releases API (asset 'digest'), "
            "cross-checked with the release's checksum file when it has one; no signature "
            "is published (verified 2026-12-15)."
        )

    def _unit(self) -> str:
        from local_ai_infra.monitoring.stack.render import UNIT_FILES  # noqa: PLC0415

        return UNIT_FILES[_component_name(self.key)]

    def installed(self, ctx: AppContext) -> bool:
        return unit_installed(ctx, self._unit())

    def current(self, ctx: AppContext) -> Current:
        spec = _catalog()[self.key]
        source = "config" if self.key in ctx.settings.components.pins else "packaged"
        pin = (
            {"version": spec.version, "sha256": dict(spec.sha256)}
            if not self.container
            else {"version": spec.version, "image": spec.image, "digest": spec.digest}
        )
        return Current(self.id, spec.version, self.installed(ctx), source, pin, spec.license)

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        spec = _catalog()[self.key]
        if self.container:
            return self._check_container(ctx, sources, spec)
        if self.repo is None:
            return []
        out = []
        for release in newer_releases(
            sources.github.releases(self.repo, 30), spec.version, prereleases=_prereleases(ctx)
        ):
            out.append(self._archive_candidate(sources, spec, release))
        return out

    def _archive_names(
        self, spec: Any, version: str, release: Release
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Asset name per architecture, and the extra pin fields (grafana build URL)."""
        extra: dict[str, str] = {}
        names: dict[str, str] = {}
        if self.key == "grafana":
            build = None
            for arch in ARCHES:
                pattern = re.compile(_GRAFANA_BUILD.format(v=re.escape(version), arch=arch))
                for name in release.assets:
                    match = pattern.fullmatch(name)
                    if match:
                        names[arch], build = name, match.group(1)
            if build:
                base = "https://dl.grafana.com/grafana/release/{version}/grafana_{version}_"
                extra["url"] = base + build + "_linux_{arch}.tar.gz"
                extra["checksums_url"] = extra["url"] + ".sha256"
            return names, extra
        for arch in ARCHES:
            names[arch] = spec.url.format(version=version, arch=arch).rsplit("/", 1)[-1]
        return names, extra

    def _archive_candidate(self, sources: Sources, spec: Any, release: Release) -> Candidate:
        version = release.version
        names, extra = self._archive_names(spec, version, release)
        values: dict[str, str] = {}
        missing: list[str] = []
        size = 0
        for arch in ARCHES:
            asset = release.assets.get(names.get(arch, ""))
            if asset is None or asset.sha256 is None:
                missing.append(names.get(arch) or f"{self.key} linux/{arch} archive")
                continue
            values[arch] = asset.sha256
            size = max(size, asset.size)
        notes = []
        if spec.checksums_url and self.key != "grafana":
            sums_name = spec.checksums_url.format(version=version).rsplit("/", 1)[-1]
            sums_asset = release.assets.get(sums_name)
            if sums_asset is not None:
                listed = parse_checksums(
                    sources.github.small_asset(sums_asset).decode("utf-8", "replace")
                )
                for arch, sha in values.items():
                    if listed.get(names[arch]) not in (None, sha):
                        raise IntegrityError(
                            f"{names[arch]}: GitHub digest and {sums_name} disagree",
                            hint="do not update; report it to the upstream project",
                        )
                notes.append(f"digests cross-checked with {sums_name}")
        integrity = Integrity(
            "github-asset-digest",
            {names[a]: v for a, v in values.items()},
            not missing,
            missing,
            self.integrity_note,
            notes,
        )
        pin: dict[str, Any] = {
            "version": version,
            "sha256": values,
            "source": release.url,
            "verified": today(),
            **extra,
        }
        if missing and not values:
            pin = {}
        elif missing:
            pin["unverified"] = True
        candidate = candidate_from_release(self.id, release, pin=pin, integrity=integrity)
        candidate.size_bytes = size or None
        return candidate

    def _check_container(self, ctx: AppContext, sources: Sources, spec: Any) -> list[Candidate]:
        pattern = CONTAINER_TAGS[self.key]
        versions: dict[str, str] = {}
        for tag in sources.registry.tags(spec.image):
            match = pattern.match(tag)
            if match and newer(match.group(1), spec.version):
                versions.setdefault(match.group(1), tag)
        out = []
        for version in sorted(versions, key=version_key, reverse=True)[:3]:
            tag = versions[version]
            resolved = sources.registry.resolve(spec.image, tag)
            integrity = Integrity(
                "oci-digest",
                {f"{spec.image}:{tag}": resolved.digest},
                True,
                [],
                self.integrity_note,
                ["tag scheme unverified: review the tag before updating"],
            )
            url = f"https://github.com/{self.repo}/releases" if self.repo else None
            candidate = Candidate(
                self.id,
                version,
                title=f"{spec.image}:{tag}",
                provenance=[u for u in (url,) if u],
                integrity=integrity,
                changelog_url=url,
                pin={
                    "version": version,
                    "image": spec.image,
                    "tag": tag,
                    "digest": resolved.digest,
                    "source": url or "https://" + spec.image,
                    "verified": today(),
                },
            )
            out.append(candidate)
        return out

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        if not self.installed(ctx):
            plan.steps.append(f"{self.name} is not installed on this host: pin only")
            return
        plan.restarts = [self._unit()]
        size = plan.candidate.size_bytes
        if size:
            free = free_bytes(ctx.paths.opt)
            plan.disk = {
                "need": size * 3,
                "free": free,
                "path": str(ctx.paths.opt),
                "ok": free > size * 3,
            }
            if not plan.disk["ok"]:
                plan.blockers.append(f"not enough disk space under {ctx.paths.opt}")
        plan.steps.append(
            "download and verify the archive, extract next to the current "
            "version, switch the 'current' symlink, restart"
        )
        plan.rollback = (
            "the 'current' symlink points back to the previous version (kept on "
            "disk) and the unit is restarted"
        )

    def _planned(self, ctx: AppContext) -> tuple[list[Any], Any]:
        from local_ai_infra.monitoring.stack import plan_monitoring_stack  # noqa: PLC0415

        inventory = None
        path = ctx.paths.state / "inventory.json"
        try:
            inventory = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            inventory = None
        planned = plan_monitoring_stack(ctx, inventory if isinstance(inventory, dict) else None)
        name = _component_name(self.key)
        comp = next(c for c in planned if c.name == name)
        return planned, comp

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        if not self.installed(ctx):
            return
        from local_ai_infra.monitoring.stack import install_monitoring_stack  # noqa: PLC0415

        planned, comp = self._planned(ctx)
        if not comp.selected:
            ctx.console.warn(f"{self.name}: not selected by the monitoring plan ({comp.reason})")
            return
        # The whole plan: configuration files that list components stay identical.
        install_monitoring_stack(
            ctx, tx, planned, allow_unverified=bool(plan.candidate.pin.get("unverified"))
        )

    def healthy(self, ctx: AppContext, plan: UpdatePlan) -> bool:
        if not self.installed(ctx):
            return True
        from local_ai_infra.monitoring.stack import verify_monitoring_stack  # noqa: PLC0415

        _planned, comp = self._planned(ctx)
        results = verify_monitoring_stack(ctx, [comp])
        return all(r.ok for r in results) and unit_active(ctx, self._unit())


# -- Caddy -------------------------------------------------------------------------------------
class CaddyComponent(Component):
    id = "tls:caddy"
    name = "Caddy (TLS front)"
    kind = "monitoring"
    pin_key = "caddy"
    repo = "caddyserver/caddy"
    integrity_note = (
        "SHA-256 per architecture from the GitHub releases API (asset 'digest'). Caddy also "
        "publishes a SHA-512 checksum file signed with cosign (.sig/.pem); that signature is "
        "not verified by local-ai (verified 2026-12-15)."
    )

    def _versions(self) -> dict[str, Any]:
        from local_ai_infra.webadmin.caddy import load_versions  # noqa: PLC0415

        return load_versions()

    def _web(self, ctx: AppContext) -> Any:
        from local_ai_infra.settings.web import load_web_settings  # noqa: PLC0415

        return load_web_settings(ctx.paths.etc, ctx.settings.web.model_dump())

    def installed(self, ctx: AppContext) -> bool:
        from local_ai_infra.webadmin.units import CADDY_UNIT  # noqa: PLC0415

        return unit_installed(ctx, CADDY_UNIT)

    def current(self, ctx: AppContext) -> Current:
        caddy = self._versions()["caddy"]
        source = "config" if "caddy" in ctx.settings.components.pins else "packaged"
        return Current(
            self.id,
            str(caddy["version"]),
            self.installed(ctx),
            source,
            {"version": caddy["version"], "sha256": dict(caddy.get("sha256", {}))},
            str(caddy.get("license", "")),
        )

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        current = str(self._versions()["caddy"]["version"])
        out = []
        for release in newer_releases(
            sources.github.releases(self.repo, 20), current, prereleases=_prereleases(ctx)
        ):
            values, missing = {}, []
            for arch in ARCHES:
                name = f"caddy_{release.version}_linux_{arch}.tar.gz"
                asset = release.assets.get(name)
                if asset is None or asset.sha256 is None:
                    missing.append(name)
                else:
                    values[arch] = asset.sha256
            signed = any(n.endswith("_checksums.txt.sig") for n in release.assets)
            integrity = Integrity(
                "github-asset-digest",
                {f"caddy_{release.version}_linux_{a}.tar.gz": v for a, v in values.items()},
                not missing,
                missing,
                self.integrity_note,
                ["cosign signature of the checksum file published"] if signed else [],
            )
            pin: dict[str, Any] = {
                "version": release.version,
                "sha256": values,
                "source": release.url,
                "verified": today(),
            }
            if not values:
                pin = {}
            elif missing:
                pin["unverified"] = True
            out.append(candidate_from_release(self.id, release, pin=pin, integrity=integrity))
        return out

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        from local_ai_infra.webadmin.units import CADDY_UNIT  # noqa: PLC0415

        if not self.installed(ctx):
            plan.steps.append("Caddy is not installed by local-ai on this host: pin only")
            return
        if self._web(ctx).caddy_source == "system":
            plan.blockers.append(
                "Caddy comes from the distribution package here "
                "(web.caddy_source: system): update it with the OS updates"
            )
            return
        plan.restarts = [CADDY_UNIT]
        plan.steps.append(
            "download and verify the release tarball, install the binary under "
            "/opt/local-ai/caddy/<version>/, re-render the unit, restart"
        )
        plan.rollback = "unit file restored (previous binary kept on disk), Caddy restarted"
        plan.warnings.append(
            "the console and the API are unreachable for a few seconds while Caddy restarts"
        )

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        if not plan.restarts:
            return
        from local_ai_infra.runtimes import systemd  # noqa: PLC0415
        from local_ai_infra.webadmin import caddy, units  # noqa: PLC0415

        web = self._web(ctx)
        target = caddy.install_caddy(
            ctx, tx, web, allow_unverified=bool(plan.candidate.pin.get("unverified"))
        )
        layout = caddy.CaddyLayout.from_ctx(ctx)
        text = units.caddy_unit(
            caddy=layout.host_path(ctx, target), caddyfile=layout.host_path(ctx, layout.caddyfile)
        )
        tx.write_file(ctx.paths.systemd_units / units.CADDY_UNIT, text.encode(), mode=0o644)
        systemd.daemon_reload(tx)
        tx.run(["systemctl", "restart", units.CADDY_UNIT], description="restart Caddy")

    def healthy(self, ctx: AppContext, plan: UpdatePlan) -> bool:
        return all(unit_active(ctx, unit) for unit in plan.restarts)


def chat_components() -> list[Component]:
    return [
        ChatImageComponent("openwebui", "Open WebUI", "openwebui", "open-webui/open-webui"),
        ChatImageComponent(
            "librechat", "LibreChat", "librechat", "LibreChat-AI/LibreChat", prereleases=True
        ),
        ChatImageComponent("mongodb", "MongoDB (LibreChat database)", "librechat", None),
    ]


def monitoring_components() -> list[Component]:
    out: list[Component] = [MonitoringComponent(k) for k in MONITORING_REPOS]
    out.append(CaddyComponent())
    return out


__all__ = [
    "CaddyComponent",
    "ChatImageComponent",
    "MonitoringComponent",
    "analyze_notes",
    "chat_components",
    "monitoring_components",
]
