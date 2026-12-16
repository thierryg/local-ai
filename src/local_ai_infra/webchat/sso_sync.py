"""Pull synchronization of SSO accounts with the IdP (``chat.sso.provisioning: jit+pull``).

Just-in-time provisioning alone leaves a user removed from the IdP enabled locally until
they try to sign in again (and their personal API tokens keep working). The pull job asks
the IdP's admin API, for every local SSO account of the configured issuer, whether the user
still exists and is enabled, and refreshes the IdP-managed fields (names, e-mail, mapped
groups). A user disabled or deleted in the IdP is disabled locally (``idp_disabled``): the
chat session, the forward-auth answer and the API front (personal tokens, gateway identity)
all refuse it at the next request, because they re-read the store (C-8).

Where it runs: a background task of ``local-ai-chat.service`` (every
``chat.sso.sync.interval_minutes``), plus ``local-ai chat sso sync`` and the console's
"Synchronize now" for an immediate run. No systemd timer: the chat service is already the
component that holds the IdP configuration and secrets, and one more unit would add an
installer/IaC dependency for no gain. A crash or an IdP outage changes nothing (a user is
disabled only on an explicit "not found" or "disabled" answer), and a run that would
disable an implausible share of the accounts is refused (``sync.max_disable_ratio``).

Adapters are pluggable (:data:`ADAPTERS`): ``keycloak`` (Admin REST API, service account with
client credentials) is implemented; ``none`` disables the pull. Another IdP needs a class
with ``fetch(subject) -> RemoteUser | None`` (``None`` = deleted).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import quote

import httpx

from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.webadmin.stores import now_iso
from local_ai_infra.webchat.sso import (
    RelyingParty,
    SsoError,
    managed_groups,
    map_groups,
    normalize_external_group,
)
from local_ai_infra.webchat.sso_config import host_path, read_secret, write_sync_report
from local_ai_infra.webchat.users import ChatUserStore, RemoteState, split_external_id

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.chat import SsoSettings
    from local_ai_infra.webchat.app import ChatState

log = logging.getLogger("local_ai.webchat.sso")

SAFETY_MIN = 5
AuditFn = Callable[[str, str, dict[str, Any]], None]
"""``audit(action, result, details)``."""


@dataclass(frozen=True)
class RemoteUser:
    enabled: bool
    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    groups: tuple[str, ...] | None = None
    """IdP group names / paths (normalized), ``None`` when unknown."""
    roles: tuple[str, ...] | None = None
    """Role names of ``roles_claim``; ``None`` when they cannot be computed."""


class SyncAdapter(Protocol):
    name: str

    def fetch(self, subject: str) -> RemoteUser | None: ...

    def close(self) -> None: ...


def keycloak_admin_base(settings: SsoSettings) -> str:
    """``https://<host>[/<prefix>]/admin/realms/<realm>`` from the issuer
    ``https://<host>[/<prefix>]/realms/<realm>`` (or ``sync.admin_url``)."""
    if settings.sync.admin_url:
        return settings.sync.admin_url.rstrip("/")
    base, sep, realm = settings.issuer.rstrip("/").partition("/realms/")
    if not sep and not settings.sync.realm:
        raise SsoError("sync-admin-url", "set chat.sso.sync.admin_url")
    return f"{base}/admin/realms/{quote(settings.sync.realm or realm, safe='')}"


class KeycloakAdapter:
    """Keycloak Admin REST API. The service-account client needs the ``realm-management``
    roles ``view-users`` (users, groups, role mappings) and, for client roles,
    ``view-clients`` (see ``docs/administration/sso.md``)."""

    name = "keycloak"

    def __init__(self, settings: SsoSettings, rp: RelyingParty, secret: str) -> None:
        self.settings = settings
        self.base = keycloak_admin_base(settings)
        token = rp.client_credentials_token(settings.sync.client_id, secret)
        self.client: httpx.Client = rp._client()  # same TLS, timeout and CA policy
        self.client.headers["Authorization"] = f"Bearer {token}"
        self._client_uuid: dict[str, str | None] = {}

    def close(self) -> None:
        self.client.close()

    def _get(self, path: str, **params: str) -> Any:
        try:
            response = self.client.get(self.base + path, params=params or None)
        except httpx.HTTPError as exc:
            raise SsoError("sync-unreachable") from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise SsoError(f"sync-http-{response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise SsoError("sync-not-json") from exc

    def _client_id(self, client: str) -> str | None:
        if client not in self._client_uuid:
            found = self._get("/clients", clientId=client) or []
            match = [c for c in found if isinstance(c, dict) and c.get("clientId") == client]
            self._client_uuid[client] = str(match[0]["id"]) if match else None
        return self._client_uuid[client]

    def _roles(self, user_path: str) -> tuple[str, ...] | None:
        claim = self.settings.roles_claim
        if not claim:
            return ()
        if claim == "realm_access.roles":
            data = self._get(f"{user_path}/role-mappings/realm/composite")
        elif claim.startswith("resource_access.") and claim.endswith(".roles"):
            uuid = self._client_id(claim[len("resource_access.") : -len(".roles")])
            if uuid is None:
                return ()
            data = self._get(f"{user_path}/role-mappings/clients/{quote(uuid, safe='')}/composite")
        else:
            return None  # a custom claim: the admin API cannot tell
        return tuple(
            sorted(
                {
                    r["name"]
                    for r in data or []
                    if isinstance(r, dict) and isinstance(r.get("name"), str)
                }
            )
        )

    def fetch(self, subject: str) -> RemoteUser | None:
        user_path = f"/users/{quote(subject, safe='')}"
        data = self._get(user_path)
        if data is None:
            return None
        if not isinstance(data, dict):
            raise SsoError("sync-bad-user")
        groups: set[str] = set()
        for group in self._get(f"{user_path}/groups", briefRepresentation="true") or []:
            if isinstance(group, dict):
                for key in ("path", "name"):
                    if isinstance(group.get(key), str):
                        groups.add(normalize_external_group(group[key]))
        return RemoteUser(
            enabled=data.get("enabled") is True,
            email=data.get("email") if isinstance(data.get("email"), str) else None,
            first_name=data.get("firstName") if isinstance(data.get("firstName"), str) else None,
            last_name=data.get("lastName") if isinstance(data.get("lastName"), str) else None,
            groups=tuple(sorted(groups)),
            roles=self._roles(user_path),
        )


ADAPTERS: dict[str, Callable[[SsoSettings, RelyingParty, str], SyncAdapter]] = {
    "keycloak": KeycloakAdapter,
}


def _remote_state(
    settings: SsoSettings, username: str, external_id: str, remote: RemoteUser | None
) -> RemoteState:
    if remote is None:
        return RemoteState(username, external_id, "deleted")
    if not remote.enabled:
        return RemoteState(username, external_id, "disabled")
    groups: tuple[str, ...] | None = None
    if remote.groups is not None and remote.roles is not None:
        names = [*remote.groups, *(f"role:{r}" for r in remote.roles)]
        groups = tuple(sorted(set(map_groups(settings, names)) | set(settings.default_groups)))
    return RemoteState(
        username,
        external_id,
        "active",
        email=remote.email,
        first_name=remote.first_name,
        last_name=remote.last_name,
        groups=groups,
        managed=tuple(managed_groups(settings)),
    )


def run_sync(  # noqa: PLR0915 - one linear procedure
    ctx: AppContext,
    settings: SsoSettings,
    *,
    transport: httpx.BaseTransport | None = None,
    audit: AuditFn | None = None,
    trigger: str = "schedule",
) -> dict[str, Any]:
    """One synchronization run; returns (and writes) the report. Never raises for IdP or
    network problems: they are in ``report["error"]`` / ``report["errors"]``."""
    started = time.monotonic()
    report: dict[str, Any] = {
        "started": now_iso(),
        "finished": None,
        "trigger": trigger,
        "ok": False,
        "adapter": settings.sync.adapter,
        "issuer": settings.issuer,
        "checked": 0,
        "changes": [],
        "errors": [],
        "error": None,
    }

    def finish(error: str | None = None) -> dict[str, Any]:
        report["error"] = error
        report["ok"] = error is None
        report["finished"] = now_iso()
        report["duration_seconds"] = round(time.monotonic() - started, 3)
        try:
            write_sync_report(ctx.paths, report)
        except OSError as exc:
            log.warning("SSO sync report not written: %s", exc)
        if audit is not None:
            audit(
                "chat.sso.sync",
                "ok" if error is None else "failed",
                {
                    "trigger": trigger,
                    "checked": report["checked"],
                    "changes": len(report["changes"]),
                    "errors": len(report["errors"]),
                    "error": error,
                },
            )
        return report

    if not settings.enabled or settings.provisioning != "jit+pull":
        return finish("pull synchronization is not enabled (chat.sso.provisioning: jit+pull)")
    factory = ADAPTERS.get(settings.sync.adapter)
    if factory is None:
        return finish(f"no synchronization adapter {settings.sync.adapter!r}")
    store = ChatUserStore(ctx.paths)
    try:
        users = [
            u
            for u in store.all()
            if u.is_sso and u.external_id and split_external_id(u.external_id)[0] == settings.issuer
        ]
    except LocalAIError as exc:
        return finish(exc.message)
    secret = read_secret(host_path(ctx.paths, settings.sync.client_secret_file))
    if not secret:
        return finish(f"sync client secret missing ({settings.sync.client_secret_file})")
    rp = RelyingParty(settings, ctx.paths, transport=transport)
    try:
        adapter = factory(settings, rp, secret)
    except SsoError as exc:
        return finish(f"cannot reach the IdP admin API: {exc.reason}")
    items: list[RemoteState] = []
    try:
        for user in users:
            external = str(user.external_id)
            try:
                remote = adapter.fetch(split_external_id(external)[1])
            except SsoError as exc:
                report["errors"].append({"user": user.username, "reason": exc.reason})
                items.append(RemoteState(user.username, external, "unknown"))
                continue
            items.append(_remote_state(settings, user.username, external, remote))
    finally:
        adapter.close()
    report["checked"] = len(users)
    current = {u.username: u for u in users}
    to_disable = [
        i for i in items if i.status in ("disabled", "deleted") and not current[i.username].disabled
    ]
    if len(to_disable) > SAFETY_MIN and len(to_disable) > settings.sync.max_disable_ratio * len(
        users
    ):
        return finish(
            f"safety stop: {len(to_disable)} of {len(users)} SSO accounts would be disabled; "
            "nothing was changed (check the realm and the service account, or raise "
            "chat.sso.sync.max_disable_ratio)"
        )
    try:
        with ctx.transaction("chat-sso-sync") as tx:
            changes = store.sso_apply_remote(tx, items)
    except (LocalAIError, OSError) as exc:
        return finish(f"the account store could not be updated: {exc}")
    report["changes"] = changes
    if audit is not None:
        for change in changes:
            details = {k: v for k, v in change.items() if k not in ("user", "change")}
            audit(f"chat.sso.sync.{change['change']}", "ok", {"target": change["user"], **details})
    if report["errors"] and len(report["errors"]) == len(users):
        return finish("the IdP admin API answered with errors for every account")
    return finish(None)


def sync_due(state: ChatState) -> bool:
    settings = state.sso_settings()
    if settings is None or settings.provisioning != "jit+pull":
        return False
    return bool(time.monotonic() - state.sso.last_sync >= settings.sync.interval_minutes * 60)


def sync_in_service(state: ChatState) -> dict[str, Any]:
    """Scheduled run inside ``local-ai-chat.service`` (audited as ``sso-sync``)."""
    state.sso.last_sync = time.monotonic()
    settings = state.sso.settings()

    def audit(action: str, result: str, details: dict[str, Any]) -> None:
        try:
            state.audit.record(actor="sso-sync", action=action, result=result, ip=None, **details)
        except OSError as exc:
            log.warning("chat audit log not writable: %s", exc)

    report = run_sync(state.ctx, settings, transport=state.sso.transport, audit=audit)
    state.directory.invalidate()
    return report
