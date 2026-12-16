# The AI landscape: applications, agents, evaluation, safety, licenses, regulation, hardware

| | |
|---|---|
| Scope | Everything around the model itself: what it is used for, agents and their protocols, how quality is measured, risks, privacy and the case for local inference, licenses, the EU AI Act, energy and hardware, open problems |
| Audience | Decision makers, security and compliance engineers, operators |
| Checked | 2026-12-16. Legal content is a technical summary, **not legal advice** |
| Related | [ai-fundamentals.md](ai-fundamentals.md) · [model-taxonomy.md](model-taxonomy.md) · [llm-anatomy.md](llm-anatomy.md) · [training-and-fine-tuning.md](training-and-fine-tuning.md) · [glossary.md](glossary.md) |

## 1. Applications

| Application | What the model does | Model types ([taxonomy](model-taxonomy.md)) | In this project |
|---|---|---|---|
| **Chat assistant** | Answers questions, drafts and rewrites text | Instruct LLM, VLM | Web chat ([web-chat.md](../architecture/web-chat.md)): built-in, Open WebUI or LibreChat |
| **Code assistant** | Completes, explains, refactors and reviews code; runs commands in agent mode | Code LLM, reasoning LLM with tool calling | 21 client adapters: Claude Code, OpenCode, Codex, Aider, Continue, Cline, ... ([clients/README.md](../clients/README.md)) |
| **Agents** | Plan, call tools, observe results, iterate toward a goal | LLM with tool calling, often reasoning | Through clients today; server-side agent layer planned (§3) |
| **RAG / enterprise search** | Answers from your documents with citations | Embedding model, reranker, LLM | Catalog categories `embedding`, `reranker`; RAG in the front ends ([llm-anatomy.md §12](llm-anatomy.md#12-embeddings-rag-and-reranking)) |
| **Document processing** | OCR, extraction to JSON, classification, summarization | OCR/VLM, LLM with structured output, encoder classifiers | OCR models in [models.md §2.8](../research/models.md#28-other-image-generation-ocr-and-document-parsing-detection) |
| **Vision** | Describe, answer questions about, compare images; detect and segment objects | VLM, detection models, SAM | VLMs served with an `mmproj` file (llama.cpp) |
| **Speech** | Transcription (ASR), voice synthesis (TTS), voice assistants | Whisper-class ASR, TTS | Catalog category `audio`; not served by the three LLM runtimes |
| **Image and video generation** | Create or edit images and video | Diffusion models | Catalog category `image`; not served by the current runtimes |
| **Translation** | Between languages | LLM, encoder-decoder | Any multilingual LLM |
| **Robotics** | Perception to physical action | VLA | Out of scope |

## 2. Privacy and why local inference

Sending a prompt to a hosted API sends its content (documents, code, personal data) to a
third party, often in another jurisdiction. Running the model on your own server changes
that:

| Concern | Hosted API | Local inference (this project) |
|---|---|---|
| **Data residency** | Data processed where the provider runs it; contractual guarantees vary | Prompts, documents and outputs stay on your hardware; runtimes bind to loopback and have no egress (`IPAddressDeny=any` in the llama.cpp unit, `OLLAMA_NO_CLOUD=1`, see [runtimes.md](../administration/runtimes.md)) |
| **GDPR** (Regulation (EU) 2016/679) | The provider is a processor (Art. 28 contract) or more; transfers outside the EEA need a legal basis (Chapter V) | You remain the controller; no transfer. GDPR still applies to the prompts, logs and any training data: minimization, retention limits, access control, a DPIA where required |
| **Retention and training** | Provider policies decide whether prompts are logged or used for training | You decide; the project's security research recommends logging metadata (model, token counts, latency), not prompt or completion text, by default ([ai-security.md §7.8](../research/ai-security.md#78-logging-and-privacy-p0)) |
| **Availability and cost** | Pay per token; rate limits; outages; model deprecations | Fixed hardware cost; you pin model revisions (`models.lock`) |
| **Quality** | Frontier closed models are usually ahead | Open-weight models trail but cover most enterprise tasks; pick per task |
| **Responsibility** | Shared with the provider | Yours: patching, security, model choice, monitoring |

Note that **model weights themselves can contain personal data** when they were trained on
it: the European Data Protection Board considers that an AI model trained on personal data is
not automatically anonymous (Opinion 28/2024). Treat fine-tuned weights accordingly
([training-and-fine-tuning.md §5](training-and-fine-tuning.md#5-data-preparation)).

## 3. Agents and protocols

An **agent** is a program in which an LLM chooses actions in a loop: read the goal, decide
on a tool call, observe the result, decide again, until it stops. "Agentic" capability comes
from the **loop and the tools** around the model, not from a different kind of model
(although models are trained for tool use, see LAM in [model-taxonomy.md](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)).

```mermaid
flowchart LR
    G["Goal from user"] --> L["LLM decides next step"]
    L -->|"tool call"| T["Tool: shell, file, search,<br/>database, MCP server"]
    T -->|"observation"| L
    L -->|"done"| A["Answer / result"]
    L -.->|"delegates a sub-task (A2A)"| O["Another agent"]
    O -.-> L
```

| Protocol | Connects | Status (from the project's research, verified 2026-12-15) |
|---|---|---|
| **Function / tool calling** | Model ↔ client code, inside one API request | OpenAI `tools`, Anthropic `tool_use`; supported by the three runtimes with the right templates ([llm-anatomy.md §13](llm-anatomy.md#13-tool-calling-and-structured-output)) |
| **MCP** (Model Context Protocol) | Agent (host/client) ↔ tool and data servers | De facto standard; current revision `2026-07-28` (stateless); governed by the Agentic AI Foundation (Linux Foundation) |
| **A2A** (Agent2Agent) | Agent ↔ agent | v1.0.x; hosted by the Agentic AI Foundation since 2026-08-17 |
| **AG-UI** | Agent ↔ user interface (event stream) | Leading agent-to-front-end protocol |

Each protocol explained with its messages and complete exchanges: [agent-protocols.md](agent-protocols.md).
Agent patterns and multi-agent teams: [agentic-systems.md](agentic-systems.md). Normative
detail, security analysis and recommendations: [research/agent-protocols.md](../research/agent-protocols.md#1-executive-summary).
In this project the server-side agent layer (decision **D-11**: MCP / A2A / AG-UI) is
**not started** ([overview.md §6](../architecture/overview.md#6-design-decisions)); clients
such as Claude Code or OpenCode run their own agent loop and MCP servers against the
server's OpenAI- or Anthropic-compatible endpoints.

Agents multiply risk: a model that can act can be manipulated into acting (§5).

## 4. Evaluation and benchmarks

Two different questions are often confused:

| Question | Metrics | Tools in this project |
|---|---|---|
| **Is the model good at the task?** (quality) | Accuracy on benchmarks and on your own held-out set; human or LLM-as-judge preference | None built in; use evaluation harnesses ([training-and-fine-tuning.md §8.2](training-and-fine-tuning.md#82-evaluation)) |
| **Does the server serve it well?** (performance) | TTFT, inter-token latency, output tokens/s, throughput under concurrency, error and 429 rates | Console Playground and Benchmarks pages ([ai-console.md](../administration/ai-console.md#playground-and-benchmarks)); synthetic probes of the monitoring agent ([observability.md](../architecture/observability.md)) |

Common quality benchmarks (examples, not an endorsement):

| Area | Benchmarks |
|---|---|
| Knowledge and reasoning | MMLU (2020), MMLU-Pro (2024), GPQA (2023), Humanity's Last Exam (2025), ARC-AGI (1 and 2) |
| Math | GSM8K (2021), MATH (2021), AIME problems |
| Code | HumanEval (2021), LiveCodeBench (2024), SWE-bench / SWE-bench Verified (2023–2024) |
| Instruction following | IFEval (2023) |
| Tool calling | Berkeley Function-Calling Leaderboard (BFCL) |
| Embeddings and retrieval | MTEB (2022) |
| Human preference | LMArena (formerly Chatbot Arena): pairwise votes, Elo-style ranking |

Limits:

- **Contamination**: benchmark items leak into training data; scores rise without real
  improvement. Newer "live" benchmarks rotate questions.
- **Saturation**: top models reach the ceiling (MMLU, GSM8K), so the benchmark no longer
  separates them.
- **Narrow format**: multiple-choice scores say little about long, open-ended work.
- **Vendor-reported numbers** use different prompts, sampling and harnesses; compare only
  results produced under identical conditions.
- **Quantization and runtime matter**: a model served at Q4 with a given template is not the
  model that was benchmarked at BF16. Evaluate what you serve.
- **Your data beats leaderboards**: 100–300 real, graded requests from your users predict
  satisfaction better than any public score **(rule of thumb)**.

## 5. Safety, security and alignment

**Alignment** is the work of making a model behave according to its developers' intent
(helpful, honest, harmless); **safety** covers misuse and harmful outputs; **security**
covers attacks on the system around the model. Project-specific threat research:
[ai-security.md](../research/ai-security.md); controls: [security.md](../architecture/security.md).

| Risk | What happens | Mitigations (and where the project addresses them) |
|---|---|---|
| **Hallucination** (confabulation) | Fluent, confident, wrong statements; invented citations, APIs or packages | RAG with citations; low temperature for factual tasks; ask for "I don't know"; human review for consequential outputs; never trust generated package names blindly ("slopsquatting") |
| **Prompt injection** (OWASP LLM01) | Text in the input overrides the developer's instructions. **Direct**: the user types it. **Indirect**: it hides in a web page, document, e-mail or tool output the model reads | No complete fix exists. Treat model output as untrusted; least-privilege tools; human confirmation for side effects; isolate untrusted content ([ai-security.md §7.7](../research/ai-security.md#77-prompt-injection-and-tool-safety-p0-for-the-design-p1-for-implementation)) |
| **Jailbreak** | Prompts that bypass the model's safety training (role-play, encodings, many-shot) | Guard models (Llama Guard, Prompt Guard), output filtering, monitoring, usage policies |
| **Sensitive information disclosure / data leakage** (LLM02) | The model reveals secrets from its prompt, from RAG documents the user should not see, or from training data | Access control on retrieval *before* the prompt; no secrets in system prompts (LLM07, system prompt leakage); per-user identity at the API front ([web-chat.md](../architecture/web-chat.md)) |
| **Supply chain** (LLM03) | Malicious model files (pickle code execution), poisoned weights, compromised runtimes | Safetensors/GGUF only, pickle and remote-code refusal, SHA pinning, hash checks, CVE minimum versions ([security.md §2](../architecture/security.md#2-model-supply-chain-d-09)) |
| **Data and model poisoning** (LLM04) | Training or RAG data manipulated to plant backdoors or bias | Provenance of models and documents; curated catalog with provenance labels |
| **Improper output handling** (LLM05) | Model output passed unescaped to a shell, SQL, HTML | Validate and escape; structured output with schemas |
| **Excessive agency** (LLM06) | An agent has more tools or permissions than needed | Least privilege, confirmations, sandboxing |
| **Vector and embedding weaknesses** (LLM08) | Cross-tenant leakage or poisoning in RAG stores | Per-tenant indexes, access-controlled retrieval |
| **Misinformation** (LLM09) | Users over-rely on wrong outputs | UI disclosure, citations, training (AI literacy, §7) |
| **Unbounded consumption** (LLM10) | Denial of service or cost explosion via long prompts or many requests | Quotas, token limits, concurrency limits and 429 with `Retry-After` in the API front ([overview.md §3.1](../architecture/overview.md#31-configuration-store)) |

The OWASP Top 10 for LLM Applications 2025, MITRE ATLAS and the NIST AI RMF are mapped in
[ai-security.md §3](../research/ai-security.md#3-frameworks-and-taxonomies).

## 6. Licenses: open weights versus open source

| Term | Meaning |
|---|---|
| **Open source (software)** | Released under a license meeting the OSI Open Source Definition: no restriction on field of use or users |
| **Open Source AI** | OSI Open Source AI Definition **v1.0** (released 2024-10-28): weights *and* training code *and* sufficiently detailed information about the training data, all under OSI-approved terms. Few models qualify (Ai2 OLMo is a commonly cited example) |
| **Open weights** | The weights can be downloaded. Says nothing about the rights granted |
| **Restricted open weights** | Downloadable with conditions: acceptable-use policies, user or revenue thresholds, naming obligations, non-commercial or research-only clauses |

| License family | Examples | Key conditions (summary; read the text) |
|---|---|---|
| Apache-2.0 | Qwen3.5 and most Qwen, Mistral Small/Ministral, Gemma 4, gpt-oss, OLMo, Granite | Permissive, patent grant, keep notices |
| MIT | DeepSeek V3-0324 and later, R1, Phi | Permissive, keep notice |
| Llama Community License | Llama 3.x, Llama 4 | Acceptable use policy; separate license needed above 700M monthly active users; "Built with Llama" attribution and naming rules for derivatives |
| Gemma Terms of Use | Gemma 1–3 (not Gemma 4) | Use restrictions (prohibited use policy) passed on to derivatives |
| Non-commercial (CC BY-NC, MNPL, research licenses) | Codestral 22B, Command A, some FLUX and Qwen-Image | No commercial use |
| "Modified MIT" and vendor licenses | Kimi, MiniMax, some Mistral 2026 models | Not MIT: attribution display, revenue caps, service bans |
| AGPL-3.0 | Ultralytics YOLO | Network copyleft |

The project classifies each catalog entry's license, requires a critical confirmation for
restricted, non-commercial, research-only and AGPL classes, and never installs `needs-review`
unattended ([catalog.md §3](../models/catalog.md#3-security-policy-d-09)). Full analysis:
[licenses.md](../research/licenses.md#2-terminology-available-weights-do-not-mean-freedom-to-use).
A fine-tuned model inherits its base model's license ([licenses.md §4.5](../research/licenses.md#45-base-model-inheritance-applies-everywhere)).

## 7. Regulation: EU AI Act

The **AI Act**, Regulation (EU) **2024/1689**, entered into force on **2024-08-01** and applies
in stages. It was amended by the **Digital Omnibus on AI**, Regulation (EU) **2026/1744**
(Parliament vote 2026-06-16, Council adoption 2026-06-29, published in the Official Journal
2026-07-24, in force 2026-07-27), which postponed the high-risk obligations.

```mermaid
flowchart LR
    A["2024-08-01<br/>Entry into force"] --> B["2025-02-02<br/>Prohibited practices (Art. 5)<br/>AI literacy (Art. 4)"]
    B --> C["2025-08-02<br/>GPAI model obligations<br/>(Chapter V), governance,<br/>penalties"]
    C --> D["2026-07-27<br/>Omnibus in force;<br/>rewritten Art. 4"]
    D --> E["2026-08-02<br/>General application;<br/>Art. 50 transparency;<br/>fines on GPAI providers"]
    E --> F["2026-12-02<br/>Two new prohibitions;<br/>Art. 50(2) marking for<br/>pre-Aug-2026 systems"]
    F --> G["2027-08-02<br/>GPAI models placed on the<br/>market before 2025-08-02<br/>must comply"]
    G --> H["2027-12-02<br/>High-risk, Annex III<br/>(was 2026-08-02)"]
    H --> I["2028-08-02<br/>High-risk, Annex I products<br/>(was 2027-08-02)"]
```

### 7.1 Roles

| Role | Who, in a local-ai-infra deployment |
|---|---|
| **Provider of a GPAI model** (general-purpose AI model) | The model publisher (Meta, Mistral, Alibaba, ...). Obligations: technical documentation, information for downstream providers, copyright policy, training-content summary (Art. 53); extra duties for models with **systemic risk** (Art. 55; presumed above 10²⁵ training FLOPs). Providers releasing under a free and open-source license are exempt from some documentation duties unless the model has systemic risk (Art. 53(2)) |
| **Provider of an AI system** | Whoever builds a system (for example an internal chat assistant on this server) and puts it into service under its own name, **including for internal use** |
| **Deployer** | An organization using an AI system under its authority (not purely personal use) |
| **Modifier of a GPAI model** | Fine-tuning can make you the provider of a *modified* model. The Commission's GPAI guidelines (July 2025) use an indicative threshold: the modification uses more than one third of the original model's training compute. Ordinary LoRA fine-tuning is far below it **(check the current guidelines for your case)** |

### 7.2 Obligations most relevant to operators of this server

| Obligation | Applies from | What it means in practice |
|---|---|---|
| **AI literacy** (Art. 4, rewritten by the Omnibus) | 2025-02-02 (new text 2026-07-27) | Providers and deployers take measures so that staff operating or using AI systems have sufficient AI literacy. This guide can be part of that |
| **Prohibited practices** (Art. 5) | 2025-02-02; two additions from 2026-12-02 (non-consensual intimate content and child sexual abuse material generation) | Do not build or use banned systems (social scoring, manipulative techniques, certain biometric uses, ...) |
| **Transparency** (Art. 50) | 2026-08-02 | Systems interacting with people must disclose that they are AI (provider duty, Art. 50(1)); generated synthetic content must be machine-readably marked (Art. 50(2); systems placed on the market before 2026-08-02 have until 2026-12-02); deployers disclose deepfakes and AI-generated text published to inform the public (Art. 50(4)) |
| **High-risk systems** (Annex III: employment, credit, education, essential services, law enforcement, ...) | **2027-12-02** (Annex I products: 2028-08-02) | Only if *your use case* is high-risk: risk management, data governance, logging, human oversight, registration; deployers must follow instructions, monitor, keep logs, and in some cases run a fundamental-rights impact assessment |
| **GPAI provider duties** (Art. 53, 55) | 2025-08-02 (legacy models 2027-08-02) | Mostly the publisher's; check that the model you deploy comes with the documentation downstream providers are entitled to |

Running a model on your own server does not exempt you from the AI Act: the obligations
follow the **use**, not the hosting location. The Omnibus date changes were checked against
the European Parliament's Legislative Train page; the article-level details of the amended
text (Art. 4 wording, Art. 50(2) transition, new Art. 5 points) come from a secondary
summary and should be read in the Official Journal text before relying on them
**(partially verified)**.

## 8. Energy and hardware

| Component | Why it matters for inference |
|---|---|
| **GPU** | Thousands of cores for matrix multiplication; tensor cores for low-precision math (FP16, FP8, FP4). NVIDIA (CUDA), AMD (ROCm), Intel (SYCL/Level Zero), and Vulkan as a portable backend ([gpu-stacks.md](../research/gpu-stacks.md)) |
| **VRAM capacity** | Decides which model, quantization, context and concurrency fit: weights + KV cache + overhead ([llm-anatomy.md §8](llm-anatomy.md#8-context-window-and-kv-cache), [catalog.md §4](../models/catalog.md#4-memory-estimator-d-10)) |
| **Memory bandwidth** | Decides single-stream decode speed, because every generated token reads all active weights: HBM (datacenter GPUs, several TB/s) > GDDR (consumer GPUs, about 0.5–1.8 TB/s) > unified memory (Apple, AMD Strix Halo, about 0.25–0.8 TB/s) > dual-channel DDR5 (about 0.1 TB/s) **(order-of-magnitude figures)** |
| **Compute (TFLOPS)** | Decides prefill speed (TTFT on long prompts) and throughput at high concurrency |
| **Interconnect** (NVLink, PCIe, Infinity Fabric) | Matters when a model is split across GPUs (tensor or pipeline parallelism) |
| **CPU and RAM** | Fallback inference (llama.cpp with AVX2/AVX-512/AMX/NEON), MoE expert offload, tokenization, the API front |
| **NPU** (neural processing unit) | Low-power accelerators in laptops and phones (Intel, AMD, Qualcomm, Apple). Good for small models and on-device features; limited runtime support for large LLMs on Linux servers |

The project inventories these resources read-only and turns them into a readiness verdict and
recommendations ([hardware-inventory.md](../administration/hardware-inventory.md)), and tunes
the host and runtime profile ([performance-tuning.md](../administration/performance-tuning.md)).

**Energy.** Training frontier models consumes gigawatt-hours, but across a model's life
**inference** dominates. The IEA estimated data-center electricity use at about 415 TWh in
2024 (about 1.5% of world electricity), with AI a fast-growing share, and projected about
945 TWh by 2030 in its base case. For a local server, energy per answer is driven by GPU power
draw × generation time: quantization, MoE models, right-sized context, batching and
avoiding needless reasoning tokens all reduce it. The monitoring stack exports GPU power
(DCGM / AMD exporters), so energy per token can be measured rather than guessed.

## 9. Limits and open problems

| Problem | State in late 2026 |
|---|---|
| **Hallucination** | Reduced by RAG, reasoning and calibration training; not solved. Models remain poorly calibrated about what they know |
| **Reasoning reliability** | Strong on math and code benchmarks; brittle on novel problems, long multi-step tasks and planning (ARC-AGI-2 remains hard for most systems) |
| **Long context** | Advertised windows reach 1M+ tokens, but recall and reasoning degrade well before the limit ("lost in the middle", Liu et al. 2023); cost grows with context |
| **Prompt injection** | No general defense; system design (least privilege, isolation, confirmation) is the mitigation |
| **Interpretability** | Mechanistic interpretability makes progress on features and circuits, but models remain largely opaque; reasoning traces are not faithful explanations |
| **Evaluation** | Contamination and saturation; no consensus metric for agentic or open-ended work |
| **Data** | High-quality human text is finite; growing reliance on synthetic data; copyright litigation over training data in several jurisdictions |
| **Bias and fairness** | Models reflect their training data; evaluation is context-specific |
| **Cost and energy** | Falling per token, rising in total |
| **Openness** | Many "open" models are open weights only; few publish data and training code (§6) |

## Sources

All checked 2026-12-16 unless noted.

- Regulation (EU) 2024/1689 (AI Act). https://eur-lex.europa.eu/eli/reg/2024/1689/oj
- European Parliament, Legislative Train, "Digital Omnibus on AI": adopted, Regulation (EU) 2026/1744, signed 2026-07-08, OJ 2026-07-24; Annex III high-risk 2027-12-02, Annex I 2028-08-02; Art. 50 marking 2026-12-02 for pre-August-2026 systems; new prohibitions. https://www.europarl.europa.eu/legislative-train/package-digital-package/file-digital-omnibus-on-ai
- AI Act Guide, "Digital Omnibus on AI: Regulation (EU) 2026/1744" (secondary summary: entry into force 2026-07-27, Art. 4 rewrite, GPAI Chapter V unchanged, Art. 101 fines from 2026-08-02). https://aiactguide.net/digital-omnibus/
- European Commission, "Guidelines for providers of general-purpose AI models" and "General-Purpose AI Code of Practice", July 2025. https://digital-strategy.ec.europa.eu/en/policies/guidelines-gpai-providers (**not re-read on 2026-12-16**)
- Regulation (EU) 2016/679 (GDPR). https://eur-lex.europa.eu/eli/reg/2016/679/oj
- EDPB, Opinion 28/2024 on certain data protection aspects related to the processing of personal data in the context of AI models, 2024-12-17. https://www.edpb.europa.eu/our-work-tools/our-documents/opinion-board-art-64/opinion-282024-certain-data-protection-aspects_en
- OWASP, "Top 10 for LLM Applications 2025". https://genai.owasp.org/llm-top-10/
- MITRE ATLAS. https://atlas.mitre.org/ ; NIST AI Risk Management Framework (AI RMF 1.0), 2023. https://www.nist.gov/itl/ai-risk-management-framework
- Greshake et al., "Not what you've signed up for: Compromising Real-World LLM-Integrated Applications with Indirect Prompt Injection", 2023. https://arxiv.org/abs/2302.12173
- Open Source Initiative, "The Open Source AI Definition 1.0", 2024-10-28. https://opensource.org/ai/open-source-ai-definition
- Model Context Protocol specification. https://modelcontextprotocol.io/specification ; A2A protocol. https://a2a-protocol.org/ (status as summarized in [agent-protocols.md](../research/agent-protocols.md), verified 2026-12-15)
- Hendrycks et al., "MMLU", 2020. https://arxiv.org/abs/2009.03300 ; Wang et al., "MMLU-Pro", 2024. https://arxiv.org/abs/2406.01574 ; Rein et al., "GPQA", 2023. https://arxiv.org/abs/2311.12022 ; Chen et al., "HumanEval", 2021. https://arxiv.org/abs/2107.03374 ; Jimenez et al., "SWE-bench", 2023. https://arxiv.org/abs/2310.06770 ; Zhou et al., "IFEval", 2023. https://arxiv.org/abs/2311.07911 ; Muennighoff et al., "MTEB", 2022. https://arxiv.org/abs/2210.07316 ; Phan et al., "Humanity's Last Exam", 2025. https://arxiv.org/abs/2501.14249 ; Chollet et al., ARC Prize. https://arcprize.org/
- Liu et al., "Lost in the Middle: How Language Models Use Long Contexts", 2023. https://arxiv.org/abs/2307.03172
- International Energy Agency, "Energy and AI", 2025-04 (415 TWh in 2024; about 945 TWh in 2030, base case). https://www.iea.org/reports/energy-and-ai
- Project: [ai-security.md](../research/ai-security.md), [licenses.md](../research/licenses.md), [agent-protocols.md](../research/agent-protocols.md), [security.md](../architecture/security.md), [overview.md](../architecture/overview.md), [gpu-stacks.md](../research/gpu-stacks.md).
