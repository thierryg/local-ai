"""JWS verification (webchat/jose.py): every algorithm, every refusal."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest

pytest.importorskip("cryptography")

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from local_ai_infra.webchat import jose
from tests.unit.webchat.fake_idp import Key, b64, sign

CLAIMS = {"iss": "https://idp.example.org", "sub": "u1"}
ALL = jose.SUPPORTED_ALGS


@pytest.fixture(scope="module")
def rsa_key() -> Key:
    return Key.rsa("r1")


@pytest.fixture(scope="module")
def ec_key() -> Key:
    return Key.ec("e1")


@pytest.mark.parametrize("alg", ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512"])
def test_rsa_algorithms(rsa_key: Key, alg: str) -> None:
    token = sign(CLAIMS, rsa_key, alg)
    jws = jose.verify(token, {"keys": [rsa_key.jwk()]}, ALL)
    assert jws.claims == CLAIMS
    assert jws.alg == alg


@pytest.mark.parametrize(
    ("alg", "curve"),
    [("ES256", ec.SECP256R1()), ("ES384", ec.SECP384R1()), ("ES512", ec.SECP521R1())],
)
def test_ec_algorithms(alg: str, curve: ec.EllipticCurve) -> None:
    key = Key.ec("e", curve)
    assert jose.verify(sign(CLAIMS, key, alg), {"keys": [key.jwk()]}, ALL).claims == CLAIMS


def test_bad_signature(rsa_key: Key) -> None:
    other = Key.rsa("r1")
    token = sign(CLAIMS, other, "RS256")
    with pytest.raises(jose.JoseError, match="bad signature"):
        jose.verify(token, {"keys": [rsa_key.jwk()]}, ALL)


def test_tampered_payload(rsa_key: Key) -> None:
    head, _, sig = sign(CLAIMS, rsa_key).split(".")
    forged = b64(json.dumps({**CLAIMS, "sub": "admin"}).encode())
    with pytest.raises(jose.JoseError, match="bad signature"):
        jose.verify(f"{head}.{forged}.{sig}", {"keys": [rsa_key.jwk()]}, ALL)


def test_alg_none_refused(rsa_key: Key) -> None:
    token = sign(CLAIMS, rsa_key, "none")
    with pytest.raises(jose.JoseError, match="not allowed"):
        jose.verify(token, {"keys": [rsa_key.jwk()]}, ALL)
    with pytest.raises(jose.JoseError):
        jose.verify(token, {"keys": [rsa_key.jwk()]}, ["none"])


def test_hs256_key_confusion_refused(rsa_key: Key) -> None:
    """Classic attack: HMAC-sign with the public key bytes, hoping the verifier uses them."""
    pem = rsa_key.private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    head = b64(json.dumps({"alg": "HS256", "kid": "r1"}).encode())
    body = b64(json.dumps(CLAIMS).encode())
    mac = hmac.new(pem, f"{head}.{body}".encode(), hashlib.sha256).digest()
    with pytest.raises(jose.JoseError, match="not allowed"):
        jose.verify(f"{head}.{body}.{b64(mac)}", {"keys": [rsa_key.jwk()]}, ALL)
    with pytest.raises(jose.JoseError):
        jose.verify(f"{head}.{body}.{b64(mac)}", {"keys": [rsa_key.jwk()]}, ["HS256"])


def test_alg_outside_allow_list(rsa_key: Key) -> None:
    with pytest.raises(jose.JoseError, match="not allowed"):
        jose.verify(sign(CLAIMS, rsa_key, "PS256"), {"keys": [rsa_key.jwk()]}, ["RS256"])


def test_unknown_kid(rsa_key: Key) -> None:
    other = Key.rsa("r2")
    with pytest.raises(jose.UnknownKeyError):
        jose.verify(sign(CLAIMS, other), {"keys": [rsa_key.jwk()]}, ALL)


def test_no_kid_single_key(rsa_key: Key) -> None:
    token = sign(CLAIMS, rsa_key, header={"kid": None})
    assert jose.verify(token, {"keys": [rsa_key.jwk()]}, ALL).claims == CLAIMS
    with pytest.raises(jose.UnknownKeyError):
        jose.verify(token, {"keys": [rsa_key.jwk(), Key.rsa("x").jwk()]}, ALL)


def test_key_type_must_match_alg(rsa_key: Key, ec_key: Key) -> None:
    # An EC key published under the kid of the token, token claims RS256: no compatible key.
    token = sign(CLAIMS, rsa_key, "RS256", {"kid": "e1"})
    with pytest.raises(jose.UnknownKeyError):
        jose.verify(token, {"keys": [ec_key.jwk()]}, ALL)


def test_key_alg_and_use_respected(rsa_key: Key) -> None:
    token = sign(CLAIMS, rsa_key, "RS256")
    with pytest.raises(jose.UnknownKeyError):
        jose.verify(token, {"keys": [rsa_key.jwk(alg="PS256")]}, ALL)
    with pytest.raises(jose.UnknownKeyError):
        jose.verify(token, {"keys": [rsa_key.jwk(use="enc")]}, ALL)


def test_duplicate_kid_refused(rsa_key: Key) -> None:
    with pytest.raises(jose.JoseError, match="ambiguous"):
        jose.verify(sign(CLAIMS, rsa_key), {"keys": [rsa_key.jwk(), rsa_key.jwk()]}, ALL)


def test_short_rsa_key_refused() -> None:
    weak = Key.rsa("w", bits=1024)
    with pytest.raises(jose.JoseError, match="2048"):
        jose.verify(sign(CLAIMS, weak), {"keys": [weak.jwk()]}, ALL)


def test_ec_wrong_curve_and_bad_point(ec_key: Key) -> None:
    jwk = ec_key.jwk()
    with pytest.raises(jose.UnknownKeyError):  # P-256 key, ES384 token
        jose.verify(sign(CLAIMS, Key.ec("e1", ec.SECP384R1()), "ES384"), {"keys": [jwk]}, ALL)
    bad = {**jwk, "y": jwk["x"]}
    with pytest.raises(jose.JoseError, match="curve"):
        jose.verify(sign(CLAIMS, ec_key, "ES256"), {"keys": [bad]}, ALL)


def test_ec_signature_length(ec_key: Key) -> None:
    head, body, sig = sign(CLAIMS, ec_key, "ES256").split(".")
    with pytest.raises(jose.JoseError, match="bad signature"):
        jose.verify(f"{head}.{body}.{sig[:-4]}", {"keys": [ec_key.jwk()]}, ALL)


@pytest.mark.parametrize(
    "token", ["", "a.b", "a.b.c.d.e", "!!.e30.x", "e30.e30.@@", b64(b"[]") + ".e30.", "x" * 40000]
)
def test_malformed(token: str) -> None:
    with pytest.raises(jose.JoseError):
        jose.verify(token, {"keys": []}, ALL)


def test_crit_header_refused(rsa_key: Key) -> None:
    token = sign(CLAIMS, rsa_key, header={"crit": ["exp"]})
    with pytest.raises(jose.JoseError, match="critical"):
        jose.verify(token, {"keys": [rsa_key.jwk()]}, ALL)


def test_jwks_without_keys(rsa_key: Key) -> None:
    with pytest.raises(jose.JoseError):
        jose.verify(sign(CLAIMS, rsa_key), {}, ALL)


def test_unverified_payload_for_preview(rsa_key: Key) -> None:
    assert jose.decode_unverified_payload(sign(CLAIMS, rsa_key)) == CLAIMS
    assert jose.decode_unverified_payload(json.dumps(CLAIMS)) == CLAIMS
    with pytest.raises(jose.JoseError):
        jose.decode_unverified_payload("garbage")


def test_left_half_hash() -> None:
    digest = hashlib.sha256(b"token").digest()
    assert jose.left_half_hash("token", "RS256") == b64(digest[:16])
    assert len(jose.left_half_hash("token", "ES512")) == len(b64(b"x" * 32))
