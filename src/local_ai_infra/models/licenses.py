"""License policy classes for catalog entries (docs/research/licenses.md §6-§7).

The HF ``license`` tag and the free-text ``license_name`` are mapped to a policy class.
Mappings and repo overrides were verified on 2026-12-15 (licenses.md §6.2, §6.3); they are
data, reviewed by maintainers, and must be updated when publishers change their terms.
Base-model inheritance (licenses.md §7.2.4) is not walked yet: entries with a
``base_model`` get the ``inherits_base_model`` flag so the operator checks it.
"""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass, field

PERMISSIVE = "permissive"
PERMISSIVE_ATTRIBUTION = "permissive-attribution"
COPYLEFT = "copyleft"
RESTRICTED_USE = "restricted-use"
RESTRICTED_THRESHOLD = "restricted-commercial-threshold"
NON_COMMERCIAL = "non-commercial"
RESEARCH_ONLY = "research-only"
NEEDS_REVIEW = "needs-review"

ACCEPTANCE_REQUIRED = frozenset(
    {RESTRICTED_USE, RESTRICTED_THRESHOLD, NON_COMMERCIAL, RESEARCH_ONLY, NEEDS_REVIEW}
)

# licenses.md §6.2 (verified 2026-12-15): HF license tag -> (class, flags)
_TAG_CLASSES: dict[str, tuple[str, tuple[str, ...]]] = {
    **{
        t: (PERMISSIVE, ())
        for t in (
            "apache-2.0",
            "mit",
            "bsd",
            "bsd-2-clause",
            "bsd-3-clause",
            "bsd-3-clause-clear",
            "isc",
            "zlib",
            "unlicense",
            "cc0-1.0",
            "bsl-1.0",
            "postgresql",
            "ncsa",
            "afl-3.0",
            "ecl-2.0",
            "pddl",
        )
    },
    "openmdw-1.0": (PERMISSIVE, ("attribution_notice",)),
    "openmdw-1.1": (PERMISSIVE, ("attribution_notice",)),
    **{
        t: (PERMISSIVE_ATTRIBUTION, ("attribution_notice",))
        for t in ("cc-by-4.0", "cc-by-3.0", "cc-by-2.0", "cc-by-2.5", "odc-by")
    },
    **{
        t: (COPYLEFT, ())
        for t in (
            "gpl",
            "gpl-2.0",
            "gpl-3.0",
            "lgpl",
            "lgpl-2.1",
            "lgpl-3.0",
            "mpl-2.0",
            "epl-1.0",
            "epl-2.0",
            "cc-by-sa-3.0",
            "cc-by-sa-4.0",
            "osl-3.0",
            "eupl-1.1",
            "eupl-1.2",
        )
    },
    "agpl-3.0": (COPYLEFT, ("network_copyleft",)),
    "gemma": (RESTRICTED_USE, ("aup", "remote_restriction", "gated")),
    **{
        t: (RESTRICTED_USE, ("aup", "aup_propagates"))
        for t in (
            "openrail",
            "creativeml-openrail-m",
            "openrail++",
            "bigscience-openrail-m",
            "bigcode-openrail-m",
            "bigscience-bloom-rail-1.0",
        )
    },
    **{
        t: (RESTRICTED_THRESHOLD, ("aup", "attribution_display", "naming_prefix", "gated"))
        for t in ("llama2", "llama3", "llama3.1")
    },
    **{
        t: (
            RESTRICTED_THRESHOLD,
            ("aup", "attribution_display", "naming_prefix", "gated", "geo_exclusion_eu_multimodal"),
        )
        for t in ("llama3.2", "llama3.3", "llama4")
    },
    **{
        t: (RESEARCH_ONLY, ())
        for t in (
            "fair-noncommercial-research-license",
            "apple-amlr",
            "deepfloyd-if-license",
            "h-research",
            "intel-research",
        )
    },
    "cc-by-nd-4.0": (PERMISSIVE_ATTRIBUTION, ("no_derivatives",)),
    "grok2-community": (NEEDS_REVIEW, ()),
}

# licenses.md §6.2: ``other`` + normalized license_name -> (class, flags)
_NAME_CLASSES: dict[str, tuple[str, tuple[str, ...]]] = {
    "openmdw-1.0": (PERMISSIVE, ("attribution_notice",)),
    "openmdw-1.1": (PERMISSIVE, ("attribution_notice",)),
    "modified-mit": (PERMISSIVE_ATTRIBUTION, ("attribution_display", "verify_text")),
    "deepseek": (RESTRICTED_USE, ("aup", "aup_propagates", "remote_restriction")),
    "deepseek-license": (RESTRICTED_USE, ("aup", "aup_propagates", "remote_restriction")),
    "nvidia-open-model-license": (RESTRICTED_USE, ("guardrail_termination", "attribution_notice")),
    "falcon-llm-license": (RESTRICTED_USE, ("aup", "attribution_display")),
    "health-ai-developer-foundations": (RESTRICTED_USE, ("aup",)),
    "gemma": (RESTRICTED_USE, ("aup", "remote_restriction", "gated")),
    "llama4": (
        RESTRICTED_THRESHOLD,
        ("aup", "attribution_display", "naming_prefix", "gated", "geo_exclusion_eu_multimodal"),
    ),
    "qwen": (RESTRICTED_THRESHOLD, ("attribution_display",)),
    "qwen-community-1.0": (RESTRICTED_THRESHOLD, ("maas_restriction", "attribution_display")),
    "qwen3.8-max": (RESTRICTED_THRESHOLD, ("maas_restriction", "attribution_display")),
    "kimi-k3": (RESTRICTED_THRESHOLD, ("maas_restriction", "attribution_display")),
    "kimi-k3.1-pro": (RESTRICTED_THRESHOLD, ("maas_restriction", "attribution_display")),
    "minimax-community": (RESTRICTED_THRESHOLD, ("aup", "registration", "attribution_display")),
    "glm-5.3": (RESTRICTED_THRESHOLD, ("maas_restriction",)),
    "stabilityai-ai-community": (RESTRICTED_THRESHOLD, ("registration", "attribution_display")),
    "mnpl": (NON_COMMERCIAL, ()),
    "flux-1-dev-non-commercial-license": (NON_COMMERCIAL, ("gated",)),
    "flux-non-commercial-license": (NON_COMMERCIAL, ("gated",)),
    "mrl": (RESEARCH_ONLY, ()),
    "qwen-research": (RESEARCH_ONLY, ("attribution_display",)),
}

# licenses.md §6.3 (verified 2026-12-15): repo glob -> (class, flags, reason)
_REPO_OVERRIDES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("deepseek-ai/DeepSeek-V3", RESTRICTED_USE, (), "README: DeepSeek Model License"),
    (
        "mistralai/Mistral-Large-4-1T-A52B*",
        RESTRICTED_THRESHOLD,
        ("maas_restriction",),
        "Mistral Ecosystem Open-Weight License",
    ),
    (
        "mistralai/Mistral-Medium-3.5-128B*",
        RESTRICTED_THRESHOLD,
        (),
        "Modified MIT with a monthly-revenue cap",
    ),
    (
        "mistralai/Devstral-2-123B-Instruct-2512",
        RESTRICTED_THRESHOLD,
        (),
        "Modified MIT with a monthly-revenue cap",
    ),
    ("tiiuae/falcon-180B", RESTRICTED_THRESHOLD, ("no_hosting",), "Falcon 180B TII License"),
    ("tiiuae/falcon-11B", RESTRICTED_USE, (), "README: TII Falcon License 2.0"),
    ("Qwen/Qwen2.5-VL-3B-Instruct", RESEARCH_ONLY, (), "Qwen Research License"),
    (
        "deepseek-ai/DeepSeek-R1-Distill-Llama-*",
        RESTRICTED_THRESHOLD,
        (),
        "README: derived from Llama 3.1 / 3.3",
    ),
)


@dataclass(frozen=True)
class LicenseInfo:
    license_class: str
    flags: tuple[str, ...] = ()
    reason: str = ""
    override: bool = False
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def needs_acceptance(self) -> bool:
        return self.license_class in ACCEPTANCE_REQUIRED or "network_copyleft" in self.flags


def _normalize(value: str | None) -> str:
    return (value or "").strip().lower()


def classify_license(
    license_tag: str | None,
    license_name: str | None = None,
    *,
    repo: str | None = None,
    gated: object = None,
    has_base_model: bool = False,
) -> LicenseInfo:
    """Classify a license following licenses.md §7.2 (steps 1-3)."""
    tag = _normalize(license_tag)
    name = _normalize(license_name)
    flags: list[str] = []
    if repo is not None:
        for pattern, cls, extra_flags, reason in _REPO_OVERRIDES:
            if fnmatch.fnmatchcase(repo, pattern):
                flags.extend(extra_flags)
                return _finish(cls, flags, reason, gated, has_base_model, override=True)
    if tag and tag not in ("other", "unknown"):
        if tag in _TAG_CLASSES:
            cls, tag_flags = _TAG_CLASSES[tag]
            return _finish(cls, [*tag_flags], f"license tag {tag}", gated, has_base_model)
        if tag.startswith(("cc-by-nc", "cc-by-nd")) and "nc" in tag:
            return _finish(NON_COMMERCIAL, [], f"license tag {tag}", gated, has_base_model)
        return _finish(NEEDS_REVIEW, [], f"unrecognized license tag {tag}", gated, has_base_model)
    if name in _NAME_CLASSES:
        cls, name_flags = _NAME_CLASSES[name]
        return _finish(cls, [*name_flags], f"license_name {name}", gated, has_base_model)
    reason = (
        "license 'other' without license_name"
        if tag == "other" and not name
        else (f"unrecognized license_name {name!r}" if name else "missing or unknown license tag")
    )
    return _finish(NEEDS_REVIEW, [], reason, gated, has_base_model)


def _finish(
    cls: str,
    flags: list[str],
    reason: str,
    gated: object,
    has_base_model: bool,
    *,
    override: bool = False,
) -> LicenseInfo:
    if gated not in (None, False) and "gated" not in flags:
        flags.append("gated")
    if has_base_model:
        flags.append("inherits_base_model")
    return LicenseInfo(cls, tuple(dict.fromkeys(flags)), reason, override)


def resolve_license_url(repo: str | None, link: str | None, endpoint: str) -> str | None:
    """Make ``cardData.license_link`` absolute (licenses.md §7.1)."""
    if not link:
        return None
    if link.startswith(("https://", "http://")):
        return link
    if repo is None:
        return None
    return f"{endpoint.rstrip('/')}/{repo}/blob/main/{link.lstrip('./')}"
