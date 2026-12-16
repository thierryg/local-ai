"""OpenID Connect provider of local-ai-chat (LibreChat login): code flow, PKCE, client
authentication, ID token signature, revocation through the chat user store, router."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.webchat import oidc
from local_ai_infra.webchat.users import ChatUserStore

ISSUER = "https://chat.example.org/_auth/oidc"
REDIRECT = "https://chat.example.org/oauth/openid/callback"
SECRET = "s3cret-" + "x" * 20


def b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@pytest.fixture
def provider(app_ctx: AppContext) -> oidc.OidcProvider:
    with app_ctx.transaction("t") as tx:
        oidc.ensure_signing_key(app_ctx, tx)
        oidc.register_client(
            app_ctx,
            tx,
            issuer=ISSUER,
            client_id="librechat",
            client_secret=SECRET,
            redirect_uris=(REDIRECT,),
        )
        ChatUserStore(app_ctx.paths).create(
            tx,
            "alice",
            None,
            email="Alice@Example.org",
            first_name="Alice",
            last_name="Doe",
            actor="t",
        )
    return oidc.OidcProvider(app_ctx.paths)


def params(**extra: str) -> dict[str, str]:
    base = {
        "response_type": "code",
        "client_id": "librechat",
        "redirect_uri": REDIRECT,
        "scope": "openid profile email",
        "state": "st",
        "nonce": "nn",
    }
    return base | extra


def code_of(location: str) -> str:
    query = parse_qs(urlsplit(location).query)
    assert query["state"] == ["st"]
    assert query["iss"] == [ISSUER]
    return query["code"][0]


def basic(client_id: str = "librechat", secret: str = SECRET) -> str:
    return "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()


def verify_jwt(provider: oidc.OidcProvider, token: str) -> dict[str, Any]:
    header_b64, payload_b64, sig_b64 = token.split(".")
    header = json.loads(b64d(header_b64))
    key = provider.jwks()["keys"][0]
    assert header == {"alg": "RS256", "typ": "JWT", "kid": key["kid"]}
    public = rsa.RSAPublicNumbers(
        int.from_bytes(b64d(key["e"]), "big"), int.from_bytes(b64d(key["n"]), "big")
    ).public_key()
    public.verify(
        b64d(sig_b64), f"{header_b64}.{payload_b64}".encode(), padding.PKCS1v15(), hashes.SHA256()
    )
    claims: dict[str, Any] = json.loads(b64d(payload_b64))
    return claims


def test_discovery_and_files(provider: oidc.OidcProvider, app_ctx: AppContext) -> None:
    meta = provider.discovery()
    assert meta["issuer"] == ISSUER
    assert meta["authorization_endpoint"] == f"{ISSUER}/authorize"
    assert meta["code_challenge_methods_supported"] == ["S256"]
    assert meta["id_token_signing_alg_values_supported"] == ["RS256"]
    stored = json.loads(oidc.provider_file(app_ctx.paths).read_text())
    assert SECRET not in json.dumps(stored)
    assert ("chown", "local-ai:local-ai", str(oidc.signing_key_file(app_ctx.paths))) in (
        app_ctx.cmd.calls  # type: ignore[attr-defined]
    )


def test_code_flow_with_pkce(provider: oidc.OidcProvider) -> None:
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    p = params(code_challenge=challenge.rstrip(b"=").decode(), code_challenge_method="S256")
    result = provider.authorize(p, "alice", "/_auth/oidc/authorize?x")
    assert not result.login_required
    assert result.location.startswith(REDIRECT + "?")
    code = code_of(result.location)
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT}
    with pytest.raises(oidc.OidcError, match="PKCE"):
        provider.token(form | {"code_verifier": "w" * 50}, basic())
    # The failed attempt consumed the code (single use).
    result = provider.authorize(p, "alice", "/")
    form["code"] = code_of(result.location)
    answer = provider.token(form | {"code_verifier": verifier}, basic())
    claims = verify_jwt(provider, answer["id_token"])
    assert claims["iss"] == ISSUER
    assert claims["aud"] == "librechat"
    assert claims["nonce"] == "nn"
    assert claims["email"] == "alice@example.org"
    assert claims["email_verified"] is True
    assert claims["preferred_username"] == "alice"
    assert claims["name"] == "Alice Doe"
    assert claims["sub"].startswith("u-")
    assert claims["exp"] - claims["iat"] == oidc.ID_TOKEN_TTL
    info = provider.userinfo(f"Bearer {answer['access_token']}")
    assert info["sub"] == claims["sub"]
    assert info["email"] == "alice@example.org"
    with pytest.raises(oidc.OidcError, match="unknown, used or expired"):
        provider.token(form | {"code_verifier": verifier}, basic())


def test_login_required_and_bad_requests(provider: oidc.OidcProvider) -> None:
    result = provider.authorize(params(), None, "/_auth/oidc/authorize?a=1&b=2")
    assert result.login_required
    assert result.location == "/_auth/login?next=%2F_auth%2Foidc%2Fauthorize%3Fa%3D1%26b%3D2"
    with pytest.raises(oidc.OidcError, match="redirect_uri"):
        provider.authorize(params(redirect_uri="https://evil.example/cb"), "alice", "/")
    with pytest.raises(oidc.OidcError, match="client_id"):
        provider.authorize(params(client_id="other"), "alice", "/")
    for bad, error in (
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"scope": "profile"}, "invalid_scope"),
        ({"code_challenge": "x", "code_challenge_method": "plain"}, "invalid_request"),
    ):
        location = provider.authorize(params(**bad), "alice", "/").location
        assert location.startswith(REDIRECT)
        assert parse_qs(urlsplit(location).query)["error"] == [error]
    denied = provider.authorize(params(), "nobody", "/").location
    assert parse_qs(urlsplit(denied).query)["error"] == ["access_denied"]


def test_client_authentication(provider: oidc.OidcProvider) -> None:
    code = code_of(provider.authorize(params(), "alice", "/").location)
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT}
    wrong = basic(secret="wrong")  # noqa: S106 - test value
    for auth in (wrong, basic(client_id="x"), None, "Basic !!!"):
        with pytest.raises(oidc.OidcError) as exc:
            provider.token(form, auth)
        assert exc.value.status == 401
    answer = provider.token(form | {"client_id": "librechat", "client_secret": SECRET}, None)
    assert answer["token_type"] == "Bearer"  # noqa: S105 - OAuth token type
    code = code_of(provider.authorize(params(), "alice", "/").location)
    with pytest.raises(oidc.OidcError, match="redirect_uri"):
        provider.token(form | {"code": code, "redirect_uri": REDIRECT + "x"}, basic())


def test_disabled_user_is_refused_everywhere(
    provider: oidc.OidcProvider, app_ctx: AppContext
) -> None:
    code = code_of(provider.authorize(params(), "alice", "/").location)
    store = ChatUserStore(app_ctx.paths)
    first = provider.token(
        {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT}, basic()
    )
    code = code_of(provider.authorize(params(), "alice", "/").location)
    with app_ctx.transaction("t") as tx:
        store.update(tx, "alice", disabled=True)
    with pytest.raises(oidc.OidcError, match="disabled"):
        provider.token(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT}, basic()
        )
    with pytest.raises(oidc.OidcError) as exc:
        provider.userinfo(f"Bearer {first['access_token']}")
    assert exc.value.status == 401
    denied = provider.authorize(params(), "alice", "/").location
    assert "access_denied" in denied


def test_recreated_username_gets_a_new_subject(app_ctx: AppContext) -> None:
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        user = store.create(
            tx, "bob", None, email="bob@example.org", first_name="B", last_name="O", actor="t"
        )
    first = oidc.subject_of(user)
    user.created = "2030-01-01T00:00:00Z"
    assert oidc.subject_of(user) != first


def test_expiry(provider: oidc.OidcProvider) -> None:
    now = [1_000_000.0]
    provider.clock = lambda: now[0]
    code = code_of(provider.authorize(params(), "alice", "/").location)
    now[0] += oidc.CODE_TTL + 1
    with pytest.raises(oidc.OidcError, match="expired"):
        provider.token(
            {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT}, basic()
        )


def test_unconfigured_provider_answers_404(app_ctx: AppContext) -> None:
    bare = oidc.OidcProvider(app_ctx.paths)
    with pytest.raises(oidc.OidcError) as exc:
        bare.discovery()
    assert exc.value.status == 404


def test_router(provider: oidc.OidcProvider) -> None:
    async def session_user(request: Request) -> str | None:
        return request.cookies.get("s")

    app = FastAPI()
    app.include_router(oidc.build_oidc_router(provider, session_user=session_user))
    client = TestClient(app, follow_redirects=False)
    assert client.get("/_auth/oidc/.well-known/openid-configuration").json()["issuer"] == ISSUER
    assert client.get("/_auth/oidc/jwks").json()["keys"][0]["kty"] == "RSA"
    anonymous = client.get("/_auth/oidc/authorize", params=params())
    assert anonymous.status_code == 303
    assert anonymous.headers["location"].startswith("/_auth/login?next=")
    client.cookies.set("s", "alice")
    granted = client.get("/_auth/oidc/authorize", params=params())
    code = code_of(granted.headers["location"])
    token = client.post(
        "/_auth/oidc/token",
        data={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT},
        headers={"Authorization": basic()},
    )
    assert token.status_code == 200
    assert token.headers["cache-control"] == "no-store"
    bad = client.post("/_auth/oidc/token", data={"grant_type": "authorization_code"})
    assert bad.status_code == 401
    assert bad.json()["error"] == "invalid_client"
    info = client.get(
        "/_auth/oidc/userinfo", headers={"Authorization": f"Bearer {token.json()['access_token']}"}
    )
    assert info.json()["preferred_username"] == "alice"
    assert client.get("/_auth/oidc/userinfo").status_code == 401
    bye = client.get("/_auth/oidc/logout", params={"post_logout_redirect_uri": "https://evil/"})
    assert bye.headers["location"] == "/_auth/logout"
    wrong = client.get("/_auth/oidc/authorize", params=params(redirect_uri="https://evil/cb"))
    assert wrong.status_code == 400


def test_unregister_last_client_turns_oidc_off(
    provider: oidc.OidcProvider, app_ctx: AppContext
) -> None:
    with app_ctx.transaction("t") as tx:
        oidc.unregister_client(app_ctx, tx, "librechat")
    assert not oidc.provider_file(app_ctx.paths).exists()
    assert not oidc.signing_key_file(app_ctx.paths).exists()
    assert provider.config() is None
