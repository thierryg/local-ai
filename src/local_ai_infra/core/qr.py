"""QR codes for TOTP enrollment (console admins and chat users), rendered as inline SVG.

The encoder is ``segno`` (pure Python, BSD-3-Clause, no dependencies), an **optional**
extra (``pip install 'local-ai-infra[qr]'``): servers are often offline and the second
factor must not depend on it. Without it :func:`qr_svg` returns ``None`` and the pages show
the ``otpauth://`` URI and the base32 secret as text, which every authenticator app accepts.
No network call, no external image service: the secret never leaves the server.
"""

from __future__ import annotations

import importlib
import io
from typing import Any

from local_ai_infra.core.totp import provisioning_uri

MAX_DATA = 1024


def otpauth_uri(issuer: str, account: str, secret: str) -> str:
    """Key Uri Format (``otpauth://totp/Issuer:account?secret=...``), percent-encoded."""
    return provisioning_uri(secret, account, issuer)


def _segno() -> Any | None:
    try:
        return importlib.import_module("segno")
    except ImportError:
        return None


def qr_svg(data: str, *, scale: int = 4) -> str | None:
    """Inline ``<svg>`` of ``data`` (error correction M), or ``None`` without ``segno``."""
    if not data or len(data) > MAX_DATA:
        raise ValueError(f"QR payload must be 1 to {MAX_DATA} characters")
    segno = _segno()
    if segno is None:
        return None
    code = segno.make(data, error="m", micro=False)
    buffer = io.BytesIO()
    code.save(
        buffer,
        kind="svg",
        scale=max(1, min(int(scale), 20)),
        border=4,
        xmldecl=False,
        svgns=True,
        title="QR code",
        nl=False,
    )
    return buffer.getvalue().decode("utf-8")


__all__ = ["otpauth_uri", "qr_svg"]
