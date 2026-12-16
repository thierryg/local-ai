# The modern AI ecosystem: the tech stack around a model

| | |
|---|---|
| Scope | The software categories that surround a model in a real application (model serving, agent frameworks and platforms, RAG, embeddings, vector databases, memory, MCP, guardrails, observability and evaluation, automation): what each solves, how data flows through it, how the pieces combine, how to choose, the risks, and what a self-hosted user adds on top of local-ai-infra |
| Audience | Developers and operators who want to build an application on the local server, and anyone trying to make sense of an "AI stack" infographic |
| Checked | 2026-12-16 (licenses read from each repository's license file or GitHub metadata on that date; ownership changes from the vendors' own announcements; see [Sources](#sources); points that could not be verified are marked **(unverified)**) |
| Related | [llm-anatomy.md §12–13](llm-anatomy.md#12-embeddings-rag-and-reranking) (RAG, tool calling) · [agent-protocols.md](agent-protocols.md) (MCP, A2A, ACP, AG-UI in detail) · [ai-landscape.md](ai-landscape.md) · [glossary.md](glossary.md) · [api-gateways.md](../research/api-gateways.md) |

Product names below are **examples** taken from a widely shared "AI tech stack" infographic,
not recommendations. The market moves fast: several products changed owner, license or status
in 2025–2026 (noted where verified). Versions are deliberately not quoted. Always read the
current license file and documentation before adopting a component.

## 1. The stack at a glance

A model alone answers one prompt. An application adds layers around it: something to decide
what to do (agent), something to find facts (retrieval), somewhere to keep state (memory),
connectors to act (tools, MCP), filters on the way in and out (guardrails), and a way to see
what happened (observability). Workflow automation sits outside and triggers the whole thing.

```mermaid
flowchart TB
    subgraph TRIG["Triggers and automation (§13)"]
        UI["Chat UI, app, API client"]
        AUTO["n8n, Temporal, Airflow,<br/>Zapier, Power Automate"]
    end
    subgraph SAFE["Guardrails (§11)"]
        GIN["Input checks<br/>injection, PII, topic"]
        GOUT["Output checks<br/>PII, toxicity, schema"]
    end
    subgraph AGENT["Agent layer (§4, §5)"]
        LOOP["Agent loop or graph<br/>LangGraph, CrewAI, Agent Framework,<br/>PydanticAI, OpenAI Agents SDK"]
    end
    subgraph KNOW["Knowledge layer (§6, §7, §8, §9)"]
        RAG["RAG pipeline<br/>LlamaIndex, Haystack, LangChain"]
        EMB["Embedding model"]
        VDB[("Vector database<br/>Qdrant, pgvector, Milvus")]
        MEM[("Memory store<br/>Mem0, Letta, Graphiti")]
    end
    subgraph TOOLS["Tool layer (§10)"]
        MCP["MCP servers<br/>filesystem, GitHub, database"]
    end
    subgraph MODEL["Model layer (§3)"]
        LLM["LLM behind an API<br/>local-ai-infra: llama.cpp, vLLM, Ollama"]
    end
    subgraph OBS["Observability and evaluation (§12)"]
        TRACE["Traces, costs, evals<br/>Langfuse, Phoenix, Ragas, Promptfoo"]
    end

    UI --> GIN
    AUTO --> GIN
    GIN --> LOOP
    LOOP --> RAG
    RAG --> EMB
    EMB --> VDB
    LOOP --> MEM
    LOOP --> MCP
    LOOP --> LLM
    LOOP --> GOUT
    GOUT --> UI
    LOOP -.-> TRACE
    LLM -.-> TRACE
```

| Layer | Category | Question it answers | Section |
|---|---|---|---|
| Model | LLM providers and serving | Which model generates the text, and where does it run? | [§3](#3-llms-and-model-serving) |
| Agent | Agentic frameworks | How does the model loop over steps and tools? | [§4](#4-agentic-ai-frameworks) |
| Agent | Agent platforms and SDKs | Who hosts and runs the agent loop? | [§5](#5-agent-platforms-and-sdks) |
| Knowledge | RAG frameworks and ingestion | How do my documents get into the prompt? | [§6](#6-rag-frameworks-and-document-ingestion) |
| Knowledge | Embedding models | How is text turned into comparable vectors? | [§7](#7-embedding-models-and-services) |
| Knowledge | Vector databases | Where are those vectors stored and searched? | [§8](#8-vector-databases) |
| Knowledge | Memory | What does the application remember between turns and sessions? | [§9](#9-memory) |
| Tools | MCP ecosystem | How does the agent reach files, APIs and databases in a standard way? | [§10](#10-the-mcp-ecosystem) |
| Cross-cutting | Security and guardrails | What must never go in or come out? | [§11](#11-ai-security-and-guardrails) |
| Cross-cutting | Observability and evaluation | What happened, what did it cost, is it good? | [§12](#12-observability-and-evaluation) |
| Outside | Automation and orchestration | What starts the work, retries it and connects it to business systems? | [§13](#13-automation-and-workflow-orchestration) |

Many products span several boxes: LangChain is a RAG toolkit and an agent library; Redis and
PostgreSQL are both vector stores and memory stores; LangSmith and Langfuse do tracing and
evaluation. The categories describe **roles**, not products.

## 2. One request, end to end

A user asks an internal assistant: "Summarize the open incidents for service X and file a
ticket for the worst one." The sequence below shows which component does what. Not every
application has every step; §14 explains when a step is worth adding.

```mermaid
sequenceDiagram
    autonumber
    participant U as User / UI
    participant G as Guardrails
    participant A as Agent framework
    participant M as Memory store
    participant E as Embedding model
    participant V as Vector database
    participant L as LLM (local-ai-infra)
    participant T as MCP server (tools)
    participant O as Observability
    U->>G: question
    G->>G: input checks (injection, PII, policy)
    G->>A: sanitized question
    A->>M: load user profile and past facts
    M-->>A: relevant memories
    A->>E: embed the question
    E-->>A: query vector
    A->>V: nearest-neighbor search with filters
    V-->>A: top passages (runbooks, incident notes)
    A->>L: prompt = instructions + memories + passages + tool list
    L-->>A: tool call list_incidents(service=X)
    A->>T: tools/call list_incidents
    T-->>A: incident data
    A->>L: tool result
    L-->>A: tool call create_ticket(...)
    A->>U: ask approval for a write action
    U-->>A: approved
    A->>T: tools/call create_ticket
    T-->>A: ticket id
    A->>L: tool result
    L-->>A: final answer with citations
    A->>M: store new facts (summary, preferences)
    A->>G: draft answer
    G->>G: output checks (PII, policy, format)
    G-->>U: answer
    A-->>O: spans: retrieval, each LLM call, each tool call, tokens, latency
```

Points worth noting:

- The **LLM never calls a tool or a database itself**: it emits a structured tool call; the
  agent executes it ([llm-anatomy.md §13](llm-anatomy.md#13-tool-calling-and-structured-output)).
- **Embedding and generation are two different models.** In a local deployment both can be
  served by the same server through `/v1/embeddings` and `/v1/chat/completions`.
- **Human approval** (steps 16–17) for write actions is a design choice of the agent, not a
  protocol feature; it is the single most effective control against a manipulated agent.
- **Observability** is emitted along the way (spans), not only at the end, so a failed tool
  call or an empty retrieval can be found later.

## 3. LLMs and model serving

**Problem solved.** Generate text (and, for multimodal models, read images or audio) from a
prompt. Everything else in the stack exists to build a better prompt or to act on the output.

**How it works.** The application sends messages to an HTTP API (OpenAI Chat Completions or
Responses, Anthropic Messages); a serving engine tokenizes, runs prefill and decode on GPUs,
and streams tokens back ([llm-anatomy.md §11](llm-anatomy.md#11-the-inference-pipeline)). Two
very different things are often listed together: **model families** (who trained the weights)
and **serving software** (what runs them).

| Example | Kind | License / access | Self-hostable | Typical use |
|---|---|---|---|---|
| Meta Llama | Open-weight model family | Llama community license (not OSI open source, see [licenses.md](../research/licenses.md)) | Yes | General chat, base for fine-tunes |
| Mistral AI | Model family + API | Some weights Apache-2.0, others commercial ([licenses.md](../research/licenses.md)) | Partly | Chat, code, European vendor |
| Hugging Face Hub | Model and dataset hub | Per-model license | Downloads only (hub itself is a service) | Finding and downloading weights |
| Ollama | Serving engine | MIT | Yes | Simple local serving, model pull |
| vLLM | Serving engine | Apache-2.0 | Yes | High-throughput GPU serving, batching |
| OpenAI GPT | Proprietary model, API | Commercial API | No | Frontier capability, hosted |
| Anthropic Claude | Proprietary model, API | Commercial API | No | Frontier capability, hosted |
| Google Gemini | Proprietary model, API | Commercial API (open-weight sibling family: Gemma) | No | Frontier capability, long context, hosted |
| Cohere | Proprietary models, API | Commercial API | No (vendor private deployments exist **(unverified)**) | Enterprise RAG, embeddings, rerank |

**Selection criteria.** Quality on *your* task (measure it, see §12), context length, tool
calling and structured-output support, license, memory footprint (weights + KV cache), and
data residency. For the vocabulary in model names see [model-taxonomy.md §6](model-taxonomy.md#6-reading-a-model-name).

**Risks.** Hosted APIs: data leaves the organization, terms and models change, cost grows
with traffic. Self-hosted: you own sizing, updates, the model supply chain (malicious files,
see [security.md §2](../architecture/security.md#2-model-supply-chain-d-09)) and the
quality gap to frontier models.

**In this project.** This layer **is** local-ai-infra: llama.cpp, vLLM and Ollama runtimes
([runtimes.md](../administration/runtimes.md)) behind one API front that speaks the OpenAI
and Anthropic dialects, with a pinned model catalog ([catalog.md](../models/catalog.md)),
bearer-token authentication, per-user usage accounting and rate limits, and server-side
sampling presets ([ai-console.md](../administration/ai-console.md)). Any framework in this
chapter that can be pointed at an "OpenAI-compatible base URL" can use it. A multi-provider
gateway (routing between local and hosted models) is a separate component; see
[api-gateways.md](../research/api-gateways.md).

## 4. Agentic AI frameworks

**Problem solved.** Turn a single model call into a **controlled loop**: plan, call tools,
observe, decide again, hand off to another agent, stop. See [ai-landscape.md §3](ai-landscape.md#3-agents-and-protocols)
for the concept; this section is about the libraries.

**How it works.** The developer declares tools (Python functions with typed signatures,
turned into JSON Schemas), one or more agents (system prompt + model + tools) and the control
flow. Two styles dominate:

- **Graph / workflow style** (LangGraph, LlamaIndex Workflows, Microsoft Agent Framework
  workflows): explicit nodes and edges, state passed between them, checkpoints so a run can
  pause for human approval and resume. Predictable and testable.
- **Role / conversation style** (CrewAI, CAMEL, the former AutoGen): several agents with
  roles talk to each other until a goal is met. Quick to prototype, harder to bound in cost
  and behavior.

The framework calls the LLM through a provider adapter (usually an OpenAI-compatible client),
executes tool calls itself, and stores the run state in memory or a database.

| Example | License (checked) | Self-hostable | Typical use |
|---|---|---|---|
| LangGraph | MIT | Yes (library; hosted platform optional) | Stateful graphs, human-in-the-loop, durable runs |
| CrewAI | MIT | Yes (library; hosted platform optional) | Role-based multi-agent "crews" |
| Microsoft Agent Framework | MIT | Yes | Successor to Semantic Kernel and AutoGen; agents + workflows, Python and .NET |
| Microsoft AutoGen | Repository **archived**; Microsoft directs new users to Agent Framework | Yes, but unmaintained | Legacy multi-agent conversations |
| Agno (formerly Phidata) | Apache-2.0 | Yes | Lightweight agents and teams, with its own runtime |
| CAMEL | Apache-2.0 | Yes | Role-playing multi-agent research |
| AWS Strands Agents | Apache-2.0 | Yes (defaults to Bedrock, other providers supported) | Model-driven agents, MCP and A2A support |
| LlamaIndex Workflows | MIT | Yes | Event-driven workflows around RAG |

**Selection criteria.** Explicit control flow and checkpoints (needed for approvals and
retries), support for OpenAI-compatible endpoints with a custom base URL, tool-calling
robustness with local models, MCP client support, tracing hooks (OpenTelemetry), and the
maintainer's track record (two of the eight examples above were superseded in 2025–2026).

**Risks.** Hidden prompts and retries inflate token usage; autonomous loops can run away;
an agent with tools is the main target of prompt injection (§11). Framework churn is high:
keep the business logic in plain functions so it survives a framework change.

**In this project.** Not provided. The server-side agent layer (decision D-11) is not started
([overview.md §6](../architecture/overview.md#6-design-decisions)). You run the framework in
your own application and point its OpenAI provider at the API front. Local models need a
chat template with tool support (llama.cpp `--jinja`, a vLLM tool parser), see
[model-parameters.md](model-parameters.md).

## 5. Agent platforms and SDKs

**Problem solved.** The same loop as §4, packaged by a vendor: an SDK with opinionated
primitives (agents, handoffs, guardrails, tracing) or a **managed service** that hosts the
agent, its threads, its tools and its knowledge base.

**How it works.** SDKs run in your process like a framework. Managed services run the loop in
the vendor's cloud: you configure instructions, tools and data sources; the service stores
conversation state and calls the vendor's models.

| Example | Kind | License / access | Self-hostable | Typical use |
|---|---|---|---|---|
| OpenAI Agents SDK | SDK | MIT | Yes (any OpenAI-compatible model) | Agents with handoffs, guardrails, tracing |
| LangChain agents | SDK | MIT | Yes | Agent abstraction built on the LangGraph runtime |
| PydanticAI | SDK | MIT | Yes | Type-safe agents, validated structured output |
| Semantic Kernel | SDK | MIT | Yes | .NET/Python enterprise apps; Microsoft points new projects to Agent Framework |
| Google ADK (Agent Development Kit) | SDK | Apache-2.0 | Yes | Agents and multi-agent apps, Gemini-first but model-agnostic |
| AWS Bedrock Agents | Managed service | Commercial | No | Agents on Bedrock models and AWS data |
| Microsoft Foundry Agent Service (formerly Azure AI Foundry Agent Service) | Managed service | Commercial | No | Agents on Azure-hosted models and Microsoft data |

**Selection criteria.** SDK versus managed: a managed service saves operations but keeps
your data, prompts and state in the vendor's cloud and ties the agent to its models. For a
local deployment only the SDKs apply.

**Risks.** Lock-in to a vendor's state format (threads, vector stores); "provider-agnostic"
SDKs sometimes use vendor-only endpoints (for example a Responses-style API) for advanced
features; check which endpoints the SDK calls. The API front proxies `/v1/responses` only
where the runtime implements it ([runtimes.md](../administration/runtimes.md)).

**In this project.** Same as §4: run the SDK in your application, set its base URL and token
to the API front. The managed services are out of scope for a self-hosted setup.

## 6. RAG frameworks and document ingestion

**Problem solved.** Give the model knowledge it was not trained on (internal documents,
recent data) without fine-tuning. The mechanism is explained in
[llm-anatomy.md §12](llm-anatomy.md#12-embeddings-rag-and-reranking); compare with
fine-tuning in [model-parameters.md §7](model-parameters.md#7-prompting-vs-rag-vs-fine-tuning-and-what-each-does-to-the-parameters).

**How it works.** Two pipelines:

1. **Ingestion (offline):** load files (PDF, HTML, Office, e-mail), **parse** them into text
   with structure (headings, tables, page numbers), **chunk**, **embed** each chunk (§7) and
   **upsert** vectors plus metadata into a store (§8).
2. **Query (online):** embed the question, search (vector, often plus keyword BM25), filter
   by metadata and permissions, **rerank**, assemble the prompt, generate, cite.

Parsing quality decides most of RAG quality: a table flattened into a word soup cannot be
retrieved correctly, whatever the model.

| Example | License (checked) | Self-hostable | Typical use |
|---|---|---|---|
| LangChain | MIT | Yes | Loaders, splitters, retrievers, glue code |
| LlamaIndex | MIT | Yes (library; hosted parsing service optional) | Indexing and query engines over documents |
| Haystack (deepset) | Apache-2.0 | Yes | Explicit, typed pipelines for search and QA |
| DSPy | MIT | Yes | Programs whose prompts are optimized against a metric |
| RAGFlow | Apache-2.0 | Yes (complete application) | Deep document parsing + RAG with its own UI |
| Microsoft GraphRAG | MIT | Yes | Builds an entity graph and community summaries for "global" questions |
| Embedchain | Repository **archived** (read-only); development moved to Mem0 | Yes, but unmaintained | Legacy simple RAG |
| Unstructured | Apache-2.0 (library; hosted platform also sold) | Yes | Parsing and partitioning documents before chunking |

**Selection criteria.** Parsing quality on your real documents, metadata and permission
filtering, hybrid search and reranking, incremental re-indexing, evaluation hooks (§12).
GraphRAG-style indexing is far more expensive (many LLM calls per document) and pays off for
questions over a whole corpus, not for lookups.

**Risks.** Retrieved text is an **injection channel** (indirect prompt injection,
[ai-security.md §7.7](../research/ai-security.md#77-prompt-injection-and-tool-safety-p0-for-the-design-p1-for-implementation));
retrieval that ignores document permissions leaks data across users; stale indexes give
confident outdated answers.

**In this project.** Not provided as a pipeline. The server supplies the two models a RAG
pipeline needs (embedding and generation) and the catalog has `embedding` and `reranker`
categories ([catalog.md §1](../models/catalog.md#1-data-model)). The installable Open WebUI
front-end has a RAG feature, but its slim image has no local embedding model and the
retrieval needs an embedding endpoint that is not configured by default
([chat-frontends.md §8](../administration/chat-frontends.md#8-limitations)).

## 7. Embedding models and services

**Problem solved.** Map a text (or image) to a fixed-length vector so that similar meanings
are close. This is what makes semantic search, clustering, deduplication and RAG retrieval
possible ([llm-anatomy.md §3 and §12](llm-anatomy.md#3-embeddings)).

**How it works.** An encoder model reads the text and pools its hidden states into one
vector (typically 384 to 4,096 dimensions). The application calls it twice: once per chunk
at indexing time, once per question at query time, and compares vectors with cosine
similarity or dot product. Some models expect different prefixes or instructions for
"query" and "document"; using the wrong one silently degrades results.

| Example | Kind | License / access | Self-hostable | Typical use |
|---|---|---|---|---|
| Sentence Transformers | Library + many models | Apache-2.0 (library; repository now under Hugging Face); per-model licenses | Yes | Running and fine-tuning embedding and reranker models |
| BGE (BAAI) | Open-weight models | FlagEmbedding repository MIT; check each model card | Yes | Multilingual dense, sparse and multi-vector embeddings, rerankers |
| OpenAI embeddings | API | Commercial | No | Hosted embeddings |
| Cohere Embed | API | Commercial | No | Hosted multilingual embeddings, paired with Cohere Rerank |
| Voyage AI | API | Commercial (Voyage was acquired by MongoDB in 2025) | No | Domain-specific embeddings and rerankers |
| Google Vertex AI embeddings | API | Commercial | No | Embeddings on Google Cloud |
| Azure OpenAI embeddings | API | Commercial | No | OpenAI embedding models in Azure regions |

**Selection criteria.** Retrieval quality on your language and domain (public leaderboards
such as MTEB are a starting point, not a verdict), dimension (storage and search cost grow
with it), maximum input length, multilingual support, license, and throughput on your
hardware.

**Risks.** **Lock-in by vectors:** vectors from two models are not comparable, so changing
the model means re-embedding the whole corpus. Embeddings are not anonymous: text can be
partly reconstructed from them, so protect the vector store like the source documents
**(research results, extent depends on the model)**.

**In this project.** Provided. The API front proxies `POST /v1/embeddings` to all three
runtimes (llama.cpp needs an embedding model or `--embeddings`), routed by model name like
chat requests (`src/local_ai_infra/apifront/capabilities.py`). Install an `embedding` model
from the catalog and point the RAG framework's OpenAI embeddings client at the server. A
`/rerank` endpoint exists in llama.cpp (`--rerank`) but is **not** proxied by the API front
today.

## 8. Vector databases

**Problem solved.** Store millions of vectors with their metadata and return the nearest
ones to a query vector in milliseconds, with filters ("only documents this user may read,
updated after 2026-01-01").

**How it works.** Exact search compares the query with every vector, which is too slow at
scale. Vector databases build an **approximate nearest-neighbor (ANN) index**: HNSW graphs
(navigate a layered proximity graph), IVF (search only the closest clusters), often with
**quantization** of the vectors (product or binary quantization) to fit in RAM. They add
CRUD, metadata filtering, hybrid keyword + vector search, replication and backups. Accuracy
is measured as **recall@k** against exact search and traded against latency and memory.

| Example | License (checked) | Self-hostable | Typical use |
|---|---|---|---|
| Qdrant | Apache-2.0 | Yes (cloud optional) | Dedicated vector DB, strong filtering, single binary |
| Weaviate | BSD-3-Clause for most code, some files under the "Weaviate License" | Yes (cloud optional) | Vector DB with built-in modules and hybrid search |
| Milvus | Apache-2.0 | Yes (cloud: Zilliz) | Very large collections, distributed |
| Chroma | Apache-2.0 | Yes (cloud optional) | Embedded, developer-friendly, prototypes |
| pgvector | PostgreSQL License | Yes | Vectors inside PostgreSQL, next to relational data |
| Elasticsearch | AGPLv3, SSPL or Elastic License 2.0 (user's choice since 2024) | Yes | Mature keyword search plus vectors, hybrid |
| Redis | RSALv2, SSPLv1 or AGPLv3 (since Redis 8, 2025) | Yes | Low-latency vectors, caches, semantic cache |
| MongoDB Atlas Vector Search | Commercial cloud; search and vector search for self-managed Community Edition announced GA in 2026 (`mongot`, SSPL) | Partly | Vectors next to documents in MongoDB |
| Pinecone | Commercial | No (managed only) | Serverless managed vector search |

**Selection criteria.** Start with what you already run: **pgvector** if you have
PostgreSQL and fewer than a few million vectors is usually the simplest choice; a dedicated
engine (Qdrant, Milvus, Weaviate) when you need high write rates, very large collections or
advanced filtering. Check: filtering during (not after) the ANN search, hybrid search,
multi-tenancy, backups, memory per million vectors at your dimension.

**Risks.** Permission filtering done in application code after retrieval leaks or loses
results; license traps (SSPL, ELv2 and RSAL are not OSI open source and restrict offering
the software as a service); an index built with one embedding model is useless with another.

**In this project.** Not provided. Run the database next to your application; it never
talks to the API front directly (the application embeds through the server, then queries
the database).

## 9. Memory

**Problem solved.** An LLM is stateless: each request contains the whole conversation, and
the context window is finite ([llm-anatomy.md §8](llm-anatomy.md#8-context-window-and-kv-cache)).
Memory components decide **what to keep, what to forget and what to bring back** across
turns and sessions.

**How it works.** Usually several layers:

| Layer | Content | Implementation |
|---|---|---|
| Short-term (thread) | Recent messages of the current conversation, trimmed or summarized | Agent state, checkpointer (database row per step) |
| Long-term semantic | Facts about the user or domain ("prefers French", "works on service X") | LLM extracts facts after each turn, stores them with embeddings, retrieves them like RAG |
| Episodic | Summaries of past sessions and outcomes | Summaries + timestamps, retrieved by similarity and recency |
| Graph | Entities and relations with validity periods | Knowledge graph (Neo4j and similar), temporal edges |

| Example | Kind | License / access | Self-hostable | Typical use |
|---|---|---|---|---|
| Mem0 | Memory layer | Apache-2.0 (hosted platform also sold) | Yes | Fact extraction and retrieval for agents |
| Zep | Memory service | Commercial cloud; Community Edition deprecated | No (cloud) | Temporal knowledge-graph memory |
| Graphiti (by Zep) | Library | Apache-2.0 | Yes | Temporal knowledge graph, the open part of Zep |
| Letta (formerly MemGPT) | Agent server with memory | Apache-2.0 | Yes | Stateful agents that edit their own memory blocks |
| LangGraph memory | Checkpointers + store | MIT | Yes | Thread state and cross-thread store inside LangGraph |
| Redis | Data store | See §8 | Yes | Session state, fast key-value and vector memory |
| PostgreSQL | Data store | PostgreSQL License | Yes | Durable state, with pgvector for semantic memory |
| Neo4j | Graph database | Community Edition GPL-3.0; commercial editions | Yes | Graph memory |
| Chroma | Vector store | Apache-2.0 | Yes | Simple semantic memory |

**Selection criteria.** Do you need cross-session memory at all? If yes: who can see and
delete a user's memories (privacy, right to erasure), how memories are corrected when they
become false, and the cost of the extra LLM calls used to extract facts.

**Risks.** Memory is **persistent prompt injection**: a malicious instruction stored once is
replayed in every later session. Memories are personal data (GDPR access and erasure).
Wrong facts are retrieved with the same confidence as right ones.

**In this project.** Not provided. The server is stateless per request (except the KV cache,
which is a performance cache, not memory). Conversation history lives in the chat front-end
or in your application.

## 10. The MCP ecosystem

**Problem solved.** Every agent framework used to define tools in its own way. The **Model
Context Protocol** (MCP) standardizes how an agent (host/client) discovers and calls tools,
reads resources and uses prompts exposed by **MCP servers**, so one GitHub or database
connector works with any MCP-capable client. Protocol details (JSON-RPC messages,
transports, authorization, sessions) are in [agent-protocols.md §3](agent-protocols.md#3-mcp-model-context-protocol-agent--tools);
this section covers the software around it.

**How it works.** The host starts or connects to MCP servers (local process over stdio, or
remote over HTTP), lists their tools, converts them into the model's tool format, and
forwards the model's tool calls to the right server. The model does not know MCP exists.

| Example | Kind | License (checked) | Self-hostable | Typical use |
|---|---|---|---|---|
| Official MCP SDKs | Libraries (Python, TypeScript and others) | MIT, transitioning to Apache-2.0 for new contributions | Yes | Building MCP clients and servers |
| FastMCP | Python framework (Prefect) | Apache-2.0 | Yes | Decorator-style MCP servers and clients; its 1.0 was folded into the official Python SDK in 2024 |
| MCP Registry | Public catalog + API (`registry.modelcontextprotocol.io`) | Open source registry code; launched in preview 2025-09-08 | The code can be run privately | Discovering servers, `server.json` metadata |
| Filesystem server | Reference server | In the official `servers` repository | Yes | Read and write files inside allowed directories |
| GitHub server | Server maintained by GitHub (`github/github-mcp-server`) | MIT | Yes (local) or GitHub-hosted remote | Issues, pull requests, code |
| Slack, PostgreSQL, Google Drive servers | Former reference servers, now in `servers-archived` | Archived: no security fixes | Yes, at your own risk | Messaging, read-only SQL, documents (prefer maintained alternatives) |

**Selection criteria.** Who maintains the server (vendor-official, community, archived),
which permissions it needs, local stdio versus remote HTTP (remote servers need OAuth and
TLS), and whether your client supports the protocol revision the server uses.

**Risks.** An MCP server is **code with your credentials**: tool descriptions can carry
injected instructions ("tool poisoning"), a server can change its tools after approval, and
an over-privileged token turns one injected prompt into data exfiltration. See
[ai-security.md §4](../research/ai-security.md#4-mcp-model-context-protocol-security).
Pin versions, run servers with least privilege, and require approval for write tools.

**In this project.** Not provided on the server side (D-11 not started). MCP runs in the
**client**: Claude Code, OpenCode and other agentic clients start their own MCP servers and
send the resulting tool calls through the server's OpenAI or Anthropic endpoints
([clients/README.md](../clients/README.md)). The planned architecture is described in
[agent-protocols.md §9](agent-protocols.md#9-planned-architecture-in-this-project).

## 11. AI security and guardrails

**Problem solved.** Models can be manipulated (prompt injection, jailbreaks), can leak
secrets or personal data, can produce harmful or off-policy content, and, inside an agent,
can take harmful actions. Guardrails are **checks placed around the model**, because the
model itself cannot be made reliably safe by prompting ([ai-landscape.md §5](ai-landscape.md#5-safety-security-and-alignment)).

**How it works.** Checks run at several points:

| Point | Checks | Techniques |
|---|---|---|
| Input | Injection and jailbreak attempts, PII, banned topics | Classifier models, pattern and NER detectors, allow-lists |
| Retrieval and tool results | Instructions hidden in documents or tool output | Same classifiers applied to untrusted content, content isolation |
| Tool calls | Dangerous actions, arguments outside policy | Allow-lists, argument validation, human approval |
| Output | PII, secrets, toxicity, schema violations, ungrounded claims | Detectors, JSON Schema validation, grounding checks, re-ask |

Implementations are either **libraries** in your process (rules + classifier models), or
**API services** that score text and return a verdict. Each check adds latency and its own
false positives.

| Example | Kind | License / access | Self-hostable | Typical use |
|---|---|---|---|---|
| NVIDIA NeMo Guardrails | Library | Apache-2.0 | Yes | Programmable dialogue and topic rails, input/output rails |
| Guardrails AI | Library + validator hub | Apache-2.0 | Yes | Output validation and structured-output re-asking |
| Microsoft Presidio | Library | MIT (repository now under the `data-privacy-stack` GitHub organization) | Yes | PII detection and anonymization |
| Lakera Guard | API | Commercial (Check Point announced the acquisition of Lakera in 2025) | No **(self-hosted option unverified)** | Prompt-injection and data-leak detection |
| Prompt Security | Platform | Commercial (SentinelOne announced the acquisition in 2025) | No **(unverified)** | Employee GenAI use and app protection |
| Protect AI | Platform | Commercial (acquired by Palo Alto Networks in 2025); its open-source LLM Guard repository is now archived | Partly | Model scanning, LLM firewall |
| Azure AI Content Safety | API | Commercial | No | Harm categories, prompt shields on Azure |
| AWS Bedrock Guardrails | Managed feature | Commercial | No | Policies applied to Bedrock calls |

**Selection criteria.** Which threats you actually face (an internal summarizer is not a
public chatbot with tools), latency budget, language coverage of the detectors, false
positive rate on your data, and whether text may leave your network for a cloud scanner (for
a local deployment, it usually may not).

**Risks.** **Guardrails are probabilistic**: classifiers miss new attacks and block legitimate
text. They do not replace architecture: least-privilege tools, no secrets in prompts, human
approval for irreversible actions, and separating trusted instructions from untrusted data.
See OWASP LLM Top 10 in [ai-security.md §3.1](../research/ai-security.md#31-owasp-top-10-for-llm-applications-2025).

**In this project.** The server provides **infrastructure** controls, not content
guardrails: authentication and tokens, loopback binding, TLS, sandboxed units, the model
supply-chain policy ([security.md](../architecture/security.md)), and server-enforced
preset limits such as maximum output tokens. Content checks (injection, PII, moderation)
belong in your application; open-weight safety classifiers from the catalog can be served
by the same server and called like any model.

## 12. Observability and evaluation

**Problem solved.** An LLM application fails quietly: a bad retrieval, a wrong tool argument
or a prompt change produces a plausible but wrong answer, not an exception. You need
**traces** (what happened in each step), **metrics** (latency, tokens, cost, errors) and
**evaluations** (is the answer good, did a change make it worse).

**How it works.**

- **Tracing:** the application or framework emits spans (one per LLM call, retrieval, tool
  call) with inputs, outputs, token counts and timings, usually through an SDK or
  OpenTelemetry; a backend stores them and shows the tree per request. OpenTelemetry has
  GenAI semantic conventions for these spans ([research/observability.md §3](../research/observability.md#3-opentelemetry-genai-semantic-conventions-status)).
  Proxy-based tools (Helicone) instead sit between the app and the model API and log every
  call without code changes.
- **Offline evaluation:** a fixed dataset of questions (and, ideally, expected answers or
  source passages) is run against each version; scores come from exact checks, heuristics,
  or an **LLM-as-judge** (another model grading faithfulness, relevance, context
  precision). Run in CI like unit tests.
- **Online evaluation:** user feedback, sampled judge scores on production traces, drift
  alerts.
- **Red teaming:** generated adversarial prompts test injection and policy violations.

| Example | Kind | License (checked) | Self-hostable | Typical use |
|---|---|---|---|---|
| Langfuse | Tracing, prompts, evals | MIT, except `ee/` directories (license key) | Yes | Open-source LLM tracing and evaluation platform |
| Arize Phoenix | Tracing, evals | Elastic License 2.0 (source-available, free self-hosting) | Yes | OpenTelemetry-based tracing and evals |
| W&B Weave | Tracing, evals | Apache-2.0 (SDK); W&B is part of CoreWeave since 2025 | Platform mostly hosted **(self-managed option unverified)** | Experiment-style evaluation of LLM apps |
| TruLens | Evals, tracing | MIT (stewarded by Snowflake) | Yes | Feedback functions, RAG triad |
| Ragas | RAG evaluation library | Apache-2.0 | Yes | Faithfulness, context precision and recall metrics |
| Promptfoo | Eval and red-team CLI | MIT (OpenAI announced its acquisition in 2026-03; project stated to remain open source) | Yes | Prompt regression tests, red teaming in CI |
| Helicone | Proxy, logging | Apache-2.0 (acquired by Mintlify in 2026-03, maintenance mode) | Yes | Request logging and cost via a proxy |
| LangSmith | Tracing, evals, prompts | Commercial | Enterprise self-hosted add-on only | Tracing and evaluation for LangChain/LangGraph apps |

**Selection criteria.** Self-hosting and data retention (traces contain prompts and
documents, often personal data), OpenTelemetry compatibility, framework integrations,
dataset and prompt versioning, and the cost of LLM-as-judge calls (judges can run on the
local server too).

**Risks.** Traces are a **second copy of all your sensitive data**; LLM-as-judge is itself a
model with biases (position, verbosity, self-preference) and must be checked against human
labels; evaluation sets that leak into prompts or fine-tuning data stop measuring anything.

**In this project.** The server provides **infrastructure** observability: Prometheus
metrics from the runtimes and a synthetic-probe agent (time to first token, inter-token
latency, tokens per second), Loki logs, Grafana dashboards, and per-user request usage in the
console ([architecture/observability.md](../architecture/observability.md)). It does **not**
trace application steps or judge answer quality (listed as a gap in
[README.md](README.md#project-gaps-found-while-writing-this-guide)). Add Langfuse or Phoenix in
your application for traces and evals, and keep the server metrics for capacity.

## 13. Automation and workflow orchestration

**Problem solved.** Something has to **start** the AI work (a new e-mail, a form, a nightly
schedule), pass data between systems, retry on failure and record the outcome. That is the
job of automation tools, which existed long before LLMs and now offer "AI steps".

**How it works.** Two families:

- **Integration / low-code automation** (Zapier, Make, Power Automate, n8n, Pipedream): a
  trigger (webhook, new row, new message) starts a visual flow of steps, each a connector to
  a SaaS API; an "AI" step calls an LLM, and some tools now expose agent nodes or MCP.
- **Durable workflow engines** (Temporal, Airflow, Prefect, Kestra): workflows defined in
  code or YAML, with scheduling, retries, state persistence and backfills. Temporal makes
  long-running agent runs survive crashes (each step's result is recorded and replayed);
  Airflow, Prefect and Kestra fit batch work such as nightly re-indexing of a RAG corpus.

| Example | Kind | License / access | Self-hostable | Typical use |
|---|---|---|---|---|
| n8n | Low-code automation | Sustainable Use License (fair-code, not OSI open source) plus enterprise files | Yes (internal use) | Self-hosted Zapier-style flows with AI nodes |
| Temporal | Durable execution engine | MIT (Temporal Cloud also sold) | Yes | Reliable long-running workflows and agents |
| Apache Airflow | Batch orchestrator | Apache-2.0 | Yes | Scheduled data pipelines, re-indexing |
| Prefect | Python orchestrator | Apache-2.0 (cloud optional) | Yes | Python-native flows and retries |
| Kestra | Declarative orchestrator | Apache-2.0 (enterprise edition sold) | Yes | YAML workflows, event-driven |
| Zapier | Integration SaaS | Commercial | No | Non-developer automations |
| Make | Integration SaaS | Commercial | No | Visual multi-step scenarios |
| Microsoft Power Automate | Integration SaaS + desktop RPA | Commercial | No | Microsoft 365 automations |
| Pipedream | Integration platform for developers and agents | Commercial (Workday announced its acquisition in 2025-11) | No | Code steps and many API connectors |

**Selection criteria.** Where the data may go (SaaS automation sends it to the vendor),
need for durable state and retries, who builds the flows (developers or business users),
and license terms if you host flows for others (n8n restricts that).

**Risks.** Automation gives an LLM's output **direct effects** (e-mails sent, records
changed) with nobody reading it first; add approval steps or limit the AI step to drafting.
Credentials for dozens of systems accumulate in one tool.

**In this project.** Not provided. A self-hosted n8n, Temporal, Airflow, Prefect or Kestra
calls the API front like any client, with its own token, so its usage and rate limits are
attributed separately.

## 14. Do you need it?

Most of this stack is optional. Many useful applications are **one LLM call with a good
prompt**: summarizing, rewriting, classifying, extracting fields into JSON. Add a layer only
when a concrete problem appears; each layer adds latency, cost, failure modes and attack
surface. See also [training-and-fine-tuning.md §3](training-and-fine-tuning.md#3-before-fine-tuning-try-the-cheaper-options-first).

```mermaid
flowchart TD
    S["Start: LLM + well-written prompt<br/>+ structured output if needed"] --> Q1{"Does the answer need<br/>private or recent documents?"}
    Q1 -->|"Few, small"| P["Paste them into the prompt"]
    Q1 -->|"Many or large"| R["Add RAG: embeddings + vector store"]
    Q1 -->|"No"| Q2
    P --> Q2{"Must it act on other systems<br/>or look things up live?"}
    R --> Q2
    Q2 -->|"Yes, one or two fixed steps"| TC["Plain tool calling in your code"]
    Q2 -->|"Yes, open-ended or many steps"| AG["Agent framework + MCP servers<br/>+ approval for writes"]
    Q2 -->|"No"| Q3
    TC --> Q3{"Must it remember users<br/>across sessions?"}
    AG --> Q3
    Q3 -->|"Yes"| ME["Add a memory layer"]
    Q3 -->|"No"| Q4
    ME --> Q4{"Exposed to untrusted input<br/>or used by many people?"}
    Q4 -->|"Yes"| GU["Guardrails + tracing + eval set"]
    Q4 -->|"No"| EV["A small eval set is still worth it"]
```

| You probably do not need... | ...when |
|---|---|
| A vector database | The corpus fits in the context window, or a keyword search (or PostgreSQL full-text) finds the passages |
| An agent framework | The flow is fixed (retrieve, then answer); a function that calls the API twice is easier to test |
| Multi-agent systems | One agent with good tools has not been tried yet; multi-agent setups multiply tokens and failure points |
| A memory layer | Conversations are independent, or the chat front-end's history is enough |
| A managed agent platform | Data must stay on premises (the case for this project) |
| GraphRAG | Questions are lookups ("what is the timeout of X") rather than corpus-wide ("what themes recur") |
| A cloud guardrail API | Text must not leave the network; start with architecture controls and local classifiers |

What you almost always need, even in the simplest case: a **small evaluation set** (20–50
real questions with expected answers) to catch regressions when you change the model, the
prompt or a parameter.

## 15. Reference self-hosted stack on top of local-ai-infra

All components below are open source (OSI-approved licenses) unless noted, can run on the
same network as the server and send no data to third parties by default. It is one coherent
example, not the only correct choice.

| Layer | Component | Role | Connection to local-ai-infra |
|---|---|---|---|
| Model serving | **local-ai-infra** (llama.cpp, vLLM, Ollama) | Chat, embeddings, tool calling | Provides `/v1/chat/completions`, `/v1/messages`, `/v1/embeddings` |
| Generation model | An instruct model with tool support from the catalog | Answers, tool calls | Installed with `local-ai models` |
| Embedding model | A catalog model in the `embedding` category (BGE-family or similar, check its license) | Vectors for RAG and memory | Called through `/v1/embeddings` |
| Ingestion | Unstructured (Apache-2.0) | Parse PDF/Office/HTML | None (runs before embedding) |
| RAG pipeline | LlamaIndex (MIT) or Haystack (Apache-2.0) | Chunk, index, retrieve, assemble prompts | OpenAI-compatible client with the server's base URL and token |
| Vector store | PostgreSQL + pgvector (PostgreSQL License), or Qdrant (Apache-2.0) at larger scale | ANN search with metadata filters | None |
| Agent | LangGraph (MIT) or PydanticAI (MIT) | Loop, tools, human approval, checkpoints | OpenAI-compatible client |
| Memory | LangGraph checkpointer and store in the same PostgreSQL, or Mem0 (Apache-2.0) | Thread state, long-term facts | Mem0 uses the server for fact extraction and embeddings |
| Tools | MCP servers built with the official SDK or FastMCP (Apache-2.0), plus the reference Filesystem server | Controlled access to files, internal APIs, databases | None (called by the agent) |
| Guardrails | Presidio (MIT) for PII, NeMo Guardrails (Apache-2.0) for rails, a local safety classifier model | Input, output and tool checks | Classifier served by the same server |
| Tracing and evals | Langfuse (MIT core) and Ragas (Apache-2.0) | Traces, prompt versions, RAG metrics; LLM-as-judge | Judge model served by the same server |
| Red teaming | Promptfoo (MIT) | Regression and injection tests in CI | Targets the server's OpenAI-compatible endpoint |
| Automation | Temporal (MIT) for durable agent runs, or Airflow/Prefect (Apache-2.0) for nightly re-indexing | Triggers, retries, schedules | Calls the API front with its own token |
| User interface | Open WebUI front-end installed by the project, or your own UI | Chat | Already wired to the API front ([chat-frontends.md](../administration/chat-frontends.md)); exception to the OSI rule: Open WebUI License = BSD-3-Clause plus a branding clause ([chat-frontends.md §7](../administration/chat-frontends.md#7-license-notes)); LibreChat is MIT |
| Infrastructure metrics | Prometheus, Loki, Grafana installed by the project | Capacity, latency, GPU | Already provided |

Practical notes:

- Give each component **its own API token** so usage and limits are attributed per
  component in the console.
- Keep the **embedding model pinned**: changing it requires re-indexing every document.
- Run the judge model and the generation model as **different** models where possible, to
  limit self-preference bias.
- Put PostgreSQL to double use (relational data, pgvector, agent checkpoints, Langfuse's
  database needs) only while load is small; Langfuse v3 also needs ClickHouse, Redis and
  object storage for its self-hosted deployment **(check the current Langfuse self-hosting
  guide)**.

## 16. Pitfalls

| Pitfall | Symptom | Remedy |
|---|---|---|
| Starting with the full stack | Weeks of integration, no measurable gain over a prompt | Start at §14's top box; add one layer per measured problem |
| No evaluation set | "It feels better" after each change; silent regressions | 20–50 real questions with expected answers, run on every change |
| Poor document parsing | Tables and lists retrieved as noise, wrong answers with citations | Inspect parsed chunks; use a layout-aware parser |
| Embedding mismatch | Retrieval suddenly useless after an update | Pin the embedding model; re-index on change; store the model name with the index |
| Permissions ignored in retrieval | Users see passages from documents they cannot open | Filter by ACL metadata inside the vector query |
| Over-autonomous agents | Loops, high token use, unwanted actions | Step and token budgets, explicit graphs, approval for writes |
| Unvetted MCP servers | Credential misuse, tool poisoning | Maintained servers only, pinned versions, least-privilege tokens |
| Memory poisoning | A bad instruction or false fact reappears in every session | Review, expire and let users delete memories; treat memories as untrusted input |
| Guardrails as the only defense | Bypass by a new jailbreak | Architecture first: least privilege, isolation of untrusted data, human approval |
| Traces with personal data | A second unprotected copy of sensitive prompts | Self-host tracing, mask PII, set retention |
| Framework churn | Abandoned or archived dependency (AutoGen, Embedchain in 2025–2026) | Keep business logic in plain code; check activity and governance before adopting |
| License surprises | "Open source" product under SSPL, ELv2, fair-code or an enterprise directory | Read the license file; see [ai-landscape.md §6](ai-landscape.md#6-licenses-open-weights-versus-open-source) |
| Tool calling assumed to work on every local model | Malformed or missing tool calls | Use models and chat templates with tool support; test with `local-ai clients test` and your own cases |
| Cloud components in a "local" stack | Prompts or documents sent to a SaaS guardrail, tracer or automation tool | Check every component's data flow, not only the model's |

## Sources

All checked 2026-12-16. Licenses: license file or GitHub repository metadata of each project
on that date.

Project files: `src/local_ai_infra/apifront/capabilities.py` (proxied endpoints per runtime,
including `/v1/embeddings`), `src/local_ai_infra/runtimes/params.py` (`--rerank`),
[catalog.md](../models/catalog.md), [chat-frontends.md](../administration/chat-frontends.md),
[architecture/observability.md](../architecture/observability.md),
[overview.md](../architecture/overview.md), [ai-security.md](../research/ai-security.md),
[api-gateways.md](../research/api-gateways.md), [licenses.md](../research/licenses.md).

Models and serving:

- Meta Llama: https://www.llama.com/ · Mistral AI: https://mistral.ai/ · Hugging Face Hub: https://huggingface.co/docs/hub
- Ollama: https://github.com/ollama/ollama · vLLM: https://github.com/vllm-project/vllm · llama.cpp: https://github.com/ggml-org/llama.cpp
- OpenAI API: https://platform.openai.com/docs · Anthropic API: https://docs.anthropic.com/ · Gemini API: https://ai.google.dev/ · Cohere: https://docs.cohere.com/

Agent frameworks and platforms:

- LangGraph: https://github.com/langchain-ai/langgraph · CrewAI: https://github.com/crewAIInc/crewAI
- Microsoft Agent Framework: https://github.com/microsoft/agent-framework ; announcement https://devblogs.microsoft.com/foundry/introducing-microsoft-agent-framework-the-open-source-engine-for-agentic-ai-apps/
- AutoGen (archived, README notice): https://github.com/microsoft/autogen
- Agno: https://github.com/agno-agi/agno · CAMEL: https://github.com/camel-ai/camel
- Strands Agents: https://aws.amazon.com/blogs/opensource/introducing-strands-agents-an-open-source-ai-agents-sdk/ ; https://github.com/strands-agents
- LlamaIndex (Workflows): https://github.com/run-llama/llama_index
- OpenAI Agents SDK: https://github.com/openai/openai-agents-python · PydanticAI: https://github.com/pydantic/pydantic-ai
- LangChain: https://github.com/langchain-ai/langchain · Semantic Kernel: https://github.com/microsoft/semantic-kernel ; https://devblogs.microsoft.com/semantic-kernel/semantic-kernel-and-microsoft-agent-framework/
- Google ADK: https://github.com/google/adk-python
- AWS Bedrock Agents: https://aws.amazon.com/bedrock/agents/
- Microsoft Foundry Agent Service: https://learn.microsoft.com/en-us/azure/ai-foundry/agents/whats-new

RAG and embeddings:

- Haystack: https://github.com/deepset-ai/haystack · DSPy: https://github.com/stanfordnlp/dspy · RAGFlow: https://github.com/infiniflow/ragflow
- GraphRAG: https://github.com/microsoft/graphrag · Unstructured: https://github.com/Unstructured-IO/unstructured
- Embedchain archive (read-only): https://github.com/mem0ai/embedchain-archive
- Sentence Transformers: https://github.com/huggingface/sentence-transformers · BGE / FlagEmbedding: https://github.com/FlagOpen/FlagEmbedding
- OpenAI embeddings: https://platform.openai.com/docs/guides/embeddings · Cohere Embed: https://docs.cohere.com/docs/embeddings
- Voyage AI acquisition: https://www.mongodb.com/press/mongodb-announces-acquisition-of-voyage-ai
- Vertex AI embeddings: https://cloud.google.com/vertex-ai/generative-ai/docs/embeddings · Azure OpenAI embeddings: https://learn.microsoft.com/en-us/azure/ai-foundry/openai/how-to/embeddings
- MTEB leaderboard: https://huggingface.co/spaces/mteb/leaderboard

Vector databases and memory:

- Qdrant: https://github.com/qdrant/qdrant · Weaviate (LICENSE): https://github.com/weaviate/weaviate · Milvus: https://github.com/milvus-io/milvus · Chroma: https://github.com/chroma-core/chroma · pgvector: https://github.com/pgvector/pgvector
- Elasticsearch AGPL option: https://www.elastic.co/blog/elasticsearch-is-open-source-again
- Redis 8 tri-license: https://redis.io/blog/agplv3/
- MongoDB Search and Vector Search for Community Edition: https://www.mongodb.com/products/updates/now-ga-mongodb-search-and-vector-search-for-community-edition/
- Pinecone: https://docs.pinecone.io/
- Mem0: https://github.com/mem0ai/mem0 · Zep Community Edition deprecation: https://blog.getzep.com/announcing-a-new-direction-for-zeps-open-source-strategy/ · Graphiti: https://github.com/getzep/graphiti
- Letta: https://github.com/letta-ai/letta · LangGraph memory: https://docs.langchain.com/oss/python/langgraph/memory · Neo4j: https://github.com/neo4j/neo4j
- Malkov and Yashunin, "Efficient and robust approximate nearest neighbor search using Hierarchical Navigable Small World graphs", 2016. https://arxiv.org/abs/1603.09320

MCP:

- Specification and SDKs: https://modelcontextprotocol.io/ ; Python SDK https://github.com/modelcontextprotocol/python-sdk
- FastMCP: https://github.com/PrefectHQ/fastmcp
- MCP Registry preview: https://blog.modelcontextprotocol.io/posts/2025-09-08-mcp-registry-preview/ ; https://github.com/modelcontextprotocol/registry
- Reference servers: https://github.com/modelcontextprotocol/servers · Archived servers: https://github.com/modelcontextprotocol/servers-archived
- GitHub MCP server: https://github.com/github/github-mcp-server

Security and guardrails:

- NeMo Guardrails: https://github.com/NVIDIA-NeMo/Guardrails · Guardrails AI: https://github.com/guardrails-ai/guardrails · Presidio: https://github.com/data-privacy-stack/presidio
- Check Point and Lakera: https://www.checkpoint.com/press-releases/check-point-acquires-lakera/
- SentinelOne and Prompt Security: https://www.calcalistech.com/ctechnews/article/bjt0500luxl (secondary report)
- Palo Alto Networks and Protect AI: https://www.calcalist.co.il/ctechnews/article/im5ma59bu (secondary report) · LLM Guard (archived): https://github.com/protectai/llm-guard
- Azure AI Content Safety: https://learn.microsoft.com/en-us/azure/ai-services/content-safety/ · Bedrock Guardrails: https://aws.amazon.com/bedrock/guardrails/
- OWASP Top 10 for LLM Applications: https://genai.owasp.org/llm-top-10/

Observability and evaluation:

- Langfuse (LICENSE): https://github.com/langfuse/langfuse ; open-source scope https://langfuse.com/docs/open-source
- Arize Phoenix license: https://arize.com/docs/phoenix/self-hosting/license
- W&B Weave: https://github.com/wandb/weave ; CoreWeave acquisition: https://coreweave.com/news/coreweave-completes-acquisition-of-weights-biases
- TruLens: https://github.com/truera/trulens · Ragas: https://github.com/vibrantlabsai/ragas
- Promptfoo: https://github.com/promptfoo/promptfoo ; https://openai.com/index/openai-to-acquire-promptfoo/
- Helicone: https://github.com/Helicone/helicone ; https://www.helicone.ai/blog/joining-mintlify
- LangSmith self-hosting: https://docs.langchain.com/langsmith/self-hosted
- OpenTelemetry GenAI semantic conventions: https://opentelemetry.io/docs/specs/semconv/gen-ai/

Automation and orchestration:

- n8n Sustainable Use License: https://docs.n8n.io/sustainable-use-license/
- Temporal: https://github.com/temporalio/temporal · Airflow: https://github.com/apache/airflow · Prefect: https://github.com/PrefectHQ/prefect · Kestra: https://github.com/kestra-io/kestra
- Zapier: https://zapier.com/ · Make: https://www.make.com/ · Power Automate: https://learn.microsoft.com/en-us/power-automate/
- Workday and Pipedream: https://newsroom.workday.com/2025-11-19-Workday-Signs-Definitive-Agreement-to-Acquire-Pipedream
