"""Installed OS packages from the native package database (read-only argv queries).

* Debian/Ubuntu: ``dpkg-query -W -f <format>`` (binary name, version, arch, source package
  and source version, status). Only packages in state ``ii`` (installed) are kept.
* RHEL family / SUSE: ``rpm -qa --queryformat <format>`` (name, epoch, version, release,
  arch, source RPM, license, vendor).

Under ``LOCAL_AI_ROOT`` the queries use ``--admindir`` (dpkg) / ``--root`` (rpm) so tests and
container runs read the relocated database, never the host's.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import CommandError
from local_ai_infra.security import purl as purl_mod
from local_ai_infra.security.types import Component, Kind

DPKG_FORMAT = (
    "${Package}\\t${Version}\\t${Architecture}\\t${source:Package}\\t${source:Version}"
    "\\t${db:Status-Abbrev}\\n"
)
RPM_FORMAT = (
    "%{NAME}\\t%{EPOCH}\\t%{VERSION}\\t%{RELEASE}\\t%{ARCH}\\t%{SOURCERPM}\\t%{LICENSE}"
    "\\t%{VENDOR}\\n"
)
RPM_VENDOR = {
    "rhel": "redhat",
    "rocky": "rocky",
    "almalinux": "almalinux",
    "fedora": "fedora",
    "centos": "centos",
    "opensuse-leap": "opensuse",
    "sles": "suse",
}


@dataclass(frozen=True)
class Distro:
    id: str
    version_id: str
    codename: str | None
    family: str

    @property
    def qualifier(self) -> str:
        return f"{self.id}-{self.version_id}" if self.version_id else self.id


def dpkg_argv(ctx: AppContext) -> list[str]:
    argv = ["dpkg-query", "-W", "-f", DPKG_FORMAT]
    if ctx.paths.root != Path("/"):
        argv.insert(1, f"--admindir={ctx.paths.host('/var/lib/dpkg')}")
    return argv


def rpm_argv(ctx: AppContext) -> list[str]:
    argv = ["rpm", "-qa", "--queryformat", RPM_FORMAT]
    if ctx.paths.root != Path("/"):
        argv[1:1] = ["--root", str(ctx.paths.root)]
    return argv


def parse_dpkg(text: str, distro: Distro) -> list[Component]:
    out: list[Component] = []
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) < 6 or not fields[5].startswith("ii"):
            continue
        name, version, arch, source, source_version = (f.strip() for f in fields[:5])
        if not name or not version:
            continue
        source = source or name
        source_version = source_version or version
        out.append(
            Component(
                bom_ref=f"deb:{name}:{arch}@{version}",
                kind=Kind.OS_PACKAGE,
                name=name,
                version=version,
                type="library",
                purl=purl_mod.deb(
                    name,
                    version,
                    vendor=distro.id,
                    arch=arch,
                    distro=distro.codename or distro.qualifier,
                ),
                ecosystem="deb",
                package_name=name,
                source_package=source,
                source_version=source_version,
                properties={"local-ai:os:source-package": f"{source} {source_version}"},
            )
        )
    return out


def parse_rpm(text: str, distro: Distro) -> list[Component]:
    out: list[Component] = []
    vendor = RPM_VENDOR.get(distro.id, distro.id)
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) < 8:
            continue
        name, epoch, version, release, arch, srpm, lic, _vendor = (f.strip() for f in fields[:8])
        if not name or name == "gpg-pubkey":
            continue
        epoch = "" if epoch in ("(none)", "") else epoch
        vr = f"{version}-{release}"
        evr = f"{epoch or '0'}:{vr}"
        source = srpm.rsplit("-", 2)[0] if srpm and srpm != "(none)" else name
        out.append(
            Component(
                bom_ref=f"rpm:{name}.{arch}@{evr}",
                kind=Kind.OS_PACKAGE,
                name=name,
                version=evr,
                type="library",
                purl=purl_mod.rpm(
                    name, vr, vendor=vendor, arch=arch, epoch=epoch or None, distro=distro.qualifier
                ),
                licenses=[f"name:{lic}"] if lic and lic != "(none)" else [],
                ecosystem="rpm",
                package_name=name,
                source_package=source,
                source_version=evr,
                properties={"local-ai:os:source-rpm": srpm},
            )
        )
    return out


def collect(ctx: AppContext, distro: Distro, notes: list[str]) -> list[Component]:
    """Query the package database of the distribution family; never raises for absence."""
    if distro.family == "debian":
        argv, parser = dpkg_argv(ctx), parse_dpkg
        db = ctx.paths.host("/var/lib/dpkg/status")
    elif distro.family in ("redhat", "suse"):
        argv, parser = rpm_argv(ctx), parse_rpm
        db = ctx.paths.host("/var/lib/rpm")
    else:
        notes.append(f"OS packages not collected: unsupported family {distro.family!r}")
        return []
    if not db.exists():
        notes.append(f"OS packages not collected: {db} not found")
        return []
    if ctx.cmd.which(argv[0]) is None:
        notes.append(f"OS packages not collected: {argv[0]} not found")
        return []
    try:
        result = ctx.cmd.run(argv, mutating=False, check=True, timeout=300)
    except CommandError as exc:
        notes.append(f"OS packages not collected: {exc.message}")
        return []
    return parser(result.stdout, distro)
