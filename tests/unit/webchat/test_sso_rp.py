"""SSO settings, relying party (discovery, JWKS, ID / logout token validation) and mapping."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

pytest.importorskip("cryptography")

from pydantic import ValidationError

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.core.paths import Paths
from local_ai_infra.settings.chat import (
    SSO_EMAIL_RE,
    SSO_GROUP_RE,
    SSO_USERNAME_RE,
    ChatSettings,
    SsoSettings,
)
from local_ai_infra.webchat import jose, users
from local_ai_infra.webchat.sso import (
    JWKS_MIN_REFRESH,
    LogoutHandles,
    PendingLogins,
    RelyingParty,
    ReplayCache,
    SsoError,
    b64_digest,
    claim_path,
    map_identity,
    sanitize_username,
    skip_local_mfa,
)
from local_ai_infra.webchat.sso_config import load_sso_settings, sso_settings_file
from tests.unit.webchat.fake_idp import (
    CLIENT_ID,
    ISSUER,
    FakeIdp,
    Key,
    sign,
    sso_config,
    write_client_secret,
)


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


def settings(**kw: Any) -> SsoSettings:
    return SsoSettings.model_validate(sso_config(**kw))


@pytest.fixture
def idp() -> FakeIdp:
    fake = FakeIdp()
    fake.add_user("ada")
    return fake


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def rp(idp: FakeIdp, clock: Clock, tmp_path: Path) -> RelyingParty:
    write_client_secret(tmp_path)
    return RelyingParty(settings(), Paths(tmp_path), transport=idp.transport(), clock=clock)


def claims(**kw: Any) -> dict[str, Any]:
    now = int(time.time())
    base = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": "0000-ada",
        "iat": now,
        "exp": now + 300,
        "nonce": "n-1",
        "email": "ada@corp.example",
        "email_verified": True,
        "preferred_username": "ada",
        "groups": ["/staff"],
    }
    base.update(kw)
    return {k: v for k, v in base.items() if v is not None}


# -- settings ------------------------------------------------------------------------------------
def test_defaults_keep_local_management() -> None:
    sso = ChatSettings().sso
    assert sso.enabled is False
    assert sso.allow_local_login is True
    assert sso.provisioning == "jit"
    assert sso.mfa == "idp-or-local"
    assert sso.require_email_verified is True
    assert sso.link_existing_by_email is False
    assert sso.allow_unmapped is False
    assert sso.client_secret_file == "/etc/local-ai/secrets/chat-sso-client-secret"  # noqa: S105
    assert sso.scopes == ("openid", "email", "profile")
    assert "none" not in sso.allowed_algs
    assert not any(a.startswith("HS") for a in sso.allowed_algs)


def test_regexes_match_the_store() -> None:
    assert SSO_USERNAME_RE.pattern == users.USERNAME_RE.pattern
    assert SSO_GROUP_RE.pattern == users.GROUP_RE.pattern
    assert SSO_EMAIL_RE.pattern == users.EMAIL_RE.pattern


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"issuer": "http://idp.example.org/realms/acme"}, "https"),
        ({"issuer": "https://idp.example.org/realms/acme?x=1"}, "query"),
        ({"issuer": ""}, "needs issuer"),
        ({"client_id": ""}, "needs client_id"),
        ({"scopes": ["email"]}, "openid"),
        ({"group_mapping": {"staff": ["Not Valid"]}}, "valid local group"),
        ({"default_groups": ["UPPER"]}, "valid local group"),
        ({"allow_local_login": False}, "break_glass"),
        ({"provisioning": "jit+pull"}, "sync.adapter"),
        ({"provisioning": "jit+pull", "sync": {"adapter": "keycloak"}}, "sync.client_id"),
        ({"allowed_algs": ["HS256"]}, "never accepted"),
        ({"allowed_algs": ["none"]}, "never accepted"),
        ({"break_glass_users": ["not a user!"]}, "break_glass_users"),
        ({"client_secret_file": "relative/path"}, "absolute"),
        ({"username_claim": "bad claim"}, "claim"),
        ({"base_url": "https://chat.example.org/sub"}, "path"),
    ],
)
def test_validation(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        settings(**change)


def test_loopback_http_needs_dev_flag() -> None:
    with pytest.raises(ValidationError):
        settings(issuer="http://127.0.0.1:8080/realms/acme")
    ok = settings(issuer="http://127.0.0.1:8080/realms/acme", allow_insecure_loopback=True)
    assert ok.issuer.startswith("http://")
    with pytest.raises(ValidationError):  # the flag is for loopback hosts only
        settings(issuer="http://idp.example.org/realms/acme", allow_insecure_loopback=True)


def test_break_glass_allows_local_off() -> None:
    sso = settings(allow_local_login=False, break_glass_users=["Root-Admin", "ops@example.org"])
    assert sso.break_glass_users == ("root-admin", "ops@example.org")


def test_sso_yaml_overrides_config(tmp_path: Path) -> None:
    paths = Paths(tmp_path)
    base = SsoSettings(display_name="From config", sync={"interval_minutes": 30})
    assert load_sso_settings(paths, base).display_name == "From config"
    path = sso_settings_file(paths)
    path.parent.mkdir(parents=True)
    path.write_text("sso:\n  display_name: From file\n  sync:\n    realm: other\n")
    loaded = load_sso_settings(paths, base)
    assert loaded.display_name == "From file"
    assert loaded.sync.realm == "other"
    assert loaded.sync.interval_minutes == 30  # nested sections are merged
    path.write_text("sso:\n  enabled: true\n")
    with pytest.raises(ConfigError, match="needs issuer"):
        load_sso_settings(paths, base)


# -- discovery and keys --------------------------------------------------------------------------
def test_discovery_and_cache(rp: RelyingParty, idp: FakeIdp) -> None:
    doc = rp.discovery()
    assert doc.token_endpoint.endswith("/token")
    rp.discovery()
    assert sum(1 for r in idp.requests if "well-known" in str(r.url)) == 1


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"issuer": "https://evil.example.org/realms/acme"}, "discovery-issuer-mismatch"),
        ({"token_endpoint": None}, "discovery-missing-token_endpoint"),
        ({"jwks_uri": "http://idp.example.org/certs"}, "discovery-bad-jwks_uri"),
        ({"code_challenge_methods_supported": ["plain"]}, "discovery-no-pkce-s256"),
    ],
)
def test_discovery_refusals(
    rp: RelyingParty, idp: FakeIdp, extra: dict[str, Any], reason: str
) -> None:
    idp.discovery_extra = extra
    with pytest.raises(SsoError) as err:
        rp.discovery()
    assert err.value.reason == reason


def test_idp_unreachable(tmp_path: Path) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    rp = RelyingParty(settings(), Paths(tmp_path), transport=httpx.MockTransport(boom))
    with pytest.raises(SsoError) as err:
        rp.discovery()
    assert err.value.reason == "discovery-unreachable"


def test_jwks_rotation_refresh_rate_limited(rp: RelyingParty, idp: FakeIdp, clock: Clock) -> None:
    rp.validate_id_token(idp.id_token(idp.users["0000-ada"], "n"), nonce="n")
    assert idp.jwks_fetches == 1
    idp.keys = [Key.ec("ec-2")]  # rotation: new kid
    idp.sign_alg = "ES256"
    token = idp.id_token(idp.users["0000-ada"], "n")
    with pytest.raises(SsoError, match="unknown-signing-key"):  # refresh just happened
        rp.validate_id_token(token, nonce="n")
    clock.now += JWKS_MIN_REFRESH + 1
    assert rp.validate_id_token(token, nonce="n")["sub"] == "0000-ada"
    assert idp.jwks_fetches == 2


def test_algorithms_narrowed_to_discovery(rp: RelyingParty, idp: FakeIdp) -> None:
    idp.discovery_extra = {"id_token_signing_alg_values_supported": ["ES256"]}
    assert rp.algorithms() == ("ES256",)
    with pytest.raises(SsoError, match="not_allowed"):
        rp.validate_id_token(idp.id_token(idp.users["0000-ada"], "n"), nonce="n")


# -- ID token ------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"iss": "https://evil.example.org/realms/acme"}, "wrong-issuer"),
        ({"aud": "someone-else"}, "wrong-audience"),
        ({"aud": [CLIENT_ID, "other"], "azp": None}, "wrong-azp"),
        ({"azp": "other"}, "wrong-azp"),
        ({"exp": int(time.time()) - 120}, "expired"),
        ({"exp": None}, "missing-exp"),
        # Values computed at collection: a one-day margin outlasts the whole suite.
        ({"iat": int(time.time()) + 86400}, "iat-in-future"),
        ({"iat": int(time.time()) - 3600}, "token-too-old"),
        ({"iat": None}, "missing-iat"),
        ({"nonce": "other"}, "nonce-mismatch"),
        ({"nonce": None}, "nonce-mismatch"),
        ({"sub": ""}, "bad-subject"),
        ({"nbf": int(time.time()) + 86400}, "not-yet-valid"),
    ],
)
def test_id_token_refusals(
    rp: RelyingParty, idp: FakeIdp, change: dict[str, Any], reason: str
) -> None:
    token = sign(claims(**change), idp.keys[0])
    with pytest.raises(SsoError) as err:
        rp.validate_id_token(token, nonce="n-1")
    assert err.value.reason == reason


def test_id_token_clock_skew_tolerated(rp: RelyingParty, idp: FakeIdp) -> None:
    token = sign(claims(iat=int(time.time()) + 30, exp=int(time.time()) - 30), idp.keys[0])
    assert rp.validate_id_token(token, nonce="n-1")["sub"] == "0000-ada"


def test_id_token_signature_and_alg_refusals(rp: RelyingParty, idp: FakeIdp) -> None:
    with pytest.raises(SsoError, match="bad_signature"):
        rp.validate_id_token(sign(claims(), Key.rsa("rsa-1")), nonce="n-1")
    with pytest.raises(SsoError, match="not_allowed"):
        rp.validate_id_token(sign(claims(), idp.keys[0], "none"), nonce="n-1")


def test_at_hash_checked(rp: RelyingParty, idp: FakeIdp) -> None:
    good = jose.left_half_hash("access", "RS256")
    assert rp.validate_id_token(
        sign(claims(at_hash=good), idp.keys[0]),
        nonce="n-1",
        access_token="access",  # noqa: S106
    )
    with pytest.raises(SsoError, match="at-hash"):
        rp.validate_id_token(
            sign(claims(at_hash=good), idp.keys[0]),
            nonce="n-1",
            access_token="other",  # noqa: S106
        )


def test_reauth_needs_fresh_auth_time(rp: RelyingParty, idp: FakeIdp) -> None:
    started = time.time()
    old = sign(claims(auth_time=int(started) - 3600), idp.keys[0])
    with pytest.raises(SsoError, match="reauth-not-fresh"):
        rp.validate_id_token(old, nonce="n-1", auth_after=started)
    fresh = sign(claims(auth_time=int(started)), idp.keys[0])
    assert rp.validate_id_token(fresh, nonce="n-1", auth_after=started)


def test_authorization_url_pkce(rp: RelyingParty) -> None:
    url = rp.authorization_url(
        redirect_uri="https://chat.example.org/_auth/sso/callback",
        state="s",
        nonce="n",
        verifier="v" * 50,
        reauth=True,
    )
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert query["code_challenge"] == b64_digest("v" * 50)
    assert query["code_challenge_method"] == "S256"
    assert query["scope"] == "openid email profile"
    assert query["prompt"] == "login"
    assert query["max_age"] == "0"
    assert "acr_values" not in query


def test_code_exchange_basic_and_post(rp: RelyingParty, idp: FakeIdp, tmp_path: Path) -> None:
    url = rp.authorization_url(redirect_uri="https://c/cb", state="s", nonce="n", verifier="v" * 50)
    code = parse_qs(urlsplit(idp.authorize(url)).query)["code"][0]
    tokens = rp.exchange_code(code, redirect_uri="https://c/cb", verifier="v" * 50)
    assert rp.validate_id_token(tokens.id_token, nonce="n")["email"] == "ada@corp.example"
    with pytest.raises(SsoError, match="token-400-invalid_grant"):  # single-use code
        rp.exchange_code(code, redirect_uri="https://c/cb", verifier="v" * 50)
    post = RelyingParty(
        settings(client_auth="client_secret_post"), Paths(tmp_path), transport=idp.transport()
    )
    url = post.authorization_url(
        redirect_uri="https://c/cb", state="s", nonce="n", verifier="w" * 50
    )
    code = parse_qs(urlsplit(idp.authorize(url)).query)["code"][0]
    with pytest.raises(SsoError, match="invalid_client"):  # the fake wants Basic auth
        post.exchange_code(code, redirect_uri="https://c/cb", verifier="w" * 50)
    body = parse_qs(idp.requests[-1].content.decode())
    assert body["client_id"] == [CLIENT_ID]
    assert "client_secret" in body


def test_missing_client_secret(idp: FakeIdp, tmp_path: Path) -> None:
    rp = RelyingParty(settings(), Paths(tmp_path), transport=idp.transport())
    with pytest.raises(SsoError, match="client-secret-missing"):
        rp.exchange_code("c", redirect_uri="https://c/cb", verifier="v")


def test_userinfo_subject_must_match(rp: RelyingParty) -> None:
    assert rp.userinfo("at", "0000-ada")["groups"] == ["/staff"]
    with pytest.raises(SsoError, match="userinfo-sub-mismatch"):
        rp.userinfo("at", "someone-else")


# -- logout token --------------------------------------------------------------------------------
def test_logout_token_valid(rp: RelyingParty, idp: FakeIdp) -> None:
    claims_ = rp.validate_logout_token(idp.logout_token(sid="sid-1"))
    assert claims_["sid"] == "sid-1"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"events": None}, "logout-no-event"),
        ({"events": {"other": {}}}, "logout-no-event"),
        ({"nonce": "x"}, "logout-has-nonce"),
        ({"sid": None, "sub": None}, "logout-no-sid-sub"),
        ({"jti": None}, "logout-no-jti"),
        ({"aud": "other"}, "wrong-audience"),
        ({"iss": "https://evil"}, "wrong-issuer"),
    ],
)
def test_logout_token_refusals(
    rp: RelyingParty, idp: FakeIdp, change: dict[str, Any], reason: str
) -> None:
    base: dict[str, Any] = {"sid": "sid-1", "sub": "0000-ada"}
    base.update(change)
    with pytest.raises(SsoError) as err:
        rp.validate_logout_token(idp.logout_token(**base))
    assert err.value.reason == reason


def test_logout_token_bad_signature(rp: RelyingParty, idp: FakeIdp) -> None:
    with pytest.raises(SsoError, match="bad_signature"):
        rp.validate_logout_token(idp.logout_token(sid="s", key=Key.rsa("rsa-1")))


def test_end_session_url(rp: RelyingParty) -> None:
    url = rp.end_session_url("the-id-token", "https://chat.example.org/_auth/login")
    assert url is not None
    query = parse_qs(urlsplit(url).query)
    assert query["id_token_hint"] == ["the-id-token"]
    assert query["post_logout_redirect_uri"] == ["https://chat.example.org/_auth/login"]


def test_console_test_report_has_no_secret(rp: RelyingParty) -> None:
    report = rp.test()
    assert report["ok"]
    assert report["client_secret_set"]
    assert "CLIENT_SECRET" not in str(report)
    assert "client-secret-value" not in str(report)
    assert report["keys"][0]["kid"] == "rsa-1"


# -- pending logins, replay cache, logout handles --------------------------------------------------
def test_pending_login_single_use_and_bound(clock: Clock) -> None:
    pending = PendingLogins(ttl=600, clock=clock)
    item = pending.start("cookie-a" * 5, "/next")
    assert pending.take(item.state, "cookie-b" * 5) is None  # other browser
    item = pending.start("cookie-a" * 5, "/next")
    assert pending.take(item.state, "cookie-a" * 5) is item
    assert pending.take(item.state, "cookie-a" * 5) is None  # replay
    item = pending.start("cookie-a" * 5, "/next")
    clock.now += 601
    assert pending.take(item.state, "cookie-a" * 5) is None  # expired


def test_replay_cache_and_handles(clock: Clock) -> None:
    cache = ReplayCache(clock=clock)
    assert cache.first_use("j1", clock.now + 60)
    assert not cache.first_use("j1", clock.now + 60)
    handles = LogoutHandles(clock=clock)
    handle = handles.put("tok")
    assert handles.take(handle) == (True, "tok")
    assert handles.take(handle) == (False, None)


# -- mapping -------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ada", "ada"),
        ("Ada.Lovelace", "ada.lovelace"),
        ("ada@corp.example", "ada"),
        ("Élodie Müller", "elodie_muller"),
        ("42bob", "bob"),
        ("x" * 40, "x" * 32),
    ],
)
def test_sanitize_username(raw: str, expected: str) -> None:
    assert sanitize_username(raw, "iss#sub") == expected


def test_sanitize_username_fallback_is_deterministic() -> None:
    first = sanitize_username("日本", "iss#sub")
    assert first.startswith("sso_")
    assert first == sanitize_username("", "iss#sub")
    assert first != sanitize_username("", "iss#other")


def test_claim_path_with_dotted_client() -> None:
    data = {"resource_access": {"my.client": {"roles": ["chat"]}}, "a.b": 1}
    assert claim_path(data, "resource_access.my.client.roles") == ["chat"]
    assert claim_path(data, "a.b") == 1
    assert claim_path(data, "missing.path") is None


def test_map_identity_groups_roles_defaults() -> None:
    sso = settings(
        group_mapping={
            "staff": ["chat-users"],
            "role:chat-admin": ["power"],
            "/research/ml": ["gpu"],
        },
        default_groups=["everyone"],
        roles_claim="realm_access.roles",
    )
    ident = map_identity(
        sso,
        claims(
            groups=["/staff", "/research/ml", "/other"], realm_access={"roles": ["chat-admin", "x"]}
        ),
    )
    assert ident.refused is None
    assert ident.mapped_groups == ["chat-users", "gpu", "power"]
    assert ident.groups == ["chat-users", "everyone", "gpu", "power"]
    assert ident.managed == ["chat-users", "everyone", "gpu", "power"]
    assert "role:chat-admin" in ident.external_groups


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"email": None}, "no-email"),
        ({"email": "not-an-email"}, "invalid-email"),
        ({"email_verified": False}, "email-not-verified"),
        ({"groups": ["/nobody"]}, "unmapped"),
    ],
)
def test_map_identity_refusals(change: dict[str, Any], reason: str) -> None:
    assert map_identity(settings(), claims(**change)).refused == reason


def test_map_identity_options() -> None:
    assert map_identity(settings(allow_unmapped=True), claims(groups=[])).refused is None
    loose = settings(require_email_verified=False)
    assert map_identity(loose, claims(email_verified=False)).refused is None


def test_mfa_assertion_and_modes() -> None:
    sso = settings(required_acr=["gold"])
    plain = map_identity(sso, claims(acr="1", amr=["pwd"]))
    otp = map_identity(sso, claims(amr=["pwd", "otp"]))
    gold = map_identity(sso, claims(acr="gold"))
    assert not plain.mfa_asserted
    assert otp.mfa_asserted
    assert gold.mfa_asserted
    assert not skip_local_mfa(sso, plain)
    assert skip_local_mfa(sso, otp)
    local = settings(mfa="local")
    assert not skip_local_mfa(local, map_identity(local, claims(amr=["otp"])))
    delegated = settings(mfa="idp")
    assert skip_local_mfa(delegated, map_identity(delegated, claims()))
    strict = settings(mfa="idp", required_acr=["gold"])
    assert map_identity(strict, claims(acr="1")).refused == "mfa-not-asserted"
    assert map_identity(strict, claims(acr="gold")).refused is None
