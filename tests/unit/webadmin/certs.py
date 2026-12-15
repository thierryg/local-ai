"""Test PKI: Let's Encrypt-like, staging, self-signed, expired, short-lived certificates and
a loopback TLS server (Python ssl in a thread). No network, no Let's Encrypt."""

from __future__ import annotations

import datetime as dt
import socket
import ssl
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

PEM = serialization.Encoding.PEM


@dataclass
class CA:
    cert: x509.Certificate
    key: ec.EllipticCurvePrivateKey

    @property
    def pem(self) -> bytes:
        return self.cert.public_bytes(PEM)


def _name(cn: str, org: str | None = None) -> x509.Name:
    attrs = [x509.NameAttribute(NameOID.COUNTRY_NAME, "US")]
    if org:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, org))
    attrs.append(x509.NameAttribute(NameOID.COMMON_NAME, cn))
    return x509.Name(attrs)


def make_ca(cn: str, org: str | None, parent: CA | None = None) -> CA:
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    subject = _name(cn, org)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(parent.cert.subject if parent else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=365))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(parent.key if parent else key, hashes.SHA256())
    )
    return CA(cert, key)


def le_chain(*, staging: bool = False) -> tuple[CA, CA]:
    """(intermediate, root) named like Let's Encrypt production or staging."""
    if staging:
        root = make_ca("(STAGING) Pretend Pear X1", "(STAGING) Internet Security Research Group")
        inter = make_ca("(STAGING) Artificial Amaranth YE1", "(STAGING) Let's Encrypt", root)
    else:
        root = make_ca("Test ISRG Root X1", "Internet Security Research Group")
        inter = make_ca("YE1", "Let's Encrypt", root)
    return inter, root


def issue(
    name: str,
    issuer: CA | None,
    *,
    days_left: float = 60.0,
    lifetime_days: float = 90.0,
    sans: list[str] | None = None,
) -> tuple[bytes, bytes]:
    """(leaf PEM, key PEM); ``issuer=None`` = self-signed. Negative days_left = expired."""
    key = ec.generate_private_key(ec.SECP256R1())
    end = dt.datetime.now(dt.UTC) + dt.timedelta(days=days_left)
    start = end - dt.timedelta(days=lifetime_days)
    subject = _name(name)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer.cert.subject if issuer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(end)
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(n) for n in (sans or [name])]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
    )
    if issuer is not None:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.key.public_key()),
            critical=False,
        )
    cert = builder.sign(issuer.key if issuer else key, hashes.SHA256())
    key_pem = key.private_bytes(
        PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    return cert.public_bytes(PEM), key_pem


class TLSServer:
    """Loopback TLS server on an ephemeral port; certificate swappable at run time."""

    def __init__(self, tmp: Path, chain_pem: bytes, key_pem: bytes) -> None:
        self.tmp = tmp
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = int(self.sock.getsockname()[1])
        self._stop = threading.Event()
        self.handshakes = 0
        self.load(chain_pem, key_pem)
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def load(self, chain_pem: bytes, key_pem: bytes) -> None:
        cert, key = self.tmp / f"srv-{self.handshakes}.crt", self.tmp / f"srv-{self.handshakes}.key"
        cert.write_bytes(chain_pem)
        key.write_bytes(key_pem)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.context = context

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            with suppress(OSError, ssl.SSLError):
                conn.settimeout(2)
                tls = self.context.wrap_socket(conn, server_side=True)
                self.handshakes += 1
                tls.close()
            with suppress(OSError):
                conn.close()

    def start(self) -> TLSServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self.sock.close()


@contextmanager
def tls_server(tmp: Path, chain_pem: bytes, key_pem: bytes) -> Iterator[TLSServer]:
    server = TLSServer(tmp, chain_pem, key_pem).start()
    try:
        yield server
    finally:
        server.stop()
