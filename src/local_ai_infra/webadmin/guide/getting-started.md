# Getting started

The admin console manages one local AI inference server: models, runtimes, API clients,
chat users, credentials and certificates. It is published by Caddy over HTTPS and only
administrators can sign in.

## First steps

1. Sign in with the administrator account created by the installer
   (`sudo local-ai web set-password --user admin` creates or resets it on the server).
2. Enable two-factor authentication for your account on **Settings** (see
   [Two-factor authentication](/admin/guide/two-factor)).
3. Check the **Dashboard**: runtimes up, GPU and memory usage, recent requests.
4. Install or switch a model on **Models** and **Runtimes**.
5. Give access:
   - people who chat in a browser: **Chat users** (see
     [Chat users and groups](/admin/guide/chat-users-and-groups));
   - tools and scripts: an API token on **Clients** or **Credentials**.

## Pages

| Page | Purpose |
|---|---|
| Dashboard | Health, load and live metrics |
| Inventory | Hardware and software inventory of the server |
| Models / Runtimes | Install, switch and control models and inference runtimes |
| Usage | Requests and tokens per client and model |
| Clients | Setup steps for coding agents and API clients, client API tokens |
| Chat users / Chat groups | Accounts of the web chat |
| Credentials | Every credential in one place (tokens, passwords, keys) |
| Security | CVE scans, model checks, SBOM |
| Certificates | TLS certificates of the console, API and chat sites |
| Jobs | Long-running actions and their logs |
| Settings | Your password and second factor, console settings (read-only) |

Every change made in the console asks for confirmation when it is destructive and is
recorded in the audit log (`/var/log/local-ai/web-audit.log`) without secrets.

## Language

The top bar has a **Language** selector (also on the sign-in page). Your choice is saved in
your administrator account and also sets the language of the e-mails sent to you (CVE
alerts). **Settings > Language** offers **Automatic** (the browser's language, then the
server default) and shows the server defaults of the console and of the chat, set by the
installer (or on the server with `local-ai config set web.default_language ...`). Chat
users choose their own language; you can preset it on a user's page, which decides the
language of the invitation e-mail. The CLI, the JSON API and the logs stay in English. See
`docs/administration/i18n.md`.

## Reference

The long-form documentation lives in `docs/administration/` of the project, for example
`docs/administration/web-console.md`.
