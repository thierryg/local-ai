"""Package URL construction (https://github.com/package-url/purl-spec, ECMA-427).

Types used here exist in the purl-spec ``types/`` directory (verified 2026-12-15):
``pypi``, ``deb``, ``rpm``, ``github``, ``docker``, ``golang``, ``huggingface``, ``generic``.

* ``pypi`` names are normalized per PEP 503 (lowercase, runs of ``-_.`` become ``-``).
* ``huggingface``: namespace = org, name = repo (both case sensitive), version = commit SHA
  lowercased (``types/huggingface-definition.json``).
* Versions and qualifier values are percent-encoded (``:`` becomes ``%3A``, as in the
  spec's ``docker`` example ``pkg:docker/customer/dockerimage@sha256%3A244fd47e07d10``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import quote

_SAFE = "-._~"


def _enc(value: str) -> str:
    return quote(value, safe=_SAFE)


def pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def build(
    ptype: str,
    name: str,
    *,
    namespace: str | None = None,
    version: str | None = None,
    qualifiers: Mapping[str, str | None] | None = None,
) -> str:
    """Return ``pkg:type/namespace/name@version?qualifiers`` (qualifiers sorted by key)."""
    out = f"pkg:{ptype.lower()}/"
    if namespace:
        out += "/".join(_enc(part) for part in namespace.split("/") if part) + "/"
    out += _enc(name)
    if version:
        out += "@" + _enc(version)
    quals = {k.lower(): v for k, v in (qualifiers or {}).items() if v}
    if quals:
        out += "?" + "&".join(f"{k}={_enc(str(quals[k]))}" for k in sorted(quals))
    return out


def pypi(name: str, version: str | None) -> str:
    return build("pypi", pep503(name), version=version)


def deb(name: str, version: str, *, vendor: str, arch: str | None, distro: str | None) -> str:
    return build(
        "deb", name, namespace=vendor, version=version, qualifiers={"arch": arch, "distro": distro}
    )


def rpm(
    name: str,
    version: str,
    *,
    vendor: str,
    arch: str | None,
    epoch: str | None,
    distro: str | None,
) -> str:
    return build(
        "rpm",
        name,
        namespace=vendor,
        version=version,
        qualifiers={
            "arch": arch,
            "epoch": epoch if epoch not in (None, "0", "(none)") else None,
            "distro": distro,
        },
    )


def github(owner: str, repo: str, version: str | None) -> str:
    return build("github", repo.lower(), namespace=owner.lower(), version=version)


def docker(image: str, digest_or_tag: str | None) -> str:
    """``docker.io/vllm/vllm-openai`` -> ``pkg:docker/vllm/vllm-openai@...``."""
    ref = image
    registry = None
    first = ref.split("/", 1)[0]
    if "." in first or ":" in first:
        registry, ref = ref.split("/", 1)
    namespace, _, name = ref.rpartition("/")
    quals = {"repository_url": registry} if registry and registry != "docker.io" else None
    return build(
        "docker", name, namespace=namespace or None, version=digest_or_tag, qualifiers=quals
    )


def huggingface(repo: str, sha: str) -> str:
    org, _, name = repo.partition("/")
    return build("huggingface", name or org, namespace=org if name else None, version=sha.lower())


def generic(name: str, version: str | None, **qualifiers: str | None) -> str:
    return build("generic", name, version=version, qualifiers=qualifiers)
