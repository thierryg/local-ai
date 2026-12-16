"""A fake OpenID Connect provider (Keycloak-shaped URLs) for the SSO unit tests.

Served through ``httpx.MockTransport``: discovery, JWKS (rotatable), token endpoint
(authorization code + PKCE S256, client credentials), userinfo and the subset of the
Keycloak Admin REST API used by the pull synchronization. Keys are generated locally (RSA
2048 and EC P-256); tokens are signed with ``cryptography`` (no JOSE library).
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

ISSUER = "https://idp.example.org/realms/acme"
CLIENT_ID = "local-ai-chat"
CLIENT_SECRET = "client-secret-value-0123456789"  # noqa: S105 - test fixture
SYNC_ID = "local-ai-sync"
SYNC_SECRET = "sync-secret-value-0123456789"  # noqa: S105 - test fixture
REDIRECT = "https://chat.example.org/_auth/sso/callback"
BASE = "https://idp.example.org"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _int_b64(value: int, size: int | None = None) -> str:
    length = size or (value.bit_length() + 7) // 8
    return b64(value.to_bytes(length, "big"))


@dataclass
class Key:
    kid: str
    kind: str  # "RSA" or "EC"
    private: Any

    @classmethod
    def rsa(cls, kid: str, bits: int = 2048) -> Key:
        return cls(kid, "RSA", rsa.generate_private_key(public_exponent=65537, key_size=bits))

    @classmethod
    def ec(cls, kid: str, curve: ec.EllipticCurve | None = None) -> Key:
        return cls(kid, "EC", ec.generate_private_key(curve or ec.SECP256R1()))

    def jwk(self, **extra: Any) -> dict[str, Any]:
        pub = self.private.public_key().public_numbers()
        if self.kind == "RSA":
            return {
                "kty": "RSA",
                "kid": self.kid,
                "use": "sig",
                "n": _int_b64(pub.n),
                "e": _int_b64(pub.e),
                **extra,
            }
        size = (self.private.curve.key_size + 7) // 8
        crv = {"secp256r1": "P-256", "secp384r1": "P-384", "secp521r1": "P-521"}
        return {
            "kty": "EC",
            "kid": self.kid,
            "use": "sig",
            "crv": crv[self.private.curve.name],
            "x": _int_b64(pub.x, size),
            "y": _int_b64(pub.y, size),
            **extra,
        }


def sign(
    claims: dict[str, Any], key: Key, alg: str = "RS256", header: dict[str, Any] | None = None
) -> str:
    head = {"alg": alg, "typ": "JWT", "kid": key.kid, **(header or {})}
    head = {k: v for k, v in head.items() if v is not None}
    signing_input = (
        b64(json.dumps(head).encode()) + "." + b64(json.dumps(claims).encode())
    ).encode()
    digest = {"256": hashes.SHA256(), "384": hashes.SHA384(), "512": hashes.SHA512()}
    if alg == "none":
        return signing_input.decode() + "."
    h = digest[alg[2:]]
    if alg.startswith("RS"):
        sig = key.private.sign(signing_input, padding.PKCS1v15(), h)
    elif alg.startswith("PS"):
        sig = key.private.sign(
            signing_input, padding.PSS(mgf=padding.MGF1(h), salt_length=h.digest_size), h
        )
    else:
        der = key.private.sign(signing_input, ec.ECDSA(h))
        r, s = decode_dss_signature(der)
        size = (key.private.curve.key_size + 7) // 8
        sig = r.to_bytes(size, "big") + s.to_bytes(size, "big")
    return signing_input.decode() + "." + b64(sig)


@dataclass
class IdpUser:
    sub: str
    username: str
    email: str
    first: str = "Ada"
    last: str = "Lovelace"
    email_verified: bool = True
    groups: list[str] = field(default_factory=lambda: ["/staff"])
    roles: list[str] = field(default_factory=list)
    enabled: bool = True
    amr: list[str] | None = None
    acr: str | None = "1"


@dataclass
class FakeIdp:
    issuer: str = ISSUER
    keys: list[Key] = field(default_factory=lambda: [Key.rsa("rsa-1")])
    users: dict[str, IdpUser] = field(default_factory=dict)
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)
    discovery_extra: dict[str, Any] = field(default_factory=dict)
    id_token_overrides: dict[str, Any] = field(default_factory=dict)
    sign_alg: str = "RS256"
    jwks_fetches: int = 0
    sid_counter: int = 0
    fail_admin: bool = False

    def add_user(self, username: str = "ada", **kw: Any) -> IdpUser:
        sub = kw.pop("sub", f"0000-{username}")
        user = IdpUser(
            sub=sub, username=username, email=kw.pop("email", f"{username}@corp.example"), **kw
        )
        self.users[sub] = user
        return user

    # -- endpoints --------------------------------------------------------------------------
    @property
    def proto(self) -> str:
        return self.issuer + "/protocol/openid-connect"

    def discovery(self) -> dict[str, Any]:
        return {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.proto}/auth",
            "token_endpoint": f"{self.proto}/token",
            "jwks_uri": f"{self.proto}/certs",
            "userinfo_endpoint": f"{self.proto}/userinfo",
            "end_session_endpoint": f"{self.proto}/logout",
            "id_token_signing_alg_values_supported": ["RS256", "ES256", "PS256"],
            "code_challenge_methods_supported": ["plain", "S256"],
            "backchannel_logout_supported": True,
            **self.discovery_extra,
        }

    def jwks(self) -> dict[str, Any]:
        return {"keys": [k.jwk() for k in self.keys]}

    def id_token(
        self, user: IdpUser, nonce: str, *, sid: str | None = None, **override: Any
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "azp": CLIENT_ID,
            "sub": user.sub,
            "exp": now + 300,
            "iat": now,
            "auth_time": now,
            "nonce": nonce,
            "preferred_username": user.username,
            "email": user.email,
            "email_verified": user.email_verified,
            "given_name": user.first,
            "family_name": user.last,
            "groups": user.groups,
            "realm_access": {"roles": user.roles},
            "sid": sid,
            "acr": user.acr,
        }
        if user.amr is not None:
            claims["amr"] = user.amr
        claims.update(self.id_token_overrides)
        claims.update(override)
        claims = {k: v for k, v in claims.items() if v is not None}
        return sign(claims, self.keys[0], self.sign_alg)

    def logout_token(
        self,
        *,
        sub: str | None = None,
        sid: str | None = None,
        key: Key | None = None,
        **override: Any,
    ) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 120,
            "jti": secrets.token_hex(8),
            "sub": sub,
            "sid": sid,
            "events": {"http://schemas.openid.net/event/backchannel-logout": {}},
        }
        claims.update(override)
        claims = {k: v for k, v in claims.items() if v is not None}
        return sign(claims, key or self.keys[0], "RS256", {"typ": "logout+jwt"})

    def authorize(self, url: str, username: str = "ada") -> str:
        """Simulate the browser at the IdP: returns the callback URL with code and state."""
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert query["response_type"] == "code"
        assert query["code_challenge_method"] == "S256"
        user = next(u for u in self.users.values() if u.username == username)
        code = secrets.token_urlsafe(16)
        self.sid_counter += 1
        self.codes[code] = {"query": query, "user": user, "sid": f"sid-{self.sid_counter}"}
        return f"{query['redirect_uri']}?{urlencode({'code': code, 'state': query['state']})}"

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url).split("?")[0]
        if url == self.issuer + "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.discovery())
        if url == f"{self.proto}/certs":
            self.jwks_fetches += 1
            return httpx.Response(200, json=self.jwks())
        if url == f"{self.proto}/token" and request.method == "POST":
            return self.token(request)
        if url == f"{self.proto}/userinfo":
            user = next(iter(self.users.values()))
            return httpx.Response(200, json={"sub": user.sub, "groups": user.groups})
        if url.startswith(BASE + "/admin/realms/acme/"):
            return self.admin(request, url[len(BASE + "/admin/realms/acme") :])
        return httpx.Response(404, json={"error": "not found"})

    def _client_ok(self, request: httpx.Request, client: str, secret: str) -> bool:
        expected = "Basic " + base64.b64encode(f"{client}:{secret}".encode()).decode()
        return request.headers.get("authorization") == expected

    def token(self, request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if form.get("grant_type") == "client_credentials":
            if not self._client_ok(request, SYNC_ID, SYNC_SECRET):
                return httpx.Response(401, json={"error": "unauthorized_client"})
            return httpx.Response(200, json={"access_token": "svc-access", "token_type": "Bearer"})
        if not self._client_ok(request, CLIENT_ID, CLIENT_SECRET):
            return httpx.Response(401, json={"error": "invalid_client"})
        record = self.codes.pop(form.get("code", ""), None)
        if record is None:
            return httpx.Response(400, json={"error": "invalid_grant"})
        query = record["query"]
        challenge = b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
        if (
            challenge != query["code_challenge"]
            or form.get("redirect_uri") != query["redirect_uri"]
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        token = self.id_token(record["user"], query["nonce"], sid=record["sid"])
        return httpx.Response(
            200,
            json={
                "id_token": token,
                "access_token": "at-" + secrets.token_hex(8),
                "token_type": "Bearer",
            },
        )

    def admin(self, request: httpx.Request, path: str) -> httpx.Response:
        if request.headers.get("authorization") != "Bearer svc-access":
            return httpx.Response(401, json={"error": "HTTP 401 Unauthorized"})
        if self.fail_admin:
            return httpx.Response(500, json={"error": "boom"})
        parts = path.strip("/").split("/")
        if parts[0] == "users" and len(parts) >= 2:
            user = self.users.get(parts[1])
            if user is None:
                return httpx.Response(404, json={"error": "User not found"})
            if len(parts) == 2:
                return httpx.Response(
                    200,
                    json={
                        "id": user.sub,
                        "username": user.username,
                        "enabled": user.enabled,
                        "email": user.email,
                        "emailVerified": user.email_verified,
                        "firstName": user.first,
                        "lastName": user.last,
                    },
                )
            if parts[2] == "groups":
                return httpx.Response(
                    200,
                    json=[{"id": g, "name": g.rsplit("/", 1)[-1], "path": g} for g in user.groups],
                )
            if parts[2:] == ["role-mappings", "realm", "composite"]:
                return httpx.Response(200, json=[{"name": r} for r in user.roles])
        return httpx.Response(404, json={"error": "not found"})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def write_client_secret(
    root: Any, secret: str = CLIENT_SECRET, name: str = "chat-sso-client-secret"
) -> None:
    path = root / "etc/local-ai/secrets" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(secret + "\n")
    path.chmod(0o600)


def sso_config(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "enabled": True,
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "display_name": "Acme SSO",
        "group_mapping": {"staff": ["chat-users"]},
        "base_url": "https://chat.example.org",
    }
    data.update(overrides)
    return data
