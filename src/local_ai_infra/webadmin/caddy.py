# ruff: noqa: PLC0415 - lazy imports keep optional dependencies and peer subsystems out of import time
"""Caddy, the TLS front of the console (decision D-02): Caddyfile rendering, installation
of a pinned release binary, TLS preflight checks and provided-certificate validation.

Caddyfile directives used, verified against https://caddyserver.com/docs on 2026-12-15
and validated with ``caddy adapt --validate`` of Caddy 2.11.9:

* global options ``admin off``, ``http_port``, ``https_port``, ``email``, ``acme_ca``,
  ``servers { listener_wrappers { http_redirect; tls } }`` (redirect plain HTTP sent to a
  non-standard HTTPS port);
* ``tls internal`` | ``tls <cert> <key>`` | ``tls { issuer acme { dir; email;
  disable_tlsalpn_challenge } }`` (TLS-ALPN-01 needs port 443; with another HTTPS port
  only HTTP-01 on port 80 can succeed);
* ``encode``, ``request_body { max_size }``, ``header`` (``-Server`` deletes), ``log``,
  ``redir``, ``handle``, ``reverse_proxy`` (``flush_interval -1`` for streamed tokens),
  ``respond``, ``import`` (an empty glob is not an error).
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import platform
import socket
import string
import tarfile
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.errors import (
    ConfigError,
    IntegrityError,
    NetworkError,
    PrecheckError,
    UnsupportedError,
)
from local_ai_infra.settings.web import LETSENCRYPT_PRODUCTION, LETSENCRYPT_STAGING, WebSettings
from local_ai_infra.webadmin.units import CADDY_STATE_DIR

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
MAX_TARBALL_BYTES = 200 * 1024 * 1024


def data_dir() -> Path:
    """Packaged ``config/`` directory (source tree or installed wheel)."""
    source = Path(__file__).resolve().parents[3] / "config"
    if (source / "web-versions.toml").exists():
        return source
    return Path(str(resources.files("local_ai_infra") / "_data" / "config"))


def load_versions() -> dict[str, Any]:
    path = data_dir() / "web-versions.toml"
    try:
        with path.open("rb") as handle:
            versions = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    # Pin written by a component update (components.pins.caddy of config.yaml).
    from local_ai_infra.components.pins import overlay_web_versions

    return overlay_web_versions(versions)


# -- paths ----------------------------------------------------------------------------
@dataclass(frozen=True)
class CaddyLayout:
    etc: Path  # /etc/local-ai/caddy
    caddyfile: Path
    confd: Path
    tls_dir: Path  # /etc/local-ai/caddy/tls (provided certificates, readable by Caddy)
    data: Path  # XDG_DATA_HOME of Caddy: ACME account, certificates, local CA
    binary_dir: Path

    @classmethod
    def from_ctx(cls, ctx: AppContext) -> CaddyLayout:
        etc = ctx.paths.etc / "caddy"
        return cls(
            etc=etc,
            caddyfile=etc / "Caddyfile",
            confd=etc / "conf.d",
            tls_dir=etc / "tls",
            data=ctx.paths.host(CADDY_STATE_DIR),
            binary_dir=ctx.paths.opt / "caddy",
        )

    def host_path(self, ctx: AppContext, path: Path) -> str:
        """Path as seen by the running service (strip a relocated LOCAL_AI_ROOT)."""
        try:
            return "/" + str(path.relative_to(ctx.paths.root))
        except ValueError:
            return str(path)

    def local_ca_root(self) -> Path:
        """Root certificate of ``tls internal`` (Caddy data dir ``pki/authorities/local``)."""
        return self.data / "caddy" / "pki" / "authorities" / "local" / "root.crt"


# -- rendering ------------------------------------------------------------------------
def _address(name: str, port: int) -> str:
    try:
        if ipaddress.ip_address(name).version == 6:
            name = f"[{name}]"
    except ValueError:
        pass  # a DNS name
    return f"https://{name}:{port}"


def render_caddyfile(
    settings: WebSettings,
    *,
    confd: str = "/etc/local-ai/caddy/conf.d",
    cert_file: str | None = None,
    key_file: str | None = None,
    caddy_version: str | None = None,
) -> str:
    version = caddy_version or str(load_versions()["caddy"]["version"])
    global_extra = ""
    if settings.tls_mode == "letsencrypt":
        if not settings.acme_email:
            raise ConfigError("letsencrypt mode requires an ACME e-mail address")
        ca = LETSENCRYPT_STAGING if settings.acme_staging else LETSENCRYPT_PRODUCTION
        lines = [
            "\ttls {",
            "\t\tissuer acme {",
            f"\t\t\tdir {ca}",
            f"\t\t\temail {settings.acme_email}",
        ]
        if settings.public_port != 443:
            lines.append("\t\t\tdisable_tlsalpn_challenge")
        lines += ["\t\t}", "\t}"]
        tls_block = "\n".join(lines)
        global_extra = f"\temail {settings.acme_email}\n"
    elif settings.tls_mode == "internal":
        tls_block = "\ttls internal"
    else:
        cert = cert_file or settings.cert_file
        key = key_file or settings.key_file
        if not cert or not key:
            raise ConfigError("provided mode requires certificate and key paths")
        tls_block = f"\ttls {cert} {key}"

    routes: list[str] = []
    if settings.grafana_url and settings.grafana_proxy:
        routes += [
            "\t# Grafana must run with root_url=%(protocol)s://%(domain)s:<port>/grafana/ and",
            "\t# serve_from_sub_path=true (see docs/administration/web-console.md).",
            "\thandle /grafana* {",
            f"\t\treverse_proxy {_upstream(settings.grafana_url)}",
            "\t}",
        ]
    if settings.api_upstream:
        routes += [
            "\t# Authenticated API front (token check happens upstream, decision D-02).",
            "\thandle /v1* {",
            f"\t\treverse_proxy {_upstream(settings.api_upstream)} {{",
            "\t\t\tflush_interval -1",
            "\t\t}",
            "\t}",
        ]
    template = string.Template((data_dir() / "caddy" / "Caddyfile.tmpl").read_text("utf-8"))
    return template.substitute(
        caddy_version=version,
        http_port=settings.http_port,
        https_port=settings.public_port,
        global_extra=global_extra,
        site_addresses=", ".join(
            _address(n, settings.public_port) for n in settings.server_names()
        ),
        tls_block=tls_block,
        app_upstream=f"{settings.bind}:{settings.internal_port}",
        optional_routes="\n".join(routes) + ("\n" if routes else ""),
        confd=confd,
    )


def _upstream(url: str) -> str:
    """``http://127.0.0.1:3000`` -> ``127.0.0.1:3000`` (loopback upstreams only)."""
    target = url.split("://", 1)[-1].rstrip("/")
    host = target.rsplit(":", 1)[0].strip("[]")
    if host not in ("localhost",):
        try:
            if not ipaddress.ip_address(host).is_loopback:
                raise ConfigError(f"upstream {url} is not a loopback address (decision D-02)")
        except ValueError as exc:
            raise ConfigError(f"upstream {url}: host must be a loopback IP") from exc
    return target


# -- TLS preflight ----------------------------------------------------------------------
def local_addresses() -> set[str]:
    import psutil

    found: set[str] = set()
    for addrs in psutil.net_if_addrs().values():
        for addr in addrs:
            if addr.family in (socket.AF_INET, socket.AF_INET6):
                found.add(addr.address.split("%", 1)[0])
    return found


def resolve(name: str) -> set[str]:
    try:
        infos = socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return set()
    return {str(info[4][0]) for info in infos}


def letsencrypt_preflight(
    domain: str,
    *,
    resolver: Any = resolve,
    local: Any = local_addresses,
) -> list[str]:
    """Warnings for an ACME HTTP-01 setup (empty = looks right). Never blocking: NAT and
    port forwarding legitimately make the public address differ from local addresses."""
    warnings: list[str] = []
    addresses = resolver(domain)
    if not addresses:
        return [f"{domain} does not resolve in DNS: Let's Encrypt validation will fail"]
    private = [a for a in addresses if not ipaddress.ip_address(a).is_global]
    if private and len(private) == len(addresses):
        warnings.append(
            f"{domain} resolves only to non-public addresses ({', '.join(sorted(private))}): "
            "Let's Encrypt cannot reach it; use tls_mode=internal on a LAN"
        )
    mine = local()
    if not set(addresses) & mine:
        warnings.append(
            f"{domain} resolves to {', '.join(sorted(addresses))}, not to an address of this "
            "host: fine behind NAT if ports 80 (and the HTTPS port) are forwarded here"
        )
    return warnings


@dataclass
class CertificateInfo:
    subject: str
    not_after: datetime
    names: tuple[str, ...]

    @property
    def days_left(self) -> int:
        return (self.not_after - datetime.now(UTC)).days


def inspect_certificate(cert_pem: bytes) -> CertificateInfo:
    try:
        from cryptography import x509
    except ImportError as exc:  # pragma: no cover - cryptography is in the web extra
        raise ConfigError("cryptography is required to validate certificates") from exc
    try:
        cert = x509.load_pem_x509_certificate(cert_pem)
    except ValueError as exc:
        raise ConfigError(f"not a PEM X.509 certificate: {exc}") from exc
    names: list[str] = []
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names += san.get_values_for_type(x509.DNSName)
        names += [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        pass  # SAN-less legacy certificate: subject CN is reported instead
    return CertificateInfo(cert.subject.rfc4514_string(), cert.not_valid_after_utc, tuple(names))


def validate_provided(cert: Path, key: Path, domain: str | None) -> CertificateInfo:
    """Check that ``cert``/``key`` are readable PEM, matching, unexpired, and cover ``domain``."""
    from cryptography.hazmat.primitives import serialization

    for path in (cert, key):
        if not path.is_file():
            raise PrecheckError(f"file not found: {path}")
    info = inspect_certificate(cert.read_bytes())
    if info.days_left < 0:
        raise PrecheckError(f"certificate {cert} expired on {info.not_after:%Y-%m-%d}")
    try:
        private = serialization.load_pem_private_key(key.read_bytes(), password=None)
    except (ValueError, TypeError) as exc:
        raise PrecheckError(
            f"{key}: not an unencrypted PEM private key ({exc})",
            hint="Caddy cannot prompt for a passphrase; provide an unencrypted key (mode 0600)",
        ) from exc
    from cryptography import x509

    leaf = x509.load_pem_x509_certificate(cert.read_bytes())
    pub = serialization.PublicFormat.SubjectPublicKeyInfo
    enc = serialization.Encoding.DER
    if private.public_key().public_bytes(enc, pub) != leaf.public_key().public_bytes(enc, pub):
        raise PrecheckError(f"{key} does not match the certificate {cert}")
    if domain and info.names and not any(_name_matches(domain, n) for n in info.names):
        raise PrecheckError(
            f"certificate {cert} does not cover {domain} (names: {', '.join(info.names)})"
        )
    return info


def _name_matches(host: str, pattern: str) -> bool:
    host, pattern = host.lower().rstrip("."), pattern.lower().rstrip(".")
    if pattern.startswith("*."):
        return host.count(".") == pattern.count(".") and host.endswith(pattern[1:])
    return host == pattern


# -- installation -----------------------------------------------------------------------
def host_arch() -> str:
    machine = platform.machine().lower()
    if machine not in ARCHES:
        raise UnsupportedError(f"no Caddy release binary mapping for architecture {machine}")
    return ARCHES[machine]


def caddy_binary_path(ctx: AppContext, settings: WebSettings) -> Path:
    if settings.caddy_source == "system":
        found = ctx.cmd.which("caddy")
        return Path(found) if found else Path("/usr/bin/caddy")
    version = str(load_versions()["caddy"]["version"])
    return CaddyLayout.from_ctx(ctx).binary_dir / version / "caddy"


def _download(url: str, limit: int = MAX_TARBALL_BYTES) -> bytes:
    import httpx

    buffer = io.BytesIO()
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=60.0) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                buffer.write(chunk)
                if buffer.tell() > limit:
                    raise NetworkError(f"{url}: larger than {limit} bytes, refusing")
    except httpx.HTTPError as exc:
        raise NetworkError(f"download failed: {url}: {exc}") from exc
    return buffer.getvalue()


def verify_tarball(
    data: bytes,
    arch: str,
    versions: dict[str, Any],
    *,
    allow_unverified: bool,
    fetch: Any = _download,
) -> str:
    """Return a description of the verification performed; raise IntegrityError on mismatch."""
    caddy = versions["caddy"]
    expected = str(caddy.get("sha256", {}).get(arch, ""))
    if expected:
        actual = hashlib.sha256(data).hexdigest()
        if actual != expected:
            raise IntegrityError(
                f"Caddy tarball SHA-256 mismatch for {arch}: {actual} != {expected}",
                hint="the download is corrupt or tampered with; nothing was installed",
            )
        return f"sha256 {expected[:16]}... (pinned)"
    if not allow_unverified:
        raise IntegrityError(
            f"no pinned checksum for Caddy on {arch}",
            hint="pin it in config/web-versions.toml, use --caddy-source system, or pass "
            "--allow-unverified-download (still checked against the release checksums file)",
        )
    url = str(caddy["checksums_url"]).format(version=caddy["version"])
    listing = fetch(url, 1 << 20).decode("utf-8", errors="replace")
    name = f"caddy_{caddy['version']}_linux_{arch}.tar.gz"
    digest = next((ln.split()[0] for ln in listing.splitlines() if ln.endswith(" " + name)), None)
    if digest is None or hashlib.sha512(data).hexdigest() != digest:
        raise IntegrityError(f"{name} does not match the release checksums file")
    return "sha512 from the release checksums file (not pinned: --allow-unverified-download)"


def extract_caddy(data: bytes) -> bytes:
    """Return the ``caddy`` executable from a release tarball (regular member only)."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        try:
            member = archive.getmember("caddy")
        except KeyError as exc:
            raise IntegrityError("release tarball has no 'caddy' member") from exc
        if not member.isreg():
            raise IntegrityError("'caddy' in the tarball is not a regular file")
        handle = archive.extractfile(member)
        if handle is None:  # pragma: no cover - isreg() guarantees a file object
            raise IntegrityError("cannot read 'caddy' from the tarball")
        return handle.read()


def install_caddy(
    ctx: AppContext,
    tx: Transaction,
    settings: WebSettings,
    *,
    allow_unverified: bool = False,
    fetch: Any = _download,
) -> Path:
    """Install Caddy (pinned release binary, or the distribution package)."""
    target = caddy_binary_path(ctx, settings)
    if settings.caddy_source == "system":
        if ctx.cmd.which("caddy"):
            ctx.console.ok(f"using the distribution Caddy: {target}")
            return target
        from local_ai_infra.distributions.detect import detect_distribution
        from local_ai_infra.distributions.packages import package_manager_for

        manager = package_manager_for(ctx.cmd, detect_distribution(ctx.paths.os_release))
        for argv in manager.install_argv(["caddy"]):
            tx.run(argv, description="install the caddy distribution package", timeout=1800)
        return Path(ctx.cmd.which("caddy") or target)
    if target.exists():
        ctx.console.ok(f"Caddy already installed: {target}")
        return target
    versions = load_versions()
    arch = host_arch()
    url = str(versions["caddy"]["download_url"]).format(
        version=versions["caddy"]["version"], arch=arch
    )
    if ctx.dry_run:
        ctx.console.dry(f"would download {url} and verify it before installing {target}")
        return target
    ctx.console.step(f"downloading Caddy {versions['caddy']['version']} ({arch})")
    data = fetch(url, MAX_TARBALL_BYTES)
    how = verify_tarball(data, arch, versions, allow_unverified=allow_unverified, fetch=fetch)
    ctx.console.ok(f"Caddy tarball verified: {how}")
    tx.mkdir(target.parent, mode=0o755)
    tx.write_file(target, extract_caddy(data), mode=0o755)
    return target
