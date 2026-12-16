"""QR helper: optional segno, otpauth URI."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest

from local_ai_infra.core import qr


def test_otpauth_uri_is_percent_encoded() -> None:
    uri = qr.otpauth_uri("local-ai admin", "alice@example.org", "JBSWY3DPEHPK3PXP")
    assert uri.startswith("otpauth://totp/local-ai%20admin:alice@example.org?")
    assert "secret=JBSWY3DPEHPK3PXP" in uri
    assert "issuer=local-ai+admin" in uri
    assert " " not in uri


def test_qr_svg_without_segno_returns_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "segno", None)  # import fails
    assert qr.qr_svg("otpauth://totp/x?secret=A") is None


def test_qr_svg_with_segno(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Code:
        def save(self, out: Any, **kwargs: Any) -> None:
            seen.update(kwargs)
            out.write(b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')

    def make(data: str, **kwargs: Any) -> Code:
        seen["data"] = data
        return Code()

    monkeypatch.setitem(sys.modules, "segno", SimpleNamespace(make=make))
    svg = qr.qr_svg("otpauth://totp/x?secret=A", scale=99)
    assert svg is not None
    assert svg.startswith("<svg")
    assert seen["kind"] == "svg"
    assert seen["scale"] == 20
    assert seen["xmldecl"] is False


@pytest.mark.parametrize("data", ["", "x" * 2000])
def test_qr_svg_rejects_bad_payloads(data: str) -> None:
    with pytest.raises(ValueError, match="QR payload"):
        qr.qr_svg(data)
