"""Verification of compact JWS (JSON Web Signature, RFC 7515) with ``cryptography``.

Scope: what an OpenID Connect relying party needs to verify ID tokens and back-channel
logout tokens signed by an IdP with an asymmetric key published as a JWK Set (RFC 7517).
Algorithms (RFC 7518 §3): RS256/384/512 (RSASSA-PKCS1-v1_5), PS256/384/512 (RSASSA-PSS,
salt length = hash length) and ES256/384/512 (ECDSA P-256/P-384/P-521, raw ``r || s``
signature). ``none`` and the HMAC algorithms (HS*) are always refused: with a public key
set, accepting HS* is the classic algorithm-confusion hole, and ``none`` is no signature.

Why not a JOSE library: ``cryptography`` is already a dependency of the ``web`` extra
(Argon2 aside, it signs the OIDC tokens of :mod:`local_ai_infra.webchat.oidc`), the
verification subset is small and fully covered by tests (every failure mode), and the
dependency set stays unchanged. Encryption (JWE), JWT creation and symmetric keys are out of
scope on purpose.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

MAX_TOKEN_LENGTH = 32768
MIN_RSA_BITS = 2048
_HASHES: dict[str, type[hashes.HashAlgorithm]] = {
    "256": hashes.SHA256,
    "384": hashes.SHA384,
    "512": hashes.SHA512,
}
_CURVES: dict[str, tuple[str, type[ec.EllipticCurve], int]] = {
    "ES256": ("P-256", ec.SECP256R1, 32),
    "ES384": ("P-384", ec.SECP384R1, 48),
    "ES512": ("P-521", ec.SECP521R1, 66),
}
SUPPORTED_ALGS: tuple[str, ...] = (
    "RS256",
    "RS384",
    "RS512",
    "PS256",
    "PS384",
    "PS512",
    "ES256",
    "ES384",
    "ES512",
)


class JoseError(Exception):
    """A token or key that must not be trusted. ``reason`` is short and safe to audit."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class UnknownKeyError(JoseError):
    """No key of the set matches the token (``kid``): the caller may refresh the set once."""


def b64url_decode(text: str) -> bytes:
    if not isinstance(text, str) or any(c in text for c in "=+/ \t\r\n"):
        raise JoseError("malformed base64url")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise JoseError("malformed base64url") from exc


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _json_object(data: bytes, what: str) -> dict[str, Any]:
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise JoseError(f"{what} is not JSON") from exc
    if not isinstance(value, dict):
        raise JoseError(f"{what} is not a JSON object")
    return value


@dataclass(frozen=True)
class Jws:
    header: dict[str, Any]
    claims: dict[str, Any]
    signing_input: bytes
    signature: bytes

    @property
    def alg(self) -> str:
        return str(self.header.get("alg", ""))

    @property
    def kid(self) -> str | None:
        kid = self.header.get("kid")
        return kid if isinstance(kid, str) else None


def parse(token: str) -> Jws:
    """Split and decode a compact JWS **without** verifying it (claims are untrusted)."""
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise JoseError("token missing or too large")
    parts = token.split(".")
    if len(parts) != 3:
        raise JoseError("not a compact JWS (JWE and unsecured tokens are refused)")
    header = _json_object(b64url_decode(parts[0]), "header")
    claims = _json_object(b64url_decode(parts[1]), "payload")
    signature = b64url_decode(parts[2])
    if "crit" in header:
        raise JoseError("critical header parameters are not supported")
    return Jws(header, claims, f"{parts[0]}.{parts[1]}".encode("ascii"), signature)


def decode_unverified_payload(token: str) -> dict[str, Any]:
    """Claims of a JWS or of a bare JSON payload, unverified (console preview only)."""
    text = token.strip()
    if text.startswith("{"):
        return _json_object(text.encode("utf-8"), "payload")
    parts = text.split(".")
    if len(parts) < 2:
        raise JoseError("neither a JSON object nor a JWT")
    return _json_object(b64url_decode(parts[1]), "payload")


# -- keys ----------------------------------------------------------------------------------------
def _int(jwk: Mapping[str, Any], name: str) -> int:
    value = jwk.get(name)
    if not isinstance(value, str) or not value:
        raise JoseError(f"JWK parameter {name!r} missing")
    return int.from_bytes(b64url_decode(value), "big")


def public_key(jwk: Mapping[str, Any]) -> rsa.RSAPublicKey | ec.EllipticCurvePublicKey:
    """The public key of a JWK (RSA or EC). Private parameters are ignored, never used."""
    kty = jwk.get("kty")
    if kty == "RSA":
        n, e = _int(jwk, "n"), _int(jwk, "e")
        if n.bit_length() < MIN_RSA_BITS:
            raise JoseError(f"RSA key shorter than {MIN_RSA_BITS} bits")
        try:
            return rsa.RSAPublicNumbers(e, n).public_key()
        except ValueError as exc:
            raise JoseError("invalid RSA key") from exc
    if kty == "EC":
        crv = jwk.get("crv")
        curve = next((c for name, c, _ in _CURVES.values() if name == crv), None)
        if curve is None:
            raise JoseError(f"unsupported EC curve {crv!r}")
        try:
            return ec.EllipticCurvePublicNumbers(
                _int(jwk, "x"), _int(jwk, "y"), curve()
            ).public_key()
        except ValueError as exc:
            raise JoseError("invalid EC key (not on the curve)") from exc
    raise JoseError(f"unsupported key type {kty!r}")


def _compatible(jwk: Mapping[str, Any], alg: str) -> bool:
    if jwk.get("use") not in (None, "sig"):
        return False
    if "alg" in jwk and jwk.get("alg") != alg:
        return False
    ops = jwk.get("key_ops")
    if isinstance(ops, list) and "verify" not in ops:
        return False
    if alg.startswith(("RS", "PS")):
        return jwk.get("kty") == "RSA"
    if alg in _CURVES:
        return jwk.get("kty") == "EC" and jwk.get("crv") == _CURVES[alg][0]
    return False


def select_key(jwks: Mapping[str, Any], jws: Jws) -> Mapping[str, Any]:
    """The JWK that must have signed ``jws`` (by ``kid``; else the only compatible key)."""
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise JoseError("JWK Set without 'keys'")
    candidates = [k for k in keys if isinstance(k, dict) and _compatible(k, jws.alg)]
    if jws.kid is not None:
        matches = [k for k in candidates if k.get("kid") == jws.kid]
        if not matches:
            raise UnknownKeyError("unknown signing key (kid)")
        if len(matches) > 1:
            raise JoseError("ambiguous signing key (duplicate kid)")
        return matches[0]
    if len(candidates) != 1:
        raise UnknownKeyError("no kid in the token and no single matching key")
    return candidates[0]


# -- verification --------------------------------------------------------------------------------
def verify_signature(jws: Jws, jwk: Mapping[str, Any]) -> None:
    alg = jws.alg
    key = public_key(jwk)
    digest = _HASHES[alg[2:]]()
    try:
        if alg.startswith("RS") and isinstance(key, rsa.RSAPublicKey):
            key.verify(jws.signature, jws.signing_input, padding.PKCS1v15(), digest)
        elif alg.startswith("PS") and isinstance(key, rsa.RSAPublicKey):
            pss = padding.PSS(mgf=padding.MGF1(digest), salt_length=digest.digest_size)
            key.verify(jws.signature, jws.signing_input, pss, digest)
        elif alg in _CURVES and isinstance(key, ec.EllipticCurvePublicKey):
            size = _CURVES[alg][2]
            if len(jws.signature) != 2 * size:
                raise JoseError("bad signature")
            r = int.from_bytes(jws.signature[:size], "big")
            s = int.from_bytes(jws.signature[size:], "big")
            key.verify(encode_dss_signature(r, s), jws.signing_input, ec.ECDSA(digest))
        else:
            raise JoseError("key type does not match the algorithm")
    except InvalidSignature as exc:
        raise JoseError("bad signature") from exc


def verify(token: str, jwks: Mapping[str, Any], allowed_algs: Sequence[str]) -> Jws:
    """Parse ``token`` and verify its signature with the JWK Set. Returns the verified JWS.

    Raises :class:`UnknownKeyError` when no key matches (refresh the set and retry once),
    :class:`JoseError` for anything else. The claims are *not* validated here."""
    jws = parse(token)
    alg = jws.alg
    if alg not in SUPPORTED_ALGS or alg not in allowed_algs:
        raise JoseError(f"algorithm {alg or 'missing'!r} not allowed")
    verify_signature(jws, select_key(jwks, jws))
    return jws


def left_half_hash(value: str, alg: str) -> str:
    """``at_hash`` / ``c_hash`` (OpenID Connect Core §3.1.3.6) for ``alg``."""
    algorithm = {"256": hashlib.sha256, "384": hashlib.sha384, "512": hashlib.sha512}[alg[2:]]
    digest = algorithm(value.encode("ascii")).digest()
    return b64url(digest[: len(digest) // 2])
