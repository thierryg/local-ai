"""TOTP against the RFC 6238 Appendix B test vectors (SHA-1, 8 digits) and our 6-digit use."""

from __future__ import annotations

import base64
from urllib.parse import parse_qs, urlsplit

import pytest

from local_ai_infra.core import totp

RFC_SECRET = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize(
    ("timestamp", "expected"),
    [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ],
)
def test_rfc6238_vectors(timestamp: int, expected: str) -> None:
    assert totp.hotp(RFC_SECRET, timestamp // 30, digits=8) == expected


def test_verify_accepts_drift_and_refuses_replay() -> None:
    secret = totp.generate_secret()
    now = 1_800_000_000.0
    code = totp.totp(secret, now)
    step = totp.verify(secret, code, now=now)
    assert step == totp.current_step(now)
    assert totp.verify(secret, code, now=now + 30) == step  # one step of drift
    assert totp.verify(secret, code, now=now + 90) is None  # too old
    assert totp.verify(secret, code, now=now, last_step=step) is None  # replay


@pytest.mark.parametrize("code", ["", "12345", "1234567", "abcdef", "12 34 5x"])
def test_verify_rejects_malformed(code: str) -> None:
    assert totp.verify(totp.generate_secret(), code) is None


def test_secret_and_uri() -> None:
    secret = totp.generate_secret()
    assert len(base64.b32decode(secret + "=" * (-len(secret) % 8))) == totp.SECRET_BYTES
    uri = totp.provisioning_uri(secret, "alice@example.org", "Local AI")
    parts = urlsplit(uri)
    assert parts.scheme == "otpauth"
    assert parts.netloc == "totp"
    query = parse_qs(parts.query)
    assert query["secret"] == [secret]
    assert query["issuer"] == ["Local AI"]
    assert query["digits"] == ["6"]


def test_recovery_codes() -> None:
    codes = totp.generate_recovery_codes()
    assert len(codes) == totp.RECOVERY_CODES
    assert len(set(codes)) == len(codes)
    code = codes[0]
    assert totp.recovery_digest(code) == totp.recovery_digest(code.upper().replace("-", " "))
