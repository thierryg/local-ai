# ruff: noqa: PLC0415 - cryptography and peer subsystems are imported lazily
"""TLS certificate status of every site Caddy serves (console port, API front port).

Shared by the web console (Certificates page, dashboard badge, banner, JSON API),
``local-ai web cert status|check``, ``local-ai doctor`` and the metrics agent (through the
status file written by ``local-ai-cert-check.service``).

For each site three views are combined:

* **served** - what clients actually get: a TLS handshake to ``127.0.0.1:<port>`` with
  SNI = the configured name (the address itself when the name is an IP: no SNI then).
  The chain is read with verification disabled, then a second
  handshake verifies it against the system trust store (or the Caddy local CA root for
  ``tls internal``); hostname matching is computed separately so both verdicts are shown.
* **stored** - Caddy's storage (``$XDG_DATA_HOME/caddy/certificates/<issuer>/<name>/``):
  ``<name>.crt`` and ``<name>.json`` only, to show the renewal state. Private keys are never
  opened. The directory is 0700 ``local-ai-caddy``: when the console user cannot read it,
  the copy recorded by the (root) check service is used, or the page says so.
* **renewal expectation** - when Caddy should have renewed.

Renewal facts (verified 2026-12-15, docs/research/tls-certificates.md):

* certmagic ``maintain.go``: ``DefaultRenewalWindowRatio = 1.0 / 3.0`` (renew when 1/3 of
  the lifetime remains), ``DefaultRenewCheckInterval = 10 * time.Minute``; certmagic main
  39d4023d (2026-12-13), Caddy v2.11.9 pins certmagic v0.25.6. No automatic ratio change for
  short-lived certificates. When ACME Renewal Information (ARI, RFC 9773; certmagic
  v0.21.0 / Caddy v2.8.0, May 2024) suggests a window, certmagic renews at a time selected
  inside it (``renewal_info`` in the ``.json`` metadata). Emergency renewal below 1/50 of
  the lifetime. Failed attempts back off exponentially up to 1 day
  (https://caddyserver.com/docs/automatic-https).
* Let's Encrypt lifetimes (https://letsencrypt.org/docs/profiles/, updated 2026-10-04;
  https://letsencrypt.org/2025/12/02/from-90-to-45/): ``classic`` 90 days (default),
  ``tlsserver`` 45 days (since 2026-05-13), ``shortlived`` ~6 days (160 h, GA 2026-01-15);
  ``classic`` becomes 64 days on 2027-02-10 and 45 days on 2028-02-16. Thresholds are
  therefore derived from each certificate's own lifetime, never from a constant 90 days.
* Issuers (https://letsencrypt.org/certificates/, 2026-11-11): production intermediates
  carry O="Let's Encrypt" (YE1/YE2/YR1/YR2 at the time of writing; not hardcoded);
  staging intermediates have a CN starting with "(STAGING)"
  (https://letsencrypt.org/docs/staging-environment/, 2026-04-10). Older staging chains
  used "Fake LE" names.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from local_ai_infra.core.transaction import atomic_write
from local_ai_infra.i18n import N_, format_datetime, gettext, ngettext

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.web import WebSettings

OK, WARNING, CRITICAL, UNKNOWN = "OK", "WARNING", "CRITICAL", "UNKNOWN"
LEVELS = (OK, WARNING, CRITICAL, UNKNOWN)
_RANK = {OK: 0, UNKNOWN: 1, WARNING: 2, CRITICAL: 3}

RENEWAL_WINDOW_RATIO = 1.0 / 3.0  # certmagic DefaultRenewalWindowRatio (verified 2026-12-15)
RENEW_CHECK_INTERVAL = 600.0  # certmagic DefaultRenewCheckInterval: 10 min
GRACE_MIN, GRACE_MAX = 3600.0, 2 * 86400.0
CERT_STATE_DIR = "/var/lib/local-ai-cert"
"""Root-owned (0755) output directory of local-ai-cert-check/-renew.service."""
STATUS_FILE = "status.json"
LE_ISSUER_DIRS = {
    "acme-v02.api.letsencrypt.org-directory": "letsencrypt",
    "acme-staging-v02.api.letsencrypt.org-directory": "letsencrypt-staging",
    "local": "internal",
}
JOURNAL_HINT = "journalctl -u local-ai-caddy.service -e"
ACME_HINT = (
    "Caddy could not renew: check that port 80 is reachable from the Internet (HTTP-01), "
    "that the domain still resolves to this host, and Let's Encrypt rate limits; "
    f"see {JOURNAL_HINT}"
)


# -- UI texts ------------------------------------------------------------------------------
class Span:
    """A duration inside a :class:`UiText`: English text in records, localized on pages."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def __str__(self) -> str:
        return _human(self.seconds)

    def localized(self) -> str:
        seconds = self.seconds
        if seconds >= 2 * 86400:
            n = round(seconds / 86400)
            return ngettext("%(num)d day", "%(num)d days", n)
        if seconds >= 7200:
            n = round(seconds / 3600)
            return ngettext("%(num)d hour", "%(num)d hours", n)
        n = round(max(seconds, 0) / 60)
        return ngettext("%(num)d minute", "%(num)d minutes", n)


class Moment:
    """A UTC time inside a :class:`UiText` (records: ``YYYY-MM-DD HH:MM UTC``)."""

    def __init__(self, value: datetime, *, date_only: bool = False) -> None:
        self.value = value
        self.date_only = date_only

    def __str__(self) -> str:
        return f"{self.value:%Y-%m-%d}" if self.date_only else f"{self.value:%Y-%m-%d %H:%M} UTC"

    def localized(self) -> str:
        return format_datetime(self.value, date_only=self.date_only)


class UiText(str):
    """A status message: the English text (records, JSON API, CLI, logs) that the console
    pages translate with :func:`localize` (key: the English template, see i18n)."""

    key: str
    params: dict[str, Any]

    def __new__(cls, key: str, /, **params: Any) -> UiText:
        text = key % {k: str(v) for k, v in params.items()} if params else key
        obj = super().__new__(cls, text)
        obj.key = key
        obj.params = params
        return obj

    def localized(self) -> str:
        values = {
            k: v.localized() if isinstance(v, Span | Moment | UiText) else v
            for k, v in self.params.items()
        }
        return gettext(self.key, **values)


def localize(value: Any) -> Any:
    """The text of ``value`` in the current language when it is a :class:`UiText`."""
    return value.localized() if isinstance(value, UiText) else value


# -- certificate parsing ----------------------------------------------------------------
@dataclass(frozen=True)
class CertDetails:
    subject: str
    sans: tuple[str, ...]
    issuer: str
    issuer_cn: str
    issuer_org: str
    serial: str
    not_before: str  # ISO 8601 UTC
    not_after: str
    key_type: str
    key_size: int | None
    signature_algorithm: str
    sha256: str  # colon-separated upper-case hex
    ca_kind: str  # letsencrypt | letsencrypt-staging | internal | self-signed | other

    @property
    def not_before_dt(self) -> datetime:
        return datetime.fromisoformat(self.not_before)

    @property
    def not_after_dt(self) -> datetime:
        return datetime.fromisoformat(self.not_after)

    @property
    def lifetime_seconds(self) -> float:
        return max((self.not_after_dt - self.not_before_dt).total_seconds(), 1.0)

    @property
    def issuer_label(self) -> str:
        return {
            "letsencrypt": f"Let's Encrypt {self.issuer_cn}".strip(),
            "letsencrypt-staging": f"Let's Encrypt STAGING {self.issuer_cn}".strip(),
            "internal": UiText(N_("Caddy local CA")),
            "self-signed": UiText(N_("self-signed")),
        }.get(self.ca_kind, self.issuer_cn or self.issuer_org or self.issuer)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["sans"] = list(self.sans)
        data["issuer_label"] = self.issuer_label
        data["lifetime_days"] = round(self.lifetime_seconds / 86400, 2)
        return data


def classify_issuer(issuer_cn: str, issuer_org: str, *, self_signed: bool) -> str:
    """Identify the CA family from the issuer name (no intermediate name list)."""
    text = f"{issuer_cn} {issuer_org}"
    if "(STAGING)" in text.upper() or "FAKE LE" in text.upper():
        return "letsencrypt-staging"
    if issuer_org == "Let's Encrypt":
        return "letsencrypt"
    if "Caddy Local Authority" in text:
        return "internal"
    if self_signed:
        return "self-signed"
    return "other"


def _fingerprint(der: bytes) -> str:
    digest = hashlib.sha256(der).hexdigest().upper()
    return ":".join(digest[i : i + 2] for i in range(0, len(digest), 2))


def parse_certificate(data: bytes) -> CertDetails:
    """Parse a DER or PEM certificate (``ValueError`` if it is neither)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
    from cryptography.x509.oid import NameOID

    cert = (
        x509.load_pem_x509_certificate(data)
        if data.lstrip().startswith(b"-----BEGIN")
        else x509.load_der_x509_certificate(data)
    )

    def attr(name: x509.Name, oid: x509.ObjectIdentifier) -> str:
        values = name.get_attributes_for_oid(oid)
        return str(values[0].value) if values else ""

    sans: list[str] = []
    with contextlib.suppress(x509.ExtensionNotFound):
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        sans += ext.get_values_for_type(x509.DNSName)
        sans += [str(ip) for ip in ext.get_values_for_type(x509.IPAddress)]
    key = cert.public_key()
    key_size: int | None = None
    if isinstance(key, rsa.RSAPublicKey):
        key_type, key_size = "RSA", key.key_size
    elif isinstance(key, ec.EllipticCurvePublicKey):
        key_type, key_size = f"ECDSA {key.curve.name}", key.curve.key_size
    elif isinstance(key, ed25519.Ed25519PublicKey):
        key_type = "Ed25519"
    elif isinstance(key, ed448.Ed448PublicKey):
        key_type = "Ed448"
    elif isinstance(key, dsa.DSAPublicKey):
        key_type, key_size = "DSA", key.key_size
    else:
        key_type = type(key).__name__
    sig = cert.signature_algorithm_oid
    sig_name = getattr(sig, "_name", None) or sig.dotted_string
    issuer_cn = attr(cert.issuer, NameOID.COMMON_NAME)
    issuer_org = attr(cert.issuer, NameOID.ORGANIZATION_NAME)
    return CertDetails(
        subject=cert.subject.rfc4514_string(),
        sans=tuple(sans),
        issuer=cert.issuer.rfc4514_string(),
        issuer_cn=issuer_cn,
        issuer_org=issuer_org,
        serial=format(cert.serial_number, "x"),
        not_before=cert.not_valid_before_utc.isoformat(),
        not_after=cert.not_valid_after_utc.isoformat(),
        key_type=key_type,
        key_size=key_size,
        signature_algorithm=str(sig_name),
        sha256=_fingerprint(cert.public_bytes(serialization.Encoding.DER)),
        ca_kind=classify_issuer(issuer_cn, issuer_org, self_signed=cert.issuer == cert.subject),
    )


def name_matches(host: str, pattern: str) -> bool:
    """RFC 6125 matching: exact, or one left-most ``*`` label."""
    host, pattern = host.lower().rstrip("."), pattern.lower().rstrip(".")
    if pattern.startswith("*."):
        return host.count(".") == pattern.count(".") and host.endswith(pattern[1:])
    return host == pattern


def hostname_ok(details: CertDetails, host: str) -> bool:
    if details.sans:
        return any(name_matches(host, n) for n in details.sans)
    cn = details.subject.split("CN=", 1)[1].split(",", 1)[0] if "CN=" in details.subject else ""
    return bool(cn) and name_matches(host, cn)


# -- served certificate -----------------------------------------------------------------
@dataclass
class Served:
    details: CertDetails | None = None
    chain_length: int = 0
    chain: list[str] = field(default_factory=list)  # issuer labels, leaf first
    trusted: bool | None = None
    trust_error: str | None = None
    trust_store: str = "system"
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "details": self.details.to_dict() if self.details else None,
            "chain_length": self.chain_length,
            "chain": self.chain,
            "trusted": self.trusted,
            "trust_error": self.trust_error,
            "trust_store": self.trust_store,
            "error": self.error,
        }


_ENCODING_DER = 2  # _ssl.ENCODING_DER (ssl.Certificate.public_bytes format)


def _peer_chain(tls: ssl.SSLSocket) -> list[bytes]:
    """DER chain as sent by the server (public API in Python >= 3.13, private before)."""
    getter = getattr(tls, "get_unverified_chain", None)
    if getter is None:
        sslobj = getattr(tls, "_sslobj", None)
        getter = getattr(sslobj, "get_unverified_chain", None)
    if getter is not None:
        chain = getter() or []
        out = []
        for item in chain:
            out.append(item if isinstance(item, bytes) else item.public_bytes(_ENCODING_DER))
        if out:
            return out
    leaf = tls.getpeercert(binary_form=True)
    return [leaf] if leaf else []


def fetch_served(
    address: str,
    port: int,
    server_name: str,
    *,
    cafile: Path | None = None,
    timeout: float = 5.0,
) -> Served:
    """Read the served chain, then verify it (trust store / ``cafile``) in a second handshake."""
    read = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    read.check_hostname = False
    read.verify_mode = ssl.CERT_NONE  # only to READ the chain; verified below
    try:
        with (
            socket.create_connection((address, port), timeout=timeout) as raw,
            read.wrap_socket(raw, server_hostname=server_name) as tls,
        ):
            chain = _peer_chain(tls)
    except (OSError, ssl.SSLError) as exc:
        return Served(error=f"TLS handshake with {address}:{port} (SNI {server_name}): {exc}")
    if not chain:
        return Served(error="the server sent no certificate")
    try:
        details = [parse_certificate(der) for der in chain]
    except ValueError as exc:
        return Served(error=f"unparsable certificate: {exc}")
    served = Served(
        details=details[0],
        chain_length=len(chain),
        chain=[d.subject for d in details],
        trust_store=str(cafile) if cafile else "system",
    )
    verify = ssl.create_default_context(cafile=str(cafile) if cafile else None)
    verify.check_hostname = False  # hostname is reported separately (hostname_ok)
    try:
        with (
            socket.create_connection((address, port), timeout=timeout) as raw,
            verify.wrap_socket(raw, server_hostname=server_name),
        ):
            served.trusted = True
    except ssl.SSLCertVerificationError as exc:
        served.trusted, served.trust_error = False, str(exc.verify_message or exc)
    except (OSError, ssl.SSLError) as exc:
        served.trusted, served.trust_error = None, f"verification handshake failed: {exc}"
    return served


# -- stored certificate (Caddy storage) ---------------------------------------------------
@dataclass
class Stored:
    readable: bool
    note: str = ""
    issuer_dir: str | None = None
    path: str | None = None
    details: CertDetails | None = None
    ari_window: tuple[str, str] | None = None
    ari_selected: str | None = None
    as_of: float | None = None  # copied from the status file of the check service

    def to_dict(self) -> dict[str, Any]:
        return {
            "readable": self.readable,
            "note": self.note,
            "issuer_dir": self.issuer_dir,
            "path": self.path,
            "details": self.details.to_dict() if self.details else None,
            "ari_window": list(self.ari_window) if self.ari_window else None,
            "ari_selected": self.ari_selected,
            "as_of": self.as_of,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Stored:
        det = data.get("details")
        window = data.get("ari_window")
        return cls(
            readable=bool(data.get("readable")),
            note=str(data.get("note") or ""),
            issuer_dir=data.get("issuer_dir"),
            path=data.get("path"),
            details=_details_from(det) if isinstance(det, dict) else None,
            ari_window=(str(window[0]), str(window[1])) if window else None,
            ari_selected=data.get("ari_selected"),
            as_of=data.get("as_of"),
        )


def _details_from(data: Mapping[str, Any]) -> CertDetails:
    names = {f for f in CertDetails.__dataclass_fields__}
    values = {k: v for k, v in data.items() if k in names}
    values["sans"] = tuple(values.get("sans") or ())
    return CertDetails(**values)


def certificates_dir(caddy_data: Path) -> Path:
    """``$XDG_DATA_HOME/caddy/certificates`` (certmagic KeyBuilder layout)."""
    return caddy_data / "caddy" / "certificates"


def safe_name(name: str) -> str:
    """certmagic ``StorageKeys.Safe``: lower-case, ``*`` -> ``wildcard_``, ``:`` -> ``-``."""
    name = name.strip().lower().replace(" ", "_").replace("*", "wildcard_")
    name = name.replace("+", "_plus_").replace(":", "-").replace("..", "")
    return "".join(c for c in name if c.isalnum() or c in "-_.@")


def read_stored(caddy_data: Path, name: str, preferred: Iterable[str] = ()) -> Stored:
    """Certificate + metadata Caddy stored for ``name`` (never the ``.key``)."""
    base = certificates_dir(caddy_data)
    key = safe_name(name)
    try:
        issuers = sorted(p.name for p in base.iterdir() if p.is_dir())
    except FileNotFoundError:
        return Stored(readable=True, note=f"no certificate stored yet in {base}")
    except PermissionError:
        return Stored(
            readable=False,
            note=f"{base} is not readable by this user (0700 local-ai-caddy); "
            "the check service (root) records it",
        )
    order = [i for i in preferred if i in issuers] + [i for i in issuers if i not in preferred]
    for issuer in order:
        crt = base / issuer / key / f"{key}.crt"
        try:
            pem = crt.read_bytes()
        except FileNotFoundError:
            continue
        except PermissionError:
            return Stored(readable=False, note=f"{crt} is not readable by this user")
        stored = Stored(readable=True, issuer_dir=issuer, path=str(crt))
        try:
            stored.details = parse_certificate(pem)
        except ValueError as exc:
            stored.note = f"{crt}: {exc}"
            return stored
        meta = base / issuer / key / f"{key}.json"
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            info = json.loads(meta.read_text("utf-8")).get("issuer_data") or {}
            ari = info.get("renewal_info") or {}
            window = ari.get("suggestedWindow") or {}
            if window.get("start") and window.get("end"):
                stored.ari_window = (str(window["start"]), str(window["end"]))
            if ari.get("_selectedTime"):
                stored.ari_selected = str(ari["_selectedTime"])
        return stored
    return Stored(readable=True, note=f"no stored certificate for {name} under {base}")


# -- renewal expectation ------------------------------------------------------------------
def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def renewal_grace(lifetime_seconds: float) -> float:
    """How late Caddy may be before we call it overdue: 1/30 of the lifetime, 1 h..2 days."""
    return min(max(lifetime_seconds / 30.0, GRACE_MIN), GRACE_MAX)


@dataclass(frozen=True)
class Renewal:
    due_at: datetime  # when certmagic considers the certificate due
    overdue_at: datetime  # due + grace (+ ARI window end, if later)
    source: str  # "ratio" | "ari"

    def to_dict(self, now: datetime) -> dict[str, Any]:
        return {
            "due_at": self.due_at.isoformat(),
            "overdue_at": self.overdue_at.isoformat(),
            "due": now >= self.due_at,
            "overdue": now >= self.overdue_at,
            "due_since_seconds": max(0.0, (now - self.due_at).total_seconds()),
            "source": self.source,
        }


def renewal_expectation(
    details: CertDetails,
    *,
    ratio: float = RENEWAL_WINDOW_RATIO,
    ari_window: tuple[str, str] | None = None,
    ari_selected: str | None = None,
) -> Renewal:
    """certmagic ``currentlyInRenewalWindow``: due once ``now > notAfter - lifetime*ratio``.

    With ARI the renewal time is selected inside the suggested window: due at the selected
    time (or window start), overdue after the window end plus grace.
    """
    lifetime = details.lifetime_seconds
    due = details.not_after_dt - timedelta(seconds=lifetime * ratio)
    grace = timedelta(seconds=renewal_grace(lifetime))
    overdue = due + grace
    start = _parse_time(ari_window[0]) if ari_window else None
    end = _parse_time(ari_window[1]) if ari_window else None
    selected = _parse_time(ari_selected)
    if start and end:
        ari_due = selected or start
        return Renewal(ari_due, max(end, ari_due) + grace, "ari")
    return Renewal(due, overdue, "ratio")


def thresholds(settings: WebSettings, lifetime_seconds: float) -> tuple[float, float]:
    """(warning, critical) in seconds, capped to 1/4 and 1/8 of the lifetime."""
    warn_days = (
        settings.cert_provided_warn_days
        if settings.tls_mode == "provided"
        else settings.cert_warn_days
    )
    if settings.tls_mode == "provided":
        # Nothing renews a provided certificate: absolute thresholds.
        return warn_days * 86400.0, settings.cert_critical_days * 86400.0
    warn = min(warn_days * 86400.0, lifetime_seconds / 4.0)
    crit = min(settings.cert_critical_days * 86400.0, lifetime_seconds / 8.0)
    return warn, crit


# -- evaluation ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Site:
    name: str  # "console" | "api"
    label: str
    port: int
    server_name: str  # SNI and hostname to verify

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SiteStatus:
    site: Site
    mode: str
    level: str
    reasons: list[str]
    hints: list[str]
    served: Served
    stored: Stored | None
    checked_at: float
    days_left: float | None = None
    lifetime_used_pct: float | None = None
    renewal: dict[str, Any] | None = None
    hostname_match: bool | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def details(self) -> CertDetails | None:
        return self.served.details

    def to_dict(self) -> dict[str, Any]:
        return {
            "site": self.site.to_dict(),
            "mode": self.mode,
            "level": self.level,
            "reasons": self.reasons,
            "hints": self.hints,
            "notes": self.notes,
            "served": self.served.to_dict(),
            "stored": self.stored.to_dict() if self.stored else None,
            "checked_at": self.checked_at,
            "days_left": self.days_left,
            "lifetime_used_pct": self.lifetime_used_pct,
            "renewal": self.renewal,
            "hostname_match": self.hostname_match,
        }


def _worse(a: str, b: str) -> str:
    return a if _RANK[a] >= _RANK[b] else b


def evaluate(  # noqa: PLR0915 - one decision table, kept in one place
    site: Site,
    settings: WebSettings,
    served: Served,
    stored: Stored | None,
    *,
    now: float,
) -> SiteStatus:
    mode = settings.tls_mode
    status = SiteStatus(site, mode, OK, [], [], served, stored, now)
    if served.error or served.details is None:
        status.level = UNKNOWN
        status.reasons.append(served.error or UiText(N_("no certificate")))
        status.hints.append(f"is Caddy running? systemctl status local-ai-caddy; {JOURNAL_HINT}")
        return status
    det = served.details
    now_dt = datetime.fromtimestamp(now, UTC)
    left = (det.not_after_dt - now_dt).total_seconds()
    lifetime = det.lifetime_seconds
    status.days_left = round(left / 86400.0, 2)
    status.lifetime_used_pct = round(
        min(max((now_dt - det.not_before_dt).total_seconds() / lifetime, 0.0), 1.0) * 100, 1
    )
    warn, crit = thresholds(settings, lifetime)

    def flag(level: str, reason: str, hint: str | None = None) -> None:
        status.level = _worse(status.level, level)
        status.reasons.append(reason)
        if hint and hint not in status.hints:
            status.hints.append(hint)

    if left <= 0:
        flag(CRITICAL, UiText(N_("expired on %(when)s"), when=Moment(det.not_after_dt)))
    elif left < crit:
        flag(
            CRITICAL,
            UiText(
                N_("expires in %(left)s (critical below %(limit)s)"),
                left=Span(left),
                limit=Span(crit),
            ),
        )
    elif left < warn:
        flag(
            WARNING,
            UiText(
                N_("expires in %(left)s (warning below %(limit)s)"),
                left=Span(left),
                limit=Span(warn),
            ),
        )
    if now_dt < det.not_before_dt:
        flag(
            CRITICAL,
            UiText(N_("not valid before %(when)s (clock?)"), when=Moment(det.not_before_dt)),
        )

    status.hostname_match = hostname_ok(det, site.server_name)
    if not status.hostname_match:
        flag(
            CRITICAL,
            UiText(
                N_("does not cover %(name)s (names: %(names)s)"),
                name=site.server_name,
                names=", ".join(det.sans) or det.subject,
            ),
            "re-run 'sudo local-ai web setup' with the right --domain / certificate",
        )

    staging = det.ca_kind == "letsencrypt-staging"
    if mode == "letsencrypt":
        if staging and not settings.acme_staging:
            flag(
                CRITICAL,
                UiText(N_("Let's Encrypt STAGING certificate served in production (untrusted)")),
                "sudo local-ai web setup --tls-mode letsencrypt (without --acme-staging), "
                "then 'local-ai web cert renew --force'",
            )
        elif staging:
            flag(
                WARNING, UiText(N_("staging CA configured (web.acme_staging): untrusted by design"))
            )
        elif det.ca_kind != "letsencrypt":
            flag(
                WARNING,
                UiText(
                    N_("letsencrypt mode but the served certificate is issued by %(issuer)s"),
                    issuer=det.issuer_label,
                ),
                ACME_HINT,
            )
        if served.trusted is False and not staging:
            flag(
                CRITICAL, UiText(N_("not trusted: %(error)s"), error=served.trust_error), ACME_HINT
            )
    elif mode == "internal":
        if served.trust_store != "system" and served.trusted is False:
            flag(
                CRITICAL,
                UiText(
                    N_("not trusted by the Caddy local CA root: %(error)s"),
                    error=served.trust_error,
                ),
            )
        elif served.trusted is False:
            status.notes.append(
                UiText(
                    N_(
                        "issued by the Caddy local CA: untrusted by clients until its root "
                        "is installed on them (expected)"
                    )
                )
            )
    elif mode == "provided" and served.trusted is False:
        flag(
            WARNING,
            UiText(
                N_("not trusted by this host's trust store: %(error)s"), error=served.trust_error
            ),
            "fine if your clients trust your private CA; otherwise include the intermediate "
            "certificates (leaf first) when uploading",
        )
    if served.trusted is None and served.trust_error:
        status.notes.append(served.trust_error)

    if mode in ("letsencrypt", "internal"):
        ari_window = stored.ari_window if stored else None
        ari_sel = stored.ari_selected if stored else None
        # The stored metadata belongs to the served certificate only when serials match.
        if stored and stored.details and stored.details.serial != det.serial:
            ari_window = ari_sel = None
        renewal = renewal_expectation(det, ari_window=ari_window, ari_selected=ari_sel)
        status.renewal = renewal.to_dict(now_dt)
        if now_dt >= renewal.overdue_at and left > 0:
            flag(
                WARNING,
                UiText(
                    N_(
                        "renewal overdue: due since %(when)s, Caddy has not replaced the "
                        "certificate"
                    ),
                    when=Moment(renewal.due_at),
                ),
                ACME_HINT if mode == "letsencrypt" else JOURNAL_HINT,
            )
    else:
        status.notes.append(
            UiText(
                N_(
                    "provided certificate: nothing renews it automatically; upload a new "
                    "one before it expires"
                )
            )
        )
    if stored and stored.details and stored.details.serial != det.serial:
        newer = stored.details.not_after_dt > det.not_after_dt
        serial, until = (
            stored.details.serial[:16],
            Moment(stored.details.not_after_dt, date_only=True),
        )
        status.notes.append(
            UiText(
                N_(
                    "Caddy's storage holds a NEWER certificate (serial %(serial)s..., until "
                    "%(until)s) than the one served; restart Caddy to serve it"
                ),
                serial=serial,
                until=until,
            )
            if newer
            else UiText(
                N_(
                    "Caddy's storage holds a different certificate (serial "
                    "%(serial)s..., until %(until)s) than the one served"
                ),
                serial=serial,
                until=until,
            )
        )
    return status


def _human(seconds: float) -> str:
    if seconds >= 2 * 86400:
        return f"{seconds / 86400:.0f} days"
    if seconds >= 7200:
        return f"{seconds / 3600:.0f} hours"
    return f"{max(seconds, 0) / 60:.0f} minutes"


# -- report ---------------------------------------------------------------------------------
@dataclass
class CertReport:
    sites: list[SiteStatus]
    checked_at: float
    mode: str
    local_ca: dict[str, Any] | None = None

    @property
    def level(self) -> str:
        level = OK
        for s in self.sites:
            level = _worse(level, s.level)
        return level if self.sites else UNKNOWN

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "mode": self.mode,
            "checked_at": self.checked_at,
            "checked_at_iso": datetime.fromtimestamp(self.checked_at, UTC).isoformat(),
            "local_ca": self.local_ca,
            "sites": [s.to_dict() for s in self.sites],
        }


ServedProbe = Callable[[str, int, str, Path | None], Served]


def default_probe(address: str, port: int, name: str, cafile: Path | None) -> Served:
    return fetch_served(address, port, name, cafile=cafile)


def sites_for(ctx: AppContext, settings: WebSettings) -> list[Site]:
    """Console site, plus the API front site when its Caddy block is installed."""
    from local_ai_infra.webadmin.caddy import CaddyLayout

    name = settings.server_names()[0]
    sites = [Site("console", UiText(N_("Web console")), settings.public_port, name)]
    if (CaddyLayout.from_ctx(ctx).confd / "api-front.caddy").exists():
        with contextlib.suppress(AttributeError):
            port = int(ctx.settings.server.api_port)
            sites.append(Site("api", UiText(N_("API front")), port, name))
    return sites


def state_dir(ctx: AppContext) -> Path:
    return ctx.paths.host(CERT_STATE_DIR)


def status_file(ctx: AppContext) -> Path:
    return state_dir(ctx) / STATUS_FILE


def load_status_file(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_status_file(path: Path, report: CertReport) -> None:
    """Root-owned 0644 (no secret inside): read by the console and the metrics agent."""
    atomic_write(path, json.dumps(report.to_dict(), indent=2).encode(), 0o644)


def _local_ca(root: Path) -> dict[str, Any] | None:
    try:
        det = parse_certificate(root.read_bytes())
    except (OSError, ValueError):
        return None
    return {
        "path": str(root),
        "subject": det.subject,
        "sha256": det.sha256,
        "not_after": det.not_after,
    }


def check_certificates(
    ctx: AppContext,
    settings: WebSettings,
    *,
    probe: ServedProbe = default_probe,
    now: Callable[[], float] = time.time,
    caddy_data: Path | None = None,
) -> CertReport:
    """Full check of every site (handshake + storage + evaluation)."""
    from local_ai_infra.webadmin.caddy import CaddyLayout

    layout = CaddyLayout.from_ctx(ctx)
    data = caddy_data or layout.data
    previous = load_status_file(status_file(ctx)) or {}
    previous_sites = {
        str(s.get("site", {}).get("name")): s
        for s in previous.get("sites", [])
        if isinstance(s, dict)
    }
    root = layout.local_ca_root()
    local_ca = _local_ca(root) if settings.tls_mode == "internal" else None
    if settings.tls_mode == "internal" and local_ca is None:
        local_ca = previous.get("local_ca")
    cafile = root if settings.tls_mode == "internal" and _readable(root) else None
    preferred = {
        "letsencrypt": [
            "acme-staging-v02.api.letsencrypt.org-directory"
            if settings.acme_staging
            else "acme-v02.api.letsencrypt.org-directory"
        ],
        "internal": ["local"],
    }.get(settings.tls_mode, [])
    from local_ai_infra.webadmin.setup import probe_address

    stamp = now()
    results = []
    for site in sites_for(ctx, settings):
        served = probe(probe_address(site.server_name), site.port, site.server_name, cafile)
        stored: Stored | None = None
        if settings.tls_mode != "provided":
            stored = read_stored(data, site.server_name, preferred)
            if not stored.readable:
                cached = (previous_sites.get(site.name) or {}).get("stored")
                if isinstance(cached, dict) and cached.get("readable"):
                    stored = Stored.from_dict(cached)
                    stored.as_of = stored.as_of or previous.get("checked_at")
        results.append(evaluate(site, settings, served, stored, now=stamp))
    return CertReport(results, stamp, settings.tls_mode, local_ca)


def _readable(path: Path) -> bool:
    return os.access(path, os.R_OK)


class CertStatusCache:
    """Reuse a check for ``ttl`` seconds; ``get(force=True)`` refreshes ("Check now")."""

    def __init__(self, compute: Callable[[], CertReport], ttl: float = 300.0) -> None:
        self.compute = compute
        self.ttl = ttl
        self._lock = threading.Lock()
        self._report: CertReport | None = None
        self._at = 0.0

    def get(self, *, force: bool = False) -> CertReport:
        with self._lock:
            if force or self._report is None or time.monotonic() - self._at >= self.ttl:
                self._report = self.compute()
                self._at = time.monotonic()
            return self._report

    def peek(self) -> CertReport | None:
        return self._report
