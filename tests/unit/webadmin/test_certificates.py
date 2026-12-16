"""TLS certificate status, renewal, upload, privilege bridge, metrics, rules and pages."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
import typer
import yaml
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from local_ai_infra.cli import web as web_cli
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ExitCode, PrecheckError, UsageError, VerificationError
from local_ai_infra.core.transaction import ManagedFiles, sha256_file
from local_ai_infra.monitoring.agent import MetricsAgent
from local_ai_infra.monitoring.probe import ProbeClient
from local_ai_infra.monitoring.tls import tls_families
from local_ai_infra.services.uninstall import Planner
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webadmin import cert_view, certrenew, certstatus, units
from local_ai_infra.webadmin.app import WebState
from local_ai_infra.webadmin.certstatus import (
    CRITICAL,
    OK,
    UNKNOWN,
    WARNING,
    Served,
    Site,
    evaluate,
    parse_certificate,
)
from local_ai_infra.webadmin.demo import DemoCerts

from .certs import CA, issue, le_chain, make_ca, tls_server
from .conftest import page_csrf

REPO = Path(__file__).resolve().parents[3]
DOMAIN = "ai.example.org"
LE = WebSettings(tls_mode="letsencrypt", domain=DOMAIN, acme_email="ops@example.org")
LE_STAGING = LE.model_copy(update={"acme_staging": True})
INTERNAL = WebSettings(domain=DOMAIN)
PROVIDED = WebSettings(
    tls_mode="provided",
    domain=DOMAIN,
    cert_file="/etc/local-ai/caddy/tls/cert.pem",
    key_file="/etc/local-ai/caddy/tls/key.pem",
)
LE_DIR = "acme-v02.api.letsencrypt.org-directory"


def served_for(pem: bytes, *, trusted: bool | None = True, error: str | None = None) -> Served:
    return Served(
        details=parse_certificate(pem), chain_length=2, trusted=trusted, trust_error=error
    )


def status_of(settings: WebSettings, served: Served, stored: Any = None) -> certstatus.SiteStatus:
    site = Site("console", "Web console", settings.public_port, DOMAIN)
    return evaluate(site, settings, served, stored, now=time.time())


@pytest.fixture(scope="module")
def le() -> tuple[CA, CA]:
    return le_chain()


# -- parsing and classification ------------------------------------------------------------
def test_parse_and_classify_issuers(le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le[0])
    det = parse_certificate(leaf)
    assert det.ca_kind == "letsencrypt"
    assert det.issuer_label == "Let's Encrypt YE1"
    assert det.sans == (DOMAIN,)
    assert det.key_type == "ECDSA secp256r1"
    assert det.key_size == 256
    assert len(det.sha256.split(":")) == 32
    assert "sha256" in det.signature_algorithm.lower()
    staging, _ = issue(DOMAIN, le_chain(staging=True)[0])
    assert parse_certificate(staging).ca_kind == "letsencrypt-staging"
    selfsigned, _ = issue(DOMAIN, None)
    assert parse_certificate(selfsigned).ca_kind == "self-signed"
    caddy_ca = make_ca("Caddy Local Authority - ECC Intermediate", None)
    assert parse_certificate(issue(DOMAIN, caddy_ca)[0]).ca_kind == "internal"
    assert certstatus.classify_issuer("Fake LE Intermediate X1", "", self_signed=False) == (
        "letsencrypt-staging"
    )


def test_hostname_matching() -> None:
    assert certstatus.name_matches("a.example.org", "*.example.org")
    assert not certstatus.name_matches("a.b.example.org", "*.example.org")
    assert not certstatus.name_matches("example.org", "*.example.org")
    assert certstatus.name_matches("AI.example.org.", "ai.example.org")


# -- served certificate: real handshake on loopback -----------------------------------------
def test_handshake_reads_chain_and_verifies_separately(tmp_path: Path, le: tuple[CA, CA]) -> None:
    leaf, key = issue(DOMAIN, le[0])
    root_file = tmp_path / "root.pem"
    root_file.write_bytes(le[1].pem)
    with tls_server(tmp_path, leaf + le[0].pem, key) as server:
        untrusted = certstatus.fetch_served("127.0.0.1", server.port, DOMAIN)
        trusted = certstatus.fetch_served("127.0.0.1", server.port, DOMAIN, cafile=root_file)
    assert untrusted.error is None
    assert untrusted.chain_length == 2
    assert untrusted.details is not None
    assert untrusted.details.ca_kind == "letsencrypt"
    assert untrusted.trusted is False
    assert untrusted.trust_error
    assert trusted.trusted is True
    assert certstatus.hostname_ok(trusted.details, DOMAIN)  # type: ignore[arg-type]
    assert not certstatus.hostname_ok(trusted.details, "other.example.org")  # type: ignore[arg-type]


def test_handshake_failure_is_unknown() -> None:
    with __import__("socket").socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]  # bound but not listening: connection refused
        served = certstatus.fetch_served("127.0.0.1", port, DOMAIN, timeout=1)
    assert served.error
    assert served.details is None
    status = status_of(LE, served)
    assert status.level == UNKNOWN
    assert "journalctl" in " ".join(status.hints)


# -- thresholds and levels -------------------------------------------------------------------
@pytest.mark.parametrize(
    ("days_left", "expected"),
    [(60, OK), (40, OK), (10, WARNING), (3, CRITICAL), (-1, CRITICAL)],
)
def test_letsencrypt_levels(le: tuple[CA, CA], days_left: float, expected: str) -> None:
    leaf, _ = issue(DOMAIN, le[0], days_left=days_left)
    assert status_of(LE, served_for(leaf)).level == expected


def test_renewal_overdue_is_warning_with_acme_hint(le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le[0], days_left=25)  # due at 30 days left, + 2 days grace
    status = status_of(LE, served_for(leaf))
    assert status.level == WARNING
    assert status.renewal
    assert status.renewal["overdue"]
    assert status.renewal["due"]
    assert any("port 80" in h for h in status.hints)
    assert any("renewal overdue" in r for r in status.reasons)


def test_short_lived_thresholds_derive_from_lifetime(le: tuple[CA, CA]) -> None:
    lifetime = 160 / 24  # Let's Encrypt "shortlived" profile
    ok, _ = issue(DOMAIN, le[0], days_left=4.5, lifetime_days=lifetime)
    assert status_of(LE, served_for(ok)).level == OK  # 14-day threshold would warn forever
    late, _ = issue(DOMAIN, le[0], days_left=1.0, lifetime_days=lifetime)
    assert status_of(LE, served_for(late)).level == WARNING
    crit, _ = issue(DOMAIN, le[0], days_left=0.5, lifetime_days=lifetime)
    assert status_of(LE, served_for(crit)).level == CRITICAL


def test_hostname_mismatch_and_trust_are_critical(le: tuple[CA, CA]) -> None:
    wrong, _ = issue("other.example.org", le[0])
    status = status_of(LE, served_for(wrong))
    assert status.level == CRITICAL
    assert status.hostname_match is False
    leaf, _ = issue(DOMAIN, le[0])
    untrusted = status_of(LE, served_for(leaf, trusted=False, error="unable to get issuer"))
    assert untrusted.level == CRITICAL


def test_staging_certificate(le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le_chain(staging=True)[0])
    prod = status_of(LE, served_for(leaf, trusted=False, error="untrusted"))
    assert prod.level == CRITICAL
    assert "STAGING" in prod.reasons[0]
    test = status_of(LE_STAGING, served_for(leaf, trusted=False, error="untrusted"))
    assert test.level == WARNING


def test_internal_mode_untrusted_is_expected(le: tuple[CA, CA]) -> None:
    caddy_ca = make_ca("Caddy Local Authority - ECC Intermediate", None)
    leaf, _ = issue(DOMAIN, caddy_ca, days_left=0.4, lifetime_days=0.5)  # Caddy: 12 h leaves
    status = status_of(INTERNAL, served_for(leaf, trusted=False, error="self-signed"))
    assert status.level == OK
    assert any("local CA" in n for n in status.notes)


def test_provided_mode_thresholds_and_trust(le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, None, days_left=20, lifetime_days=365)
    status = status_of(PROVIDED, served_for(leaf, trusted=False, error="self-signed"))
    assert status.level == WARNING  # 20 < cert_provided_warn_days (30), untrusted = warning
    assert status.renewal is None
    assert any("nothing renews" in n for n in status.notes)


def test_settings_reject_incoherent_thresholds() -> None:
    with pytest.raises(ValueError, match="cert_critical_days"):
        WebSettings(cert_warn_days=5, cert_critical_days=7)


# -- renewal window --------------------------------------------------------------------------
def test_renewal_window_ratio_and_ari(le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le[0], days_left=60, lifetime_days=90)
    det = parse_certificate(leaf)
    renewal = certstatus.renewal_expectation(det)
    assert abs((det.not_after_dt - renewal.due_at).total_seconds() - 30 * 86400) < 2
    assert (renewal.overdue_at - renewal.due_at).total_seconds() == 2 * 86400  # capped grace
    ari = certstatus.renewal_expectation(
        det, ari_window=("2030-01-01T00:00:00Z", "2030-01-02T00:00:00Z")
    )
    assert ari.source == "ari"
    assert ari.due_at.year == 2030
    assert certstatus.renewal_grace(6 * 86400) == pytest.approx(6 * 86400 / 30)
    assert certstatus.renewal_grace(12 * 3600) == 3600  # floor


# -- Caddy storage -----------------------------------------------------------------------------
def store(root: Path, pem: bytes, *, issuer: str = LE_DIR, ari: bool = True) -> Path:
    folder = certstatus.certificates_dir(root) / issuer / DOMAIN
    folder.mkdir(parents=True)
    (folder / f"{DOMAIN}.crt").write_bytes(pem)
    key = folder / f"{DOMAIN}.key"
    key.write_bytes(b"-----BEGIN PRIVATE KEY-----\nsecret\n")
    key.chmod(0)  # never read
    meta: dict[str, Any] = {"sans": [DOMAIN], "issuer_data": {"url": "x", "ca": issuer}}
    if ari:
        meta["issuer_data"]["renewal_info"] = {
            "suggestedWindow": {"start": "2030-01-01T00:00:00Z", "end": "2030-01-03T00:00:00Z"},
            "_selectedTime": "2030-01-02T00:00:00Z",
        }
    (folder / f"{DOMAIN}.json").write_text(json.dumps(meta))
    return folder


def test_read_stored_tree_never_touches_key(tmp_path: Path, le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le[0])
    store(tmp_path, leaf)
    stored = certstatus.read_stored(tmp_path, DOMAIN, [LE_DIR])
    assert stored.readable
    assert stored.issuer_dir == LE_DIR
    assert stored.details is not None
    assert stored.details.sha256 == parse_certificate(leaf).sha256
    assert stored.ari_window == ("2030-01-01T00:00:00Z", "2030-01-03T00:00:00Z")
    assert stored.ari_selected == "2030-01-02T00:00:00Z"
    assert "secret" not in json.dumps(stored.to_dict())
    empty = certstatus.read_stored(tmp_path / "none", DOMAIN)
    assert empty.readable
    assert "no certificate stored" in empty.note
    assert certstatus.safe_name("*.Example.org") == "wildcard_.example.org"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_read_stored_unreadable_says_so(tmp_path: Path, le: tuple[CA, CA]) -> None:
    store(tmp_path, issue(DOMAIN, le[0])[0])
    base = certstatus.certificates_dir(tmp_path)
    base.chmod(0)
    try:
        stored = certstatus.read_stored(tmp_path, DOMAIN)
    finally:
        base.chmod(0o755)
    assert not stored.readable
    assert "not readable" in stored.note


def test_newer_stored_certificate_is_reported(le: tuple[CA, CA], tmp_path: Path) -> None:
    old, _ = issue(DOMAIN, le[0], days_left=40)
    new, _ = issue(DOMAIN, le[0], days_left=89)
    store(tmp_path, new, ari=False)
    stored = certstatus.read_stored(tmp_path, DOMAIN)
    status = status_of(LE, served_for(old), stored)
    assert any("NEWER" in n for n in status.notes)


# -- full check with fake root -----------------------------------------------------------------
def caddy_data(ctx: AppContext) -> Path:
    return ctx.paths.host(units.CADDY_STATE_DIR)


def test_check_certificates_all_sites(
    app_ctx: AppContext, tmp_path: Path, le: tuple[CA, CA]
) -> None:
    leaf, key = issue(DOMAIN, le[0], days_left=70)
    store(caddy_data(app_ctx), leaf)
    confd = app_ctx.paths.etc / "caddy" / "conf.d"
    confd.mkdir(parents=True)
    (confd / "api-front.caddy").write_text("# api\n")
    with tls_server(tmp_path, leaf + le[0].pem, key) as server:

        def probe(address: str, port: int, name: str, cafile: Path | None) -> Served:
            assert address == "127.0.0.1"
            assert name == DOMAIN
            return certstatus.fetch_served(address, server.port, name, cafile=cafile)

        report = certstatus.check_certificates(app_ctx, LE, probe=probe)
    assert [s.site.name for s in report.sites] == ["console", "api"]
    assert report.sites[1].site.port == 8443
    console = report.sites[0]
    assert console.stored
    assert console.stored.details
    assert console.renewal
    assert console.renewal["source"] == "ari"
    # Untrusted by the system store (test CA): critical, and reported as such.
    assert console.level == CRITICAL
    assert console.served.trusted is False
    data = report.to_dict()
    assert data["sites"][0]["served"]["details"]["issuer_label"] == "Let's Encrypt YE1"
    json.dumps(data)


def test_cache_ttl_and_force() -> None:
    calls: list[int] = []

    def compute() -> certstatus.CertReport:
        calls.append(1)
        return certstatus.CertReport([], time.time(), "internal")

    cache = certstatus.CertStatusCache(compute, ttl=300)
    assert cache.peek() is None
    cache.get()
    cache.get()
    assert len(calls) == 1
    cache.get(force=True)
    assert len(calls) == 2
    assert cache.peek() is not None


# -- renewal (fake runner, fake storage, loopback probe) ---------------------------------------
class SequenceProbe:
    """Served certificates in order (the last one repeats)."""

    def __init__(self, *pems: bytes, trusted: bool = True) -> None:
        self.pems = list(pems)
        self.trusted = trusted
        self.calls = 0

    def __call__(self, address: str, port: int, name: str, cafile: Path | None) -> Served:
        pem = self.pems[min(self.calls, len(self.pems) - 1)]
        self.calls += 1
        return served_for(pem, trusted=self.trusted)


def test_renew_not_due_requires_force(app_ctx: AppContext, le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le[0], days_left=70)
    with pytest.raises(UsageError, match="not due"), app_ctx.transaction("t") as tx:
        certrenew.renew(app_ctx, tx, LE, certrenew.RenewOptions(), probe=SequenceProbe(leaf))
    with pytest.raises(UsageError, match="internal"), app_ctx.transaction("t") as tx:
        certrenew.renew(app_ctx, tx, INTERNAL, certrenew.RenewOptions())
    with pytest.raises(UsageError, match="operator certificate"), app_ctx.transaction("t") as tx:
        certrenew.renew(app_ctx, tx, PROVIDED, certrenew.RenewOptions())


def test_renew_in_window_restarts_caddy(app_ctx: AppContext, le: tuple[CA, CA]) -> None:
    old, _ = issue(DOMAIN, le[0], days_left=20)
    new, _ = issue(DOMAIN, le[0], days_left=90)
    probe = SequenceProbe(old, old, new)
    with app_ctx.transaction("t") as tx:
        result = certrenew.renew(
            app_ctx, tx, LE, certrenew.RenewOptions(interval=0), probe=probe, sleep=lambda s: None
        )
    assert result["mode"] == "restart"
    assert result["serial"] == parse_certificate(new).serial
    assert ("systemctl", "restart", units.CADDY_UNIT) in app_ctx.runner.calls  # type: ignore[union-attr]


def test_forced_renewal_backs_up_and_verifies(app_ctx: AppContext, le: tuple[CA, CA]) -> None:
    old, _ = issue(DOMAIN, le[0], days_left=70)
    new, _ = issue(DOMAIN, le[0], days_left=90)
    folder = store(caddy_data(app_ctx), old)
    (folder / f"{DOMAIN}.key").chmod(0o600)
    with app_ctx.transaction("t") as tx:
        result = certrenew.renew(
            app_ctx,
            tx,
            LE,
            certrenew.RenewOptions(force=True, interval=0),
            probe=SequenceProbe(old, new),
            sleep=lambda s: None,
        )
    assert result["mode"] == "force"
    assert not list(folder.iterdir())  # removed: Caddy obtains a new certificate
    backups = list(app_ctx.paths.backups.rglob(f"{DOMAIN}.crt"))
    assert backups
    assert backups[0].read_bytes() == old


def test_forced_renewal_rolls_back_when_unchanged(app_ctx: AppContext, le: tuple[CA, CA]) -> None:
    old, _ = issue(DOMAIN, le[0], days_left=70)
    folder = store(caddy_data(app_ctx), old)
    (folder / f"{DOMAIN}.key").chmod(0o600)
    runner = app_ctx.runner
    with pytest.raises(VerificationError, match="did not change"), app_ctx.transaction("t") as tx:
        certrenew.renew(
            app_ctx,
            tx,
            LE,
            certrenew.RenewOptions(force=True, timeout=0, interval=0),
            probe=SequenceProbe(old),
            sleep=lambda s: None,
        )
    assert (folder / f"{DOMAIN}.crt").read_bytes() == old  # restored
    assert (folder / f"{DOMAIN}.json").exists()
    calls = runner.calls  # type: ignore[union-attr]
    chown = ("chown", "-R", "local-ai-caddy:local-ai-caddy", str(folder))
    assert chown in calls
    # Restart after the restore (the last call), not only before it.
    assert calls[-1] == ("systemctl", "restart", units.CADDY_UNIT)


# -- provided upload -------------------------------------------------------------------------
def test_chain_order(le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le[0])
    assert certrenew.check_chain_order(leaf + le[0].pem + le[1].pem) == 3
    with pytest.raises(PrecheckError, match="chain order"):
        certrenew.check_chain_order(le[0].pem + leaf)


def test_install_provided_and_rollback(app_ctx: AppContext, le: tuple[CA, CA]) -> None:
    tls_dir = app_ctx.paths.etc / "caddy" / "tls"
    with pytest.raises(UsageError, match="managed by Caddy"), app_ctx.transaction("x") as tx:
        certrenew.install_provided(app_ctx, tx, LE, b"", b"")
    first, first_key = issue(DOMAIN, le[0], days_left=200, lifetime_days=365)
    with app_ctx.transaction("t") as tx:
        info = certrenew.install_provided(
            app_ctx,
            tx,
            PROVIDED,
            first + le[0].pem,
            first_key,
            probe=SequenceProbe(first),
            sleep=lambda s: None,
        )
    assert info["chain_length"] == 2
    assert oct((tls_dir / "key.pem").stat().st_mode & 0o777) == "0o600"
    # A second certificate that Caddy does not serve: rolled back to the first one.
    second, second_key = issue(DOMAIN, le[0], days_left=300, lifetime_days=365)
    with pytest.raises(VerificationError), app_ctx.transaction("t2") as tx:
        certrenew.install_provided(
            app_ctx,
            tx,
            PROVIDED,
            second,
            second_key,
            probe=SequenceProbe(first),
            sleep=lambda s: None,
            timeout=0,
        )
    assert (tls_dir / "cert.pem").read_bytes() == first + le[0].pem
    assert (tls_dir / "key.pem").read_bytes() == first_key
    assert app_ctx.runner.calls[-1] == ("systemctl", "restart", units.CADDY_UNIT)  # type: ignore[union-attr]


def test_upload_validation_rejects_bad_input(le: tuple[CA, CA]) -> None:
    leaf, key = issue(DOMAIN, le[0])
    _, other_key = issue(DOMAIN, le[0])
    with pytest.raises(PrecheckError, match="does not match"):
        certrenew.validate_upload(leaf, other_key, DOMAIN)
    wrong, wrong_key = issue("other.example.org", le[0])
    with pytest.raises(PrecheckError, match="does not cover"):
        certrenew.validate_upload(wrong, wrong_key, DOMAIN)
    expired, expired_key = issue(DOMAIN, le[0], days_left=-2)
    with pytest.raises(PrecheckError, match="expired"):
        certrenew.validate_upload(expired, expired_key, DOMAIN)
    assert certrenew.validate_upload(leaf, key, DOMAIN)["names"] == [DOMAIN]


# -- periodic check / auto-renew ---------------------------------------------------------------
def test_run_check_writes_status_and_auto_renews_once(
    app_ctx: AppContext, le: tuple[CA, CA], monkeypatch: pytest.MonkeyPatch
) -> None:
    old, _ = issue(DOMAIN, le[0], days_left=20)  # overdue
    new, _ = issue(DOMAIN, le[0], days_left=90)
    monkeypatch.setattr(type(app_ctx), "is_root", lambda self: True)
    probe = SequenceProbe(old, old, old, new)
    _report, actions = certrenew.run_check(app_ctx, LE, probe=probe, sleep=lambda s: None)
    assert any("new serial" in a for a in actions), actions
    status = certstatus.load_status_file(certstatus.status_file(app_ctx))
    assert status
    assert status["sites"][0]["served"]["details"]["serial"] == parse_certificate(new).serial
    # Overdue again within 24 h: no second restart (rate limits).
    _, again = certrenew.run_check(app_ctx, LE, probe=SequenceProbe(old), sleep=lambda s: None)
    assert any("last 24 h" in a for a in again)
    disabled = LE.model_copy(update={"cert_auto_renew": False})
    _, off = certrenew.run_check(app_ctx, disabled, probe=SequenceProbe(old))
    assert any("disabled" in a for a in off)


# -- privilege bridge --------------------------------------------------------------------------
def test_request_roundtrip(
    app_ctx: AppContext, le: tuple[CA, CA], monkeypatch: pytest.MonkeyPatch
) -> None:
    old, _ = issue(DOMAIN, le[0], days_left=20)
    new, _ = issue(DOMAIN, le[0], days_left=90)
    requests = certrenew.CertRequests(app_ctx, sleep=lambda s: None, timeout=1)
    rid = requests.submit("renew", "admin", site="console")
    with pytest.raises(UsageError, match="pending"):
        requests.submit("renew", "admin")
    requests.start()
    assert ("systemctl", "start", "--no-block", units.CERT_RENEW_UNIT) in app_ctx.runner.calls  # type: ignore[union-attr]
    result = certrenew.apply_request(
        app_ctx, LE, probe=SequenceProbe(old, old, new), sleep=lambda s: None
    )
    assert result["ok"]
    assert result["id"] == rid
    assert not (certrenew.request_dir(app_ctx) / "request.json").exists()
    lines: list[str] = []
    followed = requests.follow(rid, lines.append, lambda: False)
    assert followed["ok"]
    assert any("restarting" in line for line in lines)


def test_request_upload_files_are_removed(app_ctx: AppContext, le: tuple[CA, CA]) -> None:
    leaf, key = issue(DOMAIN, le[0], days_left=200, lifetime_days=365)
    requests = certrenew.CertRequests(app_ctx)
    requests.submit("upload", "admin", cert_pem=leaf, key_pem=key)
    folder = certrenew.request_dir(app_ctx)
    assert oct((folder / "upload-key.pem").stat().st_mode & 0o777) == "0o600"
    result = certrenew.apply_request(
        app_ctx, PROVIDED, probe=SequenceProbe(leaf), sleep=lambda s: None
    )
    assert result["ok"], result
    assert not (folder / "upload-key.pem").exists()
    assert not (folder / "upload-cert.pem").exists()


def test_request_validation_and_symlinks(app_ctx: AppContext, tmp_path: Path) -> None:
    now = time.time()
    good = {"id": "0123456789abcdef", "action": "renew", "site": "api", "created": now}
    assert certrenew.parse_request(json.dumps(good).encode(), now=now)["site"] == "api"
    for bad in (
        {**good, "id": "../x"},
        {**good, "action": "rm"},
        {**good, "site": "x; reboot"},
        {**good, "created": now - 3600},
    ):
        with pytest.raises(UsageError):
            certrenew.parse_request(json.dumps(bad).encode(), now=now)
    folder = certrenew.request_dir(app_ctx)
    folder.mkdir(parents=True)
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps(good))
    (folder / "request.json").symlink_to(target)
    with pytest.raises(UsageError, match="refused"):
        certrenew.apply_request(app_ctx, LE)
    assert target.exists()


# -- metrics and alert rules -------------------------------------------------------------------
def test_metrics_exposition(le: tuple[CA, CA]) -> None:
    leaf, _ = issue(DOMAIN, le[0], days_left=50)
    ok = status_of(LE, served_for(leaf))
    down = evaluate(
        Site("api", "API front", 8443, DOMAIN), LE, Served(error="refused"), None, now=time.time()
    )
    report = certstatus.CertReport([ok, down], 1_900_000_000.0, "letsencrypt").to_dict()
    text = "".join(f.render() for f in tls_families(report))
    expiry = int(parse_certificate(leaf).not_after_dt.timestamp())
    assert (
        f'local_ai_tls_cert_not_after_seconds{{site="console",domain="{DOMAIN}",'
        f'issuer="Let\'s Encrypt YE1"}} {expiry}' in text
    )
    assert f'local_ai_tls_cert_check_success{{site="console",domain="{DOMAIN}"}} 1' in text
    assert f'local_ai_tls_cert_check_success{{site="api",domain="{DOMAIN}"}} 0' in text
    assert f'local_ai_tls_cert_status{{site="api",domain="{DOMAIN}"}} 3' in text
    assert "# TYPE local_ai_tls_cert_not_after_seconds gauge" in "".join(
        f.render() for f in tls_families(None)
    )
    agent = MetricsAgent([], probe_client=ProbeClient(), tls_status=lambda: report)
    assert "local_ai_tls_cert_check_timestamp_seconds" in agent.render()


def test_alert_rules() -> None:
    rules = yaml.safe_load((REPO / "monitoring/prometheus/rules/local-ai.rules.yml").read_text())
    alerts = {r["alert"]: r for g in rules["groups"] for r in g["rules"] if "alert" in r}
    for name, severity in (
        ("TLSCertExpiringSoon", "warning"),
        ("TLSCertExpiringCritical", "critical"),
        ("TLSCertCheckFailed", "warning"),
    ):
        assert alerts[name]["labels"]["severity"] == severity
        assert "local_ai_tls_cert_" in alerts[name]["expr"]
        assert alerts[name]["annotations"]["summary"]
    assert "14 * 86400" in alerts["TLSCertExpiringSoon"]["expr"]
    assert "7 * 86400" in alerts["TLSCertExpiringCritical"]["expr"]


# -- units and uninstall ---------------------------------------------------------------------
def test_cert_units_and_reference_files() -> None:
    check, renew, timer = units.cert_check_unit(), units.cert_renew_unit(), units.cert_check_timer()
    for text in (check, renew):
        for directive in (
            "Type=oneshot",
            "NoNewPrivileges=yes",
            "ProtectSystem=strict",
            "CapabilityBoundingSet=CAP_CHOWN",
            "StateDirectory=local-ai-cert",
        ):
            assert directive in text, directive
    assert "web cert check --auto-renew" in check
    assert "web cert apply-request" in renew
    assert "OnCalendar=*-*-* 00,12:00:00" in timer
    assert "RandomizedDelaySec=" in timer
    assert "Persistent=true" in timer
    for name, text in (
        (units.CERT_CHECK_UNIT, check),
        (units.CERT_RENEW_UNIT, renew),
        (units.CERT_CHECK_TIMER, timer),
    ):
        assert (REPO / "systemd" / name).read_text() == text
    assert units.CERT_RENEW_UNIT in units.polkit_rule()


def test_uninstall_web_removes_timer_first(app_ctx: AppContext) -> None:
    units_dir = app_ctx.paths.systemd_units
    units_dir.mkdir(parents=True)
    managed = ManagedFiles(app_ctx.paths)
    for name in (units.CERT_CHECK_TIMER, units.CERT_CHECK_UNIT, units.WEB_UNIT):
        path = units_dir / name
        path.write_text("[Unit]\n")
        managed.record(path, sha256_file(path))
    steps = Planner(app_ctx).plan(["web"], purge_models=False, purge_config=False)
    unit_steps = [s.target for s in steps if s.kind == "unit"]
    assert unit_steps[0] == units.CERT_CHECK_TIMER
    assert units.CERT_CHECK_UNIT in unit_steps


# -- web pages ---------------------------------------------------------------------------------
class FakeCerts:
    def __init__(self, report: certstatus.CertReport, settings: WebSettings = LE) -> None:
        self._report = report
        self.settings = settings
        self.forced = 0
        self.renewed: list[tuple[str, bool]] = []

    def report(self, *, force: bool = False) -> certstatus.CertReport:
        self.forced += force
        return self._report

    def peek(self) -> certstatus.CertReport | None:
        return self._report

    def renew(self, job: Any, actor: str, site: str, *, force: bool) -> None:
        self.renewed.append((site, force))
        job.log("renewed")

    def upload(self, job: Any, actor: str, cert_pem: bytes, key_pem: bytes) -> None:
        job.log("uploaded")

    def validate_upload(self, cert_pem: bytes, key_pem: bytes) -> dict[str, Any]:
        return certrenew.validate_upload(cert_pem, key_pem, DOMAIN)

    def preflight(self) -> list[str]:
        return ["port 80 looks closed"]


def report_with(level_days: float, le: tuple[CA, CA]) -> certstatus.CertReport:
    leaf, _ = issue(DOMAIN, le[0], days_left=level_days)
    return certstatus.CertReport([status_of(LE, served_for(leaf))], time.time(), "letsencrypt")


def test_certificates_page_renders(
    admin_client: TestClient, web_state: WebState, le: tuple[CA, CA]
) -> None:
    web_state.certs = FakeCerts(report_with(60, le))
    web_state.settings = LE
    page = admin_client.get("/admin/certificates")
    assert page.status_code == 200
    html = page.text
    for needle in (
        "Let&#39;s Encrypt YE1",
        "Check now",
        "Renew now",
        "Force renewal",
        "<progress",
        "lifetime",
        "SHA-256",
        "OK",
        "<time datetime=",  # time_tag (data-local only in browser time mode)
        "rate limits",
    ):
        assert needle in html, needle
    assert 'href="/admin/certificates" aria-current="page"' in html
    assert "TLS certificate WARNING" not in html  # no banner when OK
    dash = admin_client.get("/admin/")
    assert "TLS certificates" in dash.text
    assert "days left" in dash.text


def test_banner_on_warning_and_critical(
    admin_client: TestClient, web_state: WebState, le: tuple[CA, CA]
) -> None:
    web_state.certs = FakeCerts(report_with(3, le))
    html = admin_client.get("/admin/settings").text
    assert "TLS certificate CRITICAL" in html
    assert 'role="alert"' in html


def test_check_now_requires_csrf_and_returns_partial(
    admin_client: TestClient, web_state: WebState, le: tuple[CA, CA]
) -> None:
    fake = FakeCerts(report_with(60, le))
    web_state.certs = fake
    assert admin_client.post("/admin/certificates/check").status_code == 403
    csrf = page_csrf(admin_client, "/admin/certificates")
    partial = admin_client.post(
        "/admin/certificates/check", headers={"X-CSRF-Token": csrf, "HX-Request": "true"}
    )
    assert partial.status_code == 200
    assert 'id="certs-panel"' in partial.text
    assert "<html" not in partial.text
    assert fake.forced == 1


def test_json_api_requires_authentication(
    client: TestClient, admin_client: TestClient, web_state: WebState, le: tuple[CA, CA]
) -> None:
    web_state.certs = FakeCerts(report_with(60, le))
    data = admin_client.get("/admin/api/certificates").json()
    assert data["level"] == OK
    assert data["sites"][0]["site"]["server_name"] == DOMAIN
    admin_client.cookies.clear()
    assert admin_client.get("/admin/api/certificates").status_code == 401


def test_renew_confirmation_then_job(
    admin_client: TestClient, web_state: WebState, le: tuple[CA, CA]
) -> None:
    fake = FakeCerts(report_with(20, le))
    web_state.certs = fake
    web_state.settings = LE
    csrf = page_csrf(admin_client, "/admin/certificates")
    confirm = admin_client.post(
        "/admin/certificates/renew", data={"csrf_token": csrf, "site": "console", "force": "1"}
    )
    assert confirm.status_code == 200
    assert "rate limits" in confirm.text
    assert "pre-flight: port 80" in confirm.text
    assert "staging CA first is not offered" in confirm.text
    assert not fake.renewed
    done = admin_client.post(
        "/admin/certificates/renew",
        data={"csrf_token": csrf, "site": "console", "force": "1", "confirmed": "1"},
        follow_redirects=False,
    )
    assert done.status_code == 303
    assert done.headers["location"].startswith("/admin/jobs/")
    web_state.jobs.wait(done.headers["location"].rsplit("/", 1)[1])
    assert fake.renewed == [("console", True)]


def test_upload_only_in_provided_mode(
    admin_client: TestClient, web_state: WebState, le: tuple[CA, CA]
) -> None:
    web_state.certs = FakeCerts(report_with(60, le), PROVIDED)
    web_state.settings = LE
    csrf = page_csrf(admin_client, "/admin/certificates")
    files = {"cert": ("c.pem", b"x"), "key": ("k.pem", b"y")}
    refused = admin_client.post(
        "/admin/certificates/upload", data={"csrf_token": csrf, "confirmed": "1"}, files=files
    )
    assert refused.status_code == 400
    web_state.settings = PROVIDED
    page = admin_client.get("/admin/certificates").text
    assert 'enctype="multipart/form-data"' in page
    bad = admin_client.post(
        "/admin/certificates/upload",
        data={"csrf_token": csrf, "confirmed": "1"},
        files=files,
        follow_redirects=True,
    )
    assert "Certificate rejected" in bad.text
    leaf, key = issue(DOMAIN, le[0], days_left=200, lifetime_days=365)
    good = admin_client.post(
        "/admin/certificates/upload",
        data={"csrf_token": csrf, "confirmed": "1"},
        files={"cert": ("c.pem", leaf), "key": ("k.pem", key)},
        follow_redirects=False,
    )
    assert good.status_code == 303
    assert "/admin/jobs/" in good.headers["location"]


def test_demo_certs_and_view() -> None:
    demo = DemoCerts(WebSettings(), step_delay=0)
    view = cert_view.view(demo.report())
    assert view["level"] == OK
    assert len(view["sites"]) == 2
    assert view["sites"][0]["issuer"] == "Let's Encrypt YE1"
    assert view["sites"][0]["renewal_due"]["utc"].endswith("UTC")
    assert cert_view.banner(demo.report()) is None


def test_host_service_uses_cache_and_requests(app_ctx: AppContext, le: tuple[CA, CA]) -> None:
    calls: list[int] = []

    def check() -> certstatus.CertReport:
        calls.append(1)
        return report_with(60, le)

    service = cert_view.HostCertService(app_ctx, LE, check=check, preflight=lambda d: [d])
    service.report()
    service.report()
    assert len(calls) == 1
    assert service.peek() is not None
    assert service.preflight() == [DOMAIN]


# -- CLI -------------------------------------------------------------------------------------
def _cli(app_ctx: AppContext) -> typer.Typer:
    root = typer.Typer()

    @root.callback()
    def main(ctx: typer.Context) -> None:
        ctx.obj = app_ctx

    root.add_typer(web_cli.app, name="web")
    return root


def test_cli_status_and_cert_status_use_shared_module(
    app_ctx: AppContext, le: tuple[CA, CA], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[WebSettings] = []

    def fake_check(ctx: AppContext, settings: WebSettings, **_: Any) -> certstatus.CertReport:
        calls.append(settings)
        return report_with(3, le)

    monkeypatch.setattr(certstatus, "check_certificates", fake_check)
    app_ctx.runner.script[("systemctl", "is-active")] = (0, "active\n", "")  # type: ignore[union-attr]
    runner = CliRunner()
    cert = runner.invoke(_cli(app_ctx), ["web", "cert", "status"])
    assert cert.exit_code == int(ExitCode.FAILURE), cert.output
    status = runner.invoke(_cli(app_ctx), ["web", "status"])
    assert status.exit_code == int(ExitCode.DEGRADED), status.output
    assert len(calls) == 2
    renew = runner.invoke(_cli(app_ctx), ["web", "cert", "renew"])
    # Default settings are tls_mode=internal: Caddy's local CA renews by itself.
    assert renew.exit_code == int(ExitCode.USAGE), renew.output
