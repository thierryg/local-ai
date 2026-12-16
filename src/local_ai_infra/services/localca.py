"""Public copy of Caddy's internal root CA certificate (``web.tls_mode: internal``).

Caddy keeps its local CA in its data directory (``pki/authorities/local/root.crt``, readable
by Caddy only). Workstations must trust that root to reach the console and the chat without
warnings, so the *public certificate only* is copied to ``/etc/local-ai/public/local-ca.pem``
(directory 0755, file 0644). The chat service (user local-ai) serves it at
``/_auth/ca.pem`` with its fingerprint; ``local-ai clients setup`` downloads it.

The copy is refreshed by ``local-ai web setup`` and by every certificate check
(``local-ai-cert-check.timer``), so a rotated CA is republished within one check period.
Only ``CERTIFICATE`` PEM blocks are ever written: input containing any other block (a private
key, for instance) is refused, and nothing is written.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.transaction import atomic_write

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.paths import Paths

PUBLIC_DIR = "public"
CA_FILE = "local-ca.pem"
DIR_MODE = 0o755
FILE_MODE = 0o644

_BLOCK = re.compile(rb"-----BEGIN ([A-Z0-9 ]+)-----\s*(.*?)\s*-----END \1-----", re.DOTALL)


@dataclass(frozen=True)
class CaExport:
    """Outcome of :func:`export_local_ca`."""

    status: str  # written | unchanged | missing | skipped | error
    path: str
    fingerprint: str | None = None  # SHA-256 of the first certificate (DER), AA:BB:...
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status in ("written", "unchanged", "skipped")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def local_ca_path(paths: Paths) -> Path:
    return paths.etc / PUBLIC_DIR / CA_FILE


def public_certificates(pem: bytes) -> bytes:
    """The ``CERTIFICATE`` blocks of ``pem``, normalized.

    Raises ``ValueError`` when ``pem`` holds any other PEM block (private key...) or no
    certificate, or when a certificate does not parse."""
    from cryptography import x509  # noqa: PLC0415

    blocks = _BLOCK.findall(pem)
    others = sorted({label.decode() for label, _ in blocks if label != b"CERTIFICATE"})
    if others or b"PRIVATE KEY" in pem:
        raise ValueError(
            f"refusing to publish non-certificate PEM material ({', '.join(others) or 'key'})"
        )
    certs = [x509.load_pem_x509_certificate(_pem(body)) for _, body in blocks]
    if not certs:
        raise ValueError("no certificate found")
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in certs)


def fingerprint(pem: bytes) -> str:
    """SHA-256 fingerprint (``AA:BB:...``) of the first certificate of ``pem``."""
    from cryptography import x509  # noqa: PLC0415
    from cryptography.hazmat.primitives import serialization  # noqa: PLC0415

    cert = x509.load_pem_x509_certificate(pem)
    digest = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def _pem(body: bytes) -> bytes:
    return b"-----BEGIN CERTIFICATE-----\n" + body.strip() + b"\n-----END CERTIFICATE-----\n"


def export_local_ca(paths: Paths, source: Path) -> CaExport:
    """Copy the public root certificate ``source`` to ``/etc/local-ai/public/local-ca.pem``.

    Idempotent (``unchanged`` when the content is the same; modes are still enforced).
    ``missing`` when Caddy has not created its CA yet (it does at its first start)."""
    target = local_ca_path(paths)
    try:
        raw = source.read_bytes()
    except FileNotFoundError:
        return CaExport(
            "missing", str(target), detail=f"{source} not created yet (Caddy not started?)"
        )
    except OSError as exc:
        return CaExport("error", str(target), detail=f"cannot read {source}: {exc}")
    try:
        data = public_certificates(raw)
    except ValueError as exc:
        return CaExport("error", str(target), detail=str(exc))
    fp = fingerprint(data)
    try:
        target.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
        target.parent.chmod(DIR_MODE)
        if target.is_file() and target.read_bytes() == data:
            target.chmod(FILE_MODE)
            return CaExport("unchanged", str(target), fp)
        atomic_write(target, data, FILE_MODE)
    except OSError as exc:
        return CaExport("error", str(target), fp, f"cannot write {target}: {exc}")
    return CaExport("written", str(target), fp)


def export_for_console(ctx: AppContext) -> CaExport:
    """Export when the console uses ``tls_mode: internal``; ``skipped`` otherwise."""
    from local_ai_infra.webadmin.caddy import CaddyLayout  # noqa: PLC0415
    from local_ai_infra.webadmin.server import web_settings_for  # noqa: PLC0415

    target = local_ca_path(ctx.paths)
    if web_settings_for(ctx).tls_mode != "internal":
        return CaExport("skipped", str(target), detail="tls_mode is not internal")
    return export_local_ca(ctx.paths, CaddyLayout.from_ctx(ctx).local_ca_root())


def remove_local_ca(paths: Paths) -> bool:
    """Remove the public copy (uninstall of the console). True when a file was removed."""
    target = local_ca_path(paths)
    try:
        target.unlink()
    except FileNotFoundError:
        return False
    with contextlib.suppress(OSError):
        target.parent.rmdir()  # only when empty
    return True
