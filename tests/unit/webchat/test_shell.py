"""Web-OS shell of the web chat: status bar, notification shade, least privilege."""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("argon2")

from fastapi.testclient import TestClient

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.webadmin import shell
from local_ai_infra.webchat.app import ChatState
from tests.unit.webchat.chatkit import (
    NAVIGATE,
    FakeApiFront,
    add_user,
    client_for,
    login,
    make_state,
)

HOST_WORDS = ("CPU", "RAM", "VRAM", "GPU", "/admin", "alert", "security")


@pytest.fixture
def api() -> FakeApiFront:
    return FakeApiFront()


@pytest.fixture
def state(app_ctx: AppContext, api: FakeApiFront) -> ChatState:
    add_user(app_ctx)
    return make_state(app_ctx, api=api)


@pytest.fixture
def signed_in(state: ChatState) -> Iterator[TestClient]:
    with client_for(state) as client:
        login(client)
        yield client


def test_chat_notices() -> None:
    assert shell.chat_notices(mfa_policy="off", mfa_enabled=False) == []
    assert shell.chat_notices(mfa_policy="optional", mfa_enabled=True) == []
    [mfa] = shell.chat_notices(mfa_policy="required", mfa_enabled=False)
    assert mfa.href == "/_auth/account"
    assert mfa.text == shell.MFA_HINT
    notices = shell.chat_notices(mfa_policy="optional", mfa_enabled=False, model_error="down")
    assert [n.level for n in notices] == ["crit", "info"]


def test_shell_needs_a_session(state: ChatState) -> None:
    with client_for(state) as client:
        response = client.get("/_auth/shell")
        assert response.status_code == 401
        assert response.text == ""
        page = client.get("/_auth/notifications", headers=NAVIGATE, follow_redirects=False)
        assert page.status_code in (302, 303, 401)


def test_shell_fragment_shows_the_model_and_nothing_of_the_host(signed_in: TestClient) -> None:
    response = signed_in.get("/_auth/shell")
    assert response.status_code == 200
    text = response.text
    for element in ("lai-live-count", "lai-live-status", "lai-live-notices"):
        assert f'id="{element}"' in text
    assert "llama-3.1-8b" in text  # the first model allowed to the account (sorted)
    assert "sb-dot sb-ok" in text
    # MFA is optional by default and alice has none: an account notice.
    assert "A second factor protects your account" in text
    for word in HOST_WORDS:
        assert word not in text, word


def test_model_errors_become_a_notice(app_ctx: AppContext) -> None:
    add_user(app_ctx)
    state = make_state(app_ctx, api=FakeApiFront(status=503),
                       chat=ChatSettings(enabled=True, mfa="off"))  # fmt: skip
    with client_for(state) as client:
        login(client)
        text = client.get("/_auth/shell").text
    assert "sb-dot sb-crit" in text
    assert 'data-level="crit"' in text
    assert "A second factor" not in text


def test_model_list_is_cached_per_user(signed_in: TestClient, api: FakeApiFront) -> None:
    signed_in.get("/_auth/shell")
    calls = sum(1 for r in api.requests if r.url.path == "/v1/models")
    signed_in.get("/_auth/shell")
    assert sum(1 for r in api.requests if r.url.path == "/v1/models") == calls


def test_pages_have_the_shell(signed_in: TestClient) -> None:
    page = signed_in.get("/", headers=NAVIGATE).text
    assert 'class="lai-shell chat"' in page
    assert 'data-shell-url="/_auth/shell"' in page
    assert 'src="/_auth/static/lai-shell.js"' in page
    assert re.search(r'<a class="lai-iconbtn lai-bell" href="/_auth/notifications" '
                     r'data-shade-toggle aria-controls="lai-shade"', page)  # fmt: skip
    assert 'data-drawer-toggle aria-controls="sidebar"' in page
    assert 'id="sidebar" data-drawer' in page
    assert 'role="status" aria-live="polite"' in page
    assert '<footer class="lai-statusbar"' in page
    assert 'id="lang-select-shade"' in page  # quick settings in the shade
    assert " style=" not in page
    notifications = signed_in.get("/_auth/notifications", headers=NAVIGATE)
    assert notifications.status_code == 200
    assert "lai-notices-page" in notifications.text


def test_login_page_status_bar_shows_only_clock_and_connection(state: ChatState) -> None:
    with client_for(state) as client:
        page = client.get("/_auth/login", headers=NAVIGATE).text
    footer = page[page.index('<footer class="lai-statusbar"') :]
    footer = footer[: footer.index("</footer>")]
    assert "data-clock" in footer
    assert "data-connection" in footer
    assert "lai-live-status" not in footer
    assert "data-shell-url" not in page
    assert "lai-shade" not in page
    assert 'id="lang-select"' in page  # language and theme stay in the top bar
