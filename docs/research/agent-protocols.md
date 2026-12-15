# Agentic Interoperability Protocols: Research and Audit

**Project:** local-ai-infra (local AI inference server on GNU/Linux with agent interoperability)
**Phase:** 1 (research and audit)
**Status as of:** 2026-12-15
**Audience:** senior engineers (protocol, platform, security)

> **Method.** Every evolving fact (version, date, governance, field name, state enum) was checked against a
> primary source (specification site, GitHub repository or release page, arXiv abstract, foundation press
> release, standards-body page) on **2026-12-15**. Each claim is tagged with a confidence level:
> **[H]** high (read directly in the normative primary source), **[M]** medium (primary source read
> indirectly or only partially, or inferred from release notes), **[L]** low (secondary source only, or
> partially contradictory sources). Anything that could not be checked is marked **unverified**.
> Numbered references `[n]` point to the "Sources" section at the end.

---

## Table of contents

1. [Executive summary](#1-executive-summary)
2. [Taxonomy: which layer each protocol covers](#2-taxonomy)
3. [MCP: Model Context Protocol](#3-mcp-model-context-protocol)
4. [A2A: Agent2Agent Protocol](#4-a2a-agent2agent-protocol)
5. [ACP (IBM/BeeAI), and two other protocols named "ACP"](#5-acp-ibmbeeai-agent-communication-protocol)
6. [AG-UI: Agent-User Interaction Protocol](#6-ag-ui-agent-user-interaction-protocol)
7. [Agent Client Protocol (Zed)](#7-agent-client-protocol-zed)
8. [NLWeb (Microsoft)](#8-nlweb-microsoft)
9. [AGNTCY (Linux Foundation)](#9-agntcy-linux-foundation)
10. [LangChain Agent Protocol](#10-langchain-agent-protocol)
11. [ANP: Agent Network Protocol](#11-anp-agent-network-protocol)
12. [Agora](#12-agora)
13. [Eclipse LMOS](#13-eclipse-lmos)
14. [Coral Protocol](#14-coral-protocol)
15. [LOKA and ACNBP (research protocols)](#15-loka-and-acnbp)
16. [Pilot Protocol](#16-pilot-protocol)
17. [Legacy foundations: FIPA-ACL and KQML](#17-legacy-foundations-fipa-acl-and-kqml)
18. [Agentic commerce protocols](#18-agentic-commerce-protocols)
19. [Comparison matrix](#19-comparison-matrix)
20. [Proposed interoperability architecture for local-ai-infra](#20-proposed-interoperability-architecture-for-local-ai-infra)
21. [Open questions and risks](#21-open-questions-and-risks)
22. [Sources](#sources)

---

## 1. Executive summary

- **MCP is the de facto agent-to-tool standard. Its current revision is `2026-07-28`** [H][1][2]. The
  revision is a breaking redesign: MCP is now **stateless**. The `initialize` / `notifications/initialized`
  handshake and the `Mcp-Session-Id` header are gone. Every request carries its protocol version and client
  capabilities in `_meta`, and a mandatory `server/discover` RPC was added. Server-to-client requests
  (sampling, elicitation, roots) are replaced by **Multi Round-Trip Requests (MRTR)**. Tasks moved into an
  official extension (`io.modelcontextprotocol/tasks`). **Roots, Sampling and Logging are deprecated** [H][2].
  `2025-11-25` is now a Final revision, and interoperating with it requires the legacy handshake [H][1].
- **MCP governance:** Anthropic donated MCP to the **Agentic AI Foundation (AAIF)**, a directed fund of the
  Linux Foundation announced **2025-12-09**. The founding projects were MCP (Anthropic), goose (Block) and
  AGENTS.md (OpenAI) [H][10].
- **A2A is the de facto agent-to-agent standard.** The current specification is **v1.0.x**: v1.0.0 was
  tagged 2026-03-12 and v1.0.1 on 2026-05-28 [H][20]. v1.0 introduces a protobuf-canonical data model, three
  bindings (JSON-RPC, gRPC, HTTP+JSON), the `A2A-Version` header, multi-tenancy and signed Agent Cards
  [H][18][21]. A2A moved from the Linux Foundation to **AAIF as a hosted project on 2026-08-17** [H][22].
- **IBM's ACP merged into A2A in August 2025** and is archived. "ACP" is ambiguous: also check for the Agent
  Client Protocol (Zed, editor-to-agent) and the Agentic Commerce Protocol (OpenAI/Stripe).
- **AG-UI** (CopilotKit) is the leading agent-to-frontend event protocol.
- **AAIF in late 2026:**
  - 305 members, per the LF release of 2026-10-22 [17] [H].
  - Executive Director: Mazin Gilbert [17] [H].
  - Trade press reports ten hosted projects after four were added on 2026-10-22: Agent Skills (Anthropic), Open Responses (OpenAI), OpenEnv (Hugging Face) and OpenSandbox (Alibaba). These joined MCP, goose, AGENTS.md, A2A, agentgateway and Agent Router. This list is **[L]**: the LF release we read does not enumerate projects, so it was not confirmed on aaif.io.
- **Recommendation for local-ai-infra:** implement **MCP `2026-07-28` (plus a `2025-11-25` compatibility
  path) as host/client and gateway**, **A2A v1.0 (JSON-RPC + HTTP+JSON bindings, 0.3 compatibility
  optional)** for agent-to-agent, and **AG-UI over SSE** for the UI. Keep everything bound to loopback or
  Unix sockets by default, with an explicit policy engine at each trust boundary (see section 20). Commerce
  protocols are out of scope for the base server.

---

## 2. Taxonomy

| Layer / relation | Primary protocol(s) | Alternatives / adjacent |
|---|---|---|
| Agent / LLM app → tools, data, prompts | **MCP** | NLWeb (exposes MCP), OpenAPI-based tool calling |
| Agent ↔ agent (opaque peers, tasks) | **A2A** | ACP (IBM, merged), AGNTCY ACP/SLIM, ANP, Agora, LMOS, Coral, LangChain Agent Protocol |
| Agent → end-user UI (streaming events, HITL) | **AG-UI** | A2UI / MCP Apps (UI payloads), Agent Client Protocol (IDE) |
| Editor / IDE ↔ coding agent | **Agent Client Protocol** | — |
| Discovery / directory / identity | A2A Agent Card, MCP Registry, AGNTCY OASF + Directory, ANP did:wba, ERC-8004 | — |
| Payments / commerce | AP2, ACP (OpenAI/Stripe), x402, UCP, Visa TAP, Mastercard Agent Pay | — |
| Historical foundations | FIPA-ACL, KQML | — |

---

## 3. MCP: Model Context Protocol

### 3.1 Identity card

| Item | Value | Source / confidence |
|---|---|---|
| Creator | Anthropic. Open-sourced 2024-11-25 | [3] [M] (announcement not re-fetched) |
| Governance | Project of the **Agentic AI Foundation (AAIF)**, a Linux Foundation directed fund announced 2025-12-09. The site footer reads "a Series of LF Projects, LLC". Specification Enhancement Proposals (SEPs) follow a PR-based workflow (SEP-1850) | [10][2] [H] |
| Current revision | **`2026-07-28`** ("Current"). Released 2026-07-28 after a `2026-07-28-RC` pre-release on 2026-05-29 | [1][4][5] [H] |
| Previous revisions (Final) | `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05` | [5] [H] |
| Newer draft as of 2026-12-15 | None published as a release. GitHub lists `2026-07-28` as "Latest" | [5] [M] |
| Wire format | JSON-RPC 2.0 (UTF-8). TypeScript schema is normative; JSON Schema is generated from it | [6] [H] |
| Transports | stdio; Streamable HTTP. HTTP+SSE (2024-11-05) is formally **Deprecated** (SEP-2596) | [2][7] [H] |
| Maturity | **Standardized** (de facto industry standard under a neutral foundation, dated revisions, formal deprecation policy). It is not an IETF/ISO standard | — |

### 3.2 History and goals

MCP standardizes how an LLM application (the *host*) connects to external context providers (the *servers*)
through per-server *clients*. The design borrows the Language Server Protocol's idea that M hosts times N
integrations becomes M + N [3]. Major milestones, all [H] from the release pages [5] and changelogs:

- **2024-11-05**: first public revision. HTTP+SSE transport, stateful `initialize` handshake, tools/resources/prompts, sampling, roots.
- **2025-03-26**: Streamable HTTP replaces HTTP+SSE; first OAuth 2.1 authorization framework; tool annotations.
- **2025-06-18**: authorization rewritten around RFC 9728 (MCP server as OAuth resource server); RFC 8707 resource indicators made mandatory; elicitation; structured tool output; `MCP-Protocol-Version` header; JSON-RPC batching removed.
- **2025-11-25**: Client ID Metadata Documents (CIMD); URL-mode elicitation; experimental Tasks; icons; JSON Schema 2020-12 as default dialect.
- **2026-07-28**: stateless core, `server/discover`, MRTR, `subscriptions/listen`, Tasks as an extension, header-based routing, cacheable lists, deprecation of Roots/Sampling/Logging, DCR deprecated in favor of CIMD [2].

> Confidence on the per-revision feature attribution for 2025-03-26 through 2025-11-25: **[M]**. It comes
> from the respective changelogs, which were not all re-read for this document. The `2026-07-28` list is
> **[H]**, read from the normative changelog [2].

### 3.3 Architecture: hosts, clients, servers

```mermaid
flowchart LR
  subgraph Host["Host (LLM application, e.g. local-ai-infra agent runtime)"]
    LLM[LLM / orchestrator]
    C1[MCP client #1]
    C2[MCP client #2]
    C3[MCP client #3]
  end
  C1 -- stdio --> S1[Local MCP server<br/>filesystem]
  C2 -- Streamable HTTP --> S2[Remote MCP server<br/>SaaS API]
  C3 -- Streamable HTTP + OAuth 2.1 --> S3[Remote MCP server<br/>protected resource]
  LLM --- C1 & C2 & C3
```

- **Host**: the user-facing application. It owns the LLM, user consent, and the security policy.
- **Client**: a protocol endpoint inside the host. Before `2026-07-28` each client held a 1:1 stateful
  connection to one server. In `2026-07-28` a connection is no longer a session: "an open connection, such
  as a STDIO process, is not a conversation or session" [6] [H].
- **Server**: exposes primitives.

**Server primitives** (`2026-07-28`) [6] [H]:

| Primitive | Control model | Key methods |
|---|---|---|
| Tools | Model-controlled (LLM decides to call) | `tools/list`, `tools/call` |
| Resources | Application-controlled (host decides what to attach) | `resources/list`, `resources/read`, `resources/templates/list`, subscriptions via `subscriptions/listen` |
| Prompts | User-controlled (templates, slash commands) | `prompts/list`, `prompts/get` |
| Utilities | — | `completion/complete` (argument completion), pagination, progress, cancellation |

**Client features** (`2026-07-28`) [6][2] [H]:

| Feature | Status in 2026-07-28 | Delivered via |
|---|---|---|
| Elicitation (form mode, URL mode) | Active | `inputRequests` in an MRTR `InputRequiredResult` |
| Sampling (`sampling/createMessage`) | **Deprecated** (SEP-2577). Migration: call LLM provider APIs directly | MRTR |
| Roots (`roots/list`) | **Deprecated**. Migration: pass paths as tool params, resource URIs, or config | MRTR |
| Logging (`notifications/message`) | **Deprecated**. Migration: stderr (stdio) or OpenTelemetry | per-request `io.modelcontextprotocol/logLevel` |

**Extensions** [2][4] [H]: `ClientCapabilities`/`ServerCapabilities` gained an `extensions` field. Official
extensions include **Tasks** (`io.modelcontextprotocol/tasks`, contributed by AWS per the release blog),
**MCP Apps** (interactive UI), and **Enterprise Managed Authorization (EMA)**. Authorization extensions are
maintained in `modelcontextprotocol/ext-auth` [8].

### 3.4 Base protocol internals (JSON-RPC 2.0 profile)

Normative rules from `basic/index` of `2026-07-28` [6] [H]:

- Request `id` MUST be a string or integer, MUST NOT be `null`, and MUST be unique among the sender's in-flight requests.
- Every result MUST carry `resultType`: `"complete"` or `"input_required"`. Extensions may add values. Clients MUST treat an absent `resultType` from older servers as `"complete"`.
- Notifications carry no `id` and get no response.
- JSON-RPC **batching** is not part of MCP (removed in 2025-06-18) [M].
- Every request carries reserved `_meta` keys:
  - `io.modelcontextprotocol/protocolVersion` (required)
  - `io.modelcontextprotocol/clientCapabilities` (required)
  - `io.modelcontextprotocol/clientInfo` (SHOULD)
  - optional `io.modelcontextprotocol/logLevel`
  - W3C trace context: `traceparent`, `tracestate`, `baggage` (SEP-414)
- Results SHOULD carry `io.modelcontextprotocol/serverInfo` in `_meta`.
- `clientInfo` and `serverInfo` are self-reported. The spec says implementations "SHOULD NOT rely on them for security decisions."
- Any `_meta` prefix whose second label is `modelcontextprotocol` or `mcp` is reserved (for example `io.modelcontextprotocol/`, `dev.mcp/`).

**Error codes** (`2026-07-28`) [6] [H]:

| Code | Name / meaning |
|---|---|
| -32700, -32600..-32603 | Standard JSON-RPC (parse error, invalid request, method not found, invalid params, internal error) |
| -32602 | Also used for **resource not found** (changed from -32002 by SEP-2164) and for missing required `_meta` fields |
| -32000..-32019 | Legacy, implementation-defined. New codes MUST NOT be allocated here |
| **-32020** | `HeaderMismatch` (HTTP header vs. body mismatch, or missing required header) |
| **-32021** | `MissingRequiredClientCapability` (`data.requiredCapabilities`) |
| **-32022** | `UnsupportedProtocolVersion` (lists supported versions) |
| -32002, -32042 | Retired (resource not found ≤2025-11-25; URL elicitation required in 2025-11-25). MUST NOT be emitted; clients SHOULD still accept -32002 from old servers |

Tool *execution* failures are reported in-band as a `CallToolResult` with `isError: true`, not as JSON-RPC
errors, so that the LLM can see and recover from them. This is long-standing MCP behavior [M].

### 3.5 Lifecycle, version negotiation and "sessions"

#### 3.5.1 `2026-07-28` (stateless)

There is no handshake. Version negotiation is per request [1] [H]:

1. The client sends any request with `io.modelcontextprotocol/protocolVersion`. On HTTP it also sends the
   matching `MCP-Protocol-Version` header.
2. If the server does not support that version, it returns `UnsupportedProtocolVersionError` (`-32022`, HTTP
   400) listing the supported versions, and the client retries with a common version.
3. Optionally, the client calls **`server/discover`** first. Servers MUST implement it, and the response is
   cacheable.

```json
// server/discover request (verbatim from spec [9])
{
  "jsonrpc": "2.0",
  "id": "discover-1",
  "method": "server/discover",
  "params": {
    "_meta": {
      "io.modelcontextprotocol/protocolVersion": "2026-07-28",
      "io.modelcontextprotocol/clientInfo": { "name": "ExampleClient", "version": "1.0.0" },
      "io.modelcontextprotocol/clientCapabilities": {}
    }
  }
}
// response
{
  "jsonrpc": "2.0",
  "id": "discover-1",
  "result": {
    "resultType": "complete",
    "supportedVersions": ["2026-07-28"],
    "capabilities": { "tools": {}, "resources": {} },
    "_meta": { "io.modelcontextprotocol/serverInfo": { "name": "ExampleServer", "version": "1.0.0" } },
    "instructions": "This server provides weather and resource utilities.",
    "ttlMs": 3600000,
    "cacheScope": "public"
  }
}
```

**State across calls**: protocol sessions are gone. "State that needs to span multiple requests ... MUST be
referenced by an explicit identifier the client passes on each request" [6] [H], for example a
server-minted cart or workflow handle passed as a normal tool argument. The security best practices
require binding such handles to the authenticated principal ("State Handle Hijacking") [11] [H].

**Backward compatibility** [7][9] [H]:

- **HTTP**: a dual-era client tries a modern request first. On `400`, it inspects the body. A recognized
  modern JSON-RPC error means a modern server; otherwise it falls back to `initialize`.
- **stdio**: the client SHOULD send `server/discover` first as a probe.
- A modern-only server SHOULD answer `GET`/`DELETE` with `405`, ignore `Mcp-Session-Id`, and ignore
  `Last-Event-ID`.

#### 3.5.2 `2025-11-25` and earlier (stateful handshake): still required for interop

Most of the deployed ecosystem in late 2026 still speaks the handshake revisions, so local-ai-infra must
implement them too. The flow is:

1. The client sends `initialize`.
2. The server replies with the chosen `protocolVersion`, `capabilities`, and `serverInfo`.
3. The client sends `notifications/initialized`.
4. Over HTTP, the server MAY assign `Mcp-Session-Id`. The client echoes it on every request and terminates
   it with HTTP `DELETE`. Subsequent HTTP requests carry `MCP-Protocol-Version` (introduced 2025-06-18).

The illustrative messages below follow the `2025-11-25` schema [M]:

```json
// -> client
{ "jsonrpc": "2.0", "id": 1, "method": "initialize",
  "params": {
    "protocolVersion": "2025-11-25",
    "capabilities": { "roots": { "listChanged": true }, "sampling": {}, "elicitation": {} },
    "clientInfo": { "name": "local-ai-infra", "version": "0.1.0" } } }
// <- server
{ "jsonrpc": "2.0", "id": 1, "result": {
    "protocolVersion": "2025-11-25",
    "capabilities": { "tools": { "listChanged": true }, "resources": { "subscribe": true }, "prompts": {} },
    "serverInfo": { "name": "fs-server", "version": "1.2.0" },
    "instructions": "Read-only access to ~/projects" } }
// -> client (notification, no id)
{ "jsonrpc": "2.0", "method": "notifications/initialized" }
```

If the server does not support the requested version, it answers with another version it supports. If the
client cannot use that version, it disconnects [M].

### 3.6 Tools: `tools/list` and `tools/call`

```json
// tools/list request (2026-07-28)
{ "jsonrpc": "2.0", "id": 2, "method": "tools/list",
  "params": { "_meta": {
    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
    "io.modelcontextprotocol/clientCapabilities": {} } } }

// tools/list result (illustrative; ttlMs/cacheScope REQUIRED via CacheableResult, SEP-2549)
{ "jsonrpc": "2.0", "id": 2, "result": {
    "resultType": "complete",
    "tools": [{
      "name": "get_weather",
      "title": "Weather lookup",
      "description": "Current weather for a location",
      "inputSchema": { "type": "object",
        "properties": { "location": { "type": "string" } }, "required": ["location"] },
      "annotations": { "readOnlyHint": true, "openWorldHint": true }
    }],
    "ttlMs": 300000, "cacheScope": "private" } }
```

```http
POST /mcp HTTP/1.1
Host: example.com
Content-Type: application/json
Accept: application/json, text/event-stream
MCP-Protocol-Version: 2026-07-28
Mcp-Method: tools/call
Mcp-Name: get_weather

{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_weather",
 "arguments":{"location":"Seattle, WA"},
 "_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28",
          "io.modelcontextprotocol/clientInfo":{"name":"ExampleClient","version":"1.0.0"},
          "io.modelcontextprotocol/clientCapabilities":{}}}}
```

The HTTP request above is verbatim from the transport spec [7] [H].

A successful `CallToolResult` contains:
- `content[]`: text, image, audio, `resource_link`, or embedded resource blocks;
- optional `structuredContent`, validated against `outputSchema`, which since SEP-2106 may be any JSON Schema 2020-12 and any JSON value [2] [H];
- `isError` (boolean).

Servers SHOULD return tools in deterministic order to help client caches and LLM prompt caches [2] [H].
Tool `annotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`) are *hints from an
untrusted server* and MUST NOT be used as a security control [M].

### 3.7 Multi Round-Trip Requests (MRTR): elicitation and sampling in a stateless world

When the server needs input (elicitation, sampling, roots), it returns an `InputRequiredResult` on
`tools/call`, `resources/read` or `prompts/get`. Those are the only methods allowed to return it. The client
then retries the original request **with a new JSON-RPC id**, `inputResponses`, and the echoed
`requestState` [12] [H].

```json
{ "jsonrpc": "2.0", "id": 1, "result": {
    "resultType": "input_required",
    "inputRequests": {
      "github_login": { "method": "elicitation/create", "params": {
          "mode": "form", "message": "Please provide your GitHub username",
          "requestedSchema": { "type": "object",
            "properties": { "name": { "type": "string" } }, "required": ["name"] } } } },
    "requestState": "AEAD-protected blob" } }
```

The spec's security rules for `requestState` [12] [H]:
- `requestState` is **attacker-controlled input**. If it influences authorization or business logic, the
  server MUST integrity-protect it (HMAC or AEAD) and MUST reject state that fails verification.
- Servers SHOULD bind it to the authenticated principal, a short TTL, and the originating method plus a
  parameter digest.
- Single-use semantics must be enforced server-side.
- Servers MUST NOT send `inputRequests` for capabilities the client did not declare.

### 3.8 Notifications and subscriptions

- **Request-scoped** notifications (`notifications/progress`, `notifications/message`) flow on the SSE
  response stream of the request they relate to [7] [H].
- **Change notifications** (`notifications/tools/list_changed`, `.../prompts/list_changed`,
  `.../resources/list_changed`, `notifications/resources/updated`) require the client to open a
  **`subscriptions/listen`** request.
  - Its SSE response stays open.
  - The server acknowledges with `notifications/subscriptions/acknowledged` and tags each notification with
    `io.modelcontextprotocol/subscriptionId`.
  - This replaces the HTTP GET stream and `resources/subscribe`/`unsubscribe` [2] [H].
- **Removed** in `2026-07-28`: `ping`, `logging/setLevel`, `notifications/roots/list_changed`, and
  `notifications/elicitation/complete` [2] [H].
- **Cancellation**:
  - Over Streamable HTTP, closing the SSE response stream *is* the cancellation. The server MUST treat it
    as such and MUST NOT send further messages for that request.
  - `notifications/cancelled` is used only on stdio [7] [H].

### 3.9 Transports

**stdio**: the host launches the server as a subprocess, and newline-delimited JSON-RPC flows over
stdin/stdout. stderr is reserved for logs, which is also the migration target for the deprecated Logging
feature [2]. Authorization: stdio implementations "SHOULD NOT" use the OAuth flow; they retrieve
credentials from the environment [13] [H].

**Streamable HTTP (`2026-07-28`)** [7] [H]:
- **Endpoint and messages**
  - A single MCP endpoint (e.g., `/mcp`) that accepts **POST only**.
  - Each JSON-RPC message is one POST. Notifications return `202 Accepted`.
  - Requests get either `application/json` or `text/event-stream` back, scoped to that request.
  - Clients MUST send `Accept: application/json, text/event-stream`.
- **Required headers**
  - `MCP-Protocol-Version`: MUST match `_meta`.
  - `Mcp-Method`: all requests.
  - `Mcp-Name`: required for `tools/call`, `resources/read` and `prompts/get`. Non-ASCII values use the
    sentinel `=?base64?…?=`.
  - Tool parameters annotated with `x-mcp-header` are mirrored as `Mcp-Param-{Name}`.
  - Servers MUST validate that headers match the body and reject mismatches with `400` and `-32020`.
    This prevents routing-versus-execution confusion behind gateways.
- **Errors and streaming behavior**
  - An unknown method gets `404` with JSON-RPC `-32601`.
  - **No resumability**: `Last-Event-ID` and SSE event IDs were removed. A broken stream loses the request,
    which MUST be reissued with a new id.
  - Servers SHOULD send `X-Accel-Buffering: no` on SSE responses and are encouraged to send `:` comment
    keep-alives.
- **Security**
  - Servers **MUST validate `Origin`** to prevent DNS rebinding. An invalid `Origin` gets **403**.
  - Locally, servers SHOULD bind to **127.0.0.1**, not 0.0.0.0.
  - Servers SHOULD authenticate all connections.

**HTTP+SSE (2024-11-05)**: Deprecated. It may be removed after the 12-month deprecation window defined by
the feature lifecycle policy [2] [H].

### 3.10 Authorization (HTTP transports)

The authorization model is normative for `2026-07-28` [13] [H]. It is **optional** overall, but when used
over HTTP it SHOULD conform to the following.

- **Roles**
  - The MCP server is an **OAuth 2.1 resource server** (draft-ietf-oauth-v2-1-13).
  - The MCP client is an OAuth 2.1 client.
  - The authorization server (AS) may be co-hosted or separate.
- **Discovery**
  - Servers MUST implement **RFC 9728 Protected Resource Metadata**.
  - A `401` carries `WWW-Authenticate: Bearer resource_metadata="https://…/.well-known/oauth-protected-resource", scope="…"`.
  - Clients MUST support both **RFC 8414** and **OpenID Connect Discovery** to find AS metadata.
- **Client registration** (priority order defined in the client-registration page)
  1. **Client ID Metadata Documents** (draft-ietf-oauth-client-id-metadata-document-00). The client_id is an
     HTTPS URL to a JSON metadata document; this is a SHOULD.
  2. Pre-registration.
  3. **Dynamic Client Registration (RFC 7591)**, which is **Deprecated** in `2026-07-28`.
  - Credentials MUST be keyed by issuer and never reused across authorization servers (SEP-2352).
  - DCR clients must set `application_type` (SEP-837).
- **Token requests**
  - PKCE is required (S256, per OAuth 2.1).
  - **RFC 8707 `resource` parameter** is MUST, in both the authorization and token requests, set to the
    canonical server URI (e.g., `https://mcp.example.com/mcp`). It is sent even if the AS ignores it.
  - **RFC 9207 `iss`**: the AS SHOULD return it. The client MUST record the expected issuer and validate a
    present `iss` before redeeming the code. This is the mix-up attack defense.
- **Token usage**
  - The token goes in the `Authorization: Bearer` header on every request, never in the query string.
  - Servers MUST validate the **audience** (RFC 8707). Invalid or expired tokens get `401`.
  - **"MCP servers MUST NOT accept or transit any other tokens."** This bans token passthrough.
- **Scopes**
  - Least privilege: the client uses the `scope` from the `WWW-Authenticate` challenge, else `scopes_supported`.
  - Runtime step-up: the server answers `403` with `error="insufficient_scope"`. The client re-authorizes with
    the union of old and new scopes.

```http
HTTP/1.1 403 Forbidden
WWW-Authenticate: Bearer error="insufficient_scope",
                         scope="files:write",
                         resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource",
                         error_description="File write permission required for this operation"
```

### 3.11 Security best practices (normative highlights)

From "Security Best Practices", `2026-07-28` [11] [H]:

| Threat | Mitigation |
|---|---|
| **Confused deputy** (MCP proxy with static third-party client_id + consent cookie) | Per-client consent stored server-side *before* forwarding to the third-party AS; consent UI shows client name, scopes and redirect URI; CSRF protection and `frame-ancestors`; `__Host-` cookies; exact redirect-URI match; single-use `state` set only after consent |
| **Token passthrough** | MUST NOT accept tokens not issued for this server. Validate `aud`. Mint downstream tokens separately |
| **SSRF** during OAuth discovery (malicious `resource_metadata`, AS URLs, CIMD fetch) | HTTPS only (loopback excepted in dev); block RFC 1918, loopback, link-local (169.254.0.0/16) and fc00::/7; validate every redirect hop; egress proxy (e.g., Smokescreen); DNS pinning against TOCTOU |
| **State handle hijacking** (replaces session hijacking) | Never treat handle possession as authentication; random handles; bind to the user ID derived from the verified token |
| **Local MCP server compromise** (malicious one-click config, DNS rebinding) | Show the full command before execution; sandbox (containers, etc.); prefer stdio; for HTTP require a token or use Unix domain sockets |
| **OAuth authorization URL injection** (`javascript:` URLs, shell injection) | Allow only http(s) (http only on loopback); never open URLs via a shell; CSP |
| **Mix-up attacks** | RFC 9207 `iss` validation |
| **Localhost redirect impersonation** under CIMD | AS shows warnings and the redirect host |
| **Scope inflation** | Minimal baseline scopes plus incremental step-up |

Additional protocol-level hardening in `2026-07-28` [6] [H]:
- Implementations MUST NOT auto-dereference network `$ref` in JSON Schemas.
- They SHOULD bound composition-keyword complexity (validator denial of service).
- Icons MUST be `https:` or `data:`, fetched without credentials, and treated as untrusted (SVG may contain script).

### 3.12 SDKs (official)

Tiering is from the SDK page [14] [H]. Versions come from GitHub release pages [15] [M]: the release pages
show day and month, and the year is inferred from adjacent releases and notes.

| SDK | Tier | Latest observed release | 2026-07-28 support |
|---|---|---|---|
| TypeScript (`@modelcontextprotocol/sdk`; v2 split into `@modelcontextprotocol/{core,server,client,server-legacy,codemod}`) | 1 | v2.5.0 (08 Dec 2026). npm `@modelcontextprotocol/sdk` latest = 1.32.2 (v1 line) | Yes (v2.x) |
| Python (`mcp` on PyPI) | 1 | v2.3.0 (02 Oct 2026). v2.0.0 (28 Jul 2026) states support for 2026-07-28. v1.30.0 maintenance line | Yes (v2.x) |
| Go (`modelcontextprotocol/go-sdk`, maintained with Google per earlier announcements, unverified here) | 1 | v1.9.1 (07 Dec 2026) | Yes ("2026-07-28 remains the newest version the SDK negotiates") |
| C# (`modelcontextprotocol/csharp-sdk`, with Microsoft) | 1 | v2.0 announced by Microsoft .NET blog; exact latest tag **unverified** | Yes per the release blog [4] |
| Rust (`rmcp`) | 1 | rmcp-v3.14.0 (14 Dec 2026) | "Beta" support at spec release [4]; current status **unverified** |
| Ruby | 1 | **unverified** | **unverified** |
| Java | 2 | **unverified** | **unverified** |
| Swift, PHP, Kotlin | 3 | **unverified** | **unverified** |

The `2026-07-28` release blog lists TypeScript, Python, Go and C# as the four Tier 1 SDKs supporting the
revision on release day, and Rust as beta [4] [H]. The SDK page now lists Rust and Ruby as Tier 1 as well
[14] [H].

### 3.13 MCP Registry

- **What it is**: an official, community-driven metadata registry of MCP servers ("like an app store").
  - It is not a package host: it points to npm, PyPI, OCI and similar registries via `server.json`.
  - Publishing uses the `mcp-publisher` CLI [16] [H].
- **Status**
  - Preview launched 2025-09-08.
  - API freeze at **v0.1** announced 2025-10-24.
  - GA "planned", with no dated GA found as of 2026-12-15 [16] [M].
  - Base URL: `https://registry.modelcontextprotocol.io/v0/servers`.
- **Namespace verification**
  - `io.github.<user>/…` uses GitHub OAuth or GitHub OIDC (Actions).
  - Reverse-DNS namespaces use a DNS or HTTP challenge [16] [H].
- **Relevance**: local-ai-infra can consume the registry, or a private mirror/sub-registry, as a *catalog*.
  It must still apply its own allow-list, signature/provenance checks and sandboxing. Registry presence is not
  a trust signal.

### 3.14 Use cases, limits, outlook

- **Use cases**: tool calling for local and remote LLMs; IDE/desktop assistants; enterprise gateways
  (header routing was designed for these); retrieval over resources.
- **Limits**
  - MCP is client→server only. It has no peer-agent semantics, and Tasks is an extension.
  - Tool descriptions are an injection surface (prompt injection, "tool poisoning").
  - Capability negotiation is per request in 2026-07-28, so payloads are larger.
  - Migration cost from session-based servers is high: the release blog acknowledges this [4].
  - Deprecating sampling removes the "server borrows the host's LLM" pattern. Servers needing an LLM must
    call a model API directly, which for local-ai-infra means *our* OpenAI-compatible endpoint.
- **Outlook**: the 12-month deprecation window means Roots, Sampling, Logging, HTTP+SSE and DCR may be
  removed in a revision after mid-2027 [2] [H for policy, L for timing].

### 3.15 Relevance to local-ai-infra: **critical**

1. Act as an **MCP host/client** for the built-in agent runtime: support both stdio and Streamable HTTP, and
   both eras (`2026-07-28` plus `2025-11-25`/`2025-06-18` via the handshake fallback).
2. Optionally expose the server's own capabilities as an **MCP server** (model listing, embeddings, local
   RAG) on `127.0.0.1` or a Unix socket, with `Origin` validation.
3. Use an **MCP gateway** inside the server to enforce per-tool policy using the `Mcp-Method`/`Mcp-Name`
   headers.
4. Since sampling is deprecated, MCP servers that need inference should call the local OpenAI-compatible
   endpoint directly with their own scoped credentials.

---

## 4. A2A: Agent2Agent Protocol

### 4.1 Identity card

| Item | Value | Source / confidence |
|---|---|---|
| Creator | Google (announced April 2025) | [22] [H] |
| Governance history | Donated to the **Linux Foundation** on 2025-06-23 (Open Source Summit NA). Founding organizations: AWS, Cisco, Google, Microsoft, Salesforce, SAP, ServiceNow. IBM's ACP merged in during Aug 2025. On **2026-08-17** A2A joined the **AAIF** as a hosted project. A Technical Steering Committee (TSC) governs the specification | [23][22] [H] |
| Current version | **v1.0.1** (tag 2026-05-28). v1.0.0 (2026-03-12) was the first stable release. Earlier: v0.3.0 (2025-07-30), v0.2.x (May–July 2025), v0.1.0 | [20] [H] |
| Spec site | `https://a2a-protocol.org/latest/specification/` | [18] [H] |
| Canonical data model | Protocol Buffers (`specification/a2a.proto`) | [18][21] [H] |
| Bindings | JSON-RPC 2.0 over HTTP(S), gRPC, HTTP+JSON/REST, plus custom bindings | [18] [H] |
| Maturity | **Standardized** in practice: a 1.0 stable spec under a neutral foundation, with 150+ supporting organizations [24] | — |

### 4.2 Goals and design principles

A2A lets **opaque** agents collaborate, possibly built on different frameworks and run by different vendors.
Agents do not share memory, tools or prompts. They exchange messages and artifacts within a task lifecycle,
and long-running work, streaming and asynchronous push are first-class [18]. A2A deliberately complements
MCP: MCP is agent→tool, A2A is agent↔agent [22].

### 4.3 Layered architecture (v1.0)

The v1.0 spec has three layers [18] [H]:

1. **Canonical data model**: protobuf messages such as `Task`, `Message`, `Part`, `Artifact` and `AgentCard`.
2. **Abstract operations**: SendMessage, SendStreamingMessage, GetTask, ListTasks, CancelTask,
   SubscribeToTask, Create/Get/List/Delete TaskPushNotificationConfig, and GetExtendedAgentCard.
3. **Protocol bindings**: JSON-RPC, gRPC, HTTP+JSON, and custom bindings identified by a URI in
   `supportedInterfaces[].protocolBinding`.

### 4.4 Core objects (from `a2a.proto`, v1.0) [21] [H]

| Object | Fields (REQUIRED in bold) |
|---|---|
| `AgentCard` | **name**, **description**, **supported_interfaces[]**, provider, **version**, documentation_url, **capabilities**, security_schemes (map), security_requirements[], **default_input_modes[]**, **default_output_modes[]**, **skills[]**, signatures[], icon_url |
| `AgentInterface` | **url**, **protocol_binding**, tenant, **protocol_version** |
| `AgentCapabilities` | streaming, push_notifications, extensions[], extended_agent_card |
| `AgentSkill` | **id**, **name**, **description**, **tags[]**, examples[], input_modes[], output_modes[], security_requirements[] |
| `Message` | **message_id**, context_id, task_id, **role** (`ROLE_USER`, `ROLE_AGENT`), **parts[]**, metadata, extensions[], reference_task_ids[] |
| `Part` | exactly one of `text`, `raw` (base64 in JSON), `url`, `data` (any JSON). Optional `metadata`, `filename`, `mediaType` [18] |
| `Task` | **id**, context_id, **status**, artifacts[], history[], metadata |
| `TaskStatus` | **state**, message, timestamp |
| `Artifact` | **artifact_id**, name, description, **parts[]**, metadata, extensions[] |

The JSON representation uses the proto3 JSON mapping, so field names are camelCase (`messageId`,
`contextId`, `supportedInterfaces`) [M].

`contextId` groups related tasks and messages into a conversation. `taskId` identifies one unit of stateful
work. An agent may answer `SendMessage` with either a direct `Message` (stateless interaction) or a `Task`
[18] [H].

### 4.5 Task states: exact enums per version

| v1.0 (`TaskState`, proto enum) [18][21] [H] | v0.3.0 (JSON string) [19] [H] | Category |
|---|---|---|
| `TASK_STATE_UNSPECIFIED` | `unknown` | invalid / unknown |
| `TASK_STATE_SUBMITTED` | `submitted` | active |
| `TASK_STATE_WORKING` | `working` | active |
| `TASK_STATE_INPUT_REQUIRED` | `input-required` | **interrupted** |
| `TASK_STATE_AUTH_REQUIRED` | `auth-required` | **interrupted** |
| `TASK_STATE_COMPLETED` | `completed` | **terminal** |
| `TASK_STATE_CANCELED` | `canceled` | **terminal** |
| `TASK_STATE_FAILED` | `failed` | **terminal** |
| `TASK_STATE_REJECTED` | `rejected` | **terminal** |

Mapping `unknown` to `TASK_STATE_UNSPECIFIED` is an editorial alignment, not a normative statement [M].
Tasks in a terminal state cannot be restarted. `SubscribeToTask` on a terminal task returns
`UnsupportedOperationError` [18] [H]. The spec warns that `TASK_STATE_AUTH_REQUIRED` "alone must not be
treated as authorization for any operation". Credentials must be obtained out-of-band over a secure channel
[18] [H].

```mermaid
stateDiagram-v2
  [*] --> SUBMITTED
  SUBMITTED --> WORKING
  SUBMITTED --> REJECTED
  WORKING --> INPUT_REQUIRED
  WORKING --> AUTH_REQUIRED
  INPUT_REQUIRED --> WORKING: client sends Message (same taskId)
  AUTH_REQUIRED --> WORKING: credentials provided out-of-band
  WORKING --> COMPLETED
  WORKING --> FAILED
  WORKING --> CANCELED: CancelTask
  INPUT_REQUIRED --> CANCELED
  COMPLETED --> [*]
  FAILED --> [*]
  CANCELED --> [*]
  REJECTED --> [*]
```

The transitions in this diagram are illustrative. The spec defines the states and their categories, not a
complete transition table [M].

### 4.6 Operations and bindings

| Operation | JSON-RPC v1.0 method [18] [H] | HTTP+JSON v1.0 [21] [H] | JSON-RPC v0.3 [19] [H] |
|---|---|---|---|
| Send message | `SendMessage` | `POST /message:send` | `message/send` |
| Streaming send (SSE) | `SendStreamingMessage` | `POST /message:stream` | `message/stream` |
| Get task | `GetTask` | `GET /tasks/{id}` | `tasks/get` |
| List tasks | `ListTasks` | `GET /tasks` | n/a in JSON-RPC (gRPC/REST only) |
| Cancel task | `CancelTask` | `POST /tasks/{id}:cancel` | `tasks/cancel` |
| Re-subscribe to stream | `SubscribeToTask` | `GET /tasks/{id}:subscribe` | `tasks/resubscribe` |
| Push config CRUD | `Create/Get/List/DeleteTaskPushNotificationConfig` | `POST/GET/DELETE /tasks/{task_id}/pushNotificationConfigs[/{id}]` | `tasks/pushNotificationConfig/{set,get,list,delete}` |
| Extended (authenticated) card | `GetExtendedAgentCard` | `GET /extendedAgentCard` | `agent/getAuthenticatedExtendedCard` |

- **Multi-tenancy (v1.0)**: every HTTP route also has a `/{tenant}/…` variant, and the `tenant` in requests
  must match `AgentInterface.tenant` [21] [H].
- **v0.3 transport names**: `JSONRPC`, `GRPC`, `HTTP+JSON` [19] [H].
- **Versioning header (v1.0)**: clients "MUST send the `A2A-Version` header with each request". The value is
  `Major.Minor` (e.g., `1.0`), and an empty value is interpreted as `0.3`. **Extensions** are negotiated via
  the `A2A-Extensions` header, a comma-separated list of URIs [18] [H].

**Illustrative v1.0 JSON-RPC exchange.** This was constructed by us from the proto JSON mapping, because the
spec page shows only a placeholder for params. Field names are [M]; the method name and header are [H].

```http
POST /a2a/v1 HTTP/1.1
Host: agent.example.com
Content-Type: application/json
A2A-Version: 1.0
Authorization: Bearer eyJ...

{"jsonrpc":"2.0","id":"req-1","method":"SendMessage",
 "params":{"message":{"messageId":"9f2c…","role":"ROLE_USER",
   "parts":[{"text":"Summarize the attached report"},
            {"url":"https://files.example.com/r.pdf","mediaType":"application/pdf"}]}}}
```

```json
{"jsonrpc":"2.0","id":"req-1","result":{"task":{
  "id":"task-42","contextId":"ctx-7",
  "status":{"state":"TASK_STATE_COMPLETED","timestamp":"2026-12-15T10:00:00Z"},
  "artifacts":[{"artifactId":"a1","name":"summary","parts":[{"text":"…"}]}]}}}
```

**Streaming**:
- `SendStreamingMessage` and `SubscribeToTask` return SSE (`text/event-stream`) in the JSON-RPC and REST
  bindings, and server streaming in gRPC.
- Each event is a `StreamResponse` whose member name gives the type: `task`, `message`, `statusUpdate` or
  `artifactUpdate` [18] [H].

**Push notifications** [18] [H]:
- The agent POSTs a `StreamResponse` to a client-registered webhook with `Content-Type: application/a2a+json`,
  authenticated with the configured scheme.
- Delivery is at-least-once, and the spec recommends a 10–30 s timeout.
- The client must answer 2xx, process idempotently and validate the task ID.
- The webhook URL is an SSRF vector for the agent; see section 20.

### 4.7 Error handling

A2A-specific errors and their mappings in v1.0 [18] [H]:

| Error | JSON-RPC | gRPC | HTTP |
|---|---|---|---|
| TaskNotFoundError | -32001 | NOT_FOUND | 404 |
| TaskNotCancelableError | -32002 | FAILED_PRECONDITION | 400 |
| PushNotificationNotSupportedError | -32003 | FAILED_PRECONDITION | 400 |
| UnsupportedOperationError | -32004 | FAILED_PRECONDITION | 400 |
| ContentTypeNotSupportedError | -32005 | INVALID_ARGUMENT | 400 |
| InvalidAgentResponseError | -32006 | INTERNAL | 500 |
| ExtendedAgentCardNotConfiguredError | -32007 | FAILED_PRECONDITION | 400 |
| ExtensionSupportRequiredError | -32008 | FAILED_PRECONDITION | 400 |
| VersionNotSupportedError | -32009 | FAILED_PRECONDITION | 400 |

The standard JSON-RPC codes -32700 and -32600..-32603 also apply. A2A's `-32001..-32009` codes **overlap
numerically** with the MCP legacy range. A combined gateway must never forward error codes across protocols
without translation.

### 4.8 Discovery, Agent Card, security schemes, signatures

- **Well-known URI**:
  - v0.3 and v1.0 use `https://{server_domain}/.well-known/agent-card.json` [18][19] [H].
  - Earlier 0.2.x revisions used `/.well-known/agent.json` [M]. That is from changelog memory; we did not
    re-read the 0.2.x text.
  - Other discovery methods: curated registries and direct configuration.
- **Extended Agent Card**:
  - When `capabilities.extendedAgentCard` is true, an authenticated client can fetch a richer card via
    `GetExtendedAgentCard`.
  - Authentication uses the card's `securitySchemes`/`security` [18] [H].
- **Security schemes** (`SecurityScheme` oneof, modeled on OpenAPI) [21] [H]:
  - `APIKeySecurityScheme`
  - `HTTPAuthSecurityScheme` (e.g., Bearer)
  - `OAuth2SecurityScheme`
  - `OpenIdConnectSecurityScheme`
  - `MutualTlsSecurityScheme`
- **Credentials**: A2A authenticates at the HTTP layer. Identity is not carried in A2A payloads, and
  credentials are obtained out-of-band [18] [H].
- **Signed Agent Cards (v1.0)** [18] [H]:
  - JWS (RFC 7515) over the JCS-canonicalized card (RFC 8785). Default-valued fields and `signatures` are
    removed before signing.
  - The protected header MUST include `alg` and `kid`, SHOULD set `typ: "JOSE"`, and MAY include `jku`.
  - Clients SHOULD verify at least one signature and MUST NOT accept expired or revoked keys.
- **Transport security** [18] [H]:
  - Production MUST use HTTPS/TLS, and TLS 1.3+ is recommended.
  - Clients validate server certificates.

**Minimal v1.0 Agent Card for a local agent.** This example is ours, but the fields follow the proto [21]
(JSON names per the proto3 mapping [M]).

```json
{
  "name": "local-summarizer",
  "description": "Summarization agent backed by the local inference server",
  "version": "0.1.0",
  "supportedInterfaces": [
    { "url": "http://127.0.0.1:8742/a2a/v1", "protocolBinding": "JSONRPC", "protocolVersion": "1.0" },
    { "url": "http://127.0.0.1:8742/a2a/rest", "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0" }
  ],
  "capabilities": { "streaming": true, "pushNotifications": false, "extendedAgentCard": false },
  "securitySchemes": { "bearer": { "httpAuthSecurityScheme": { "scheme": "Bearer", "bearerFormat": "JWT" } } },
  "securityRequirements": [ { "schemes": { "bearer": { "list": [] } } } ],
  "defaultInputModes": ["text/plain", "application/pdf"],
  "defaultOutputModes": ["text/plain", "text/markdown"],
  "skills": [ { "id": "summarize", "name": "Summarize", "description": "Summarize documents",
                "tags": ["nlp", "summarization"] } ]
}
```

The `securityRequirements` JSON shape is **unverified** in detail and should be checked against
`a2a.proto`/JSON schema at implementation time.

### 4.9 SDKs and implementations

- **Official SDKs** live in the `a2aproject` GitHub org.
  - `a2a-python`: latest **v1.4.1, 2026-12-08**. Release notes show 1.0 support with 0.3 compatibility
    paths [25] [M].
  - Repositories also exist for JS/TS, Java, Go and .NET (`a2aproject/a2a-js`, `a2a-java`, `a2a-go`,
    `a2a-dotnet`). Their latest versions are **unverified** for this document.
- **Ecosystem**: Google ADK, Microsoft Agent Framework / Azure AI Foundry, AWS Bedrock AgentCore and others,
  according to LF and AAIF announcements [24] [M]. The LF reported more than 150 organizations in April 2026
  [24] [H].

### 4.10 Use cases, limits, outlook

- **Use cases**: delegating to specialist agents across trust domains; long-running jobs (async with push);
  multi-agent workflows spanning frameworks; human-in-the-loop via `INPUT_REQUIRED`.
- **Limits**
  - No built-in agent identity beyond HTTP authentication plus optional signed cards. There is no DID or
    VC layer in core.
  - Discovery is per-domain, with no global directory.
  - The v0.3→v1.0 changes break wire compatibility: method names, enum spelling, and Part shape (`kind`
    discriminator → oneof). Dual-stack support is needed through 2027.
  - Webhooks require an outbound network.
- **Outlook**: under AAIF next to MCP, expect tighter MCP/A2A alignment (shared auth guidance, registry
  convergence). This is speculative, **[L]**.

### 4.11 Relevance to local-ai-infra: **high**

- Expose locally hosted agents through an A2A server endpoint on loopback by default.
- Consume remote A2A agents through an egress-controlled client.
- Serve the Agent Card at `/.well-known/agent-card.json`, optionally signed with a local key.
- Implement JSON-RPC and HTTP+JSON first. gRPC is optional.
- Support `A2A-Version` 1.0, and 0.3 if legacy peers matter.

---

## 5. ACP (IBM/BeeAI): Agent Communication Protocol

> **Disambiguation, three different "ACP"s:**
> 1. **Agent Communication Protocol**: IBM Research / BeeAI, REST, agent↔agent. **Merged into A2A** (this section).
> 2. **Agent Client Protocol**: Zed Industries, JSON-RPC over stdio, editor↔coding agent (section 7).
> 3. **Agentic Commerce Protocol**: OpenAI + Stripe, checkout API (section 18).
> AGNTCY also had an "Agent **Connect** Protocol" (section 9), now archived.

| Item | Value | Confidence |
|---|---|---|
| Creator | IBM Research, for the BeeAI platform. Launched March 2025 and donated to the LF (LF AI & Data) with BeeAI | [26] [H] |
| Architecture | REST/OpenAPI. Agents are discovered via `GET /agents` and `/agents/{name}`. Runs via `POST /runs`, `/runs/{run_id}`, `/runs/{run_id}/cancel`, `/runs/{run_id}/events`. Plus `/session/{session_id}` and `/ping` | [27] [H] |
| Run states | `created`, `in-progress`, `awaiting`, `cancelling`, `cancelled`, `completed`, `failed` | [27] [H] |
| Message format | Multipart-style messages with MIME-typed parts (no SDK required; usable with curl) | [27] [M] |
| Merger | Announced on GitHub Discussions on **2025-08-25** and on the LF AI & Data blog on **2025-08-29** ("ACP Joins Forces with A2A under the Linux Foundation's LF AI & Data"). Development wound down, the technology was folded into A2A, and Kate Blair (IBM) joined the A2A TSC. Migration uses `A2AServer`/`A2AAgent` adapters | [26][28] [H] |
| Repo | `i-am-bee/acp` **archived 2025-08-27**, read-only | [28] [H] |
| Maturity | **Archived / merged** | — |

**Relevance**: none as a target. Map any legacy ACP clients to A2A. ACP's `awaiting` state corresponds
conceptually to A2A `INPUT_REQUIRED`.

---

## 6. AG-UI: Agent-User Interaction Protocol

| Item | Value | Confidence |
|---|---|---|
| Creator / steward | CopilotKit (open source, `ag-ui-protocol/ag-ui`). Launch month (May 2025) **unverified** against a primary source | [29] [M] |
| Version | The README states "AG-UI 1.0 is here" with a frozen spec (`spec/1.0/schema.json`). `@ag-ui/core` 1.0.5 (npm); PyPI `ag-ui-protocol` 1.0.0 (uploaded 2026-09-17) | [29][30] [H] |
| Transport | Transport-agnostic. Reference: **HTTP POST + SSE**, and a binary **HTTP + Protobuf** encoding. WebSockets are an example option | [29] [H] |
| Maturity | **Evolving spec**, with 1.0 frozen and broad framework adoption | — |

**Event types** (`spec/1.0/schema.json`, 31 events) [30] [H]:

| Category | Events |
|---|---|
| Lifecycle | `RUN_STARTED`, `RUN_FINISHED`, `RUN_ERROR`, `STEP_STARTED`, `STEP_FINISHED` |
| Text messages | `TEXT_MESSAGE_START`, `TEXT_MESSAGE_CONTENT`, `TEXT_MESSAGE_END`, `TEXT_MESSAGE_CHUNK` |
| Tool calls | `TOOL_CALL_START`, `TOOL_CALL_ARGS`, `TOOL_CALL_END`, `TOOL_CALL_RESULT`, `TOOL_CALL_CHUNK` |
| State | `STATE_SNAPSHOT`, `STATE_DELTA` (JSON Patch, RFC 6902), `MESSAGES_SNAPSHOT` |
| Activity | `ACTIVITY_SNAPSHOT`, `ACTIVITY_DELTA` (JSON Patch) |
| Reasoning | `REASONING_START`, `REASONING_MESSAGE_START`, `REASONING_MESSAGE_CONTENT`, `REASONING_MESSAGE_END`, `REASONING_MESSAGE_CHUNK`, `REASONING_END`, `REASONING_ENCRYPTED_VALUE` |
| Sub-agents | `SUBAGENT_STARTED`, `SUBAGENT_FINISHED`, `SUBAGENT_ERROR` |
| Special | `RAW`, `CUSTOM` |

The `THINKING_*` events are deprecated in favor of `REASONING_*` and are absent from the 1.0 schema [30] [H].

**Run input.** `RunAgentInput` has these fields [30] [H]:
- `threadId`, `runId`, `parentRunId?`, `state?`
- `messages[]`, `tools[]` (frontend-defined tools), `context[]`
- `forwardedProps`, `resume?[]`

**Lifecycle.**
- The client POSTs a `RunAgentInput`.
- The server streams `RUN_STARTED`, then interleaved text, tool, state, reasoning and activity events, then
  `RUN_FINISHED` or `RUN_ERROR`.
- Text and tool calls follow START → CONTENT/ARGS → END triplets, with the `*_CHUNK` convenience forms.

**Human-in-the-loop** [30] [H]:
- `RUN_FINISHED.outcome` is either `{type:"success"}` or `{type:"interrupt", interrupts:[…]}`.
- Interrupt fields: `id`, `reason` (`tool_call`, `input_required`, `confirmation`, or `<framework>:<name>`),
  `message`, `toolCallId`, `responseSchema`, `expiresAt`, `metadata`, `subagentRunId`.
- The client resumes with a new run whose `resume[]` holds `{interruptId, status: "resolved"|"cancelled", payload?}`.

**Frontend tools**:
- The UI declares tools in `RunAgentInput.tools`.
- The agent emits `TOOL_CALL_*` events, the UI executes the tool locally, then sends back a `tool` message
  with `toolCallId`.

**Positioning** [29] [H]:
- AG-UI is the runtime channel.
- **A2UI** (Google), **MCP Apps** and Open-JSON-UI are generative-UI payload formats that AG-UI can carry.
- AG-UI is complementary to MCP and A2A.

**Integrations** [29] [H]: LangGraph/LangChain, CrewAI, Microsoft Agent Framework, Google ADK, AWS Strands,
Mastra, Pydantic AI, Agno, LlamaIndex, AG2, and others.

**Security**: AG-UI defines no authentication of its own; it relies on the HTTP layer. State deltas and
`CUSTOM`/`RAW` events must be treated as untrusted on the client. The frontend-tools model inverts trust:
the *agent* asks the *browser* to execute code paths, so UI-side tools must be allow-listed.

**Relevance**: **high**. AG-UI is the natural streaming contract between the local agent runtime and any web
UI (chat, HITL approvals for MCP tool calls, state sync).

---

## 7. Agent Client Protocol (Zed)

| Item | Value | Confidence |
|---|---|---|
| Creator | Zed Industries; announced **2025-08-27** ("Bring Your Own Agent to Zed"), with Gemini CLI as the first reference agent. Apache-2.0 | [31] [H] |
| Purpose | Editor/IDE (client) ↔ coding agent (agent subprocess), analogous to LSP | [32] [H] |
| Transport | **JSON-RPC 2.0 over stdio** (newline-delimited). The agent runs as a subprocess. Streamable HTTP is still a draft RFD | [33] [H] |
| Version | `protocolVersion` is an integer major version: **1** | [34] [H] |
| SDK | `@agentclientprotocol/sdk` 2.15.0 (npm). Rust, Python and other SDKs exist (versions unverified) | [35] [H] |
| Maturity | **Evolving spec**, widely adopted | — |

**Methods** [32] [H]:

| Direction | Methods |
|---|---|
| Client → agent (baseline) | `initialize`, `authenticate`, `session/new`, `session/prompt` |
| Client → agent (optional) | `session/load`, `session/list`, `session/resume`, `session/close`, `session/delete`, `logout`, `auth/status`, `session/set_mode`, `session/set_config_option`, `session/set_title` |
| Client → agent (notification) | `session/cancel` |
| Agent → client (baseline) | `session/request_permission` |
| Agent → client (optional) | `fs/read_text_file`, `fs/write_text_file`, `terminal/create`, `terminal/output`, `terminal/release`, `terminal/wait_for_exit`, `terminal/kill`, `elicitation/create` |
| Agent → client (notifications) | `session/update`, `elicitation/complete`, `auth/status_update` |

`initialize` exchanges `clientCapabilities` (fs, terminal) and `agentCapabilities` (`loadSession`,
`promptCapabilities`, `mcpCapabilities`). The client passes the MCP server configurations the agent should
connect to in `session/new`. The protocol's `ContentBlock` is "compatible with, and a superset of" the MCP
2025-06-18 ContentBlock [36] [H].

**Adoption** [32] [H]:
- 56 agents are listed, including Gemini CLI, GitHub Copilot CLI, Cline, goose, OpenHands, JetBrains Junie,
  Qwen Code and OpenCode.
- Claude Agent SDK and Codex CLI are supported through adapters.
- Editors: Zed, JetBrains IDEs, Neovim, Emacs, VS Code and others.

**Relevance**: **medium**. If local-ai-infra ships a coding agent, an Agent Client Protocol front end lets
any supporting editor drive it over stdio. Its trust model is simple: a local process launched by the user.

---

## 8. NLWeb (Microsoft)

| Item | Value | Confidence |
|---|---|---|
| Creator | Microsoft. Announced **2025-05-19** (Build), conceived by R.V. Guha (creator of RSS, RDF, Schema.org) | [37] [H] |
| What | Open project that turns a website into a natural-language endpoint over its Schema.org / structured data, with vector store and LLM backends | [37][38] [H] |
| Endpoints | `/ask` and `/mcp`, with the same arguments. `/mcp` also supports `list_tools`, `list_prompts`, `call_tool`, `get_prompt`. "Every NLWeb instance also acts as an MCP server" | [38] [H] |
| Parameters | `query`, `site`, `prev`, `decontextualized_query`, `streaming`, `query_id`, `mode` (`list`, `summarize`, `generate`). Results carry `url`, `name`, `site`, `score`, `description`, `schema_object` | [38] [H] |
| Governance | Microsoft-owned GitHub repo (MIT per repo, **unverified**); no foundation. A2A support "planned". No tagged releases | [38] [M] |
| Maturity | **Experimental** (reference implementation, no versioned spec) | — |

**Relevance**: **low to medium**. NLWeb is a pattern ("site as MCP server over Schema.org"), not a protocol
to implement. local-ai-infra can consume NLWeb sites as ordinary MCP servers.

---

## 9. AGNTCY (Linux Foundation)

| Item | Value | Confidence |
|---|---|---|
| Origin | Cisco Outshift with LangChain and Galileo; launched March 2025 (year inferred) | [39] [M] |
| Governance | Donated to the **Linux Foundation on 2025-07-29**. Formative members: Cisco, Dell Technologies, Google Cloud, Oracle, Red Hat | [40] [H] |
| Scope | "Internet of Agents" infrastructure: discovery (OASF + Agent Directory), identity, messaging (SLIM), observability, A2A/MCP interop | [39] [H] |
| Maturity | **Evolving spec** (multiple components; some archived) | — |

The components:

- **OASF** (Open Agentic Schema Framework) [41] [H]:
  - Schema framework (OCSF-inspired) describing agent capabilities, skills, domains and locators.
  - Latest **v1.1.0 (2026-07-10)**; v1.0.0 was 2026-02-12.
- **Agent Directory (`agntcy/dir`)** [42] [H]:
  - "Distributed announcement and discovery of multi-agent systems". Spec in `agntcy/dir-spec`.
  - Latest **v1.9.2 (2026-11-25)**.
  - The DHT/OCI storage internals are **unverified** in this pass.
- **SLIM** (Secure Low-Latency Interactive Messaging) [43][44] [H]:
  - A name-routed data plane plus a session layer carrying A2A and MCP traffic.
  - Point-to-point and group sessions, with configurable reliable delivery.
  - Protobuf over streaming **gRPC/HTTP/2**; WebSocket is also possible. Hops use TLS.
  - Optional end-to-end **MLS** (RFC 9420); routing nodes forward ciphertext.
  - IETF individual draft **draft-mpsb-agntcy-slim-03** (2026-11-02, Cisco authors). Related draft: `draft-robert-mls-slim-01`.
  - Latest release **slim-v3.5.2 (2026-11-26)**.
- **Identity (`agntcy/identity`)** [45] [H]:
  - Each agent or MCP server gets a unique ID backed by **Verifiable Credentials**, held in "Agent Badges".
  - IDs may be W3C DIDs or IdP-issued (e.g., Okta) or A2A cards.
  - CLI: `identity badge issue mcp`, `identity verify`.
- **Agent Connect Protocol** (`agntcy/acp-spec`) [46] [H]:
  - OpenAPI v0.2.3. Endpoints include `/agents/search`, `/agents/{id}/descriptor`, `/threads…`, `/runs…`
    with `wait`, `stream` and `cancel`.
  - **Archived 2026-04-11**, along with `acp-sdk` and `workflow-srv`, as the ecosystem consolidated on A2A.

**Relevance**: **medium**. SLIM is interesting for multi-host, NAT-traversing, end-to-end-encrypted
agent-to-agent transport; OASF and the Directory for discovery. All of this is optional for a single-host
local server.

---

## 10. LangChain Agent Protocol

| Item | Value | Confidence |
|---|---|---|
| Creator | LangChain (`langchain-ai/agent-protocol`), MIT | [47] [H] |
| What | Framework-agnostic **OpenAPI** spec for serving LLM agents. Groups: **Threads** (stateful conversations), **Runs** (stateless `/runs/wait`, `/runs/stream`, and background runs), **Store** (namespaced key/value long-term memory with search), **Agents** (search, schemas). Its implementation is the LangGraph Platform / LangSmith deployment API | [47] [H] |
| Status | The Streaming group (SSE/WebSocket) is marked DEPRECATED, and the repo's packages are no longer released. No version number stated | [47] [M] |
| Maturity | **Evolving spec / de facto vendor API**. Effectively superseded in the interop space by A2A | — |

**Do not confuse** with the older **"Agent Protocol"** (AI Engineer Foundation, now `agi-inc/agent-protocol`):
`POST /ap/v1/agent/tasks` and `/ap/v1/agent/tasks/{task_id}/steps`. Its site says it has been "inactive
since 2024" [48] [H]. That one is **Archived**.

**Relevance**: **low**. It is useful only as design inspiration for thread/run/store REST APIs, or for
LangGraph compatibility.

---

## 11. ANP: Agent Network Protocol

| Item | Value | Confidence |
|---|---|---|
| Creator | ANP open-source community, led by Gaowei Chang (`agent-network-protocol` GitHub org). Apache-2.0 | [49] [H] |
| Paper | arXiv:**2508.00007**, "Agent Network Protocol Technical White Paper" (Chang, Lin, Yuan, Cai, Chen, Xie, Zhang), submitted 2025-07-18 | [50] [H] |
| Standards venue | W3C **AI Agent Protocol Community Group**, proposed 2025-05-08. A Community Group is **not** on the W3C Recommendation track | [51] [H] |
| Current spec set | **ANP 1.2** (release date not stated) | [49] [H] |
| SDK | **AgentConnect** (`pip install anp`), latest Python **1.0.5** | [52] [M] |
| Maturity | **Evolving spec** (community) | — |

**Architecture.**
- The paper describes three layers [50] [H]:
  1. Identity and encrypted communication.
  2. Meta-protocol negotiation.
  3. Application protocols.
- In ANP 1.2, meta-protocol negotiation is an **optional draft** (ANP-06: `anp.get_capabilities`,
  `anp.negotiate`) [49] [H].
- Specification documents:
  - ANP-02: DID authentication.
  - ANP-03: did:wba.
  - ANP-04: name space.
  - ANP-05: authorization (draft).
  - ANP-07: agent description.
  - ANP-08: discovery.
  - ANP-09: end-to-end IM.
  - ANP-10: AP2 payment adaptation (draft).

**Identity: `did:wba` (ANP-03 v1.2, "Released")** [53] [H]:
- Syntax: `did:wba:<domain>[:path…]`. A bare domain resolves to `https://<domain>/.well-known/did.json`; a
  path resolves to `https://<domain>/<path>/did.json`.
- Path DIDs end in an `e1_` segment: an RFC 7638 thumbprint of an Ed25519 key.
- Proofs use `DataIntegrityProof` with `eddsa-jcs-2022`. secp256k1 (`k1_`) is optional; key agreement uses X25519.
- HTTP request authentication (ANP-02) uses **RFC 9421 HTTP Message Signatures**.

**Description and discovery.**
- ANP-07 agent descriptions are JSON (`"type": "AgentDescription"`, `interfaces`, `securityDefinitions`,
  `did`) using schema.org terms. The 1.2 examples have no `@context`, so they are only loosely JSON-LD [49] [H].
- ANP-08 discovery *is* JSON-LD: `/.well-known/agent-descriptions` returns a `CollectionPage` of `ad:AgentDescription` [54] [H].
- Passive discovery means registering with search agents.

**End-to-end encryption (ANP-09).**
- JSON-RPC 2.0 binding.
- 1:1 uses X3DH-like setup plus Double-Ratchet-like messaging; groups use MLS (candidate) [55] [H].
- **HPKE (RFC 9180) does not appear in the current ANP 1.2 specs.** The claim that ANP uses HPKE is
  **unverified** (it may have been in earlier drafts).

**Relevance**: **low to medium**. did:wba is an elegant, DNS/HTTPS-anchored agent identity that a local
server could adopt for its public agents. The full ANP stack is unnecessary for a single host.

---

## 12. Agora

| Item | Value | Confidence |
|---|---|---|
| Paper | arXiv:**2410.11905**, "A Scalable Communication Protocol for Networks of Large Language Models", Marro, La Malfa, Wright, Li, Shadbolt, Wooldridge, Torr (University of Oxford and co-authors), v1 2024-10-14 | [56] [H] |
| Concept | A meta-protocol addressing the **Agent Communication Trilemma** (versatility, efficiency, portability) | [56] [H] |
| Code | `agora-protocol` GitHub org. Python SDK `pip install agora-protocol` (MIT, "Open Beta", no tagged releases) | [57] [H] |
| Maturity | **Experimental** (academic) | — |

**Mechanism** [56] [H]:
- Agents use natural language for rare interactions, LLM-written routines for intermediate cases, and
  standardized routines for frequent ones.
- A **Protocol Document (PD)** is a plain-text protocol description identified by its **hash** (SHA-1 per
  Appendix B.2).
- Messages carry `protocolHash`, `protocolSources` and `body`. A null hash means free-form natural language.
- A receiver lacking a PD fetches it from the listed sources and verifies the hash. An optional well-known
  endpoint lists supported hashes.
- Protocols are negotiated in natural language and then "crystallized" into code.
- Transport is HTTPS + JSON.
- **No identity or auth layer** is specified.
- The paper reports a 100-agent demo with about a 5× cost reduction.

**Relevance**: **low** (research). The idea of hash-pinned protocol documents is worth borrowing for tool
descriptor pinning in local-ai-infra: pin the hash of an MCP tool schema to detect "rug-pull" changes.

---

## 13. Eclipse LMOS

| Item | Value | Confidence |
|---|---|---|
| Origin | Deutsche Telekom. Eclipse project proposal 2024-10-31 (Kai Kreuzer), approved as `technology.lmos`. Apache-2.0 | [58] [H] |
| Components | **ARC** (Kotlin agent DSL/framework), LMOS Router, LMOS Runtime, LMOS Operator (Kubernetes), **ADL** (Agent Definition Language, announced 2025-10-28) | [58][59] [H] |
| Versions | arc 0.235.0; lmos-operator 0.11.0 (2026-06-26); lmos-runtime 0.32.0 (year of the arc and runtime tags **unverified**) | [60] [M] |
| Maturity | Platform: **Evolving** (0.x). LMOS Protocol: **Evolving spec**, self-described as "work in progress… contains empty sections" | [61] [H] |

The **LMOS Protocol** [61][62] [H] has three layers: application, transport, and identity/security.
- **Descriptions**: JSON-LD extending the **W3C Web of Things (WoT) Thing Description** with an `lmos`
  vocabulary (`lmos:Agent`).
- **Discovery**: DNS-SD/mDNS (`_wot._tcp`, TD URL in TXT records) on local networks, plus registries or a
  WoT Thing Description Directory.
- **Transport**: HTTP and a WebSocket subprotocol.
- **Identity**: W3C DIDs, with signed description documents. OAuth2/Bearer is also supported.
- **Standardization**: there are plans to start a W3C process, but LMOS is not a W3C standard today.

**Relevance**: **medium for LAN scenarios**. mDNS/DNS-SD discovery of agents on a home or office LAN is
directly useful for a local server. It could be offered as an *optional* discovery adapter that advertises
A2A Agent Card URLs.

---

## 14. Coral Protocol

| Item | Value | Confidence |
|---|---|---|
| Paper | arXiv:**2505.00749**, "Coral Protocol: Open Infrastructure Connecting The Internet of Agents" (Georgio, Forder, Deb, Rahimov, Carroll, Gürcan), v1 2025-04-30, v2 2025-07-17 | [63] [H] |
| Architecture | **MCP-based Coral Servers**. Agents collaborate in "persistent threads" with "mention-based targeting". Secure team formation via multi-party signatures and shared DIDs. "Coralizer" modules onboard existing agents, tools and datasets | [63] [H] |
| Implementation | `Coral-Protocol/coral-server`, now branded **CoralOS** (Kotlin). Latest **v1.5.0 (2026-10-12)**. v1.1.0 moved the agent connection from SSE to MCP Streamable HTTP; v1.4.0 added session and agent budgets | [64] [H] |
| Payments | Docs: "Budgets are for accounting purposes and don't inherently move any money." Claims of on-chain (Solana) escrow appear only in secondary sources and are **unverified** for current releases | [65] [H]/[L] |
| Governance | Vendor (Coral Protocol company); no foundation | [M] |
| Maturity | **Evolving** (vendor) | — |

**Relevance**: **low**. It is interesting as a demonstration that MCP itself can serve as a multi-agent
coordination bus (threads as resources, mentions as tool calls).

---

## 15. LOKA and ACNBP

Both are research proposals with **no known implementation**, so both are **Experimental**.

**LOKA** [66] [H]:
- arXiv:**2504.10915**, "LOKA Protocol: A Decentralized Framework for Trustworthy and Ethical AI Agent
  Ecosystems". Authors: Rajesh Ranjan, Shailja Gupta, Surya Narayan Singh. v1 2025-04-15, v2 2025-04-22.
- Components:
  - **Universal Agent Identity Layer (UAIL)**: decentralized, verifiable agent identity based on W3C DIDs and VCs.
  - **Intent-centric communication**: semantic coordination.
  - **Decentralized Ethical Consensus Protocol (DECP)**: context-aware decisions against shared ethical baselines.
  - Post-quantum cryptography.
- The expansion of the acronym "LOKA" is **unverified** against the abstract.

**ACNBP** [67] [H]:
- arXiv:**2506.13590**, "Agent Capability Negotiation and Binding Protocol (ACNBP)". Authors: Ken Huang,
  Akram Sheriff, Vineeth Sai Narajala, Idan Habler. v1 2025-06-16.
- A 10-step Requester↔Provider sequence:
  1. Capability discovery via an **Agent Name Service (ANS)**.
  2. Candidate pre-screening.
  3. Secure, signed negotiation.
  4. Binding commitment.
- Capability attestation and digital signatures; a `protocolExtension` mechanism for evolution.
- Threat model using the **MAESTRO** framework.

**Relevance**: **low**. The ideas (capability attestation, signed binding, ethical policy consensus) inform
our policy engine design but are not implementation targets.

---

## 16. Pilot Protocol

**It exists, but credibility is low and its status is marginal.** We found a credible *primary* artifact,
an IETF individual Internet-Draft, and stopped there. Nothing beyond the draft and repository is claimed.

| Item | Value | Confidence |
|---|---|---|
| Document | **draft-teodor-pilot-protocol-01**, "Pilot Protocol: An Overlay Network for Autonomous Agent Communication", by Calin Teodor (Vulture Labs). Intended status Experimental, dated 2026-04-06. **The IETF datatracker lists it as Expired** (last updated 2026-10-08). It is an individual submission: no working group and no IETF endorsement. Companion draft: `draft-teodor-pilot-problem-statement-01` | [68] [H] |
| Scope | A **network/transport overlay beneath A2A and MCP**: "A2A defines what agents say to each other. Pilot defines how they reach each other." Virtual packets in UDP; 48-bit virtual addresses (`N:XXXX.YYYY.ZZZZ`) and 16-bit ports; reliable streams (SACK, congestion control) and datagrams | [68] [H] |
| Security | Ed25519 node identity issued by a registry; Ed25519-signed X25519 key exchange, HKDF-SHA256, AES-256-GCM; bilateral, revocable trust pairs | [68] [H] |
| Discovery | TCP registry, UDP beacon (STUN-like, hole punching, relay fallback), nameserver on virtual port 53 | [68] [H] |
| Code | `TeoSlayer/pilotprotocol` (Go, AGPL-3.0). The draft calls the reference implementation "proprietary", which **conflicts** with the AGPL repository | [69] [H] |
| Adoption | No independent adoption found | [M] |
| Maturity | **Experimental** (expired individual draft, single vendor) | — |

**Relevance**: **none** for the base server. Do not adopt.

---

## 17. Legacy foundations: FIPA-ACL and KQML

These are the intellectual ancestors of A2A's message, task and conversation model and of AGNTCY/ANP
discovery.

### 17.1 KQML (Knowledge Query and Manipulation Language)

- **Origin**: DARPA/ARPA Knowledge Sharing Effort. Canonical paper: Finin, Fritzson, McKay, McEntire, "KQML
  as an Agent Communication Language", CIKM '94, pp. 456-463, DOI 10.1145/191246.191322 [70] [H].
- **Model**: three layers.
  - Content: any language, e.g., KIF or Prolog.
  - Message: the performative plus parameters.
  - Communication: sender, receiver, IDs.
  - A facilitator architecture provides brokering, recruiting and recommending.
- **Performatives**: about two dozen reserved ones [70] [H]:
  - Basic query: `evaluate`, `ask-if`, `ask-in`, `ask-one`, `ask-all`.
  - Multi-response: `stream-in`, `stream-all`.
  - Response: `reply`, `sorry`.
  - Generic informational: `tell`, `achieve`, `cancel`, `untell`, `unachieve`.
  - Generator: `standby`, `ready`, `next`, `rest`, `discard`, `generator`.
  - Capability definition: `advertise`, `subscribe`, `monitor`, `import`, `export`.
  - Networking: `register`, `unregister`, `forward`, `broadcast`, `route`.
  - Facilitation: `broker`, `recruit`, `recommend`.
- **Example** (from the paper):
  `(ask-one :content (PRICE IBM ?price) :receiver stock-server :language LPROLOG :ontology NYSE-TICKS)`.
- **Status**: **Archived / historical**, superseded by FIPA-ACL. KQML had no formal semantics initially;
  later work by Labrou and Finin added them.

### 17.2 FIPA-ACL

- **FIPA** (Foundation for Intelligent Physical Agents) was founded in 1996 in Geneva. It "was officially
  accepted by the IEEE as its eleventh standards committee on 8 June 2005" [71] [H].
- **SC00061G, ACL Message Structure** (Standard, 2002-12-03) [72] [H]:
  - 13 parameters: `performative`, `sender`, `receiver`, `reply-to`, `content`, `language`, `encoding`,
    `ontology`, `protocol`, `conversation-id`, `reply-with`, `in-reply-to`, `reply-by`.
  - Only `performative` is mandatory. User-defined parameters are prefixed `X-`.
- **SC00037J, Communicative Act Library** (Standard, 2002-12-03) [73] [H], 22 acts: `accept-proposal`,
  `agree`, `cancel`, `cfp`, `confirm`, `disconfirm`, `failure`, `inform`, `inform-if`, `inform-ref`,
  `not-understood`, `propagate`, `propose`, `proxy`, `query-if`, `query-ref`, `refuse`, `reject-proposal`,
  `request`, `request-when`, `request-whenever`, `subscribe`. Semantics are given in SL modal logic
  (feasibility preconditions and rational effects).
- **Interaction protocols** such as FIPA-Request and FIPA-Contract-Net map conceptually to A2A task flows.

**Example FIPA-ACL message** (string encoding, SL content). It uses the parameter names and the
`agent-identifier`/`set` syntax of SC00061G/SC00037J [72][73]:

```lisp
(request
  :sender   (agent-identifier :name buyer@platform1)
  :receiver (set (agent-identifier :name seller@platform2))
  :content  "((action (agent-identifier :name seller@platform2) (sell plum 50)))"
  :language fipa-sl
  :ontology fruit-market
  :protocol fipa-request
  :conversation-id conv-0001
  :reply-with order567)
```

**Mapping to modern protocols:**

| FIPA-ACL | A2A v1.0 | MCP |
|---|---|---|
| `performative` | implicit in the operation (SendMessage ≈ request/inform; CancelTask ≈ cancel) and in task state (REJECTED ≈ refuse, FAILED ≈ failure) | JSON-RPC `method` |
| `sender` / `receiver` | HTTP authentication principal / interface URL | transport endpoints |
| `conversation-id` | `contextId` | none (stateless since 2026-07-28) |
| `reply-with` / `in-reply-to` | `messageId` / `taskId`, `referenceTaskIds` | JSON-RPC `id` |
| `language`, `ontology` | `Part.mediaType`, extensions (URIs) | `inputSchema`/`outputSchema` (JSON Schema) |
| `protocol` | extension URIs / skills | — |

**Status**: **Standardized but dormant** since 2002. The main implementation is JADE (Java), which is
historical. **Relevance**: conceptual only.

---

## 18. Agentic commerce protocols

These are summarized briefly because they are **out of scope for the base local server**: the base server
has no payment functionality. Each row is from the primary source cited.

| Protocol | Creator / date | Current version / status | Governance | Mechanism (one line) | Relation to MCP/A2A | Maturity |
|---|---|---|---|---|---|---|
| **AP2** (Agent Payments Protocol) | Google, 2025-09-16 | v0.2.0 (2026-04-28). Adds "Human Not Present" payments | **Donated to the FIDO Alliance on 2026-04-29** (FIDO Agentic Authentication & Payments TWGs). Apache-2.0 | Signed, verifiable-credential **mandates** chained into an audit trail. v0.1 named Intent/Cart/Payment Mandates; the current site names Checkout and Payment Mandates (the rename is our inference, **unverified**) | A2A extension; also usable with MCP | Evolving spec [74][75] |
| **ACP** (Agentic Commerce Protocol) | OpenAI + Stripe, 2025-09-29 (Instant Checkout in ChatGPT) | Dated versions; latest **2026-04-17** ("beta"), which adds cart, feed, orders, authentication and an MCP binding | OpenAI and Stripe as "Founding Maintainers"; foundation is only a "future path". Apache-2.0 | REST checkout-session API (OpenAPI) plus a **Delegated Payment** spec; Stripe **Shared Payment Token** scoped to a merchant and amount | MCP binding (2026-04-17); no A2A binding found | Evolving spec [76][77] |
| **x402** | Coinbase (launched 2025). Spec v2 (December 2025; date from secondary sources) | v2 spec (`specs/x402-specification-v2.md`). Schemes `exact`, `upto`, `batch-settlement` | **x402 Foundation (Linux Foundation)**, launched 2026-04-02. Repo moved to `x402-foundation/x402`. Apache-2.0 | HTTP **402** with `PAYMENT-REQUIRED`; client retries with `PAYMENT-SIGNATURE`; server returns `PAYMENT-RESPONSE`; facilitator `/verify` and `/settle`; usually on-chain stablecoins | `@x402/mcp` package; AP2 sample | Evolving spec [78][79] |
| **Visa Trusted Agent Protocol (TAP)** | Visa with Cloudflare, 2025-10-14 | Reference implementation only (no tags or releases) | Visa (open repo) | **RFC 9421 HTTP Message Signatures** aligned with Web Bot Auth; agent registry of public keys; CDN-side verification | none | Experimental [80][81] |
| **Mastercard Agent Pay** | Mastercard, 2025 | Commercial program (no open spec). Related open draft: **Verifiable Intent** (with Google, 2026-03-05, SD-JWT, "Draft v0.1", contributed to FIDO) | Mastercard / FIDO | Agent registration plus "agentic tokens" (tokenized credentials with programmable controls); Web Bot Auth verification | aligned with AP2/UCP | Commercial / Experimental [82][83] |
| **UCP** (Universal Commerce Protocol) | Google with Shopify, Etsy, Wayfair, Target, Walmart and others; **announced 2026-01-11 (NRF)**. Existence confirmed | Dated tags; latest **v2026-08-25** | "Tech Council"; no foundation. Apache-2.0 | `/.well-known/ucp` manifest; capabilities (checkout, discovery, identity linking, orders) plus extensions; payment handlers; built on AP2 | Native **MCP and A2A bindings**; REST/JSON-RPC | Evolving spec [84][85][86] |
| **ERC-8004** "Trustless Agents" | De Rossi, Crapis, Ellis, Reppel; created 2025-08-13 | **Draft** (Standards Track ERC) | Ethereum EIP process | On-chain **Identity** (ERC-721), **Reputation** and **Validation** registries; agent registration file lists endpoints (A2A/MCP) | discovery/trust layer for A2A/MCP agents | Experimental (Draft) [87] |

**Relevance to local-ai-infra: low.** No payment flows will exist in the base server. Design hooks only:
- Keep the A2A extension mechanism (`A2A-Extensions`) and MCP extension negotiation pass-through so a
  commerce plugin (AP2/UCP) could be added later.
- Never let an agent hold payment credentials. Any payment capability must be a separately authorized MCP
  tool with human-present confirmation via AG-UI interrupts.
- Commerce protocols are a strong prompt-injection target. The policy engine should treat any
  `payment`/`checkout` tool as `destructive` by default.

---

## 19. Comparison matrix

| Protocol | Usage | Transport | Format | Discovery | Security | Governance | Maturity |
|---|---|---|---|---|---|---|---|
| **MCP** (2026-07-28) | Agent/app → tools, resources, prompts | stdio; Streamable HTTP (POST + per-request SSE); HTTP+SSE deprecated | JSON-RPC 2.0; JSON Schema 2020-12 | `server/discover`; MCP Registry (preview, API v0.1); RFC 9728 for auth discovery | OAuth 2.1 resource server, RFC 9728/8707/9207, PKCE, CIMD; Origin check; no token passthrough | AAIF (Linux Foundation) | **Standardized** |
| **A2A** (v1.0.1) | Agent ↔ agent (opaque peers, tasks) | HTTP(S): JSON-RPC, HTTP+JSON/REST, gRPC; SSE streaming; webhooks | Protobuf canonical; JSON (proto3 mapping) | `/.well-known/agent-card.json`, registries, extended card | OpenAPI-like schemes (API key, HTTP, OAuth2, OIDC, mTLS); JWS-signed cards; TLS 1.3 recommended | AAIF (from 2026-08-17); before that LF (2025-06-23) | **Standardized** |
| **ACP** (IBM/BeeAI) | Agent ↔ agent | HTTP REST | JSON, MIME parts | `/agents` | HTTP-level | LF AI & Data, merged into A2A | **Archived/merged** |
| **AG-UI** (1.0) | Agent → user interface | HTTP POST + SSE; HTTP + Protobuf | JSON events (31 types), JSON Patch | n/a (configured endpoint) | delegated to HTTP layer | CopilotKit-led open source | **Evolving spec** |
| **Agent Client Protocol** (v1) | Editor ↔ coding agent | JSON-RPC over stdio (HTTP draft) | JSON-RPC 2.0, MCP-compatible content blocks | agent registry lists in editors | local process trust; `authenticate`; `session/request_permission` | Zed-led open source | **Evolving spec** |
| **NLWeb** | Website → NL/MCP endpoint | HTTP (`/ask`, `/mcp`) | JSON + Schema.org | site URL | HTTP-level | Microsoft repo | **Experimental** |
| **AGNTCY** (SLIM 3.5, OASF 1.1, Dir 1.9) | Agent infra: discovery, identity, messaging | gRPC/HTTP2 (SLIM), WebSocket | Protobuf; OASF JSON | Agent Directory (distributed), OASF records | TLS per hop + MLS E2EE; VC-based badges | Linux Foundation (2025-07-29) | **Evolving spec** |
| **LangChain Agent Protocol** | Agent server API (threads/runs/store) | HTTP REST (+SSE) | JSON (OpenAPI) | `/agents/search` | none specified | LangChain | **Evolving (vendor)** |
| **ANP** (1.2) | Open-internet agent network | HTTPS; JSON-RPC for E2EE IM | JSON / JSON-LD (discovery) | `/.well-known/agent-descriptions`, search agents | did:wba + RFC 9421 signatures; X3DH/Double-Ratchet-like and MLS E2EE | ANP community / W3C CG | **Evolving spec** |
| **Agora** | LLM-negotiated protocols | HTTPS | JSON + hash-identified PDs | optional well-known PD list | none | Academic (Oxford et al.) | **Experimental** |
| **Eclipse LMOS** | Multi-agent platform + protocol | HTTP, WebSocket subprotocol | JSON-LD (W3C WoT TD) | mDNS/DNS-SD, TD directory | DIDs, signed descriptions, OAuth2 | Eclipse Foundation | **Evolving spec (WIP)** |
| **Coral** | Multi-agent threads over MCP | MCP Streamable HTTP | MCP JSON-RPC | Coral server registry | DIDs, multi-party signatures (paper) | Vendor | **Evolving (vendor)** |
| **LOKA** | Ethical/identity framework | n/s | n/s | UAIL | DIDs/VCs, PQC | Paper only | **Experimental** |
| **ACNBP** | Capability negotiation/binding | n/s | n/s | Agent Name Service | signatures, attestation | Paper only | **Experimental** |
| **Pilot** | Agent overlay network | UDP overlay | binary frames | registry, beacon, nameserver | Ed25519/X25519, AES-GCM | Individual I-D (expired) | **Experimental** |
| **FIPA-ACL** | Agent ↔ agent speech acts | any (MTPs: IIOP, HTTP) | ACL string/XML/bit-efficient; SL content | Directory Facilitator (DF) | out of scope | IEEE FIPA (dormant) | **Standardized (dormant)** |
| **KQML** | Agent ↔ agent speech acts | any | s-expressions | facilitators | none | DARPA KSE (historical) | **Archived** |
| **AP2** | Agent payments (mandates) | A2A / MCP | VCs (signed mandates) | via A2A | VC signatures | FIDO Alliance (2026-04-29) | **Evolving spec** |
| **ACP (commerce)** | Agent checkout | HTTPS REST; MCP binding | JSON (OpenAPI) | merchant feeds | Shared Payment Token, delegated payment | OpenAI + Stripe | **Evolving spec (beta)** |
| **x402** | HTTP-native payments | HTTP 402 | JSON in base64 headers | 402 challenge | signed payment payloads, facilitator | x402 Foundation (LF) | **Evolving spec** |
| **Visa TAP** | Agent verification for merchants | HTTP | RFC 9421 signatures | key registry | Web Bot Auth | Visa | **Experimental** |
| **UCP** | Commerce capabilities | REST, JSON-RPC, MCP, A2A | JSON | `/.well-known/ucp` | AP2 mandates, OAuth identity linking | Google + partners (Tech Council) | **Evolving spec** |
| **ERC-8004** | On-chain agent identity/reputation | Ethereum | Solidity / registration JSON | on-chain registry | on-chain attestations | Ethereum ERC (Draft) | **Experimental** |

(n/s = not specified in the source.)

---

## 20. Proposed interoperability architecture for local-ai-infra

### 20.1 Design goals

1. **Local-first, closed by default.** Every protocol listener binds to `127.0.0.1`/`::1` or a Unix domain
   socket. Remote exposure is an explicit opt-in that requires TLS and authentication.
2. **One protocol per relation.**
   - **MCP** for agent → tools.
   - **A2A** for agent ↔ agent.
   - **AG-UI** for agent → UI.
   - Optional: **Agent Client Protocol** for IDEs and an **OpenAI-compatible API** for inference.
3. **Explicit trust boundaries** with a single **Policy Decision Point (PDP)** consulted by each **Policy
   Enforcement Point (PEP)**: the MCP gateway, the A2A ingress, the A2A egress and the AG-UI endpoint.
4. **No ambient authority.**
   - Tokens are audience-bound per hop (RFC 8707). No token passthrough, following MCP [13] and applied
     equally to A2A.
   - Each MCP server and each remote agent gets distinct credentials.
5. **Version agility.** MCP `2026-07-28`, with fallback to `2025-11-25`/`2025-06-18`; A2A `1.0`, with
   optional `0.3`; AG-UI `1.0`.

### 20.2 Component and trust-boundary view

```mermaid
flowchart TB
  subgraph TB0["Trust zone 0: user"]
    UI["Web UI / CLI<br/>(AG-UI client)"]
    IDE["Editor<br/>(Agent Client Protocol client)"]
  end

  subgraph TB1["Trust zone 1: local-ai-infra core (single host, systemd units)"]
    AGUI["AG-UI endpoint<br/>POST /agui (SSE)"]
    ACPZ["Agent Client Protocol adapter<br/>(stdio)"]
    RT["Agent runtime / orchestrator"]
    INF["Inference engine<br/>OpenAI-compatible API<br/>(127.0.0.1 or UDS)"]
    PDP["Policy engine (PDP)<br/>tool/agent allow-lists, scopes,<br/>HITL rules, rate limits"]
    AUD["Audit log<br/>(append-only, OTel traces)"]
    VAULT["Secret store<br/>(per-server credentials)"]
    MGW["MCP gateway / host<br/>(MCP client side, PEP)"]
    A2AIN["A2A server ingress (PEP)<br/>/.well-known/agent-card.json<br/>JSON-RPC + HTTP+JSON"]
    A2AOUT["A2A client egress (PEP)<br/>allow-listed peers"]
  end

  subgraph TB2["Trust zone 2: local tool sandboxes"]
    MS1["MCP server (stdio)<br/>bubblewrap / container"]
    MS2["MCP server (Streamable HTTP)<br/>UDS or 127.0.0.1"]
  end

  subgraph TB3["Trust zone 3: remote / third-party"]
    RMS["Remote MCP servers<br/>(OAuth 2.1 RS)"]
    RAG["Remote A2A agents"]
    AS["Authorization servers<br/>(IdP)"]
  end

  UI -- "HTTPS/loopback + session token" --> AGUI
  IDE -- stdio --> ACPZ
  AGUI --> RT
  ACPZ --> RT
  RT --> INF
  RT --> MGW
  RT --> A2AOUT
  A2AIN --> RT
  MGW -- stdio --> MS1
  MGW -- "Streamable HTTP" --> MS2
  MGW -- "HTTPS + OAuth 2.1 (aud=server)" --> RMS
  A2AOUT -- "HTTPS + OAuth2/mTLS" --> RAG
  RAG -- "HTTPS (opt-in exposure)" --> A2AIN
  MGW -. consult .-> PDP
  A2AIN -. consult .-> PDP
  A2AOUT -. consult .-> PDP
  AGUI -. consult .-> PDP
  MGW -. creds .-> VAULT
  A2AOUT -. creds .-> VAULT
  MGW -. events .-> AUD
  A2AIN -. events .-> AUD
  A2AOUT -. events .-> AUD
  RMS -. "RFC 9728 discovery" .-> AS
```

### 20.3 Identity model

| Principal | Identity mechanism | Notes |
|---|---|---|
| Local human user | OS user (`SO_PEERCRED` on UDS) or local login → short-lived session token (cookie `__Host-`, `SameSite=Strict`) for the AG-UI UI | No passwords sent to agents |
| Agent runtime instance | Service identity: a per-host Ed25519 key, used to **sign our own A2A Agent Card** (JWS/JCS, `kid`) | Optional `did:web`/`did:wba` publication if exposed publicly ([53]) |
| Local MCP servers | Identified by **pinned configuration**: command, args, binary hash, and the hash of the `tools/list` schema (Agora-style hash pinning) | `serverInfo` is self-reported, and the spec says not to trust it [6] |
| Remote MCP servers | Canonical resource URI (RFC 8707) + TLS; tokens audience-bound | Client registered via **CIMD** (`client_id` = HTTPS URL we host) or pre-registration; DCR only as a deprecated fallback [13] |
| Remote A2A agents | TLS server identity + **verified signed Agent Card** (`kid` allow-list) | Unsigned cards are allowed only in "LAN/dev" policy mode |
| Inbound A2A callers | OAuth2 bearer (JWT, `aud` = our A2A URL) or mTLS client certs, declared in our Agent Card `securitySchemes` | Tenant routing via `AgentInterface.tenant` if multi-user |

### 20.4 Authorization policies (PDP rules, examples)

1. **MCP tool calls**
   - Default deny.
   - Allow-list per agent profile: `(agent_profile, server_id, tool_name) → {allow, allow_with_confirmation, deny}`.
   - Tools whose annotations say `destructiveHint: true` or `openWorldHint: true` *and* all unannotated
     tools default to `allow_with_confirmation` (AG-UI interrupt). The annotations are hints only, so they
     can raise the requirement but never lower it.
   - The gateway enforces policy on the **`Mcp-Method`/`Mcp-Name` headers** *and* re-validates them against
     the body. This matches the spec's `HeaderMismatch` rule [7].
2. **Tool-schema pinning**
   - If a server's `tools/list` hash changes, the server's tools are quarantined until the user re-approves.
     This mitigates tool poisoning and rug-pulls.
3. **Data-flow (taint) rule**
   - Content from `openWorld` tools or remote A2A artifacts is marked *untrusted*.
   - A run that has ingested untrusted content cannot call `destructive` tools or A2A egress without a
     confirmation interrupt. This is a "lethal trifecta" mitigation: private data + untrusted content +
     exfiltration channel.
4. **A2A ingress**
   - Authenticated caller → allowed skills (`AgentSkill.id`) → max task duration and token budget.
   - `pushNotificationConfig` URLs are validated with the same SSRF rules as MCP OAuth discovery: HTTPS
     only, no RFC 1918/loopback/link-local, DNS pinning [11].
5. **A2A egress**
   - Allow-listed peer origins only.
   - Per-peer OAuth client credentials from the vault.
   - **Never forward** the user's inbound token. Mint per-hop tokens (RFC 8693 token exchange where the
     IdP supports it).
6. **AG-UI**
   - Same-origin only, with CSRF tokens.
   - Frontend tools are allow-listed per UI build.
   - `STATE_DELTA` patches from the agent are applied only to the agent-owned state subtree.
7. **MRTR `requestState` and A2A task IDs**
   - Our MCP servers protect `requestState` with AEAD, bound to principal + TTL + method digest [12].
   - Our A2A server binds `taskId`/`contextId` to the authenticated principal (cf. "state handle
     hijacking" [11]).
8. **Network**
   - Streamable HTTP and A2A listeners validate `Origin` and reject invalid ones with 403 (DNS-rebinding
     defense [7]).
   - Listeners default to UDS with filesystem permissions. TCP is used only for UI/LAN.

### 20.5 Flow 1: user → UI → agent → MCP tool (with HITL)

```mermaid
sequenceDiagram
  autonumber
  participant U as User (browser)
  participant G as AG-UI endpoint
  participant R as Agent runtime
  participant P as Policy engine
  participant M as MCP gateway
  participant S as MCP server (sandboxed)
  participant L as Local LLM

  U->>G: POST /agui RunAgentInput {threadId, runId, messages}
  G-->>U: SSE RUN_STARTED
  R->>L: chat completion (tools = filtered tools/list)
  L-->>R: tool_call delete_file(path)
  R->>P: authorize(profile, server=fs, tool=delete_file)
  P-->>R: allow_with_confirmation
  G-->>U: SSE TOOL_CALL_START/ARGS/END, RUN_FINISHED outcome=interrupt(reason=confirmation)
  U->>G: POST /agui RunAgentInput {resume:[{interruptId, status:"resolved"}]}
  R->>M: tools/call delete_file
  M->>S: POST /mcp (Mcp-Method: tools/call, Mcp-Name: delete_file, MCP-Protocol-Version: 2026-07-28)
  S-->>M: result {resultType:"complete", content:[…]}
  M-->>R: result (+ audit event)
  G-->>U: SSE TOOL_CALL_RESULT, TEXT_MESSAGE_*, RUN_FINISHED outcome=success
```

### 20.6 Flow 2: local agent delegates to a remote A2A agent

```mermaid
sequenceDiagram
  autonumber
  participant R as Agent runtime
  participant P as Policy engine
  participant E as A2A egress
  participant V as Vault / IdP
  participant X as Remote A2A agent

  R->>P: may delegate skill "translate" to peer X?
  P-->>R: allow (peer allow-listed, data class = internal)
  E->>X: GET /.well-known/agent-card.json
  X-->>E: AgentCard (+ JWS signatures)
  E->>E: verify JWS (kid allow-list), check supportedInterfaces / protocolVersion 1.0
  E->>V: obtain token (client_credentials or token exchange, aud = X interface URL)
  V-->>E: access token (audience-bound)
  E->>X: SendStreamingMessage (A2A-Version: 1.0, Bearer token)
  X-->>E: SSE statusUpdate WORKING
  X-->>E: SSE statusUpdate INPUT_REQUIRED (needs glossary)
  E-->>R: surface interrupt (policy: may auto-answer from local resource?)
  R->>E: SendMessage (same taskId, parts=[data])
  X-->>E: SSE artifactUpdate + statusUpdate COMPLETED
  E-->>R: artifacts (tainted = remote) → audit
```

### 20.7 Flow 3: remote agent calls a local agent (opt-in exposure)

1. The remote caller fetches `/.well-known/agent-card.json`, which is signed by our host key.
2. It obtains a token from the IdP declared in `securitySchemes` (OAuth2 or OIDC), with `aud` set to our A2A
   interface URL.
3. **A2A ingress PEP** checks, in order:
   - TLS, `Origin` if present, and the JWT (`iss`, `aud`, `exp`, scopes);
   - tenant mapping;
   - the skill allow-list;
   - rate and budget limits.
4. The task runs under a **restricted agent profile**: no destructive MCP tools, no egress, unless the
   policy grants them.
5. `INPUT_REQUIRED` can be bridged to the local user via AG-UI interrupts when a human is present.
   `AUTH_REQUIRED` is never satisfied in-band.

### 20.8 Implementation notes and phasing

| Phase | Deliverable | Protocol versions |
|---|---|---|
| P1 | MCP host/gateway: stdio + Streamable HTTP client; policy engine; audit; AG-UI SSE endpoint | MCP 2026-07-28 + 2025-11-25 fallback; AG-UI 1.0 |
| P2 | A2A server (JSON-RPC + HTTP+JSON) and client; signed Agent Card; push notifications disabled by default | A2A 1.0 (0.3 read-compat optional) |
| P3 | Remote MCP OAuth 2.1 (CIMD, RFC 9728/8707/9207); A2A OAuth2/mTLS; LAN discovery via mDNS/DNS-SD advertising Agent Card URLs (LMOS-inspired) | — |
| P4 (optional) | Agent Client Protocol adapter; MCP Registry consumption with allow-list; SLIM transport evaluation | ACP v1 |

**SDK choices** (versions verified 2026-12-15, see 3.12 and 4.9):
- Python: `mcp` v2.x and `a2a-sdk` (`a2aproject/a2a-python` v1.4.x).
- TypeScript (if the UI/gateway is in Node): `@modelcontextprotocol/server`/`client` 2.5.x.
- AG-UI: `@ag-ui/core` 1.0.x and `ag-ui-protocol` 1.0.x.

---

## 21. Open questions and risks

1. **MCP era split.** Many deployed servers will speak only `2025-11-25` or earlier for some time. Dual-era
   support doubles the test matrix. Track deprecation removals (earliest mid-2027 under the 12-month policy).
2. **A2A 0.3 ↔ 1.0 break.** Method names, enum spellings and Part shape all changed. Decide whether 0.3 peers
   are in scope.
3. **Error-code collision.** A2A uses `-32001..-32009` and MCP's legacy range is `-32000..-32019`, so the
   same numbers mean different things. The gateway must translate, never forward, error codes.
4. **Identity gap.** Neither MCP nor A2A core defines a portable agent identity. Signed Agent Cards plus
   did:wba/did:web are the pragmatic option, and AGNTCY identity or ERC-8004 are heavier alternatives.
5. **Prompt injection** via tool descriptions, resources and remote artifacts remains unsolved at the
   protocol level. Mitigation is architectural (section 20.4).
6. **Unverified items to recheck before implementation**:
   - C#, Ruby, Java, Swift, PHP and Kotlin MCP SDK latest versions.
   - A2A JS/Java/Go/.NET SDK versions.
   - The exact JSON shape of A2A `securityRequirements`.
   - A2A 0.2.x well-known path (`agent.json`).
   - AG-UI launch date.
   - AP2 mandate renaming.
   - x402 launch and v2 dates (secondary sources only).
   - NLWeb license.
   - LMOS arc/runtime release years.
   - Coral on-chain payments.
   - Whether ANP uses HPKE (not found in 1.2).

---

## Sources

All sources were accessed **2026-12-15**. Type: Spec = normative specification; Repo = source repository or
release page; Paper = arXiv/academic; PR = press release or official announcement; Doc = official
documentation; Std = standards-body document.

| # | Org / author | Title | URL | Type | Published |
|---|---|---|---|---|---|
| 1 | MCP project (AAIF/LF) | Versioning | https://modelcontextprotocol.io/specification/versioning | Spec | living |
| 2 | MCP project | Key Changes (2026-07-28 changelog) | https://modelcontextprotocol.io/specification/2026-07-28/changelog | Spec | 2026-07-28 |
| 3 | Anthropic | Introducing the Model Context Protocol | https://www.anthropic.com/news/model-context-protocol | PR | 2024-11-25 |
| 4 | MCP project | The 2026-07-28 Specification (blog) | https://blog.modelcontextprotocol.io/posts/2026-07-28/ | PR | 2026-07-28 |
| 5 | MCP project | Releases, modelcontextprotocol/modelcontextprotocol | https://github.com/modelcontextprotocol/modelcontextprotocol/releases | Repo | 2026-07-28 (latest) |
| 6 | MCP project | Base Protocol Overview (2026-07-28) | https://modelcontextprotocol.io/specification/2026-07-28/basic | Spec | 2026-07-28 |
| 7 | MCP project | Streamable HTTP transport (2026-07-28) | https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http | Spec | 2026-07-28 |
| 8 | MCP project | MCP Authorization Extensions (ext-auth) | https://github.com/modelcontextprotocol/ext-auth | Repo | — |
| 9 | MCP project | Discovery (`server/discover`) | https://modelcontextprotocol.io/specification/2026-07-28/server/discover | Spec | 2026-07-28 |
| 10 | Linux Foundation | Linux Foundation Announces the Formation of the Agentic AI Foundation | https://www.linuxfoundation.org/press/linux-foundation-announces-the-formation-of-the-agentic-ai-foundation | PR | 2025-12-09 |
| 11 | MCP project | Security Best Practices (2026-07-28) | https://modelcontextprotocol.io/specification/2026-07-28/basic/security_best_practices | Spec/Doc | 2026-07-28 |
| 12 | MCP project | Multi Round-Trip Requests | https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr | Spec | 2026-07-28 |
| 13 | MCP project | Authorization (2026-07-28) | https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization | Spec | 2026-07-28 |
| 14 | MCP project | SDKs | https://modelcontextprotocol.io/docs/sdk | Doc | living |
| 15 | MCP project | SDK release pages: python-sdk, typescript-sdk, go-sdk, rust-sdk | https://github.com/modelcontextprotocol/python-sdk/releases ; https://github.com/modelcontextprotocol/typescript-sdk/releases ; https://github.com/modelcontextprotocol/go-sdk/releases ; https://github.com/modelcontextprotocol/rust-sdk/releases | Repo | 2026 (various) |
| 16 | MCP project | MCP Registry | https://github.com/modelcontextprotocol/registry | Repo | preview 2025-09-08 |
| 17 | Linux Foundation | Agentic AI Foundation Surpasses 300 Members in Less Than One Year | https://www.linuxfoundation.org/press/agentic-ai-foundation-surpasses-300-members-in-less-than-one-year | PR | 2026-10-22 |
| 18 | A2A project | Agent2Agent (A2A) Protocol Specification (latest, v1.0) | https://a2a-protocol.org/latest/specification/ | Spec | 2026 |
| 19 | A2A project | A2A Specification v0.3.0 | https://a2a-protocol.org/v0.3.0/specification/ | Spec | 2025-07-30 |
| 20 | A2A project | Releases, a2aproject/A2A | https://github.com/a2aproject/A2A/releases | Repo | v1.0.1 2026-05-28 |
| 21 | A2A project | a2a.proto | https://github.com/a2aproject/A2A/blob/main/specification/a2a.proto | Spec | 2026 |
| 22 | Agentic AI Foundation | A2A joins AAIF | https://aaif.io/blog/a2a-joins-aaif | PR | 2026-08-17 |
| 23 | Linux Foundation | Linux Foundation Launches the Agent2Agent Protocol Project… | https://www.linuxfoundation.org/press/linux-foundation-launches-the-agent2agent-protocol-project-to-enable-secure-intelligent-communication-between-ai-agents | PR | 2025-06-23 |
| 24 | Linux Foundation | A2A Protocol Surpasses 150 Organizations… | https://www.linuxfoundation.org/press/a2a-protocol-surpasses-150-organizations-lands-in-major-cloud-platforms-and-sees-enterprise-production-use-in-first-year | PR | 2026-04-09 |
| 25 | A2A project | Releases, a2aproject/a2a-python | https://github.com/a2aproject/a2a-python/releases | Repo | v1.4.1 2026-12-08 |
| 26 | LF AI & Data (K. Blair, T. Segal) | ACP Joins Forces with A2A Under the Linux Foundation's LF AI & Data | https://lfaidata.foundation/communityblog/2025/08/29/acp-joins-forces-with-a2a-under-the-linux-foundations-lf-ai-data/ | PR | 2025-08-29 |
| 27 | IBM / BeeAI | ACP OpenAPI specification | https://github.com/i-am-bee/acp/blob/main/docs/spec/openapi.yaml | Spec | 2025 |
| 28 | IBM / BeeAI | ACP Joins Forces with A2A (GitHub Discussion #5) and archived repo | https://github.com/orgs/i-am-bee/discussions/5 ; https://github.com/i-am-bee/acp | Repo | 2025-08-25 / archived 2025-08-27 |
| 29 | CopilotKit / AG-UI | ag-ui-protocol/ag-ui (README) | https://github.com/ag-ui-protocol/ag-ui | Repo | — |
| 30 | AG-UI | AG-UI 1.0 schema; Events; Types; Interrupts; Tools docs | https://raw.githubusercontent.com/ag-ui-protocol/ag-ui/main/spec/1.0/schema.json ; https://docs.ag-ui.com/concepts/events ; https://docs.ag-ui.com/sdk/js/core/types ; https://docs.ag-ui.com/concepts/interrupts ; https://docs.ag-ui.com/concepts/tools | Spec/Doc | 2026 |
| 31 | Zed Industries | Bring Your Own Agent to Zed | https://zed.dev/blog/bring-your-own-agent-to-zed | PR | 2025-08-27 |
| 32 | Agent Client Protocol | Protocol overview; Agents; Clients | https://agentclientprotocol.com/protocol/overview ; https://agentclientprotocol.com/overview/agents ; https://agentclientprotocol.com/overview/clients | Spec/Doc | living |
| 33 | Agent Client Protocol | Transports | https://agentclientprotocol.com/protocol/transports | Spec | living |
| 34 | Agent Client Protocol | Initialization | https://agentclientprotocol.com/protocol/initialization | Spec | living |
| 35 | Agent Client Protocol | @agentclientprotocol/sdk (npm) | https://registry.npmjs.org/@agentclientprotocol/sdk/latest | Repo | 2.15.0 |
| 36 | Agent Client Protocol | Content | https://agentclientprotocol.com/protocol/content | Spec | living |
| 37 | Microsoft | Introducing NLWeb: Bringing conversational interfaces directly to the web | https://news.microsoft.com/source/features/company-news/introducing-nlweb-bringing-conversational-interfaces-directly-to-the-web/ | PR | 2025-05-19 |
| 38 | Microsoft | microsoft/NLWeb (README, REST API doc) | https://github.com/microsoft/NLWeb ; https://github.com/microsoft/NLWeb/blob/main/docs/nlweb-rest-api.md | Repo | — |
| 39 | Cisco Outshift | AGNTCY donated to the Linux Foundation | https://outshift.cisco.com/blog/agntcy-donated-to-linux-foundation | PR | 2025 (updated 2025-12-23) |
| 40 | Linux Foundation | Linux Foundation Welcomes the AGNTCY Project… | https://www.linuxfoundation.org/press/linux-foundation-welcomes-the-agntcy-project-to-standardize-open-multi-agent-system-infrastructure-and-break-down-ai-agent-silos | PR | 2025-07-29 |
| 41 | AGNTCY | agntcy/oasf (releases) | https://github.com/agntcy/oasf | Repo | v1.1.0 2026-07-10 |
| 42 | AGNTCY | agntcy/dir (releases) | https://github.com/agntcy/dir | Repo | v1.9.2 2026-11-25 |
| 43 | AGNTCY | agntcy/slim (releases) | https://github.com/agntcy/slim | Repo | v3.5.2 2026-11-26 |
| 44 | IETF (Muscariello et al.) | draft-mpsb-agntcy-slim-03 | https://datatracker.ietf.org/doc/draft-mpsb-agntcy-slim/ | Std (I-D) | 2026-11-02 |
| 45 | AGNTCY | agntcy/identity | https://github.com/agntcy/identity | Repo | — |
| 46 | AGNTCY | agntcy/acp-spec (OpenAPI, archived) | https://github.com/agntcy/acp-spec | Repo | archived 2026-04-11 |
| 47 | LangChain | langchain-ai/agent-protocol | https://github.com/langchain-ai/agent-protocol | Repo | — |
| 48 | AI Engineer Foundation / AGI Inc | agent-protocol | https://github.com/agi-inc/agent-protocol | Repo | inactive since 2024 |
| 49 | ANP community | AgentNetworkProtocol (spec repo) | https://github.com/agent-network-protocol/AgentNetworkProtocol | Spec/Repo | ANP 1.2 |
| 50 | G. Chang et al. | Agent Network Protocol Technical White Paper (arXiv:2508.00007) | https://arxiv.org/abs/2508.00007 | Paper | 2025-07-18 |
| 51 | W3C | AI Agent Protocol Community Group | https://www.w3.org/groups/cg/agentprotocol | Std (CG) | 2025-05-08 |
| 52 | ANP community | AgentConnect | https://github.com/agent-network-protocol/AgentConnect | Repo | 1.0.5 |
| 53 | ANP community | did:wba Method Design Specification (ANP-03) | https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/03-did-wba-method-design-specification.md | Spec | v1.2 |
| 54 | ANP community | ANP Agent Discovery Protocol Specification (ANP-08) | https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/08-ANP-Agent-Discovery-Protocol-Specification.md | Spec | v1.2 |
| 55 | ANP community | ANP End-to-End Instant Messaging Protocol (ANP-09) | https://github.com/agent-network-protocol/AgentNetworkProtocol/blob/main/09-ANP-end-to-end-instant-messaging-protocol-specification.md | Spec | v1.2 |
| 56 | S. Marro et al. (Oxford) | A Scalable Communication Protocol for Networks of Large Language Models (arXiv:2410.11905) | https://arxiv.org/abs/2410.11905 | Paper | 2024-10-14 |
| 57 | Agora project | agora-protocol/python | https://github.com/agora-protocol/python | Repo | — |
| 58 | Eclipse Foundation | Eclipse LMOS project | https://projects.eclipse.org/projects/technology.lmos | Doc | proposal 2024-10-31 |
| 59 | Eclipse Foundation | ADL announcement | https://newsroom.eclipse.org/node/43002 | PR | 2025-10-28 |
| 60 | Eclipse LMOS | eclipse-lmos GitHub org | https://github.com/eclipse-lmos | Repo | 2026 |
| 61 | Eclipse LMOS | LMOS Protocol: Introduction | https://eclipse.dev/lmos/docs/lmos_protocol/introduction/ | Spec (WIP) | living |
| 62 | Eclipse LMOS | LMOS Protocol: Agent Description; Discovery | https://eclipse.dev/lmos/docs/lmos_protocol/agent_description/ ; https://eclipse.dev/lmos/docs/lmos_protocol/discovery/ | Spec (WIP) | living |
| 63 | R. J. Georgio et al. | Coral Protocol: Open Infrastructure Connecting The Internet of Agents (arXiv:2505.00749) | https://arxiv.org/abs/2505.00749 | Paper | 2025-04-30 (v2 2025-07-17) |
| 64 | Coral Protocol | coral-server releases | https://github.com/Coral-Protocol/coral-server/releases | Repo | v1.5.0 2026-10-12 |
| 65 | Coral Protocol | CoralOS docs: Payments | https://docs.coralos.ai/concepts/payments | Doc | living |
| 66 | R. Ranjan, S. Gupta, S. N. Singh | LOKA Protocol: A Decentralized Framework for Trustworthy and Ethical AI Agent Ecosystems (arXiv:2504.10915) | https://arxiv.org/abs/2504.10915 | Paper | 2025-04-15 (v2 2025-04-22) |
| 67 | K. Huang, A. Sheriff, V. S. Narajala, I. Habler | Agent Capability Negotiation and Binding Protocol (ACNBP) (arXiv:2506.13590) | https://arxiv.org/abs/2506.13590 | Paper | 2025-06-16 |
| 68 | C. Teodor (Vulture Labs) | Pilot Protocol: An Overlay Network for Autonomous Agent Communication (draft-teodor-pilot-protocol-01) | https://datatracker.ietf.org/doc/draft-teodor-pilot-protocol/ | Std (individual I-D, expired) | 2026-04-06 |
| 69 | TeoSlayer | pilotprotocol | https://github.com/TeoSlayer/pilotprotocol | Repo | — |
| 70 | T. Finin, R. Fritzson, D. McKay, R. McEntire | KQML as an Agent Communication Language (CIKM '94) | https://research.cs.umbc.edu/kqml/papers/kqmlacl.pdf | Paper | 1994 |
| 71 | FIPA | FIPA home page (IEEE acceptance) | http://www.fipa.org/ | Std body | 2005 |
| 72 | FIPA | SC00061G FIPA ACL Message Structure Specification | http://www.fipa.org/specs/fipa00061/SC00061G.html | Std | 2002-12-03 |
| 73 | FIPA | SC00037J FIPA Communicative Act Library Specification | http://www.fipa.org/specs/fipa00037/SC00037J.html | Std | 2002-12-03 |
| 74 | Google | AP2 repository and CHANGELOG | https://github.com/google-agentic-commerce/AP2 ; https://github.com/google-agentic-commerce/AP2/blob/main/CHANGELOG.md | Repo | 0.1.0 2025-09-16; 0.2.0 2026-04-28 |
| 75 | FIDO Alliance | Google donates Agent Payments Protocol to FIDO Alliance | https://fidoalliance.org/google-donates-agent-payments-protocol-to-fido-alliance/ | PR | 2026-04-29 |
| 76 | OpenAI / Stripe | agentic-commerce-protocol repository | https://github.com/agentic-commerce-protocol/agentic-commerce-protocol | Spec/Repo | latest 2026-04-17 |
| 77 | OpenAI; Stripe | Buy it in ChatGPT; Stripe + OpenAI Instant Checkout | https://openai.com/index/buy-it-in-chatgpt/ ; https://stripe.com/newsroom/news/stripe-openai-instant-checkout | PR | 2025-09-29 |
| 78 | x402 Foundation / Coinbase | x402 repository and specs | https://github.com/x402-foundation/x402 ; https://github.com/coinbase/x402 | Spec/Repo | v2 |
| 79 | Linux Foundation | Linux Foundation is launching the x402 Foundation… | https://www.linuxfoundation.org/press/linux-foundation-is-launching-the-x402-foundation-and-welcoming-the-contribution-of-the-x402-protocol | PR | 2026-04-02 |
| 80 | Visa | Visa Trusted Agent Protocol press release | https://usa.visa.com/about-visa/newsroom/press-releases.releaseId.21716.html | PR | 2025-10-14 |
| 81 | Visa | visa/trusted-agent-protocol | https://github.com/visa/trusted-agent-protocol | Repo | — |
| 82 | Mastercard | Agentic commerce framework (Agent Pay) | https://www.mastercard.com/global/en/news-and-trends/stories/2025/agentic-commerce-framework.html | PR | 2025 |
| 83 | Mastercard | Verifiable Intent; agent-intent/verifiable-intent | https://www.mastercard.com/global/en/news-and-trends/stories/2026/verifiable-intent.html ; https://github.com/agent-intent/verifiable-intent | PR/Repo | 2026-03-05 |
| 84 | Google | Under the hood: Universal Commerce Protocol (UCP) | https://developers.googleblog.com/under-the-hood-universal-commerce-protocol-ucp/ | PR | 2026-01-11 |
| 85 | UCP Authors | ucp.dev | https://ucp.dev | Spec | living |
| 86 | UCP Authors | Universal-Commerce-Protocol/ucp releases | https://github.com/Universal-Commerce-Protocol/ucp/releases | Repo | v2026-08-25 |
| 87 | M. De Rossi, D. Crapis, J. Ellis, E. Reppel | ERC-8004: Trustless Agents | https://eips.ethereum.org/EIPS/eip-8004 | Std (ERC Draft) | 2025-08-13 |
