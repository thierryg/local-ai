# AI concepts: a reference guide for local-ai-infra

| | |
|---|---|
| Scope | What models, LLMs and the other model families are; how an LLM works inside; how models are trained and adapted; the wider AI landscape (agents, evaluation, safety, licenses, regulation, hardware); a glossary |
| Audience | Technical readers new to AI: end users of the web chat and CLI clients, operators, developers |
| Checked | 2026-12-16. Each chapter has its own sources section; estimates and unverified points are marked as such |
| Status | Reference material. It describes concepts and how this project applies them; operational procedures stay in [operations](../operations/usage.md) and [administration](../administration/runtimes.md) |

## Chapters

| # | Chapter | Content |
|---|---|---|
| 1 | [ai-fundamentals.md](ai-fundamentals.md) | AI vs machine learning vs deep learning vs generative AI; learning paradigms; what a model is on disk (GGUF, safetensors); how neural networks learn; scaling laws; history |
| 2 | [model-taxonomy.md](model-taxonomy.md) | LLM, VLM, MLLM, LRM, LAM, VLA, SAM, LCM, MoE, SSM, HRM, SLM, MLM and more: three axes, combination principle, corrections with sources |
| 3 | [llm-anatomy.md](llm-anatomy.md) | Tokenizer, embeddings, RoPE, Transformer block, attention variants, sampling parameters, KV cache, MoE, quantization, prefill/decode, batching, speculative decoding, tool calling, RAG, reasoning, multimodal adapters |
| 4 | [model-parameters.md](model-parameters.md) | Every sampling, output and serving parameter in detail (temperature, top-p, min-p, penalties, DRY, XTC, Mirostat, seed, max tokens, JSON schema, tool calling, reasoning effort, context, KV cache, slots, GPU offload...), its name per runtime, where to set it in this project, hallucination and other phenomena, troubleshooting table |
| 5 | [training-and-fine-tuning.md](training-and-fine-tuning.md) | Model life cycle, when not to fine-tune, LoRA/QLoRA, data, hardware estimates, tools, evaluation, pitfalls, and the workflow to serve a fine-tuned model on this server |
| 6 | [ai-landscape.md](ai-landscape.md) | Applications, agents and MCP/A2A, benchmarks, safety and security, privacy and local inference, licenses, EU AI Act, energy and hardware, open problems |
| 7 | [machine-learning-algorithms.md](machine-learning-algorithms.md) | The classical algorithms (linear and logistic regression, trees, random forest, gradient boosting, SVM, k-NN, Naive Bayes, k-means, hierarchical clustering, PCA, MLP, CNN, RNN, Transformer, autoencoders, DBSCAN): intuition, formula, assumptions, pros and cons, when not to use, metrics |
| 8 | [agentic-systems.md](agentic-systems.md) | Traditional AI vs agentic AI vs agentic RAG; the agent loop, ReAct, planning, reflection; multi-agent teams (orchestrator, specialists, shared memory, tools, approval gates); memory; failure modes; building agents on a local model |
| 9 | [agent-protocols.md](agent-protocols.md) | How agents talk, in detail: MCP (agent ↔ tools), A2A (agent ↔ agent), ACP (IBM, merged into A2A), AG-UI, Agent Client Protocol: actors, messages on the wire, complete exchanges, security, when to use which |
| 10 | [ai-ecosystem.md](ai-ecosystem.md) | The tech stack around a model: LLM providers, agent frameworks, RAG, embeddings, MCP servers, guardrails, observability, memory, agent platforms, automation, vector databases; a self-hosted reference stack |
| 11 | [glossary.md](glossary.md) | Terms and acronyms, alphabetical, linked to the chapters |

```mermaid
flowchart LR
    F["1. Fundamentals"] --> T["2. Taxonomy"]
    F --> A["3. LLM anatomy"]
    T --> A
    A --> P["4. Model parameters"]
    A --> TR["5. Training and<br/>fine-tuning"]
    P --> TR
    A --> L["6. Landscape"]
    TR --> L
    F --> ML["7. Classical ML<br/>algorithms"]
    L --> AS["8. Agentic systems"]
    AS --> PR["9. Agent protocols"]
    L --> EC["10. AI ecosystem"]
    PR --> EC
    G[("11. Glossary")] -.-> F
    G -.-> T
    G -.-> A
    G -.-> P
    G -.-> TR
    G -.-> L
```

## Reading paths

### End user (web chat, CLI clients)

1. [ai-fundamentals.md §1–3](ai-fundamentals.md#1-ai-machine-learning-deep-learning-generative-ai): what AI and a model are.
2. [model-taxonomy.md §1–2](model-taxonomy.md#1-the-combination-principle): what the model names in the model picker mean.
3. [llm-anatomy.md §2, §7, §14](llm-anatomy.md#2-tokenizer): tokens, temperature and why reasoning models are slower.
   For your client's settings: [model-parameters.md §2.4 and §8](model-parameters.md#24-recommended-starting-points-per-use-case) (recommended values, troubleshooting).
4. [ai-landscape.md §5](ai-landscape.md#5-safety-security-and-alignment): hallucinations and prompt injection; check what the model says.
5. Then: [CLI quick start](../users/cli-quickstart.md).

### Operator (installs and runs the server)

1. [llm-anatomy.md §8–11](llm-anatomy.md#8-context-window-and-kv-cache): KV cache, MoE, quantization, prefill/decode: the inputs of every sizing decision.
2. [model-parameters.md](model-parameters.md): presets, runtime parameters, where each is set, troubleshooting.
3. [model-taxonomy.md §6](model-taxonomy.md#6-reading-a-model-name): decoding repository names (`35B-A3B`, `Q4_K_M`, `-it`).
4. [ai-landscape.md §2, §6–8](ai-landscape.md#2-privacy-and-why-local-inference): privacy, licenses, AI Act obligations, hardware.
5. [training-and-fine-tuning.md §10](training-and-fine-tuning.md#10-serving-a-fine-tuned-model-on-this-server): deploying a model someone fine-tuned.
6. Then: [catalog.md](../models/catalog.md), [runtimes.md](../administration/runtimes.md), [performance-tuning.md](../administration/performance-tuning.md).

### Developer (clients, agents, fine-tuning)

1. [llm-anatomy.md](llm-anatomy.md) in full, especially §2 (chat templates), §7 (sampling), §12–13 (RAG, tool calling, structured output).
2. [model-parameters.md](model-parameters.md) §2–3 (request-time parameters, structured output, tool calling, reasoning effort).
3. [training-and-fine-tuning.md](training-and-fine-tuning.md) in full.
4. [ai-landscape.md §3–5](ai-landscape.md#3-agents-and-protocols): agents, evaluation, security.
5. [agentic-systems.md](agentic-systems.md) and [agent-protocols.md](agent-protocols.md): agent patterns, MCP, A2A, AG-UI; then [ai-ecosystem.md](ai-ecosystem.md) for the surrounding stack.
6. Then: [clients/README.md](../clients/README.md), the protocol audit [research/agent-protocols.md](../research/agent-protocols.md), [ai-security.md](../research/ai-security.md).

## How this guide relates to the project

| Concept | Where the project implements or documents it |
|---|---|
| Model files, formats, download policy | [catalog.md](../models/catalog.md), [security.md §2](../architecture/security.md#2-model-supply-chain-d-09) |
| Memory estimate (weights + KV cache + overhead) | `src/local_ai_infra/models/estimator.py`, [catalog.md §4](../models/catalog.md#4-memory-estimator-d-10), [models.md §5](../research/models.md#5-memory-estimation) |
| Runtimes (llama.cpp, vLLM, Ollama) | [runtimes.md](../administration/runtimes.md), [research/runtimes.md](../research/runtimes.md) |
| Sampling defaults, presets, runtime parameters | [model-parameters.md](model-parameters.md), [ai-console.md](../administration/ai-console.md), [console-coverage.md](../administration/console-coverage.md), `src/local_ai_infra/apifront/presets.py`, `src/local_ai_infra/runtimes/params.py` |
| Licenses | [licenses.md](../research/licenses.md) |
| Agents, MCP, A2A | [agent-protocols.md](agent-protocols.md) (explained), [research/agent-protocols.md](../research/agent-protocols.md) (audit); server-side agent layer: decision D-11, not started |
| Hardware and accelerators | [hardware-inventory.md](../administration/hardware-inventory.md), [gpu-stacks.md](../research/gpu-stacks.md) |

## Project gaps found while writing this guide

Closed on 2026-12-16: local model import (`local-ai models import`), LoRA adapter serving
(`local-ai models adapters`), DRY/XTC/Mirostat/logit bias/response format as presets, and the
console doc that described a non-existent "sampling defaults" tab
([lora-adapters.md](../administration/lora-adapters.md), [ai-console.md](../administration/ai-console.md)).

| Gap | Details |
|---|---|
| No quality-evaluation tooling | The console benchmarks measure performance (latency, throughput), not answer quality |
