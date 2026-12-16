"""A user disabled in the IdP and synchronized is refused by the API front (personal token)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

pytest.importorskip("argon2")
pytest.importorskip("cryptography")

from local_ai_infra.core.context import AppContext
from local_ai_infra.settings.chat import SsoSettings
from local_ai_infra.webchat.sso_sync import run_sync
from local_ai_infra.webchat.users import ChatUserStore, ExternalProfile
from tests.unit.apifront.conftest import Harness, run, token_record, write_tokens
from tests.unit.webchat.fake_idp import (
    ISSUER,
    SYNC_ID,
    SYNC_SECRET,
    FakeIdp,
    sso_config,
    write_client_secret,
)

PERSONAL = "lai_personal-ada-0123456789abcdefghijklmnopq"


def test_pull_sync_revokes_personal_token(
    make_front: Callable[..., Harness], app_ctx: AppContext
) -> None:
    idp = FakeIdp()
    user = idp.add_user("ada")
    store = ChatUserStore(app_ctx.paths)
    with app_ctx.transaction("t") as tx:
        store.sso_upsert(
            tx, ExternalProfile(ISSUER, user.sub, "ada", user.email, "Ada", "L", (), ())
        )
    front = make_front()
    write_tokens(
        app_ctx.paths.etc,
        [
            token_record(
                "tok_pa",
                "user:ada/laptop",
                PERSONAL,
                owner="ada",
                label="laptop",
                kind="personal",
                expires="2099-01-01T00:00:00Z",
            )
        ],
    )

    async def models() -> int:
        async with front.client() as client:
            response = await client.get(
                "/v1/models", headers={"Authorization": f"Bearer {PERSONAL}"}
            )
            return response.status_code

    assert run(models()) == 200
    idp.users[user.sub].enabled = False
    write_client_secret(app_ctx.paths.root, SYNC_SECRET, "chat-sso-sync-secret")
    settings = SsoSettings.model_validate(
        sso_config(
            provisioning="jit+pull",
            allow_unmapped=True,
            sync={"adapter": "keycloak", "client_id": SYNC_ID},
        )
    )
    report = run_sync(app_ctx, settings, transport=idp.transport())
    assert report["ok"]
    assert report["changes"][0]["change"] == "disabled"
    assert run(models()) == 403
