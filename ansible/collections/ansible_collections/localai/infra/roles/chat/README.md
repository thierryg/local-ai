# Role `localai.infra.chat`

Web chat accounts through local-ai chat users.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `chat`

Create web chat groups and accounts with local-ai chat (idempotent)

The front end is installed by `local-ai install` (role server); this role only creates missing groups and accounts.

Existing groups and accounts are left unchanged (they are managed in the console afterwards); personal API tokens are never created by Ansible.

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_chat_groups` | list[dict] | `[]` | Chat groups to create when absent (created before the users). |
| `localai_chat_groups[].name` | str | **required** | Group name, pattern `^[a-z0-9][a-z0-9_.-]{0,31}$`. |
| `localai_chat_groups[].allowed_models` | list[str] | see defaults/main.yml | Model names or patterns the members may use (absent = no restriction from this group). |
| `localai_chat_groups[].mfa_required` | bool | `false` | Members must enroll a second factor (TOTP). |
| `localai_chat_users` | list[dict] | `[]` | Chat accounts to create when absent. |
| `localai_chat_users[].username` | str | **required** | Login, pattern `^[a-z_][a-z0-9_.-]{0,31}$`. |
| `localai_chat_users[].email` | str | **required** | E-mail address (unique; used for invitations and resets). |
| `localai_chat_users[].first_name` | str | **required** | First name. |
| `localai_chat_users[].last_name` | str | **required** | Last name. |
| `localai_chat_users[].groups` | list[str] | `[]` | Groups of the user (from localai_chat_groups or the console). |
| `localai_chat_users[].allowed_models` | list[str] | see defaults/main.yml | User-level model allow-list (overrides the groups' lists). |
| `localai_chat_users[].mfa_required` | bool | `false` | Force a second factor for this user. |
| `localai_chat_users[].password` | str | see defaults/main.yml | Initial password (Ansible Vault), passed by file; the user changes it at first login. Omitted or empty, an invitation link is e-mailed instead (needs SMTP, see localai_smtp_host). Secret (no_log). |
| `localai_chat_sso_enabled` | bool | `false` | Single sign-on for chat users (local accounts stay available unless allow_local_login is false). |
| `localai_chat_sso_issuer` | str | see defaults/main.yml | OIDC issuer URL (https; Keycloak https://HOST/realms/REALM). Required when enabled. |
| `localai_chat_sso_client_id` | str | see defaults/main.yml | OIDC client id of the chat. Required when enabled. |
| `localai_chat_sso_display_name` | str | see defaults/main.yml | Label of the login button (1-64 characters). |
| `localai_chat_sso_base_url` | str | see defaults/main.yml | Public URL of the chat (origin only), base of the redirect URI. |
| `localai_chat_sso_group_mapping` | dict | see defaults/main.yml | IdP group or role -> list of local chat groups. |
| `localai_chat_sso_default_groups` | list[str] | see defaults/main.yml | Local groups of every SSO user. |
| `localai_chat_sso_allow_local_login` | bool | `true` | Local password logins stay allowed (false needs break_glass_users). |
| `localai_chat_sso_break_glass_users` | list[str] | see defaults/main.yml | Local accounts that can still log in when local login is off (IdP down). |
| `localai_chat_sso_mfa` | str (``, `idp-or-local`, `idp`, `local`) | `''` | Second factor: idp-or-local, idp or local. |
| `localai_chat_sso_required_acr` | list[str] | see defaults/main.yml | acr values the IdP must assert (empty = none). |
| `localai_chat_sso_provisioning` | str (``, `jit`, `jit+pull`) | `''` | jit (account at first login) or jit+pull (also synchronized from the IdP). |
| `localai_chat_sso_sync_adapter` | str (``, `none`, `keycloak`) | `''` | Pull-sync adapter (provisioning jit+pull). |
| `localai_chat_sso_sync_client_id` | str | see defaults/main.yml | Service-account client allowed to read users (pull sync). |
| `localai_chat_sso_sync_admin_url` | str | see defaults/main.yml | Keycloak admin API URL (empty = derived from the issuer). |
| `localai_chat_sso_sync_realm` | str | see defaults/main.yml | Keycloak realm (empty = derived from the issuer). |
| `localai_chat_sso_sync_interval_minutes` | int | see defaults/main.yml | Pull-sync period (5-1440). |
| `localai_chat_sso_sync_max_disable_ratio` | float | see defaults/main.yml | Safety net: a sync disabling more than this share of SSO users changes nothing. |
| `localai_chat_sso_logout_rp_initiated` | bool | see defaults/main.yml | Sign out from the IdP too (RP-Initiated Logout). |
| `localai_chat_sso_logout_backchannel` | bool | see defaults/main.yml | Accept OIDC Back-Channel Logout. |
| `localai_chat_sso_ca_file` | path | see defaults/main.yml | CA bundle of the IdP (absolute host path). |
| `localai_chat_sso_extra` | dict | `{}` | Any other key of `chat.sso` (scopes, claims, client_auth...), merged over the variables above. No secret here. |
| `localai_chat_sso_client_secret` | str | `""` (secret) | OIDC client secret (Ansible Vault), written 0600 to `/etc/local-ai/secrets/chat-sso-client-secret` by the tool. Secret (no_log). |
| `localai_chat_sso_sync_secret` | str | `""` (secret) | Keycloak service-account secret for pull sync (Ansible Vault; sent only with provisioning jit+pull). Secret (no_log). |
| `localai_chat_sso_replace_secrets` | bool | `false` | Send the secrets even when the host already has them (rotation). Otherwise only missing secrets are sent. |
