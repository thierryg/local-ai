"""Runtime components: llama.cpp (release binary), vLLM (container image), Ollama (advisory).

Integrity data comes from the official sources only:

* llama.cpp: a semver release (``v1.1.1``) carries one asset, ``nightly-tag.txt``, naming
  the build release (``b12977``) that holds the binaries. Both are read from the GitHub
  releases API; the SHA-256 of every binary archive is the asset ``digest`` field (GitHub
  computes it on upload). llama.cpp publishes no checksum file and no signature
  (verified 2026-12-15).
* vLLM: the ``docker.io/vllm/vllm-openai:v<version>`` manifest digest (multi-arch index)
  read from the registry; release notes from GitHub ``vllm-project/vllm``.
* Ollama: not installed by local-ai (no ``curl | sh``): advisory. The GitHub assets have a
  ``digest`` and the release ships ``sha256sum.txt`` (no signature, verified 2026-12-15).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from local_ai_infra.components.base import (
    Component,
    candidate_from_release,
    free_bytes,
    newer_releases,
    today,
    unit_installed,
)
from local_ai_infra.components.model import Candidate, Current, Integrity, UpdatePlan
from local_ai_infra.components.pins import overlay_runtime_versions
from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.settings.components import ComponentPin

if TYPE_CHECKING:
    from local_ai_infra.components.sources import Sources
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction
    from local_ai_infra.runtimes.versions import RuntimeVersions

LLAMA_REPO = "ggml-org/llama.cpp"
VLLM_REPO = "vllm-project/vllm"
OLLAMA_REPO = "ollama/ollama"
_SEMVER_TAG = re.compile(r"^v\d+\.\d+\.\d+$")
_BUILD = re.compile(r"^b\d{1,7}$")


def packaged_versions() -> RuntimeVersions:
    from local_ai_infra.runtimes.versions import default_versions_path, load_versions  # noqa: PLC0415

    return load_versions(default_versions_path())


def effective_versions(ctx: AppContext) -> RuntimeVersions:
    return overlay_runtime_versions(packaged_versions(), ctx.settings.components.pins)


def versions_with(ctx: AppContext, key: str, pin: dict[str, Any]) -> RuntimeVersions:
    pins = dict(ctx.settings.components.pins)
    pins[key] = ComponentPin.model_validate(pin)
    return overlay_runtime_versions(packaged_versions(), pins)


def versions_for(ctx: AppContext, key: str, plan: UpdatePlan) -> RuntimeVersions:
    """Pins after the update: the candidate pin, or (rollback to the packaged pin) the
    effective pins of ``ctx`` whose settings no longer hold one."""
    return (
        versions_with(ctx, key, plan.candidate.pin)
        if plan.candidate.pin
        else effective_versions(ctx)
    )


def _source(ctx: AppContext, key: str) -> str:
    return "config" if key in ctx.settings.components.pins else "packaged"


class _RuntimeComponent(Component):
    kind = "runtimes"
    runtime_name = ""

    def _runtime(self, ctx: AppContext, versions: RuntimeVersions | None = None) -> Any:
        from local_ai_infra.runtimes import get_runtime  # noqa: PLC0415

        rt: Any = get_runtime(self.runtime_name)
        rt._versions = versions or effective_versions(ctx)
        return rt

    def _override_blocker(self, ctx: AppContext, plan: UpdatePlan) -> None:
        key = self.pin_key or ""
        configured = getattr(ctx.settings.runtimes, key).version
        if configured:
            plan.blockers.append(
                f"runtimes.{key}.version={configured} is set in config.yaml and overrides any "
                "pin: remove it first (local-ai config unset runtimes." + key + ".version)"
            )

    def healthy(self, ctx: AppContext, plan: UpdatePlan) -> bool:
        if not plan.restarts:
            return True
        from local_ai_infra.configstore import HostApplyBackend  # noqa: PLC0415

        return HostApplyBackend(ctx).healthy(self.runtime_name)


class LlamaCppComponent(_RuntimeComponent):
    id = "runtime:llama.cpp"
    name = "llama.cpp"
    pin_key = "llama_cpp"
    runtime_name = "llama.cpp"
    integrity_note = (
        "SHA-256 of every binary archive from the GitHub releases API (asset 'digest'); "
        "llama.cpp publishes no checksum file and no signature (verified 2026-12-15)."
    )

    def installed(self, ctx: AppContext) -> bool:
        return unit_installed(ctx, "local-ai-llama.service")

    def current(self, ctx: AppContext) -> Current:
        pin = effective_versions(ctx).llama_cpp
        return Current(
            self.id,
            pin.version,
            self.installed(ctx),
            _source(ctx, "llama_cpp"),
            {"version": pin.version, "build": pin.build, "commit": pin.commit},
            f"build {pin.build}, minimum {pin.min_version}",
        )

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        pin = effective_versions(ctx).llama_cpp
        gh = sources.github
        releases = [r for r in gh.releases(LLAMA_REPO, 60) if _SEMVER_TAG.match(r.tag)]
        prereleases = ctx.settings.components.check.include_prereleases
        out = []
        for release in newer_releases(releases, pin.version, prereleases=prereleases):
            marker = release.assets.get("nightly-tag.txt")
            notes: list[str] = []
            build = ""
            if marker is not None:
                build = gh.small_asset(marker, 256).decode("utf-8", "replace").strip()
            if not _BUILD.match(build):
                integrity = Integrity(
                    "github-asset-digest", verified=False, missing=["nightly-tag.txt (build tag)"]
                )
                out.append(candidate_from_release(self.id, release, pin={}, integrity=integrity))
                continue
            binaries = gh.release(LLAMA_REPO, build)
            assets, values, missing = [], {}, []
            for asset in pin.assets:
                files = []
                for f in asset.files:
                    name = f.name.replace(pin.build, build)
                    found = binaries.assets.get(name)
                    sha = found.sha256 if found else None
                    if sha is None:
                        missing.append(name)
                    else:
                        values[name] = sha
                    entry: dict[str, Any] = {"name": name, "sha256": sha or ""}
                    if found and found.size:
                        entry["size"] = found.size
                    files.append(entry)
                assets.append({"arch": asset.arch, "backend": asset.backend, "files": files})
            if marker is not None and marker.sha256:
                notes.append(f"nightly-tag.txt sha256 {marker.sha256} (verified)")
            integrity = Integrity(
                "github-asset-digest", values, not missing, missing, self.integrity_note, notes
            )
            new_pin: dict[str, Any] = {
                "version": release.version,
                "build": build,
                "assets": assets,
                "source": binaries.url,
                "verified": today(),
            }
            if missing:
                new_pin["unverified"] = True
            candidate = candidate_from_release(
                self.id, release, pin=new_pin, integrity=integrity, extra_notes=binaries.body
            )
            candidate.provenance.append(binaries.api_url)
            candidate.extra["build"] = build
            out.append(candidate)
        return out

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        self._override_blocker(ctx, plan)
        pin = plan.candidate.pin
        rt = None
        if pin:
            try:
                rt = self._runtime(ctx, versions_with(ctx, "llama_cpp", pin))
            except LocalAIError as exc:
                plan.blockers.append(exc.message)
        if rt is not None and self.installed(ctx):
            try:
                backend = rt.backend(ctx)
                asset = rt.asset(ctx, backend)
                need = sum(f.size or 0 for f in asset.files)
                free = free_bytes(ctx.paths.opt)
                # Archives in the download cache + extracted tree: about twice the size.
                plan.disk = {
                    "need": need * 2,
                    "free": free,
                    "path": str(ctx.paths.opt),
                    "ok": free > need * 2,
                }
                if not plan.disk["ok"]:
                    plan.blockers.append(f"not enough disk space under {ctx.paths.opt}")
                plan.steps.append(
                    f"download and verify {len(asset.files)} archive(s) for "
                    f"{asset.arch}/{backend}, extract to {rt.release_dir(ctx, backend)}"
                )
            except LocalAIError as exc:
                plan.blockers.append(exc.message)
        if self.installed(ctx):
            plan.restarts = ["local-ai-llama.service"]
            plan.steps.append("point /opt/local-ai/llama.cpp/current to the new release, restart")
        plan.rollback = (
            "the 'current' symlink points back to the previous release directory "
            "(kept on disk) and local-ai-llama is restarted"
        )

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        if not plan.restarts:
            return
        rt = self._runtime(ctx, versions_for(ctx, "llama_cpp", plan))
        rt.allow_unverified_download = bool(plan.candidate.pin.get("unverified"))
        rt.install(ctx, tx)
        tx.run(
            ["systemctl", "restart", "local-ai-llama.service"],
            description="restart local-ai-llama.service",
        )


class VllmComponent(_RuntimeComponent):
    id = "runtime:vllm"
    name = "vLLM"
    pin_key = "vllm"
    runtime_name = "vllm"
    integrity_note = (
        "Image pinned by the registry manifest digest of docker.io/vllm/vllm-openai:v<version> "
        "(multi-arch index). PyPI wheels carry sha256 digests; no PEP 740 attestation was "
        "published for 0.35.0 (verified 2026-12-15)."
    )

    def installed(self, ctx: AppContext) -> bool:
        return bool(ctx.settings.runtimes.vllm.enabled)

    def current(self, ctx: AppContext) -> Current:
        pin = effective_versions(ctx).vllm
        return Current(
            self.id,
            pin.version,
            self.installed(ctx),
            _source(ctx, "vllm"),
            {"version": pin.version, "image": pin.image, "digest": pin.digest},
            f"minimum {pin.min_version}",
        )

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        pin = effective_versions(ctx).vllm
        releases = newer_releases(
            sources.github.releases(VLLM_REPO, 30),
            pin.version,
            prereleases=ctx.settings.components.check.include_prereleases,
        )
        out = []
        for release in releases:
            tag = f"v{release.version}"
            try:
                resolved = sources.registry.resolve(pin.image, tag)
            except LocalAIError as exc:
                integrity = Integrity(
                    "oci-digest", missing=[f"{pin.image}:{tag}"], notes=[exc.message]
                )
                out.append(candidate_from_release(self.id, release, pin={}, integrity=integrity))
                continue
            notes = [] if resolved.multi_arch else ["single-architecture manifest"]
            integrity = Integrity(
                "oci-digest",
                {f"{pin.image}:{tag}": resolved.digest},
                True,
                [],
                self.integrity_note,
                notes,
            )
            new_pin = {
                "version": release.version,
                "image": pin.image,
                "tag": tag,
                "digest": resolved.digest,
                "source": release.url,
                "verified": today(),
            }
            candidate = candidate_from_release(self.id, release, pin=new_pin, integrity=integrity)
            candidate.provenance.append(
                f"https://hub.docker.com/r/vllm/vllm-openai/tags?name={tag}"
            )
            candidate.extra["platforms"] = list(resolved.platforms)
            out.append(candidate)
        return out

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        self._override_blocker(ctx, plan)
        if plan.candidate.pin:
            try:
                versions_with(ctx, "vllm", plan.candidate.pin)
            except LocalAIError as exc:
                plan.blockers.append(exc.message)
        if self.installed(ctx):
            rt = self._runtime(ctx)
            plan.restarts = rt.units(ctx) or ["local-ai-vllm-<model>.service"]
            plan.steps.append(
                f"pull {plan.candidate.pin.get('image')}@"
                f"{plan.candidate.pin.get('digest')}, re-render the model units"
            )
            plan.disk = {
                "need": None,
                "note": "image size: see the registry; the previous "
                "image stays in the container storage",
            }
        plan.rollback = (
            "unit files restored (previous image digest, still in the container "
            "storage) and the model units restarted"
        )

    def apply_update(self, ctx: AppContext, tx: Transaction, plan: UpdatePlan) -> None:
        if not self.installed(ctx):
            return
        from local_ai_infra.models.store import ModelLock  # noqa: PLC0415
        from local_ai_infra.services.model_switch import HostBackend  # noqa: PLC0415

        rt = self._runtime(ctx, versions_for(ctx, "vllm", plan))
        rt.install(ctx, tx)
        backend = HostBackend(ctx)
        lock = ModelLock.load(ctx.paths)
        served = [
            backend._served(lock, sel, "vllm") for sel in backend._selections(ctx.settings, "vllm")
        ]
        profile = rt.recorded_profile(ctx)
        if profile:
            from types import SimpleNamespace  # noqa: PLC0415

            rt.apply_profile(
                SimpleNamespace(args=profile.get("args", []), env=profile.get("env", {}))
            )
        rt.configure(ctx, tx, served)
        plan.restarts = rt.units(ctx)


class OllamaComponent(_RuntimeComponent):
    id = "runtime:ollama"
    name = "Ollama"
    pin_key = "ollama"
    runtime_name = "ollama"
    apply_mode = "advisory"
    integrity_note = (
        "Release assets carry a GitHub 'digest' and the release ships sha256sum.txt; no "
        "signature is published (verified 2026-12-15). local-ai never installs Ollama."
    )

    def current(self, ctx: AppContext) -> Current:
        versions = effective_versions(ctx).ollama
        installed: str | None = None
        try:
            installed = self._runtime(ctx).installed_version(ctx)
        except (LocalAIError, OSError):
            installed = None
        return Current(
            self.id,
            installed or None,
            installed is not None,
            "host",
            {"expected": versions.version, "minimum": versions.min_version},
            f"tested {versions.version}, minimum {versions.min_version}",
        )

    def check(self, ctx: AppContext, sources: Sources) -> list[Candidate]:
        current = self.current(ctx)
        base = current.version or effective_versions(ctx).ollama.version
        out = []
        for release in newer_releases(
            sources.github.releases(OLLAMA_REPO, 30),
            base,
            prereleases=ctx.settings.components.check.include_prereleases,
        ):
            linux = {n: a for n, a in release.assets.items() if "linux" in n}
            values = {n: a.sha256 for n, a in linux.items() if a.sha256}
            missing = [n for n, a in linux.items() if not a.sha256]
            integrity = Integrity(
                "github-asset-digest",
                dict(values),
                bool(values) and not missing,
                missing,
                self.integrity_note,
            )
            pin = {
                "version": release.version,
                "source": release.url,
                "verified": today(),
                "unverified": True,
            }
            out.append(candidate_from_release(self.id, release, pin=pin, integrity=integrity))
        return out

    def plan_details(self, ctx: AppContext, plan: UpdatePlan) -> None:
        plan.blockers.append(
            "Ollama is installed and upgraded by the operator with the method used to install "
            "it; then run 'sudo local-ai install --runtime ollama' to re-check the minimum "
            "version and re-apply the hardening drop-in"
        )


__all__ = [
    "LlamaCppComponent",
    "OllamaComponent",
    "VllmComponent",
    "effective_versions",
    "packaged_versions",
    "versions_with",
]
