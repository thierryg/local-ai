"""Installer step: answers, dry-run, Caddyfile, certificates, ports, units, install, verify."""

from __future__ import annotations

import datetime as dt
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import AbortedError, ConfigError, ConflictError, PrecheckError
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webadmin import caddy, setup, units
from local_ai_infra.webadmin.setup import (
    ProbeResult,
    WebSetupAnswers,
    collect_web_setup,
    install_web_console,
    plan_web_console,
    verify_web_console,
)
from local_ai_infra.webadmin.stores import AdminStore

from .conftest import PASSWORD

REPO = Path(__file__).resolve().parents[3]


def password_file(tmp_path: Path, value: str = PASSWORD) -> Path:
    path = tmp_path / "pw"
    path.write_text(value + "\n")
    path.chmod(0o600)
    return path


def collect(ctx: AppContext, **overrides):  # type: ignore[no-untyped-def]
    values = dict(
        port=9443,
        domain=None,
        tls_mode="internal",
        acme_email=None,
        cert=None,
        key=None,
        admin_user="admin",
        admin_password_file=None,
        environ={},
    )
    values.update(overrides)
    return collect_web_setup(ctx, **values)


def make_cert(
    tmp_path: Path, name: str = "console.example.org", days: int = 90
) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / f"{name}.crt", tmp_path / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key_path.chmod(0o600)
    return cert_path, key_path


# -- answers --------------------------------------------------------------------------------
def test_non_interactive_missing_values_abort(app_ctx: AppContext) -> None:
    with pytest.raises(AbortedError) as err:
        collect(app_ctx, tls_mode="letsencrypt")
    message = err.value.message
    assert "--domain" in message
    assert "--acme-email" in message
    assert "--admin-password-file" in message
    assert err.value.hint


def test_dry_run_uses_placeholders(app_ctx: AppContext) -> None:
    app_ctx.dry_run = True
    answers = collect(app_ctx, tls_mode="letsencrypt")
    assert answers.admin_password is None
    assert any("password" in p for p in answers.pending)
    plan = plan_web_console(app_ctx, answers)
    assert plan[0].name == "Not collected (dry-run)"
    assert any("not collected" in item.detail for item in plan)


def test_install_refuses_incomplete_answers(app_ctx: AppContext) -> None:
    answers = WebSetupAnswers(
        port=9443,
        domain=None,
        tls_mode="internal",
        acme_email=None,
        cert=None,
        key=None,
        admin_user="admin",
        admin_password=None,
        pending=("--admin-password-file",),
    )
    with app_ctx.transaction("t") as tx, pytest.raises(AbortedError):
        install_web_console(app_ctx, tx, answers)


def test_password_from_file_or_env_and_policy(app_ctx: AppContext, tmp_path: Path) -> None:
    answers = collect(app_ctx, admin_password_file=password_file(tmp_path))
    assert answers.admin_password == PASSWORD
    assert PASSWORD not in repr(answers)
    env_answers = collect(app_ctx, environ={setup.PASSWORD_ENV: str(password_file(tmp_path))})
    assert env_answers.admin_password == PASSWORD
    with pytest.raises(Exception, match="password"):
        collect(app_ctx, admin_password_file=password_file(tmp_path, "short"))
    with pytest.raises(Exception, match="password"):
        collect(
            app_ctx,
            admin_user="administrator1",
            admin_password_file=password_file(tmp_path, "administrator1"),
        )


def test_password_file_only_sets_a_new_account(app_ctx: AppContext, tmp_path: Path) -> None:
    """Re-running install/setup with the initial password file must not revert a password
    the administrator changed since (seen on a real host: the console login broke)."""
    changed = "Changed-by-the-admin-42"
    with app_ctx.transaction("t") as tx:
        AdminStore(app_ctx.paths).set_password(tx, "admin", changed)
    answers = collect(app_ctx, admin_password_file=password_file(tmp_path))
    assert answers.admin_password is None
    assert not answers.pending
    other = collect(app_ctx, admin_user="operator", admin_password_file=password_file(tmp_path))
    assert other.admin_password == PASSWORD
    store = AdminStore(app_ctx.paths)
    assert store.authenticate("admin", changed)
    assert not store.authenticate("admin", PASSWORD)


def test_interactive_prompts_without_echo(app_ctx: AppContext) -> None:
    app_ctx.interactive = True
    secrets = iter([PASSWORD, PASSWORD])
    answers = collect_web_setup(
        app_ctx,
        port=None,
        domain=None,
        tls_mode="internal",
        acme_email=None,
        cert=None,
        key=None,
        admin_user=None,
        admin_password_file=None,
        environ={},
        ask=lambda label: "",
        ask_secret=lambda label: next(secrets),
    )
    assert answers.admin_user == "admin"
    assert answers.port == 9443
    assert answers.admin_password == PASSWORD


# -- Caddyfile ------------------------------------------------------------------------------
def test_caddyfile_internal() -> None:
    text = caddy.render_caddyfile(WebSettings(tls_mode="internal"))
    assert "admin off" in text
    assert "https_port 9443" in text
    assert "tls internal" in text
    assert "reverse_proxy 127.0.0.1:8090" in text
    assert "Strict-Transport-Security" in text
    assert "-Server" in text
    assert "import /etc/local-ai/caddy/conf.d/*.caddy" in text


def test_caddyfile_letsencrypt_staging() -> None:
    settings = WebSettings(
        tls_mode="letsencrypt",
        domain="ai.example.org",
        acme_email="ops@example.org",
        acme_staging=True,
    )
    text = caddy.render_caddyfile(settings)
    assert "ai.example.org:9443" in text
    assert "acme-staging-v02.api.letsencrypt.org" in text
    assert "email ops@example.org" in text
    assert "tls internal" not in text
    with pytest.raises(ConfigError):
        caddy.render_caddyfile(WebSettings(tls_mode="letsencrypt", domain="ai.example.org"))


def test_caddyfile_provided() -> None:
    settings = WebSettings(
        tls_mode="provided",
        domain="ai.example.org",
        cert_file="/etc/local-ai/caddy/tls/cert.pem",
        key_file="/etc/local-ai/caddy/tls/key.pem",
    )
    text = caddy.render_caddyfile(
        settings, cert_file=settings.cert_file, key_file=settings.key_file
    )
    assert "tls /etc/local-ai/caddy/tls/cert.pem /etc/local-ai/caddy/tls/key.pem" in text


@pytest.mark.skipif(not shutil.which("caddy"), reason="caddy binary not installed")
@pytest.mark.parametrize("mode", ["internal", "letsencrypt"])
def test_caddyfile_validates_with_caddy(tmp_path: Path, mode: str) -> None:
    settings = WebSettings(tls_mode=mode, domain="ai.example.org", acme_email="o@example.org")
    path = tmp_path / "Caddyfile"
    path.write_text(caddy.render_caddyfile(settings, confd=str(tmp_path)))
    env = {"XDG_DATA_HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path), "PATH": "/usr/bin"}
    subprocess.run(
        [shutil.which("caddy") or "caddy", "adapt", "--config", str(path)],
        check=True,
        env=env,
        capture_output=True,
    )


# -- certificates and ports -----------------------------------------------------------------
def test_provided_certificate_validation(tmp_path: Path) -> None:
    cert, key = make_cert(tmp_path)
    info = caddy.validate_provided(cert, key, "console.example.org")
    assert info.days_left >= 88
    with pytest.raises(PrecheckError, match="does not cover"):
        caddy.validate_provided(cert, key, "other.example.org")
    _, other_key = make_cert(tmp_path, "other.example.org")
    with pytest.raises(PrecheckError, match="does not match"):
        caddy.validate_provided(cert, other_key, "console.example.org")
    expired_dir = tmp_path / "expired"
    expired_dir.mkdir()
    old_cert, old_key = make_cert(expired_dir, days=-1)
    with pytest.raises(PrecheckError, match="expired"):
        caddy.validate_provided(old_cert, old_key, None)


def test_port_conflict(app_ctx: AppContext, tmp_path: Path) -> None:
    answers = collect(app_ctx, admin_password_file=password_file(tmp_path))
    assert setup.find_port_conflicts(app_ctx, answers, listening={22}) == []
    conflicts = setup.find_port_conflicts(app_ctx, answers, listening={9443, 80})
    assert len(conflicts) == 2
    setup_listening = setup.listening_ports
    try:
        setup.listening_ports = lambda: {9443}  # type: ignore[assignment]
        with pytest.raises(ConflictError):
            setup.preflight(app_ctx, answers)
    finally:
        setup.listening_ports = setup_listening  # type: ignore[assignment]


# -- units ----------------------------------------------------------------------------------
def test_units_hardened_and_reference_files_in_sync() -> None:
    web = units.web_unit()
    for directive in (
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        "PrivateTmp=yes",
        "ProtectHome=yes",
        "RestrictAddressFamilies=",
        "SystemCallFilter=",
        "CapabilityBoundingSet=",
        "User=local-ai",
    ):
        assert directive in web, directive
    assert "127.0.0.1" in web or "web serve" in web
    proxy = units.caddy_unit()
    assert "AmbientCapabilities=CAP_NET_BIND_SERVICE" in proxy
    assert "User=local-ai-caddy" in proxy
    assert "NoNewPrivileges=yes" in proxy
    assert (REPO / "systemd" / units.WEB_UNIT).read_text() == web
    assert (REPO / "systemd" / units.CADDY_UNIT).read_text() == proxy
    rule = units.polkit_rule("local-ai")
    assert units.WEB_UNIT in rule
    assert units.CADDY_UNIT in rule


# -- install and verify (fake root, fake runner) ------------------------------------------
def test_install_writes_secure_files(
    app_ctx: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(setup, "listening_ports", set)
    app_ctx.runner.available.add("caddy")  # type: ignore[union-attr]
    app_ctx.runner.script[("getent",)] = (2, "", "")  # type: ignore[union-attr]
    cert, key = make_cert(tmp_path)
    answers = collect(
        app_ctx,
        tls_mode="provided",
        domain="console.example.org",
        cert=cert,
        key=key,
        caddy_source="system",
        admin_password_file=password_file(tmp_path),
    )
    with app_ctx.transaction("web-setup") as tx:
        install_web_console(app_ctx, tx, answers)
    paths = app_ctx.paths
    admins = paths.etc / "web" / "admins.json"
    assert oct(admins.stat().st_mode & 0o777) == "0o600"
    assert PASSWORD not in admins.read_text()
    assert AdminStore(paths).authenticate("admin", PASSWORD)
    tls_key = paths.etc / "caddy" / "tls" / "key.pem"
    assert oct(tls_key.stat().st_mode & 0o777) == "0o600"
    caddyfile = (paths.etc / "caddy" / "Caddyfile").read_text()
    assert "/etc/local-ai/caddy/tls/cert.pem" in caddyfile
    assert (paths.systemd_units / units.WEB_UNIT).exists()
    calls = app_ctx.runner.calls  # type: ignore[union-attr]
    assert ("systemctl", "enable", units.CADDY_UNIT) in calls
    assert all(isinstance(arg, str) for call in calls for arg in call)
    # The units list /var/backups/local-ai in ReadWritePaths=: it must exist (226/NAMESPACE
    # otherwise), root-owned, group-writable and sticky for the console's transactions.
    backups = paths.backups
    assert backups.is_dir()
    assert oct(backups.stat().st_mode & 0o7777) == "0o1770"
    assert ("chown", "root:local-ai", str(backups)) in calls


def test_existing_backups_dir_is_prepared_with_undo(app_ctx: AppContext) -> None:
    backups = app_ctx.paths.backups
    backups.mkdir(parents=True)
    backups.chmod(0o700)
    with app_ctx.transaction("web-setup") as tx:
        setup._ensure_backups_dir(app_ctx, tx, "local-ai")
        runs = {a.description: a.details for a in tx.actions if a.kind == "run"}
    calls = app_ctx.runner.calls  # type: ignore[union-attr]
    assert ("chmod", "1770", str(backups)) in calls
    assert runs["backups directory mode (sticky, group-writable)"]["undo"] == [
        "chmod",
        "700",
        str(backups),
    ]


@pytest.mark.parametrize(
    ("name", "address"),
    [
        ("ai.example.org", "127.0.0.1"),
        ("172.16.0.6", "172.16.0.6"),  # no SNI for an IP: probe the address itself
        ("[fd00::6]", "fd00::6"),
    ],
)
def test_probe_address(name: str, address: str) -> None:
    from local_ai_infra.webadmin.setup import probe_address  # noqa: PLC0415

    assert probe_address(name) == address


def test_verify_with_fake_probes(app_ctx: AppContext, tmp_path: Path) -> None:
    app_ctx.runner.script[("systemctl", "is-active")] = (0, "active\n", "")  # type: ignore[union-attr]
    answers = collect(
        app_ctx,
        tls_mode="letsencrypt",
        domain="ai.example.org",
        acme_email="o@example.org",
        admin_password_file=password_file(tmp_path),
    )
    headers = {
        "content-security-policy": ["default-src 'none'"],
        "x-frame-options": ["DENY"],
        "strict-transport-security": ["max-age=31536000"],
        "set-cookie": ["__Host-lai_session=x; Path=/; Secure; HttpOnly; SameSite=Strict"],
    }

    def good(*args, **kwargs) -> ProbeResult:  # type: ignore[no-untyped-def]
        return ProbeResult(200, headers, cert_not_after=None)

    def redirect(*args, **kwargs) -> ProbeResult:  # type: ignore[no-untyped-def]
        return ProbeResult(308, {"location": ["https://ai.example.org:9443/admin/"]})

    checks = verify_web_console(app_ctx, answers, probe=good, plain_probe=redirect, attempts=1)
    assert all(c.ok for c in checks), [(c.name, c.detail) for c in checks]

    def down(*args, **kwargs) -> ProbeResult:  # type: ignore[no-untyped-def]
        return ProbeResult(None, {}, error="connection refused")

    failed = verify_web_console(app_ctx, answers, probe=down, plain_probe=down, attempts=1, delay=0)
    assert not all(c.ok for c in failed)


@pytest.mark.parametrize(
    "case",
    [
        ("internal", 11 * 3600.0, True),  # 12 h leaf of Caddy's local CA: normal
        ("internal", -60.0, False),  # expired: renewal is broken
        ("letsencrypt", 3 * 86400.0, False),  # public CA: < 7 days is a renewal problem
        ("letsencrypt", 60 * 86400.0, True),
    ],
)
def test_certificate_validity_by_tls_mode(
    app_ctx: AppContext,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, float, bool],
) -> None:
    import time  # noqa: PLC0415

    mode, left, ok = case

    from local_ai_infra.webadmin import caddy  # noqa: PLC0415

    app_ctx.runner.script[("systemctl", "is-active")] = (0, "active\n", "")  # type: ignore[union-attr]
    extra = {}
    if mode != "internal":
        extra = {"domain": "ai.example.org", "acme_email": "o@example.org"}
    answers = collect(app_ctx, tls_mode=mode, admin_password_file=password_file(tmp_path), **extra)
    monkeypatch.setattr(caddy.CaddyLayout, "local_ca_root", lambda self: Path(__file__))

    def probe(*args, **kwargs) -> ProbeResult:  # type: ignore[no-untyped-def]
        return ProbeResult(200, {}, cert_not_after=time.time() + left)

    def plain(*args, **kwargs) -> ProbeResult:  # type: ignore[no-untyped-def]
        return ProbeResult(308, {})

    checks = verify_web_console(app_ctx, answers, probe=probe, plain_probe=plain, attempts=1)
    cert = next(c for c in checks if c.name == "certificate validity")
    assert cert.ok is ok, cert.detail
