# Training, fine-tuning and serving an adapted model

| | |
|---|---|
| Scope | How models are made (pretraining to deployment), how to adapt one to your needs (prompting, RAG, fine-tuning, LoRA/QLoRA), hardware estimates, tools, evaluation, pitfalls, and the practical route to serve a fine-tuned model on this server |
| Audience | Developers and ML engineers; operators who receive a fine-tuned model to deploy |
| Checked | 2026-12-16. All memory figures are **estimates** computed with the formulas shown; measure before buying hardware |
| Related | [ai-fundamentals.md](ai-fundamentals.md) · [llm-anatomy.md](llm-anatomy.md) · [model-taxonomy.md](model-taxonomy.md) · [glossary.md](glossary.md) · [catalog.md](../models/catalog.md) |

> **This server is an inference server, not a training platform.** `local-ai` installs and
> operates runtimes (llama.cpp, vLLM, Ollama) and serves models. It ships no training stack,
> its runtimes hold most of the GPU memory while they run (vLLM pre-allocates it by design),
> and its systemd units are hardened for serving. Train on a separate machine (or stop the
> runtimes first), then bring the result to the server with the workflow in
> [§10](#10-serving-a-fine-tuned-model-on-this-server).

## 1. Vocabulary

| Term | Meaning |
|---|---|
| **Training** | Changing a model's weights by gradient descent on data ([ai-fundamentals.md §4](ai-fundamentals.md#4-how-a-neural-network-learns)) |
| **Pretraining** | Training from random weights on a very large corpus with a self-supervised objective (next-token prediction). Produces a **base model** |
| **Fine-tuning** | Further training of a pretrained model on a smaller, targeted dataset |
| **Post-training** | Everything after pretraining that turns a base model into an assistant: SFT, preference alignment, RL |
| **Retraining** | Informal: either fine-tuning an existing model or training again from scratch. In practice, organizations fine-tune; pretraining an LLM from scratch costs millions of GPU-hours |
| **Adapter** | A small set of extra weights trained while the base model stays frozen (LoRA is the common kind) |

## 2. The life cycle of a model

```mermaid
flowchart LR
    D["Data collection,<br/>filtering, dedup"] --> PT["Pretraining<br/>(next-token, trillions of tokens)"]
    PT --> MT["Mid-training / annealing<br/>(high-quality, long-context,<br/>code, math data)"]
    MT --> SFT["Supervised fine-tuning<br/>(instruction / chat data)"]
    SFT --> PA["Preference alignment<br/>(RLHF, DPO)"]
    PA --> RL["RL with verifiable rewards<br/>(GRPO: math, code, tools)"]
    RL --> EV["Evaluation and<br/>safety testing"]
    EV --> DI["Distillation into<br/>smaller models (optional)"]
    EV --> Q["Quantization<br/>(GGUF, AWQ, FP8)"]
    DI --> Q
    Q --> DEP["Deployment<br/>(this server)"]
```

| Stage | What it does | Data | Typical cost |
|---|---|---|---|
| **Pretraining** | Learns language, facts and skills by predicting the next token | 2–40 trillion tokens of web, books, code, papers, increasingly synthetic data | Thousands of GPUs for weeks to months |
| **Mid-training** (annealing, continued pretraining) | Shifts the mix toward high-quality, domain or long-context data while the learning rate decays; extends context (RoPE scaling) | Hundreds of billions of tokens | A fraction of pretraining |
| **SFT** (supervised fine-tuning, instruction tuning) | Teaches the chat format, instruction following, tool-call syntax, refusals | 10⁴–10⁶ (prompt, response) examples, human-written or synthetic | Hours to days on a few GPUs (for 7–70B) |
| **Preference alignment** | Teaches which of two answers people prefer (helpful, harmless, honest, style) | Pairs (chosen, rejected) | Similar to SFT |
| — **RLHF** (Christiano et al. 2017; Ouyang et al. 2022) | Train a **reward model** on preferences, then optimize the policy with RL (PPO) against it, with a KL penalty to stay close to the SFT model | | Complex, 4 models in memory |
| — **DPO** (Rafailov et al. 2023) | Optimizes the policy directly on preference pairs with a classification-style loss; no reward model, no RL loop | | Simpler and cheaper than PPO |
| **RL with verifiable rewards** (RLVR) | Rewards answers that a program can check (unit tests pass, math answer matches, tool call valid). This is how reasoning models are trained | Problems with checkable answers | Many generations per problem: inference-heavy |
| — **GRPO** (Shao et al. 2024, DeepSeekMath; used for DeepSeek-R1) | PPO variant without a value network: samples a group of answers per prompt and uses each answer's reward relative to the group mean as its advantage | | Fits RLVR well |
| **Evaluation** | Benchmarks, held-out sets, human and LLM-as-judge comparisons, red-teaming | [§8](#8-hyperparameters-and-evaluation) | |
| **Distillation** (Hinton et al. 2015) | A smaller **student** learns from a larger **teacher**: from its output probabilities (logit distillation) or, more often for LLMs, from its generated answers (sequence-level / synthetic-data distillation, e.g. DeepSeek-R1-Distill models) | Teacher outputs | |
| **Quantization** | Post-training compression for serving ([llm-anatomy.md §10](llm-anatomy.md#10-quantization)) | Optional calibration set | Minutes to hours |
| **Deployment** | Load in a runtime, expose an API, monitor | | This project |

## 3. Before fine-tuning: try the cheaper options first

Most needs that look like "retrain the model" are solved without touching the weights.

```mermaid
flowchart TD
    N["What is missing?"] --> K{"Knowledge<br/>(your documents, recent facts)?"}
    K -->|yes| RAG["RAG: retrieve and put in the prompt<br/>(llm-anatomy §12)"]
    K -->|no| B{"Behavior: format, tone,<br/>task instructions?"}
    B -->|yes| PR["Prompting: system prompt,<br/>few-shot examples, structured output.<br/>Server-side: model presets"]
    PR --> OK{"Good enough<br/>on an evaluation set?"}
    OK -->|yes| DONE["Stop: no training"]
    OK -->|no| FT["Fine-tune (LoRA/QLoRA first)"]
    B -->|"no: a skill the model lacks,<br/>a niche language or format,<br/>a smaller model to match a larger one"| FT
    N --> M{"A better or newer model<br/>exists in the catalog?"}
    M -->|yes| SW["Switch models:<br/>local-ai models install / switch"]
```

| Approach | Changes | Good for | Not good for |
|---|---|---|---|
| **Prompting** (system prompt, few-shot) | Nothing | Format, tone, task description | Knowledge the model lacks; very long instructions on every call |
| **Server presets** | Default parameters and system prompt per model ([ai-console.md](../administration/ai-console.md#presets-and-limits-data-flow)) | Enforcing the same behavior for all clients | — |
| **RAG** | The prompt | Private, changing or citable knowledge | Teaching a new skill or style |
| **Choosing another model** | The model | Code, vision, languages, reasoning | — |
| **Fine-tuning** | The weights | Consistent output format or style, domain jargon, a narrow task at high volume, distilling a big model into a small one, tool-call reliability for a fixed tool set | Adding facts that change (use RAG), "making it smarter" in general |

Fine-tuning does **not** reliably teach facts: models learn new facts slowly through
fine-tuning and doing so can increase hallucinations (Gekhman et al., 2024).

## 4. Ways to adapt the weights

| Method | What is trained | Memory | When to use |
|---|---|---|---|
| **Continued pretraining** (domain-adaptive pretraining) | All weights, next-token loss on raw domain text | Like full fine-tuning | A new language or a large domain corpus (law, medicine, a programming language); then redo SFT |
| **Full fine-tuning** | All weights | Highest (about 16 bytes per parameter + activations) | Large datasets, maximum quality, enough GPUs |
| **LoRA** (Low-Rank Adaptation, Hu et al. 2021) | For selected weight matrices W, two small matrices A (r × d) and B (d × r) with rank r ≪ d; the effective weight is `W + (α/r)·B·A`. W stays frozen | Base model weights (BF16) + small adapters | The default choice: 0.1–1% of parameters trained, adapters of tens of MB |
| **QLoRA** (Dettmers et al. 2023) | LoRA on a base model loaded in 4-bit **NF4** with double quantization and paged optimizers | About a quarter of LoRA's base memory | Fine-tuning large models on one GPU |
| **DoRA, other PEFT** | Variants of LoRA (weight-decomposed), prefix tuning, prompt tuning, (IA)³, adapter layers (Houlsby et al. 2019) | Small | Experiments; LoRA remains the most widely supported |
| **Preference tuning (DPO, ORPO, KTO) with LoRA** | Adapter on preference pairs | Like LoRA, plus a reference model (or its logits) | Adjusting tone, refusals, style after SFT |
| **RL fine-tuning (GRPO)** | Adapter or full weights, with many sampled generations per prompt | High; needs a fast generation engine (TRL can use vLLM) | Verifiable tasks: math, code, structured tool use |

**PEFT** (parameter-efficient fine-tuning) is the umbrella term for methods that train a
small number of parameters, and also the name of Hugging Face's library.

LoRA sizing example **(estimate)**: Llama 3.1 8B (32 layers, hidden 4,096, KV dimension
1,024, FFN 14,336) with r = 16 on all seven linear projections per layer gives
`r × Σ(d_in + d_out)` = 16 × (2×8,192 + 2×5,120 + 3×18,432) = 1,310,720 parameters per layer,
so about **42M trainable parameters (0.5%)**, an adapter of about 84 MB in BF16.

## 5. Data preparation

Data quality decides the outcome more than any hyperparameter.

| Topic | Guidance |
|---|---|
| **Format** | Chat-style JSONL, one conversation per line: `{"messages":[{"role":"system",...},{"role":"user",...},{"role":"assistant",...}]}`. Preference data: `{"prompt":..., "chosen":..., "rejected":...}`. TRL, Axolotl and LLaMA-Factory read these formats |
| **Chat template** | Render training examples with **the same template the model will be served with** (the base model's `chat_template`). Train only on assistant tokens (mask the prompt from the loss) |
| **Size** | A few hundred high-quality examples can change format and style; thousands to tens of thousands for a new task (**estimate; task-dependent**) |
| **Quality** | Correct, consistent, representative of real requests, including edge cases and examples where the right answer is a refusal or "I don't know" |
| **Deduplication** | Remove exact and near duplicates (MinHash); they cause memorization and overfitting |
| **Decontamination** | Remove evaluation and benchmark items from the training set, or the scores mean nothing |
| **Mixing** | Add some general instruction data to limit catastrophic forgetting ([§9](#9-pitfalls)) |
| **Synthetic data** | Generated by a larger model: effective, but check the larger model's license (some forbid training competing models) |
| **Licensing** | You need the right to use every source. The base model's license applies to the fine-tuned model ([licenses.md §4.5](../research/licenses.md#45-base-model-inheritance-applies-everywhere)): Llama derivatives must keep the Llama license and naming rules; Gemma ≤ 3 terms carry over |
| **Personal data** | Training data containing personal data is processing under GDPR (lawful basis, minimization, retention). Models can **memorize and regurgitate** training examples (Carlini et al., 2021), so weights trained on personal or confidential data must be protected like that data. Pseudonymize or remove what is not needed |

## 6. Hardware estimates

Formulas (mixed-precision training with AdamW, per parameter):

```text
Full fine-tuning  ≈ 16 B/param  = 2 (BF16 weights) + 2 (BF16 gradients)
                                 + 12 (FP32 master weights + Adam m + Adam v)   [ZeRO paper]
                  + activations (depend on batch × sequence length; reduced by
                    gradient checkpointing and FlashAttention)

LoRA              ≈ 2 B/param (frozen BF16 base)
                  + 16 B × trainable adapter params
                  + activations

QLoRA             ≈ 0.5–0.55 B/param (NF4 base with double quantization)
                  + 16 B × trainable adapter params
                  + activations (paged optimizer absorbs spikes)
```

Worked examples **(estimates: sequence length 2–4k, batch 1–4 with gradient accumulation and
checkpointing; activations taken as 2–8 GB for 8B and 8–20 GB for 70B)**:

| Method | 7–8B model | 70B model |
|---|---|---|
| Full fine-tuning | 8 × 16 = 128 GB + activations ⇒ **≈ 140–160 GB**: 2–4 × 80 GB GPUs with ZeRO-3/FSDP sharding | 70 × 16 = 1,120 GB + activations ⇒ **≈ 1.2–1.3 TB**: 16+ × 80 GB GPUs (multi-node) or CPU/NVMe offload |
| LoRA (BF16 base) | 16 GB + ≈ 0.7 GB (42M adapter params × 16 B) + activations ⇒ **≈ 20–26 GB**: one 24 GB GPU (tight) or one 40–48 GB GPU | 140 GB + ≈ 3 GB + activations ⇒ **≈ 155–165 GB**: 2–3 × 80 GB GPUs |
| QLoRA (NF4 base) | ≈ 4.5 GB + ≈ 0.7 GB + activations ⇒ **≈ 8–14 GB**: one 12–16 GB GPU | ≈ 37–40 GB + ≈ 3 GB + activations ⇒ **≈ 46–60 GB**: one 48 GB GPU (tight; the QLoRA paper fine-tuned 65B on a single 48 GB GPU) or one 80 GB GPU |
| Inference of the result (for comparison) | BF16 ≈ 16 GB, Q4_K_M ≈ 5 GB + KV cache | BF16 ≈ 141 GB, Q4_K_M ≈ 42 GB + KV cache |

Notes:

- Consumer GPUs (24–32 GB) are enough for QLoRA up to about 14B and LoRA up to about 8B.
- Training throughput needs compute (TFLOPS) as well as memory; a GPU that serves a model
  well (bandwidth-bound decode) may still train slowly.
- AMD ROCm is supported by PyTorch, PEFT and TRL; some kernels (bitsandbytes 4-bit,
  Unsloth) have narrower support on ROCm and Intel GPUs: check each tool's documentation
  **(not verified per tool on 2026-12-16)**.
- On this server, the runtime's memory must be released first (`systemctl stop` the runtime
  unit), and the hardened units are not meant to host training jobs.

## 7. Tools

Status checked on GitHub on 2026-12-16 (last push date, archived flag, license).

| Tool | What it is | Status (2026-12-16) |
|---|---|---|
| **Hugging Face Transformers** | Model definitions, loading, `Trainer` | Active (Apache-2.0) |
| **TRL** (Transformer Reinforcement Learning) | `SFTTrainer`, `DPOTrainer`, `GRPOTrainer`, reward modeling; optional vLLM generation for RL | Active, pushed 2026-12-16 (Apache-2.0) |
| **PEFT** | LoRA, QLoRA (with bitsandbytes), DoRA, adapter merging (`merge_and_unload`) | Active, pushed 2026-12-15 (Apache-2.0) |
| **Axolotl** | YAML-configured fine-tuning on top of Transformers/TRL/PEFT; multi-GPU (FSDP, DeepSpeed) | Active, pushed 2026-12-16 (Apache-2.0) |
| **Unsloth** | Faster, lower-memory LoRA/QLoRA kernels; exports GGUF | Active, pushed 2026-12-16 (Apache-2.0; some features are commercial) |
| **LlamaFactory** (formerly "LLaMA-Factory") | Web UI and CLI for SFT, DPO, LoRA/QLoRA across many model families | Active; the repository is now `hiyouga/LlamaFactory`, pushed 2026-12-11 (Apache-2.0) |
| **torchtune** (PyTorch) | PyTorch-native post-training recipes | **No longer actively maintained**: its README states that development wound down in 2025 (issue #2883). Do not start new projects on it |
| **DeepSpeed, PyTorch FSDP** | Sharding of weights, gradients and optimizer states across GPUs (ZeRO) | Used underneath the tools above |
| **llama.cpp converters** | `convert_hf_to_gguf.py`, `convert_lora_to_gguf.py`, `llama-quantize`, `llama-imatrix`, `llama-perplexity` | Active (MIT); used in [§10](#10-serving-a-fine-tuned-model-on-this-server) |
| **lm-evaluation-harness** (EleutherAI) | Standard benchmark runner | Widely used (**status not re-checked on 2026-12-16**) |

## 8. Hyperparameters and evaluation

### 8.1 Hyperparameters (starting points, not rules)

| Hyperparameter | LoRA / QLoRA | Full fine-tuning | Notes |
|---|---|---|---|
| Learning rate | 1e-4 – 2e-4 | 1e-5 – 2e-5 | Too high: forgetting, divergence. Use warmup (3–5% of steps) then cosine or linear decay |
| Epochs | 1–3 | 1–3 | Watch validation loss; stop when it rises |
| LoRA rank r | 8–64 | — | Higher r = more capacity and memory; 16 is a common default |
| LoRA alpha α | r to 2r | — | Effective scale is α/r (rsLoRA uses α/√r) |
| Target modules | All linear layers (`q,k,v,o,gate,up,down`) | — | Attention-only targets are cheaper but usually weaker |
| LoRA dropout | 0–0.1 | — | |
| Effective batch size | 16–128 sequences (via gradient accumulation) | Same | |
| Max sequence length | Covers the real request lengths | Same | Longer = more activation memory |
| Weight decay | 0–0.1 | 0–0.1 | |

How each one behaves:

- **Learning rate** is the most sensitive setting. Too high: loss spikes or diverges, the
  model forgets general skills, outputs become repetitive. Too low: little change after the
  run, underfitting. LoRA tolerates about 10× higher rates than full fine-tuning because only
  the small adapter moves. Sweep 3 values (for example 5e-5, 1e-4, 2e-4) on a short run and
  keep the best validation loss.
- **Epochs**: the first epoch does most of the work; each further epoch over a small dataset
  raises the risk of memorization. Signs: validation loss rising while training loss falls,
  answers copying training examples word for word.
- **Rank r**: the adapter's capacity. r = 8–16 is enough for format and style; 32–64 for a new
  task or domain with thousands of examples. Doubling r roughly doubles adapter parameters
  (42M at r = 16 for an 8B model, §4) and their optimizer memory, which stays small next to the
  frozen base.
- **Alpha α**: scales the adapter's contribution by α/r. With α = r the scale is 1; α = 2r
  doubles the update's weight (an effect similar to a higher learning rate). Change either
  α or the learning rate, not both at once. rsLoRA scales by α/√r so that larger ranks keep
  learning.
- **Target modules**: adapting only attention projections is cheaper but weaker; adapting
  all linear layers (including the MLP) is the common default.
- **Effective batch size** = per-device batch × gradient accumulation × GPUs. Larger batches
  give smoother gradients and allow slightly higher learning rates.
- **Sequence length**: set it to cover real requests; truncated training examples teach the
  model to stop early or lose the end of the format.

**Sampling after fine-tuning.** A fine-tuned model often has a *narrower* output distribution
than its base: the vendor's sampling defaults may no longer be optimal. A low temperature can
then produce loops, and a high one can drift away from the trained format. Re-tune
temperature, top-p/min-p and penalties on the evaluation set, and write the result as a
preset for the new model ([model-parameters.md §2](model-parameters.md#2-sampling-parameters-request-time),
[§7](model-parameters.md#7-prompting-vs-rag-vs-fine-tuning-and-what-each-does-to-the-parameters)).

### 8.2 Evaluation

- **Held-out set**: 5–10% of your data, never trained on, representative of real requests.
  Compare base model, fine-tuned model and the best prompt-only baseline on it.
- **Task metrics**: exact match, F1, JSON-schema validity, unit-test pass rate, tool-call
  accuracy: anything that a program can check.
- **General benchmarks** (MMLU-Pro, GPQA, IFEval, HumanEval/LiveCodeBench, ...) detect
  regressions on general ability. Their limits: contamination, saturation, narrow formats,
  and a weak link to your use case ([ai-landscape.md §4](ai-landscape.md#4-evaluation-and-benchmarks)).
- **LLM-as-judge**: a strong model compares answers pairwise against a rubric. Cheap and
  scalable, but biased toward position, length and its own style (Zheng et al., 2023):
  randomize order, calibrate against human ratings on a sample.
- **Safety regression**: fine-tuning, even on benign data, can weaken a model's safety
  behavior (Qi et al., 2023). Re-run refusal and jailbreak tests and the
  [OWASP LLM risks](../research/ai-security.md#31-owasp-top-10-for-llm-applications-2025)
  relevant to your deployment.
- **After quantization**: evaluate again on the quantized file you will serve, not only on
  the BF16 checkpoint (`llama-perplexity` gives a quick signal; task metrics decide).

## 9. Pitfalls

| Pitfall | Symptom | Prevention |
|---|---|---|
| **Catastrophic forgetting** (McCloskey and Cohen 1989; Kirkpatrick et al. 2017) | General skills degrade after fine-tuning | LoRA rather than full fine-tuning, low learning rate, few epochs, mix in general data |
| **Overfitting** | Training loss → 0, validation loss rises; answers copy training examples | More diverse data, fewer epochs, early stopping, dedup |
| **Chat-template mismatch** | Model rambles, ignores the system prompt, never stops, tool calls break | Train and serve with the identical template; check that the GGUF carries the right `tokenizer.chat_template`; test with the runtime's `--jinja` |
| **Special tokens / EOS** | Generation never ends, or ends early | Keep the base tokenizer; do not add tokens without resizing embeddings and training them |
| **Base vs instruct confusion** | SFT on a base model loses the vendor's alignment; SFT on an instruct model with a different template confuses it | Choose deliberately; usually start from the instruct model with its own template |
| **License of the base model** | Distribution or commercial use not allowed; naming obligations ("Built with Llama") | Read [licenses.md](../research/licenses.md) before starting; the catalog flags `inherits_base_model` |
| **Data leakage** | The model reveals training data | No secrets or unnecessary personal data in training sets; protect the weights |
| **Evaluation contamination** | Great scores, poor real-world results | Decontaminate; evaluate on fresh, real requests |
| **Quantization surprise** | Fine-tuned behavior vanishes after 4-bit quantization | Evaluate the quantized file; use imatrix or a higher quant |
| **QLoRA merge error** | Merging the adapter into the 4-bit base loses quality | Merge into the BF16 base weights, then quantize |

## 10. Serving a fine-tuned model on this server

### 10.1 What the project supports (2026-12-16)

- **Import a local model**: `local-ai models import PATH --name ID --license SPDX|--license-file F
  [--base-model ID] [--accept-license]` takes a GGUF file or a safetensors directory placed in the
  import directory (`/var/lib/local-ai/import/`). It refuses symlinks, pickle and code files and
  oversize imports, hashes every file (SHA-256) and records the model in `models.lock` with the
  source `local`. The model is then served, verified and switched like any other entry.
- **Serve a LoRA adapter without merging it**: `local-ai models adapters add|attach|detach|remove|verify`
  (llama.cpp: GGUF adapter loaded next to the base model; vLLM: PEFT adapter with
  `--enable-lora`; Ollama: not supported, manual Modelfile). The adapter must match the base
  model (checked from `adapter_config.json` or the GGUF metadata). It is exposed through the
  API front as `<base>+<name>` with its own user and group allow-lists. Operator guide:
  [lora-adapters.md](../administration/lora-adapters.md).
- `local-ai models install hf:<org>/<repo>` still works for models published on a Hugging
  Face-compatible hub, pinned to a commit and hash-verified
  ([catalog.md §3, §5](../models/catalog.md#3-security-policy-d-09)).

Two routes follow: **merge and import** a full model (§10.2), or **keep the adapter separate**
(§10.3). Ansible covers both: `localai_model_imports` and `localai_lora_adapters`
([ansible.md](../deployment/ansible.md)).

### 10.2 Step by step

```mermaid
flowchart LR
    A["LoRA adapter<br/>(safetensors)"] --> M["1. Merge into BF16 base<br/>(PEFT merge_and_unload)"]
    M --> C["2. Convert to GGUF BF16<br/>(convert_hf_to_gguf.py)"]
    C --> I["3. Optional importance matrix<br/>(llama-imatrix)"]
    I --> Q["4. Quantize<br/>(llama-quantize Q4_K_M)"]
    C --> Q
    Q --> T["5. Test and evaluate<br/>(llama-server, llama-perplexity)"]
    T --> H["6. Hash (sha256sum)"]
    H --> P["7. Copy to the server<br/>/var/lib/local-ai/import/"]
    P --> IN["8. local-ai models import<br/>(hashed, license required)"]
    IN --> SW["9. local-ai models switch"]
```

Run steps 1–6 on the training or a build machine, not on the inference server.

**1. Merge the adapter into the base weights** (Python, PEFT). For QLoRA, load the base in
BF16 here, not in 4-bit:

```python
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import PeftModel

base_id = "meta-llama/Llama-3.1-8B-Instruct"         # the exact base used for training
base = AutoModelForCausalLM.from_pretrained(base_id, torch_dtype=torch.bfloat16)
model = PeftModel.from_pretrained(base, "./my-adapter").merge_and_unload()
model.save_pretrained("./merged", safe_serialization=True)   # safetensors, never pickle
AutoTokenizer.from_pretrained(base_id).save_pretrained("./merged")  # keeps chat_template
```

**2. Convert to GGUF** with llama.cpp's converter (from a llama.cpp checkout whose version
supports the architecture; `--outtype` accepts `f32, f16, bf16, q8_0, tq1_0, tq2_0, auto`):

```bash
python convert_hf_to_gguf.py ./merged --outtype bf16 --outfile my-model-BF16.gguf
```

(Alternative for llama.cpp users who want to keep the adapter separate:
`python convert_lora_to_gguf.py --base ./base-model --outfile my-adapter.gguf ./my-adapter`.
This produces a GGUF adapter that the project can serve without merging, see §10.3.)

**3. (Optional) Compute an importance matrix** on representative text, which improves low-bit
quants:

```bash
llama-imatrix -m my-model-BF16.gguf -f calibration.txt -o imatrix.gguf
```

**4. Quantize**:

```bash
llama-quantize --imatrix imatrix.gguf my-model-BF16.gguf my-model-Q4_K_M.gguf Q4_K_M
```

Name the file with the quantization label (`...-Q4_K_M.gguf`): the project's estimator and
`--quant` option recognize the label from the file name (`models/estimator.py`,
`quant_from_filename`).

**5. Test** with the same runtime family before deploying: start
`llama-server -m my-model-Q4_K_M.gguf --jinja` locally, send real chat and tool-call
requests, run `llama-perplexity` and your task evaluation ([§8.2](#82-evaluation)).

**6. Record the integrity hash**:

```bash
sha256sum my-model-Q4_K_M.gguf > my-model-Q4_K_M.gguf.sha256
```

**7. Copy the file to the server's import directory** (checksum it again after the copy):

```bash
scp my-model-Q4_K_M.gguf server:/var/lib/local-ai/import/
ssh server 'cd /var/lib/local-ai/import && sha256sum -c' < my-model-Q4_K_M.gguf.sha256
```

**8. Import it** (as root). A license is required: give the SPDX id of the base model's license
(or `--license-file` for a custom one); `--base-model` records the provenance:

```bash
sudo local-ai models import /var/lib/local-ai/import/my-model-Q4_K_M.gguf \
  --name my-model --license apache-2.0 --base-model Qwen/Qwen3-8B
sudo local-ai models verify my-model
```

`models.lock` records the SHA-256 of every file; compare it with step 6. Publishing to a
private Hugging Face repository and installing with `local-ai models install hf:<org>/<repo>`
remains possible when you already distribute weights that way.

**9. Serve it**:

```bash
sudo local-ai models switch my-org--my-model-GGUF
```

The switch re-renders the runtime configuration, restarts, health-checks and rolls back on
failure; undo a successful switch with `local-ai rollback OP-ID`. Then set generation presets
for the new model in the console ([ai-console.md](../administration/ai-console.md)).

**Untested points (unverified):** the import was unit tested but not exercised end to end with
a real fine-tuned model; serving through vLLM instead of llama.cpp uses the same import with a
safetensors directory (skip steps 2–4) and was not checked on a GPU either.

### 10.3 Keeping the adapter separate (LoRA serving)

Serving the adapter on top of the base model avoids a full copy per variant: several adapters
share one base model in memory.

1. **llama.cpp**: convert the PEFT adapter to GGUF on the build machine, then copy it to the
   import directory:

   ```bash
   python convert_lora_to_gguf.py --base ./base-model --outtype f16 \
     --outfile /var/lib/local-ai/import/sql-adapter.gguf ./my-adapter
   ```

   **vLLM**: keep the PEFT directory (`adapter_config.json` + `adapter_model.safetensors`).
2. **Register and attach** it to the served base model (or use a pinned Hugging Face source
   `hf:<org>/<repo>@<40-hex commit>`):

   ```bash
   sudo local-ai models adapters add sql --base qwen3-8b-gguf \
     --source /var/lib/local-ai/import/sql-adapter.gguf --format gguf --scale 0.8 \
     --license apache-2.0 --attach
   sudo local-ai models adapters verify sql
   ```
3. Clients call the model `qwen3-8b-gguf+sql`; set its presets in the console (a fine-tuned
   model often needs a lower temperature than the base, see [§8.1](#81-hyperparameters-starting-points-not-rules)).

The attach goes through the safe-apply workflow (restart, health check, rollback on failure).

**Unverified:** the llama.cpp router reading the `lora` keys of `models.ini` was inferred from
the documented key rules and not tested against a running server.

Outside the managed flow, `ollama create` with a Modelfile (`FROM`, `ADAPTER`) still works on
an operator-managed Ollama, but is not recorded in `models.lock` nor covered by `models verify`.

## 11. Project gaps

| Gap | Impact | Suggested direction |
|---|---|---|
| No training or evaluation tooling | Out of scope by design (inference server) | Document a separate training host; optionally add a quality-evaluation job to the console's benchmark page |
| LoRA adapters on Ollama | Not served through the managed flow | Render Modelfiles with `ADAPTER` if Ollama gains an options pass-through on `/v1` |

## Sources

All checked 2026-12-16 unless noted.

- Hu et al., "LoRA: Low-Rank Adaptation of Large Language Models", 2021. https://arxiv.org/abs/2106.09685
- Dettmers et al., "QLoRA: Efficient Finetuning of Quantized LLMs", 2023 (65B on a single 48 GB GPU). https://arxiv.org/abs/2305.14314
- Liu et al., "DoRA", 2024. https://arxiv.org/abs/2402.09353 ; Houlsby et al., "Parameter-Efficient Transfer Learning for NLP", 2019. https://arxiv.org/abs/1902.00751 ; Kalajdzievski, "rsLoRA", 2023. https://arxiv.org/abs/2312.03732
- Rajbhandari et al., "ZeRO: Memory Optimizations Toward Training Trillion Parameter Models" (16 bytes/parameter), 2019. https://arxiv.org/abs/1910.02054
- Christiano et al., "Deep Reinforcement Learning from Human Preferences", 2017. https://arxiv.org/abs/1706.03741 ; Ouyang et al., "InstructGPT", 2022. https://arxiv.org/abs/2203.02155 ; Schulman et al., "PPO", 2017. https://arxiv.org/abs/1707.06347
- Rafailov et al., "Direct Preference Optimization", 2023. https://arxiv.org/abs/2305.18290
- Shao et al., "DeepSeekMath" (GRPO), 2024. https://arxiv.org/abs/2402.03300 ; DeepSeek-AI, "DeepSeek-R1", 2025. https://arxiv.org/abs/2501.12948 ; Lambert et al., "Tülu 3" (RLVR), 2024. https://arxiv.org/abs/2411.15124
- Hinton, Vinyals, Dean, "Distilling the Knowledge in a Neural Network", 2015. https://arxiv.org/abs/1503.02531
- Gekhman et al., "Does Fine-Tuning LLMs on New Knowledge Encourage Hallucinations?", 2024. https://arxiv.org/abs/2405.05904
- Carlini et al., "Extracting Training Data from Large Language Models", 2021. https://arxiv.org/abs/2012.07805
- McCloskey and Cohen, "Catastrophic Interference in Connectionist Networks", 1989; Kirkpatrick et al., "Overcoming catastrophic forgetting in neural networks", 2017. https://arxiv.org/abs/1612.00796
- Zheng et al., "Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena", 2023. https://arxiv.org/abs/2306.05685
- Qi et al., "Fine-tuning Aligned Language Models Compromises Safety, Even When Users Do Not Intend To!", 2023. https://arxiv.org/abs/2310.03693
- GitHub API repository metadata (pushed date, archived, license) for huggingface/trl, huggingface/peft, axolotl-ai-cloud/axolotl, unslothai/unsloth, hiyouga/LlamaFactory, meta-pytorch/torchtune, ggml-org/llama.cpp, read 2026-12-16. torchtune README notice: https://github.com/meta-pytorch/torchtune
- llama.cpp: `convert_hf_to_gguf.py` and `convert_lora_to_gguf.py` (argument lists), `tools/quantize/README.md`, `tools/server/README.md` (`--lora`), master, read 2026-12-16. https://github.com/ggml-org/llama.cpp
- Hugging Face PEFT documentation, "Merge LoRA weights" (`merge_and_unload`). https://huggingface.co/docs/peft
- Hugging Face TRL documentation (SFTTrainer, DPOTrainer, GRPOTrainer). https://huggingface.co/docs/trl
- Ollama, "Importing a model" (Modelfile `FROM` a GGUF). https://github.com/ollama/ollama/blob/main/docs/import.md (**not re-read on 2026-12-16**)
- Project code read on 2026-12-16: `src/local_ai_infra/cli/models.py`, `src/local_ai_infra/models/service.py`, `src/local_ai_infra/models/estimator.py`, `src/local_ai_infra/runtimes/llamacpp.py`, `src/local_ai_infra/runtimes/vllm.py`, `src/local_ai_infra/services/model_switch.py`.
