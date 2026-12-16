"""Workstation profile of ``local-ai clients``: where the server is and how to reach it.

``local-ai clients login`` writes, for the invoking user only (never root)::

    ~/.config/local-ai/             mode 0700
        client.toml                 0600  server URL, token file path, CA paths, default model
        token                       0600  the personal API token (unless --token-file is used)
        ca.pem                      0600  the server's private CA (TLS mode "internal")
        ca-bundle.pem               0600  system roots + ca.pem (for SSL_CERT_FILE users)

Every later ``clients`` command (configure, env, test, check-backend, install --configure,
setup) uses these values by default; command-line flags still override them. The module is
pure standard library plus ``certifi`` (a dependency of httpx), so it works on a Linux or
macOS workstation installed with ``uv tool install`` / ``pipx`` and no server extras.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import ssl
import tempfile
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path

from local_ai_infra.core.errors import ConfigError, IntegrityError

CONFIG_DIR = Path(".config") / "local-ai"
PROFILE_NAME = "client.toml"
TOKEN_NAME = "token"  # noqa: S105 - a file NAME, not a secret
CA_NAME = "ca.pem"
BUNDLE_NAME = "ca-bundle.pem"

#: Largest CA file accepted (a root certificate is ~1-2 KiB; bundles of a few roots fit).
MAX_CA_BYTES = 64 * 1024

_PEM_RE = re.compile(
    rb"-----BEGIN CERTIFICATE-----\s+([A-Za-z0-9+/=\s]+?)-----END CERTIFICATE-----"
)

#: System CA bundles tried, in order, when building ``ca-bundle.pem`` (after $SSL_CERT_FILE
#: and Python's OpenSSL default). certifi (installed with httpx) is the last resort.
SYSTEM_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",  # Debian, Ubuntu, Arch, Alpine
    "/etc/pki/tls/certs/ca-bundle.crt",  # Fedora, RHEL, Rocky, Alma
    "/etc/ssl/ca-bundle.pem",  # openSUSE
    "/etc/ssl/cert.pem",  # macOS, BSD
)


@dataclass(frozen=True)
class ProfilePaths:
    home: Path

    @property
    def directory(self) -> Path:
        return self.home / CONFIG_DIR

    @property
    def profile(self) -> Path:
        return self.directory / PROFILE_NAME

    @property
    def token(self) -> Path:
        return self.directory / TOKEN_NAME

    @property
    def ca(self) -> Path:
        return self.directory / CA_NAME

    @property
    def bundle(self) -> Path:
        return self.directory / BUNDLE_NAME


@dataclass
class ClientProfile:
    """Content of ``client.toml`` (every field optional)."""

    server: str | None = None
    """Root URL of the API front, without ``/v1`` (``https://host:8443``)."""
    token_file: str | None = None
    ca_file: str | None = None
    ca_bundle: str | None = None
    ca_fingerprint: str | None = None
    """SHA-256 of the trusted CA (DER), as confirmed by the user at login."""
    default_model: str | None = None
    updated: str | None = None

    def to_toml(self) -> str:
        lines = [
            "# Written by `local-ai clients login` / `setup`. No secret in this file:",
            "# the token is read from token_file at run time.",
        ]
        for item in fields(self):
            value = getattr(self, item.name)
            if value is not None:
                # JSON string escaping is a valid subset of TOML basic strings.
                lines.append(f"{item.name} = {json.dumps(str(value))}")
        return "\n".join(lines) + "\n"

    @classmethod
    def from_toml(cls, text: str) -> ClientProfile:
        data = tomllib.loads(text)
        known = {f.name for f in fields(cls)}
        values = {k: str(v) for k, v in data.items() if k in known and v is not None}
        return cls(**values)

    @property
    def logged_in(self) -> bool:
        return bool(self.server)


def load_profile(paths: ProfilePaths) -> ClientProfile | None:
    """The stored profile, ``None`` when absent; a broken file is a :class:`ConfigError`."""
    try:
        text = paths.profile.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ConfigError(f"cannot read {paths.profile}: {exc.strerror}") from exc
    try:
        return ClientProfile.from_toml(text)
    except (tomllib.TOMLDecodeError, TypeError) as exc:
        raise ConfigError(
            f"invalid {paths.profile}: {exc}",
            hint="fix the file or run `local-ai clients login` again",
        ) from exc


# -- private files ---------------------------------------------------------------------
def ensure_private_dir(path: Path) -> None:
    """Create ``path`` (and parents) and make sure only the owner can enter it."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.stat().st_mode & 0o077:
        path.chmod(0o700)


def write_private(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Atomic write with ``mode`` set before any byte is written (no readable window)."""
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def loose_permissions(path: Path) -> bool:
    """``True`` when group or others may read the file (a token file must be 0600)."""
    try:
        return bool(path.stat().st_mode & 0o077)
    except OSError:
        return False


# -- certificates ----------------------------------------------------------------------
def pem_certificates(data: bytes) -> list[bytes]:
    """DER bytes of every ``CERTIFICATE`` PEM block; :class:`IntegrityError` if none.

    Private keys or other PEM types are refused: a CA file must hold certificates only."""
    if len(data) > MAX_CA_BYTES:
        raise IntegrityError(f"CA file too large ({len(data)} bytes, limit {MAX_CA_BYTES})")
    if b"PRIVATE KEY" in data:
        raise IntegrityError("the CA file contains a private key: refusing it")
    ders = []
    for match in _PEM_RE.finditer(data):
        try:
            ders.append(base64.b64decode(b"".join(match.group(1).split()), validate=True))
        except binascii.Error as exc:
            raise IntegrityError(f"invalid base64 in a CERTIFICATE block: {exc}") from exc
    if not ders:
        raise IntegrityError("no PEM CERTIFICATE block found (expected a .pem/.crt file)")
    try:
        ssl.create_default_context(cadata=data.decode("ascii", "replace"))
    except (ssl.SSLError, ValueError) as exc:
        raise IntegrityError(f"the CA file is not a usable X.509 certificate: {exc}") from exc
    return ders


def fingerprint(der: bytes) -> str:
    """SHA-256 fingerprint ``AB:CD:...`` (same format as the console and the account page)."""
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def normalize_fingerprint(value: str) -> str:
    """Accept ``AB:CD...``, ``ab cd ...``, ``sha256:abcd...``; return the canonical form."""
    raw = value.strip().lower().removeprefix("sha256:").removeprefix("sha256=")
    digits = re.sub(r"[\s:]", "", raw)
    if not re.fullmatch(r"[0-9a-f]{64}", digits):
        raise IntegrityError("not a SHA-256 fingerprint (64 hexadecimal digits, colons optional)")
    upper = digits.upper()
    return ":".join(upper[i : i + 2] for i in range(0, 64, 2))


def system_bundle(environ: Mapping[str, str]) -> Path | None:
    """The system CA bundle the combined bundle starts from."""
    candidates: list[str] = []
    if environ.get("SSL_CERT_FILE"):
        candidates.append(environ["SSL_CERT_FILE"])
    default = ssl.get_default_verify_paths().cafile
    if default:
        candidates.append(default)
    candidates += SYSTEM_BUNDLES
    for item in candidates:
        path = Path(item)
        if path.is_file() and os.access(path, os.R_OK):
            return path
    try:
        import certifi  # noqa: PLC0415 - installed with httpx; only needed here
    except ImportError:  # pragma: no cover - httpx depends on certifi
        return None
    return Path(certifi.where())


def combined_bundle(ca_pem: bytes, environ: Mapping[str, str]) -> tuple[bytes, Path | None]:
    """System roots + the private CA (``SSL_CERT_FILE`` replaces the default roots, so the
    CA alone would break every other HTTPS destination of the client)."""
    source = system_bundle(environ)
    base = source.read_bytes() if source is not None else b""
    if base and not base.endswith(b"\n"):
        base += b"\n"
    marker = b"# local-ai private CA (added by `local-ai clients login`)\n"
    return base + marker + ca_pem.strip() + b"\n", source


def tls_context(ca_file: Path | None) -> ssl.SSLContext:
    """System trust store (certifi when it is empty, e.g. python.org builds on macOS),
    plus the private CA when given."""
    context = ssl.create_default_context()
    if not context.get_ca_certs() and not context.cert_store_stats().get("x509_ca"):
        try:
            import certifi  # noqa: PLC0415

            context.load_verify_locations(cafile=certifi.where())
        except ImportError:  # pragma: no cover
            pass
    if ca_file is not None:
        context.load_verify_locations(cafile=str(ca_file))
    return context
