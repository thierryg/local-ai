# Model taxonomy: what the acronyms mean

| | |
|---|---|
| Scope | The acronyms used to describe AI models (LLM, VLM, MoE, SLM, ...), what each one really classifies, and how they combine |
| Audience | Anyone reading a model card, a catalog entry or a vendor announcement |
| Checked | 2026-12-16 (every claim below has a source in [Sources](#sources); points that could not be verified are marked **(unverified)**) |
| Related | [ai-fundamentals.md](ai-fundamentals.md) · [llm-anatomy.md](llm-anatomy.md) · [glossary.md](glossary.md) · [catalog categories](../models/catalog.md#1-data-model) |

## 1. The combination principle

Model acronyms do not all classify the same thing. Some describe **what the model does**
(its inputs and outputs), some describe **how it is built** (its architecture), and some
describe **its size or how it was trained**. A single model therefore carries several labels
at once, one per axis:

- an SLM (size) can also be a VLM (function): Gemma 4 E4B is a small model that reads images
  and audio ([models.md §2.1](../research/models.md#21-general-purpose-llms));
- a VLM (function) can use an MoE architecture: Qwen3-VL-30B-A3B and Llama 4 Scout are
  mixture-of-experts models that read images;
- an LRM (function) is, in practice, an ordinary decoder-only Transformer LLM that was trained
  to produce a reasoning trace: DeepSeek-R1 is an LLM, an LRM and an MoE at the same time.

```mermaid
flowchart LR
    M(["One model, e.g. Qwen3-VL-30B-A3B-Thinking"])
    M --> F["Function axis: VLM + LRM<br/>(image + text in, text out, reasons first)"]
    M --> A["Architecture axis: MoE Transformer<br/>(30B total, about 3B active per token)"]
    M --> S["Size / training axis: mid-size,<br/>instruction-tuned, RL-trained for reasoning"]
```

Many acronyms are **informal**. Only a few (Transformer, MoE, SSM, BERT-style MLM) are tied to
a precise technical definition in a paper; others (SLM, LRM, LAM) are community or marketing
labels whose boundaries vary between authors. When a vendor uses a new acronym, ask which
axis it describes and whether a paper or model card backs it.

The project catalog uses a single, deliberately coarse **category** per entry (`llm`,
`reasoning`, `code`, `vision`, `audio`, `embedding`, `reranker`, `image`, `other`) plus
separate facts for `modalities`, `parameters` and `active_parameters`
([catalog.md §1](../models/catalog.md#1-data-model)). That is the same multi-axis idea:
category ≈ function, `active_parameters` ≠ `parameters` ⇒ MoE, `parameters` ⇒ size.

## 2. Axis 1: by what the model does (inputs → outputs)

| Acronym | Expansion | Inputs → outputs | How it works (short) | Verified examples (late 2026 where possible) |
|---|---|---|---|---|
| **LLM** | Large Language Model | Text → text | Predicts the next token, one token at a time (autoregressive). See [llm-anatomy.md](llm-anatomy.md) | GPT, Claude, Gemini, Llama, Qwen, Mistral, DeepSeek; open weights listed in [models.md §2.1](../research/models.md#21-general-purpose-llms) |
| **VLM** | Vision-Language Model | Image (+ text) → text (most common meaning) | Usually a vision encoder whose output is projected into the LLM's embedding space; some models are trained natively multimodal | LLaVA (2023), Qwen3-VL, InternVL3.5, Pixtral, Molmo3, Gemma 4, Qwen3.5 and later ([models.md §2.4](../research/models.md#24-vision-and-multimodal-image-or-video-in-text-out)) |
| **MLLM** | Multimodal Large Language Model | Several modalities (text, image, audio, video) → text (sometimes also image or audio out) | Same principle as a VLM with more encoders (and sometimes decoders) | Gemini (text, image, audio, video, code in), Gemma 4 E2B/E4B (image, audio), Phi-4-multimodal |
| **LRM** | Large Reasoning Model | Text (± image) → reasoning trace + answer | An LLM trained, usually with reinforcement learning, to generate a long chain of intermediate "thinking" tokens before the answer | OpenAI o1 (2024-09), DeepSeek-R1 (2025-01), QwQ-32B, Phi-4-reasoning, Olmo-3.1-32B-Think; since 2025 most families ship reasoning as a **mode** (thinking on/off, `reasoning_effort`) rather than a separate model ([models.md §2.2](../research/models.md#22-reasoning-and-math-or-science-models)) |
| **LAM** | Large Action Model | Request → actions (function calls, API calls, GUI clicks) | In published work: an LLM fine-tuned on action trajectories and function-calling data, run inside an agent framework that executes the actions | Salesforce xLAM (paper 2024-09, xLAM-2 2025); Microsoft "Large Action Models: From Inception to Implementation" (2024-12, Windows GUI agent data collected with UFO). **Rabbit's "LAM" is a product claim without a published model or paper** (see corrections) |
| **VLA** | Vision-Language-Action model | Camera images + instruction + robot state → robot actions | A VLM backbone plus an action decoder ("action expert") that outputs action tokens or continuous action chunks | RT-2 (Google DeepMind 2023, coined the term), OpenVLA (2024), π0 (Physical Intelligence 2024), Gemini Robotics (2025-03) and Gemini Robotics 1.5 (2025-09-25, partners only), SmolVLA (Hugging Face 2025-06, 450M, open) |
| **SAM** | Segment Anything Model | Image (SAM 2: also video) + prompt (points, boxes, masks; SAM 3: also short text "concepts" or image exemplars) → object masks | A promptable segmentation model: image encoder, prompt encoder, light mask decoder. It is a **specific Meta model family**, not a general class like "LLM" | SAM (2023-04), SAM 2 (2024-07, video), SAM 3 (2025-11-19, 848M, concept prompts) |
| **LCM** (1) | Large Concept Model | Text or speech → text or speech, sentence by sentence | Predicts the **next sentence embedding** in Meta's SONAR space instead of the next token; a SONAR decoder turns embeddings back into text | Meta FAIR research (2024-12): 1.6B models, one scaled to 7B. Research only, not a production model family |
| **LCM** (2) | Latent Consistency Model | Text (+ image) → image | A diffusion model distilled so that it generates an image in about 1–4 sampling steps instead of 25–50 | LCM-Dreamshaper, LCM-LoRA (2023) |

**The LCM ambiguity.** "LCM" means two unrelated things. In an image-generation context
(Stable Diffusion tooling, ComfyUI) it is almost always the *Latent Consistency Model*; in an
LLM research context it is Meta's *Large Concept Model*. Expand the acronym on first use.

### 2.1 Function categories the user's list did not cover

| Category | Inputs → outputs | Notes and examples |
|---|---|---|
| **Embedding model** | Text (or image) → a fixed-length vector | Used for semantic search and RAG ([llm-anatomy.md §12](llm-anatomy.md#12-embeddings-rag-and-reranking)). Examples: bge-m3, Qwen3-Embedding, embeddinggemma-2, nomic-embed-text-v2-moe ([models.md §2.6](../research/models.md#26-embeddings)) |
| **Reranker** | (query, document) pair → relevance score | Usually a cross-encoder; reorders the top results of a vector search. Examples: bge-reranker-v2-m3, Qwen3-Reranker ([models.md §2.7](../research/models.md#27-rerankers)) |
| **Diffusion model** (image, video, audio) | Text (+ image) → image/video/audio | Learns to remove noise step by step. Examples: Stable Diffusion 3.5, FLUX.1/FLUX.2 ([models.md §2.8](../research/models.md#28-other-image-generation-ocr-and-document-parsing-detection)). Diffusion **language** models (masked-diffusion text generators such as LLaDA, 2025) also exist and are still mostly research |
| **ASR** (speech-to-text) | Audio → text | Whisper, Parakeet, Canary, Voxtral, Qwen3-ASR ([models.md §2.5](../research/models.md#25-audio-speech-to-text-and-text-to-speech)) |
| **TTS** (text-to-speech) | Text → audio | Kokoro, Piper, Qwen3-TTS |
| **OCR / document parsing** | Page image → text, layout, tables | DeepSeek-OCR-2, GLM-OCR, granite-docling. Many are small VLMs |
| **Object detection** | Image → boxes + labels | DETR, RT-DETR, YOLO (note: YOLO weights are AGPL-3.0) |
| **Code model** | Text/code → code | An LLM specialized by continued pretraining and fine-tuning on code: Qwen3-Coder, Devstral, Codestral ([models.md §2.3](../research/models.md#23-code-models)) |
| **Guard / safety classifier** | Prompt or answer → safe/unsafe label | Llama Guard, Llama Prompt Guard 2, gpt-oss-safeguard |

## 3. Axis 2: by how the model is built (architecture)

| Acronym | Expansion | What it is | Status and examples |
|---|---|---|---|
| **Transformer** | — | Neural network built from attention layers and feed-forward layers (Vaswani et al., 2017). The default architecture of LLMs since 2018 | Almost every model in [models.md](../research/models.md) |
| **Dense** | — | Every parameter is used for every token | Llama 3.1 8B/70B, Qwen3.5-9B, Gemma 4 31B |
| **MoE** | Mixture of Experts | Inside each MoE layer, a small **router** (gating network) picks a few **experts** (feed-forward sub-blocks) for each token. Many parameters in total, few active per token | Mixtral 8x7B (2 of 8 experts per layer, 46.7B total, 12.9B active), DeepSeek-V3/V4, Qwen3.5-35B-A3B, gpt-oss, Llama 4. Memory scales with **total** parameters, compute per token with **active** parameters ([llm-anatomy.md §9](llm-anatomy.md#9-mixture-of-experts-routing)) |
| **SSM** | State Space Model | Sequence layer that keeps a fixed-size recurrent state instead of attending to every past token; compute is linear in sequence length | S4 (2021), Mamba (2023-12), Mamba-2 (2024). Today mostly used in **hybrids** with a few attention layers: Jamba, Falcon-H1, Nemotron-H / Nemotron-3-Nano ([models.md §5.5](../research/models.md#55-hybrid-architectures-linear-attention-or-state-space-layers)) |
| **Linear attention** | — | Attention variants with a fixed-size state (for example Gated DeltaNet) | Qwen3.5 and later mix linear-attention and full-attention layers (`layer_types` in `config.json`) |
| **RNN** | Recurrent Neural Network | Processes a sequence one element at a time, carrying a hidden state; LSTM (1997) and GRU (2014) are the classic variants | Ancestor of the Transformer for language (seq2seq, 2014). Revived in modern forms (RWKV, xLSTM; SSMs are a related family) |
| **CNN** | Convolutional Neural Network | Applies small learned filters across an image (or sequence) | Dominant in vision from AlexNet (2012) to about 2020, still widely used (detection, on-device vision, audio front ends). Not an alternative to LLMs for text generation |
| **LNN** | Liquid Neural Network | Continuous-time recurrent network whose neurons have input-dependent ("liquid") time constants (Liquid Time-constant Networks, Hasani et al., AAAI 2021) | Research from MIT CSAIL; Liquid AI (spin-off) ships LFM models, but LFM2 is described by its authors as a hybrid of short convolutions and attention, not a pure LTC network. Do not confuse with *Logical* Neural Networks (IBM, 2020) |
| **HRM** | Hierarchical Reasoning Model | A small (27M-parameter) recurrent architecture with two coupled modules: a slow **high-level** module and a fast **low-level** module that iterates several steps per high-level step, all in latent space within one forward pass, with adaptive halting. Trained from scratch on about 1,000 examples per task (Sudoku, mazes, ARC) | Sapient Intelligence, arXiv 2025-06 (revised to v4 2026-09-30). Not a language model and not a planner/executor agent. ARC Prize's independent analysis (2025-08) found the hierarchy contributes little; the outer refinement loop drives most gains. Successor: Tiny Recursive Model (TRM, 7M, 2025-10) |
| **Encoder-only / decoder-only / encoder-decoder** | — | Which halves of the original Transformer are kept: encoders read everything at once (BERT), decoders generate left to right (GPT, Llama), encoder-decoders read then generate (T5, Whisper) | See [llm-anatomy.md §6](llm-anatomy.md#6-encoder-only-decoder-only-encoder-decoder) |
| **MLA** | Multi-head Latent Attention | Attention that caches a compressed latent instead of full keys and values | DeepSeek-V2 and later, Kimi K2; changes the KV-cache formula ([models.md §5.4](../research/models.md#54-mla-multi-head-latent-attention-deepseek-v2v3-kimi-k2-glm-47-flash-mistral-small-4)) |

## 4. Axis 3: by size and by how the model was trained

| Label | Meaning | Notes and examples |
|---|---|---|
| **SLM** | Small Language Model | An LLM small enough for a laptop, phone or single consumer GPU. **No formal threshold**: authors use "below about 1B", "below 4B" or "below 10–14B". Often quantized. Examples: Phi-3/Phi-4-mini (3.8B), Llama 3.2 1B/3B, Gemma 4 E2B/E4B, Qwen3.5 0.8B–4B, SmolLM3, Ministral 3 3B |
| **MLM** | Masked Language Model | A **training objective** (hide about 15% of tokens and predict them using context on both sides) and, by extension, the encoder-only models trained with it: BERT (2018), RoBERTa (2019), DeBERTa, ModernBERT (2024-12). Used for classification, entity extraction, search, embeddings and rerankers, **not for free-form generation**. Caution: "MLM" is sometimes used for "multimodal language model" |
| **CLM** | Causal Language Model | The objective of GPT-style LLMs: predict the next token from the left context only |
| **Base (pretrained) model** | Output of pretraining only | Continues text; does not follow instructions reliably. Repos often end in `-Base` |
| **Instruct / chat model** | Base model + supervised fine-tuning + preference alignment | Follows instructions, uses a chat template. Repos end in `-Instruct`, `-it`, `-Chat`. This is what the server normally serves |
| **Thinking / reasoning variant** | Instruct model + RL for reasoning | `-Thinking`, `-Reasoning`, or a runtime switch |
| **Distilled model** | A smaller "student" trained on the outputs of a larger "teacher" | DeepSeek-R1-0528-Qwen3-8B (an 8B Qwen3 fine-tuned on R1 outputs). The name contains *both* models; the license of each may apply ([licenses.md §4.5](../research/licenses.md#45-base-model-inheritance-applies-everywhere)) |
| **Quantized variant** | Same model, weights stored with fewer bits | `-GGUF`, `-AWQ`, `-FP8`, `Q4_K_M` in the file name ([llm-anatomy.md §10](llm-anatomy.md#10-quantization)) |
| **Foundation model / GPAI model** | A large model trained on broad data, adaptable to many tasks | "Foundation model": Stanford CRFM, 2021. "General-purpose AI model" is the EU AI Act's legal term ([ai-landscape.md §7](ai-landscape.md#7-regulation-eu-ai-act)) |

## 5. Corrections and qualifications to the common summary

The summary this chapter was built from was broadly right. These points were corrected or
qualified after checking primary sources on 2026-12-16:

| # | Common claim | What the sources say |
|---|---|---|
| 1 | "An LLM is text to text" | True for the classic decoder-only LLM. Most 2025–2026 flagship "LLMs" are natively multimodal (Gemini, Claude, GPT, Qwen3.5 and later, Gemma 4), so the LLM / VLM / MLLM boundary is now a matter of which modalities are enabled, not of model families |
| 2 | "A VLM is a vision encoder plugged into an LLM; GPT-4V, LLaVA" | Accurate for LLaVA (CLIP ViT encoder + projection + Vicuna LLM). OpenAI's GPT-4V system card does **not** disclose the architecture, so GPT-4V cannot be cited as an example of that design. Natively multimodal models (Gemini, Chameleon-style early fusion) are trained on mixed modalities from the start |
| 3 | "MLLM: text, image, video, audio, 3D" | Gemini's technical report covers text, image, audio and video input. 3D input exists only in specific research models; it is not a property of MLLMs in general |
| 4 | "An LRM reasons step by step before answering" | Correct, with two qualifications: an LRM is **not a different architecture** (it is an LLM trained with reinforcement learning on verifiable tasks), and providers may hide or summarize the raw trace (OpenAI o1). "LRM" is an informal label |
| 5 | "LAM: Rabbit, Salesforce xLAM, Microsoft UFO" | **xLAM** is a published family of models (paper and weights). **Rabbit's LAM** was announced as the core of the r1 device (2024-01) but no model, paper or benchmark was published; independent reviews reported the promised app-using capability missing at launch, and Rabbit's own FAQ says it relies on third-party LLMs. Treat it as a product/marketing term. **Microsoft UFO** is an **agent framework** (UFO 2024-02, UFO² 2025-04, UFO³ Galaxy 2025-11) that calls external LLMs such as GPT-4o; it is not a model. Microsoft's separate LAM paper (2024-12) used UFO to collect training data |
| 6 | "VLA: vision + language → physical commands" | Correct in substance. Outputs are robot actions (discretized action tokens in RT-2, continuous action chunks generated by flow matching in π0 and SmolVLA), sent to the robot's low-level controller. Gemini Robotics 1.5 is available to selected partners only; its planner counterpart Gemini Robotics-ER 1.5 is available through the Gemini API |
| 7 | "SAM: image → masks" | SAM is **promptable**: it needs a point, box or mask prompt (SAM 1), and SAM 3 (2025-11) adds short noun-phrase and exemplar prompts. SAM 2 handles video. SAM names one Meta model family, not a category |
| 8 | "LCM predicts the next sentence as a SONAR embedding; research" | Confirmed (Meta FAIR, arXiv 2024-12; 1.6B and 7B experiments; the authors call it a proof of feasibility). The *Latent Consistency Model* generates images in about 1–4 steps (paper: "2~4 steps", with 1-step results) |
| 9 | "MoE: a router sends each token to a few experts; all experts must fit in memory" | The routing decision is taken **in every MoE layer**, not once per token, and experts are feed-forward sub-blocks, not complete sub-networks or topic specialists. All experts must be **resident**, but not necessarily in VRAM: llama.cpp can keep expert tensors in system RAM (slower). The project estimator counts total parameters ([catalog.md §4](../models/catalog.md#4-memory-estimator-d-10)) |
| 10 | "SSM, RNN, CNN, LNN: alternatives to or ancestors of the Transformer" | RNNs and CNNs are ancestors and remain in use; SSMs (Mamba) are current alternatives, now mostly combined with attention in **hybrid** models. LNN = **Liquid** Neural Network (continuous-time RNN, Hasani et al. 2021) |
| 11 | "HRM: a planner splits the task, an executor runs it" | **Imprecise.** HRM is a 27M-parameter recurrent network with a slow high-level module and a fast low-level module that iterate in latent space during one forward pass. It does not decompose a task into explicit sub-tasks, does not use language, and is trained per task from about 1,000 examples. The ARC Prize team's ablation (2025-08-15) found that a same-size Transformer with the same outer refinement loop performs about as well: the "hierarchy" is not what drives the results |
| 12 | "SLM: Phi-3, Gemma, Llama 3.2 1B" | Correct examples; there is no agreed size threshold. Gemma ranges from 1B to 31B, so "Gemma" as a whole is not an SLM |
| 13 | "MLM: BERT, RoBERTa; not for generation" | Correct. MLM names the training objective first. Masked-diffusion language models (LLaDA, 2025) use a masking objective to *generate* text, a research exception |

## 6. Reading a model name

Repository names encode several axes at once. Examples from the seed catalog
(`config/catalog/seed.yaml`):

| Name | Decoded |
|---|---|
| `Qwen3.5-35B-A3B` | Family Qwen3.5, 35B total parameters, **A**ctive 3B per token ⇒ MoE |
| `Llama-3.1-8B-Instruct` | Family, 8B dense, instruction-tuned (not the base model) |
| `gemma-4-E4B-it` | Gemma 4, about 4.5B **E**ffective parameters (8B with embeddings), instruction-tuned |
| `DeepSeek-R1-0528-Qwen3-8B` | Distilled: R1 (teacher, May 28 revision) outputs used to fine-tune Qwen3-8B (student) |
| `Qwen3-8B-GGUF` / `...-Q4_K_M.gguf` | Same weights converted to GGUF; this file uses the Q4_K_M quantization mix |
| `Mixtral-8x7B` | 8 experts per MoE layer; "7B" is the size of a Mistral-7B-shaped model, not 8 × 7B = 56B (the real total is 46.7B because attention layers are shared) |

## Sources

All checked 2026-12-16 unless noted.

- Vaswani et al., "Attention Is All You Need", 2017. https://arxiv.org/abs/1706.03762
- Liu et al., "Visual Instruction Tuning" (LLaVA), 2023. https://arxiv.org/abs/2304.08485
- OpenAI, "GPT-4V(ision) System Card", 2023-09-25. https://openai.com/index/gpt-4v-system-card/
- Gemini Team, "Gemini: A Family of Highly Capable Multimodal Models", 2023. https://arxiv.org/abs/2312.11805
- OpenAI, "Learning to Reason with LLMs" (o1), 2024-09-12. https://openai.com/index/learning-to-reason-with-llms/
- DeepSeek-AI, "DeepSeek-R1", 2025-01. https://arxiv.org/abs/2501.12948
- Zhang et al., "xLAM: A Family of Large Action Models to Empower AI Agent Systems", 2024-09-05. https://arxiv.org/abs/2409.03215 ; Salesforce xLAM-2 blog. https://www.salesforce.com/blog/xlam-large-action-models-v2/
- Wang et al., "Large Action Models: From Inception to Implementation", 2024-12-13. https://arxiv.org/abs/2412.10047
- Microsoft UFO repository (UFO, UFO², UFO³ Galaxy; external LLM configuration). https://github.com/microsoft/UFO
- Rabbit, "Introducing r1" (2024-01). https://www.rabbit.tech/newsroom/introducing-r1 ; TechCrunch, 2024-08-08 and 2024-09-23 coverage of the missing then web-based LAM agent. https://techcrunch.com/2024/09/23/rabbits-web-based-large-action-model-agent-arrives-on-r1-as-early-as-this-week
- Brohan et al., "RT-2: Vision-Language-Action Models", 2023. https://arxiv.org/abs/2307.15818
- Kim et al., "OpenVLA", 2024. https://arxiv.org/abs/2406.09246 ; Black et al., "π0", 2024. https://arxiv.org/abs/2410.24164
- Google DeepMind, "Gemini Robotics 1.5 brings AI agents into the physical world", 2025-09-25. https://deepmind.google/discover/blog/gemini-robotics-15-brings-ai-agents-into-the-physical-world/ ; tech report https://arxiv.org/abs/2510.03342
- Shukor et al., "SmolVLA", 2025-06. https://arxiv.org/abs/2506.01844 ; https://huggingface.co/blog/smolvla
- Kirillov et al., "Segment Anything", 2023. https://arxiv.org/abs/2304.02643 ; Ravi et al., "SAM 2", 2024. https://arxiv.org/abs/2408.00714 ; Meta, "SAM 3: Segment Anything with Concepts", 2025-11-19. https://arxiv.org/abs/2511.16719
- LCM team (Meta FAIR), "Large Concept Models: Language Modeling in a Sentence Representation Space", 2024-12-11. https://arxiv.org/abs/2412.08821
- Luo et al., "Latent Consistency Models", 2023. https://arxiv.org/abs/2310.04378
- Shazeer et al., "Outrageously Large Neural Networks: The Sparsely-Gated Mixture-of-Experts Layer", 2017. https://arxiv.org/abs/1701.06538 ; Jiang et al., "Mixtral of Experts", 2024. https://arxiv.org/abs/2401.04088
- Gu and Dao, "Mamba", 2023. https://arxiv.org/abs/2312.00752 ; Gu et al., "S4", 2021. https://arxiv.org/abs/2111.00396
- Hasani et al., "Liquid Time-constant Networks", AAAI 2021. https://arxiv.org/abs/2006.04439 ; Liquid AI LFM2 technical report, 2025 (hybrid convolution + attention; **not re-read on 2026-12-16, unverified detail**). https://www.liquid.ai/
- Wang et al., "Hierarchical Reasoning Model", 2025-06-26 (v4 2026-09-30); code https://github.com/sapientinc/HRM . https://arxiv.org/abs/2506.21734
- ARC Prize, "The Hidden Drivers of HRM's Performance on ARC-AGI", 2025-08-15. https://arcprize.org/blog/hrm-analysis
- Jolicoeur-Martineau, "Less is More: Recursive Reasoning with Tiny Networks" (TRM), 2025-10-06. https://arxiv.org/abs/2510.04871
- Devlin et al., "BERT", 2018. https://arxiv.org/abs/1810.04805 ; Liu et al., "RoBERTa", 2019. https://arxiv.org/abs/1907.11692 ; Warner et al., "ModernBERT", 2024. https://arxiv.org/abs/2412.13663
- Nie et al., "Large Language Diffusion Models" (LLaDA), 2025. https://arxiv.org/abs/2502.09992
- Abdin et al., "Phi-3 Technical Report", 2024. https://arxiv.org/abs/2404.14219
- Bommasani et al., "On the Opportunities and Risks of Foundation Models", 2021. https://arxiv.org/abs/2108.07258
- Project research: [models.md](../research/models.md) (families and sizes, verified 2026-12-15), [licenses.md](../research/licenses.md).
