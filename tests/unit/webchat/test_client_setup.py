"""Read-only CLI setup helpers of the chat service: ``/_auth/ca.pem`` and client-setup JSON."""

from __future__ import annotations

import json
import ssl
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.clients.profile import fingerprint
from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webchat.app import create_app
from local_ai_infra.webchat.client_setup import (
    CERT_STATUS_FILE,
    PUBLIC_CA_FILE,
    client_setup_info,
    read_ca,
    register_client_setup_routes,
)
from tests.unit.clients.clients_fakes import TEST_CA_PEM
from tests.unit.webchat.chatkit import add_user, login, make_state

FP = fingerprint(ssl.PEM_cert_to_DER_cert(TEST_CA_PEM.decode()))
INTERNAL = WebSettings(tls_mode="internal", extra_names=("ai.example.org",))
LETSENCRYPT = WebSettings(tls_mode="letsencrypt", domain="ai.example.org")
API_BASE = "https://ai.example.org:8443"


def publish_ca(ctx: AppContext) -> Path:
    path = ctx.paths.host(PUBLIC_CA_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(TEST_CA_PEM)
    return path


def client(ctx: AppContext, web: WebSettings) -> TestClient:
    add_user(ctx)
    state = make_state(ctx, web=web)
    state.api_base = API_BASE
    app = create_app(state)
    register_client_setup_routes(app, state)
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def test_info_internal_with_downloadable_ca(app_ctx: AppContext) -> None:
    publish_ca(app_ctx)
    info = client_setup_info(app_ctx, INTERNAL, api_base=API_BASE, api_port=8443)
    assert info["api_base"] == f"{API_BASE}/v1"
    assert info["tls_mode"] == "internal"
    assert info["ca"] == {"downloadable": True, "path": "/_auth/ca.pem", "sha256": FP}
    assert info["commands"]["login"] == (
        f"local-ai clients login --server {API_BASE} --fetch-ca --ca-fingerprint {FP}"
    )
    custom = client_setup_info(
        app_ctx, INTERNAL, api_base=API_BASE, api_port=8443, chat_public_port=9444
    )
    assert "--chat-url https://ai.example.org:9444" in custom["commands"]["login"]


def test_info_fingerprint_from_status_file_only(app_ctx: AppContext) -> None:
    status = app_ctx.paths.host(CERT_STATUS_FILE)
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text(json.dumps({"local_ca": {"sha256": FP}}))
    info = client_setup_info(app_ctx, INTERNAL, api_base=API_BASE, api_port=8443)
    assert info["ca"] == {"downloadable": False, "path": "/_auth/ca.pem", "sha256": FP}
    assert "--fetch-ca" not in info["commands"]["login"]


def test_info_public_ca(app_ctx: AppContext) -> None:
    publish_ca(app_ctx)
    info = client_setup_info(app_ctx, LETSENCRYPT, api_base=API_BASE, api_port=8443)
    assert info["ca"] is None
    assert info["commands"]["login"] == f"local-ai clients login --server {API_BASE}"
    assert read_ca(app_ctx, LETSENCRYPT) is None


def test_broken_ca_file_is_not_served(app_ctx: AppContext) -> None:
    publish_ca(app_ctx).write_text("-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n")
    assert read_ca(app_ctx, INTERNAL) is None


def test_ca_route_is_public_and_internal_only(app_ctx: AppContext) -> None:
    publish_ca(app_ctx)
    with client(app_ctx, INTERNAL) as anonymous:
        response = anonymous.get("/_auth/ca.pem")
        assert response.status_code == 200
        assert response.content == TEST_CA_PEM
        assert response.headers["content-type"].startswith("application/x-pem-file")
        assert "set-cookie" not in response.headers


def test_ca_route_404_outside_internal_mode(app_ctx: AppContext) -> None:
    publish_ca(app_ctx)
    with client(app_ctx, LETSENCRYPT) as anonymous:
        assert anonymous.get("/_auth/ca.pem").status_code == 404


def test_setup_json_requires_a_session(app_ctx: AppContext) -> None:
    publish_ca(app_ctx)
    with client(app_ctx, INTERNAL) as browser:
        assert browser.get("/_auth/client-setup.json").status_code in (302, 303, 401)
        login(browser)
        response = browser.get("/_auth/client-setup.json")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["ca"]["sha256"] == FP
