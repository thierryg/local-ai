"""Public copy of Caddy's internal root CA (/etc/local-ai/public/local-ca.pem)."""

from __future__ import annotations

import datetime as dt
import stat
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from local_ai_infra.core.paths import Paths
from local_ai_infra.services import localca


def _ca(name: str) -> tuple[bytes, bytes]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return cert.public_bytes(serialization.Encoding.PEM), key_pem


@pytest.fixture
def paths(tmp_path: Path) -> Paths:
    return Paths(tmp_path / "root")


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "caddy/pki/authorities/local/root.crt"
    path.parent.mkdir(parents=True)
    return path


def test_copy_with_public_modes(paths: Paths, source: Path) -> None:
    cert, _ = _ca("Caddy Local Authority - 2026 ECC Root")
    source.write_bytes(cert)
    result = localca.export_local_ca(paths, source)
    target = localca.local_ca_path(paths)
    assert result.status == "written"
    assert result.ok
    assert target.read_bytes() == cert
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o755
    assert result.fingerprint == localca.fingerprint(cert)
    assert len(result.fingerprint.split(":")) == 32


def test_idempotent_and_modes_enforced(paths: Paths, source: Path) -> None:
    cert, _ = _ca("root")
    source.write_bytes(cert)
    localca.export_local_ca(paths, source)
    target = localca.local_ca_path(paths)
    target.chmod(0o600)
    result = localca.export_local_ca(paths, source)
    assert result.status == "unchanged"
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_rotation_republishes_the_new_root(paths: Paths, source: Path) -> None:
    old, _ = _ca("old root")
    new, _ = _ca("new root")
    source.write_bytes(old)
    first = localca.export_local_ca(paths, source)
    source.write_bytes(new)
    second = localca.export_local_ca(paths, source)
    assert second.status == "written"
    assert second.fingerprint != first.fingerprint
    assert localca.local_ca_path(paths).read_bytes() == new


@pytest.mark.parametrize("order", ["key-first", "key-last"])
def test_private_key_material_is_never_published(paths: Paths, source: Path, order: str) -> None:
    cert, key = _ca("root")
    source.write_bytes(key + cert if order == "key-first" else cert + key)
    result = localca.export_local_ca(paths, source)
    assert result.status == "error"
    assert not result.ok
    assert "non-certificate" in result.detail
    assert not localca.local_ca_path(paths).exists()


def test_existing_copy_kept_when_the_source_turns_bad(paths: Paths, source: Path) -> None:
    cert, key = _ca("root")
    source.write_bytes(cert)
    localca.export_local_ca(paths, source)
    source.write_bytes(key)
    assert localca.export_local_ca(paths, source).status == "error"
    assert localca.local_ca_path(paths).read_bytes() == cert
    assert b"PRIVATE KEY" not in localca.local_ca_path(paths).read_bytes()


def test_missing_and_garbage_sources(paths: Paths, source: Path) -> None:
    assert localca.export_local_ca(paths, source).status == "missing"
    source.write_bytes(b"not a pem at all")
    assert localca.export_local_ca(paths, source).status == "error"


def test_remove(paths: Paths, source: Path) -> None:
    cert, _ = _ca("root")
    source.write_bytes(cert)
    localca.export_local_ca(paths, source)
    assert localca.remove_local_ca(paths)
    assert not localca.local_ca_path(paths).exists()
    assert not localca.local_ca_path(paths).parent.exists()
    assert not localca.remove_local_ca(paths)
