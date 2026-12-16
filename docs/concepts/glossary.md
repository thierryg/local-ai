# Glossary

| | |
|---|---|
| Scope | Terms and acronyms used in the [concepts guide](README.md) and in the project documentation, alphabetical |
| Checked | 2026-12-16 |
| Chapter keys | **[F]** [ai-fundamentals.md](ai-fundamentals.md) · **[T]** [model-taxonomy.md](model-taxonomy.md) · **[A]** [llm-anatomy.md](llm-anatomy.md) · **[P]** [model-parameters.md](model-parameters.md) · **[FT]** [training-and-fine-tuning.md](training-and-fine-tuning.md) · **[L]** [ai-landscape.md](ai-landscape.md) · **[ML]** [machine-learning-algorithms.md](machine-learning-algorithms.md) · **[AG]** [agentic-systems.md](agentic-systems.md) · **[AP]** [agent-protocols.md](agent-protocols.md) · **[EC]** [ai-ecosystem.md](ai-ecosystem.md) |

Acronyms are expanded in parentheses. "Project" marks a term specific to `local-ai-infra`.

[A](#a) · [B](#b) · [C](#c) · [D](#d) · [E](#e) · [F](#f) · [G](#g) · [H](#h) · [I](#i) ·
[J](#j) · [K](#k) · [L](#l) · [M](#m) · [N](#n) · [O](#o) · [P](#p) · [Q](#q) · [R](#r) ·
[S](#s) · [T](#t) · [U](#u) · [V](#v) · [W](#w) · [X](#x) · [Y](#y) · [Z](#z)

## A

- **A2A** (Agent2Agent protocol): open protocol for agents to discover each other and delegate tasks; v1.0.x, hosted by the Agentic AI Foundation. [L §3](ai-landscape.md#3-agents-and-protocols)
- **Abstention**: a model answering "I don't know" instead of guessing; rewarding it reduces hallucination. [P §6.1](model-parameters.md#61-hallucination)
- **Accelerator**: hardware specialized for neural-network arithmetic (GPU, NPU, TPU). The project's hardware probes detect eight accelerator families. [L §8](ai-landscape.md#8-energy-and-hardware)
- **ACP** (Agent Communication Protocol): IBM/BeeAI REST protocol between agents (`GET /agents`, `POST /runs`); merged into A2A in August 2025 and archived. Not to be confused with the Agent Client Protocol (Zed) or the Agentic Commerce Protocol. [AP §5](agent-protocols.md#5-acp-agent-communication-protocol-ibmbeeai-merged-into-a2a)
- **Activation**: the output values of a layer for a given input; activations must be kept in memory during training for the backward pass.
- **Activation function**: non-linear function applied after a linear layer (ReLU, GELU, SiLU); without it stacked layers would collapse into one linear map. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Active parameters**: in an MoE model, the parameters actually used for one token (for example 3B of 35B in Qwen3.5-35B-A3B); they set compute per token, while total parameters set memory. [A §9](llm-anatomy.md#9-mixture-of-experts-routing)
- **Adam / AdamW**: adaptive gradient-descent optimizers; AdamW decouples weight decay and is the standard for Transformers. Keeps two extra values per parameter (m and v). [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Adapter**: small set of trainable weights added to a frozen model; LoRA is the most common kind. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **Agent**: program in which an LLM chooses actions (tool calls) in a loop until a goal is reached. [L §3](ai-landscape.md#3-agents-and-protocols)
- **Agent Card**: A2A discovery document at `/.well-known/agent-card.json`: name, skills, endpoints, accepted media types and authentication of an agent. [AP §4.3](agent-protocols.md#43-discovery-the-agent-card)
- **Agent Client Protocol**: JSON-RPC protocol over stdio between an editor and a coding agent (Zed, 2025). [AP §7](agent-protocols.md#7-agent-client-protocol-editor--coding-agent)
- **Agentic RAG**: retrieval-augmented generation where an agent decides what to retrieve, from which source, rewrites queries, iterates and verifies the answer. [AG §4](agentic-systems.md#4-classic-rag-versus-agentic-rag)
- **AGI** (Artificial General Intelligence): hypothetical AI matching humans across most cognitive tasks; no agreed definition or test.
- **AG-UI** (Agent-User Interaction protocol): event-stream protocol between an agent and its user interface. [L §3](ai-landscape.md#3-agents-and-protocols)
- **AI** (Artificial Intelligence): the field of building systems that perform tasks associated with intelligence; includes non-learning methods. [F §1](ai-fundamentals.md#1-ai-machine-learning-deep-learning-generative-ai)
- **AI Act**: Regulation (EU) 2024/1689, amended by the Digital Omnibus on AI (Regulation (EU) 2026/1744). [L §7](ai-landscape.md#7-regulation-eu-ai-act)
- **AI literacy**: AI Act Article 4 duty for providers and deployers to ensure staff understand the AI systems they operate. [L §7](ai-landscape.md#7-regulation-eu-ai-act)
- **Alignment**: making a model behave according to its developers' intent (helpful, honest, harmless), mainly through SFT and preference training. [L §5](ai-landscape.md#5-safety-security-and-alignment)
- **AMX** (Advanced Matrix Extensions): Intel Xeon instructions for matrix math, used by llama.cpp CPU inference.
- **ANN** (Approximate Nearest Neighbor) search: fast, approximate retrieval of the closest vectors (HNSW, IVF); used in RAG. Not to be confused with "artificial neural network", also abbreviated ANN. [A §12](llm-anatomy.md#12-embeddings-rag-and-reranking)
- **API front** (project): the authenticating gateway (`apifront/`) between clients and loopback-only runtimes; applies presets, routing and quotas. See [api-front.md](../administration/api-front.md).
- **Approval gate**: point where an agent's risky action pauses until a person approves it. [AG §7.2](agentic-systems.md#72-the-approval-gate)
- **ARC-AGI** (Abstraction and Reasoning Corpus): visual puzzle benchmark of abstract reasoning; used to evaluate HRM and TRM. [L §4](ai-landscape.md#4-evaluation-and-benchmarks)
- **Architecture**: the structure of a model's computation (layer types, sizes, attention variant), described in `config.json` or GGUF metadata. [F §3](ai-fundamentals.md#3-what-a-model-is-concretely)
- **ASR** (Automatic Speech Recognition): speech-to-text (Whisper, Parakeet). [T §2.1](model-taxonomy.md#21-function-categories-the-users-list-did-not-cover)
- **Attention**: mechanism that lets each token build its representation as a weighted mix of other tokens' values, weighted by query-key similarity. [A §5.1](llm-anatomy.md#51-self-attention)
- **Autoencoder**: neural network trained to reconstruct its input through a narrow bottleneck; used for compression, denoising and anomaly detection. [ML §21](machine-learning-algorithms.md#21-autoencoder)
- **Autoregressive**: generating one token at a time, each conditioned on all previous ones. [A §1](llm-anatomy.md#1-the-pipeline-at-a-glance)
- **AVX2 / AVX-512**: x86 vector instruction sets that speed up CPU inference.
- **AWQ** (Activation-aware Weight Quantization): 4-bit post-training weight quantization that protects the weights tied to large activations; served by vLLM. [A §10](llm-anatomy.md#10-quantization)

## B

- **Backpropagation**: algorithm computing the gradient of the loss for every weight with the chain rule, from output to input. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Bagging** (bootstrap aggregating): train many models on random resamples of the data and average their predictions; the basis of random forests. [ML §8](machine-learning-algorithms.md#8-random-forest)
- **Base model**: model after pretraining only; continues text but does not follow instructions reliably. [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **Batch**: group of examples (training) or sequences (inference) processed together in one step.
- **Batch invariance**: property of a kernel whose numerical result does not depend on the batch size; its absence makes outputs vary with server load even at temperature 0. [P §6.7](model-parameters.md#67-non-determinism)
- **Batch size**: number of examples per optimizer step; the effective batch includes gradient accumulation. [FT §8](training-and-fine-tuning.md#8-hyperparameters-and-evaluation)
- **Batch size / ubatch size** (llama.cpp `batch_size`, `ubatch_size`): tokens submitted per decode call and per compute step during prompt processing; larger speeds up long prompts and grows compute buffers. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **Benchmark**: standard test set used to compare models (MMLU, GPQA, SWE-bench...). [L §4](ai-landscape.md#4-evaluation-and-benchmarks)
- **BERT** (Bidirectional Encoder Representations from Transformers): Google's 2018 encoder-only model trained with masked language modeling. [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **BF16** (bfloat16): 16-bit floating-point format with FP32's exponent range; the usual training and publishing precision. [A §10](llm-anatomy.md#10-quantization)
- **Bias (parameter)**: constant added to a neuron's weighted sum; many LLMs omit biases.
- **Bias (social)**: systematic skew in outputs reflecting training data. [L §9](ai-landscape.md#9-limits-and-open-problems)
- **Bias-variance trade-off**: a simple model underfits (high bias), a flexible model overfits (high variance); the best error lies between. [ML §4.2](machine-learning-algorithms.md#42-bias-variance-trade-off)
- **BM25**: classic keyword-ranking function, often combined with vector search ("hybrid search").
- **Boosting**: train models in sequence, each one correcting the errors of the previous ones; gradient boosting fits each new tree to the gradient of the loss. [ML §9](machine-learning-algorithms.md#9-gradient-boosting-xgboost-lightgbm-catboost)
- **BOS / EOS** (Beginning / End Of Sequence): special tokens that open a sequence and end generation. [A §2](llm-anatomy.md#2-tokenizer)
- **BPE** (Byte-Pair Encoding): tokenizer training method that repeatedly merges the most frequent symbol pairs. [A §2](llm-anatomy.md#2-tokenizer)
- **bpw** (bits per weight): average storage per parameter of a quantization format (Q4_K_M ≈ 4.8–5.0). [A §10](llm-anatomy.md#10-quantization)

## C

- **cache_prompt** (llama.cpp request field): reuse of the KV cache of a previous request's common prefix; on by default, can cause non-deterministic results. [P §2.2](model-parameters.md#22-parameter-reference)
- **Calibration set**: small representative dataset used by GPTQ, AWQ or imatrix to decide how to quantize. [A §10](llm-anatomy.md#10-quantization)
- **Catalog** (project): the list of known models with provenance labels, license class and pinned files (`local-ai models list`). [catalog.md](../models/catalog.md)
- **Catastrophic forgetting**: loss of previously learned abilities after training on new data. [FT §9](training-and-fine-tuning.md#9-pitfalls)
- **Causal mask**: attention mask preventing a token from seeing later tokens; makes decoders generative. [A §5.1](llm-anatomy.md#51-self-attention)
- **Chain of thought (CoT)**: intermediate reasoning written before the answer, prompted or trained. [A §14](llm-anatomy.md#14-reasoning-traces)
- **Chat model**: see *Instruct model*.
- **Chat template**: Jinja2 program that turns chat messages into the token sequence a model was trained on; stored in `tokenizer_config.json` and GGUF metadata. [A §2](llm-anatomy.md#2-tokenizer)
- **Checkpoint**: saved copy of a model's weights (and optionally optimizer state) at a point in training.
- **Chinchilla scaling**: compute-optimal ratio of about 20 training tokens per parameter (Hoffmann et al., 2022). [F §5](ai-fundamentals.md#5-data-compute-and-scaling-laws)
- **Chunking**: splitting documents into passages for embedding in RAG. [A §12](llm-anatomy.md#12-embeddings-rag-and-reranking)
- **CLIP** (Contrastive Language-Image Pretraining): OpenAI 2021 model that embeds images and text in one space; its vision encoder is reused in many VLMs.
- **CLM** (Causal Language Modeling): next-token prediction objective of GPT-style models. [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **CNN** (Convolutional Neural Network): network of learned local filters; dominant in vision 2012–2020. [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **Code model**: LLM specialized on source code (Qwen3-Coder, Devstral). [T §2.1](model-taxonomy.md#21-function-categories-the-users-list-did-not-cover)
- **Constrained decoding**: masking tokens at each step so the output matches a grammar or JSON Schema. [A §13](llm-anatomy.md#13-tool-calling-and-structured-output)
- **Contamination**: benchmark items present in training data, inflating scores. [L §4](ai-landscape.md#4-evaluation-and-benchmarks)
- **Context overflow**: prompt plus output exceeding the context window; the request fails or old tokens are silently dropped. [P §6.4](model-parameters.md#64-context-overflow-and-lost-in-the-middle)
- **Context shift** (llama.cpp `context_shift`): discarding old tokens when a sequence exceeds the context instead of failing; off by default. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **Context window (context length)**: maximum tokens (prompt + output) a model processes in one sequence. [A §8](llm-anatomy.md#8-context-window-and-kv-cache)
- **Continued pretraining**: further next-token training on raw domain text. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **Continuous batching**: adding and removing sequences from the running batch at every decode step. [A §11.2](llm-anatomy.md#112-batching-and-memory-management)
- **Cosine similarity**: angle-based similarity between two vectors; standard for comparing embeddings.
- **CPU offload**: keeping part of a model (layers or MoE experts) in system RAM when VRAM is insufficient; slower. [catalog.md §4](../models/catalog.md#4-memory-estimator-d-10)
- **Cross-attention**: attention from decoder tokens to encoder outputs in encoder-decoder models. [A §6](llm-anatomy.md#6-encoder-only-decoder-only-encoder-decoder)
- **Cross-encoder**: model that scores a (query, document) pair jointly; used as a reranker.
- **Cross-entropy**: loss measuring how much probability the model gave to the correct token; its exponential is perplexity. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Cross-validation**: estimate generalization by training and evaluating on k different splits of the data. [ML §4.4](machine-learning-algorithms.md#44-cross-validation)
- **CUDA** (Compute Unified Device Architecture): NVIDIA's GPU programming platform and runtime. [gpu-stacks.md](../research/gpu-stacks.md)
- **CUDA graphs**: recorded GPU kernel sequences replayed with less launch overhead; vLLM uses them, at some memory cost.

## D

- **Data parallelism**: training or serving replicas of a model on several GPUs, each on different data.
- **DBSCAN** (Density-Based Spatial Clustering of Applications with Noise): clustering that grows clusters from dense regions (`eps`, `min_samples`) and labels isolated points as noise. [ML §15](machine-learning-algorithms.md#15-dbscan)
- **Decision tree**: model that predicts by a sequence of yes/no tests on features, learned by recursive binary splits. [ML §7](machine-learning-algorithms.md#7-decision-tree)
- **Decode**: generation phase producing one token per step per sequence; memory-bandwidth bound. [A §11.1](llm-anatomy.md#111-prefill-and-decode)
- **Decoder-only**: Transformer with causal self-attention only; the architecture of GPT-style LLMs. [A §6](llm-anatomy.md#6-encoder-only-decoder-only-encoder-decoder)
- **Deep learning (DL)**: machine learning with multi-layer neural networks. [F §1](ai-fundamentals.md#1-ai-machine-learning-deep-learning-generative-ai)
- **DeepSpeed**: Microsoft library for distributed training (ZeRO sharding, offload).
- **Dense model**: model whose parameters are all used for every token. [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **Deployer** (AI Act): organization using an AI system under its authority. [L §7](ai-landscape.md#7-regulation-eu-ai-act)
- **Detokenization**: converting generated token ids back to text. [A §2](llm-anatomy.md#2-tokenizer)
- **Diffusion model**: generative model that learns to remove noise step by step; used for images, video, audio and, experimentally, text. [T §2.1](model-taxonomy.md#21-function-categories-the-users-list-did-not-cover)
- **Distillation**: training a smaller student model on a larger teacher's outputs. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **Distilled model**: the student produced by distillation (for example DeepSeek-R1-0528-Qwen3-8B). [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **DoRA** (Weight-Decomposed Low-Rank Adaptation): LoRA variant that adapts magnitude and direction separately. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **DPO** (Direct Preference Optimization): preference alignment directly on (chosen, rejected) pairs, without a reward model or RL loop. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **Dropout**: regularization that randomly zeroes activations during training.
- **DRY** (Don't Repeat Yourself sampler): llama.cpp penalty growing exponentially with the length of a repeated sequence the next token would extend (`dry_multiplier`, `dry_base`, `dry_allowed_length`). [P §2.2](model-parameters.md#22-parameter-reference)
- **Dynamic temperature** (llama.cpp `dynatemp_range`): temperature varying within a range according to the distribution's entropy; off by default.

## E

- **Early stopping**: ending training when validation loss stops improving. [F §4.2](ai-fundamentals.md#42-generalization-overfitting-underfitting)
- **Elicitation**: MCP feature by which a server asks the user, through the client, to fill a form or open a URL. [AP §3.5](agent-protocols.md#35-when-the-server-needs-more-input-elicitation-and-mrtr)
- **Embedding model**: model that outputs one vector per text; the basis of semantic search and RAG. [T §2.1](model-taxonomy.md#21-function-categories-the-users-list-did-not-cover)
- **Embedding table**: first layer of an LLM, mapping each token id to a vector. [A §3](llm-anatomy.md#3-embeddings)
- **Embedding (vector)**: list of numbers representing a token, text or image so that similar meanings are close. [A §3](llm-anatomy.md#3-embeddings)
- **Encoder-decoder**: Transformer with a bidirectional encoder and a generating decoder joined by cross-attention (T5, Whisper). [A §6](llm-anatomy.md#6-encoder-only-decoder-only-encoder-decoder)
- **Encoder-only**: Transformer with bidirectional attention only (BERT); used for understanding tasks and embeddings. [A §6](llm-anatomy.md#6-encoder-only-decoder-only-encoder-decoder)
- **Enforce** (project, preset key): list of preset keys whose values replace the client's. [P §1](model-parameters.md#1-two-kinds-of-parameters-four-places-to-set-them)
- **Entropy**: measure of how spread a probability distribution is; high entropy means the model is unsure of the next token.
- **EOS**: see *BOS / EOS*.
- **Epoch**: one full pass over the training dataset. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Evaluation harness**: tool that runs benchmarks consistently (for example EleutherAI lm-evaluation-harness). [FT §7](training-and-fine-tuning.md#7-tools)
- **Expert**: one of the parallel feed-forward sub-blocks of an MoE layer. [A §9](llm-anatomy.md#9-mixture-of-experts-routing)
- **Expert offload**: keeping MoE expert weights in system RAM while attention runs on the GPU (llama.cpp tensor overrides).

## F

- **Feed-forward network (FFN, MLP)**: per-token two-layer network inside each Transformer block; holds most parameters. [A §5.2](llm-anatomy.md#52-feed-forward-network-ffn-mlp)
- **Few-shot prompting**: giving a few worked examples in the prompt; a form of in-context learning. [F §2](ai-fundamentals.md#2-learning-paradigms)
- **Fine-tuning**: further training of a pretrained model on targeted data. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **finish_reason**: field of an OpenAI-style response saying why generation stopped (`stop`, `length`, `tool_calls`); `length` signals truncation. [P §6.3](model-parameters.md#63-truncation)
- **fit / fit_target** (llama.cpp `--fit`, `--fit-target`): automatic placement of layers to fit free GPU memory, keeping a margin in MiB (default 1024). [P §4](model-parameters.md#4-context-and-memory-load-time)
- **FlashAttention**: exact attention algorithm that tiles the computation to minimize memory traffic. [A §5.1](llm-anatomy.md#51-self-attention)
- **FLOPs** (floating-point operations): unit of compute; training a dense Transformer costs about 6 × parameters × tokens FLOPs. (FLOPS, per second, measures hardware speed.) [F §5](ai-fundamentals.md#5-data-compute-and-scaling-laws)
- **Forward pass**: computing a model's output from its input. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Foundation model**: large model trained on broad data and adaptable to many tasks (Stanford CRFM, 2021). [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **FP16** (half precision): 16-bit floating point with a narrower range than BF16. [A §10](llm-anatomy.md#10-quantization)
- **FP32** (single precision): 32-bit floating point; used for optimizer master weights. [A §10](llm-anatomy.md#10-quantization)
- **FP4 / MXFP4**: 4-bit floating-point formats; MXFP4 (OCP microscaling) uses blocks of 32 values sharing an 8-bit scale, 4.25 bpw (gpt-oss). [A §10](llm-anatomy.md#10-quantization)
- **FP8**: 8-bit floating point (E4M3, E5M2), hardware-accelerated on recent GPUs for weights, activations and KV cache. [A §10](llm-anatomy.md#10-quantization)
- **FSDP** (Fully Sharded Data Parallel): PyTorch sharding of weights, gradients and optimizer states across GPUs. [FT §6](training-and-fine-tuning.md#6-hardware-estimates)
- **Full fine-tuning**: updating all weights; about 16 bytes per parameter before activations. [FT §6](training-and-fine-tuning.md#6-hardware-estimates)
- **Function calling**: see *Tool calling*.

## G

- **GBNF** (GGML BNF): llama.cpp grammar format for constrained decoding (`grammar` request field). [P §3.1](model-parameters.md#31-structured-output-json-schemas-grammars)
- **GDPR** (General Data Protection Regulation): Regulation (EU) 2016/679, applies to prompts, logs and training data containing personal data. [L §2](ai-landscape.md#2-privacy-and-why-local-inference)
- **Generalization**: performance on data not seen in training. [F §4.2](ai-fundamentals.md#42-generalization-overfitting-underfitting)
- **Generative AI (GenAI)**: models producing new content by sampling from learned distributions. [F §1](ai-fundamentals.md#1-ai-machine-learning-deep-learning-generative-ai)
- **GGUF**: llama.cpp's single-file model format (tensors + metadata + tokenizer + chat template), memory-mappable. [F §3.1](ai-fundamentals.md#31-the-two-file-formats-this-project-uses)
- **GPAI model** (General-Purpose AI model): AI Act term for models usable for many tasks; providers have Chapter V obligations. [L §7](ai-landscape.md#7-regulation-eu-ai-act)
- **GPTQ**: post-training 4-bit quantization using second-order error correction layer by layer. [A §10](llm-anatomy.md#10-quantization)
- **GPU** (Graphics Processing Unit): massively parallel processor; the main inference accelerator. [L §8](ai-landscape.md#8-energy-and-hardware)
- **gpu_memory_utilization** (vLLM): fraction of GPU memory vLLM pre-allocates for weights and KV blocks; 0.90 in this project. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **GQA** (Grouped-Query Attention): groups of query heads share one key/value head, shrinking the KV cache. [A §5.1](llm-anatomy.md#51-self-attention)
- **Gradient**: partial derivatives of the loss with respect to the weights. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Gradient accumulation**: summing gradients over several small batches before one update, to emulate a larger batch.
- **Gradient checkpointing**: recomputing activations during the backward pass instead of storing them; trades compute for memory.
- **Gradient descent**: updating weights against the gradient, scaled by the learning rate. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Greedy decoding**: always choosing the most probable token (temperature 0). [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **Grounding**: tying model outputs to provided sources (RAG) or to the environment (GUI elements, robot perception).
- **GRPO** (Group Relative Policy Optimization): RL algorithm scoring each sampled answer against its group's mean reward; used for reasoning models. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **Guard model**: classifier that flags unsafe prompts or outputs (Llama Guard, Prompt Guard). [T §2.1](model-taxonomy.md#21-function-categories-the-users-list-did-not-cover)
- **Guardrails**: checks around a model or agent (input and output filters, PII detection, topic and tool restrictions). [EC §11](ai-ecosystem.md#11-ai-security-and-guardrails)

## H

- **Hallucination (confabulation)**: fluent but false or unsupported output. [L §5](ai-landscape.md#5-safety-security-and-alignment) [P](model-parameters.md#61-hallucination)
- **HBM** (High Bandwidth Memory): stacked memory on datacenter GPUs, several TB/s. [L §8](ai-landscape.md#8-energy-and-hardware)
- **Head (attention head)**: one of the parallel attention computations in a layer, of size `head_dim`. [A §5.1](llm-anatomy.md#51-self-attention)
- **Hidden size** (`hidden_size`, model dimension): length of the per-token vector in the residual stream. [A §3](llm-anatomy.md#3-embeddings)
- **Hierarchical clustering**: builds a tree of nested clusters (dendrogram) by merging or splitting groups; no need to fix k in advance. [ML §14](machine-learning-algorithms.md#14-hierarchical-clustering)
- **HNSW** (Hierarchical Navigable Small World): graph index for approximate nearest-neighbor search. [A §12](llm-anatomy.md#12-embeddings-rag-and-reranking)
- **HRM** (Hierarchical Reasoning Model): Sapient Intelligence's 27M-parameter recurrent model with slow high-level and fast low-level modules iterating in latent space; trained per puzzle task. [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **Hugging Face Hub**: main public repository of models and datasets; the project's primary model source. [models.md §1.1](../research/models.md#11-hugging-face-hub-primary-source)
- **Human in the loop** (HITL): a person reviews, edits or approves steps of an AI system. [AG §7](agentic-systems.md#7-human-in-the-loop-and-approval-gates)
- **Hybrid model**: model mixing full-attention layers with linear-attention or SSM layers (Qwen3.5, Nemotron-H, Falcon-H1). [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **Hyperparameter**: setting chosen before training (learning rate, epochs, LoRA rank). [FT §8](training-and-fine-tuning.md#8-hyperparameters-and-evaluation)

## I

- **imatrix** (importance matrix): per-weight importance statistics from calibration text that improve llama.cpp low-bit quantization. [FT §10](training-and-fine-tuning.md#10-serving-a-fine-tuned-model-on-this-server)
- **In-context learning**: adapting behavior from examples in the prompt, without weight updates. [F §2](ai-fundamentals.md#2-learning-paradigms)
- **Inference**: running a trained model to produce outputs. [F §3.2](ai-fundamentals.md#32-training-versus-inference)
- **Inference runtime (engine)**: software that loads weights and executes the model (llama.cpp, vLLM, Ollama). [runtimes.md](../administration/runtimes.md)
- **Instruct model**: base model after SFT and alignment; follows instructions through a chat template. [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **INT4 / INT8**: 4- and 8-bit integer weight formats. [A §10](llm-anatomy.md#10-quantization)
- **Interpretability**: research into how models compute their outputs internally. [L §9](ai-landscape.md#9-limits-and-open-problems)
- **I-quant**: GGUF quantization family (IQ2–IQ4) using lattice codebooks, best at very low bits. [A §10](llm-anatomy.md#10-quantization)
- **ITL** (Inter-Token Latency): time between consecutive generated tokens; also TPOT. [A §11.1](llm-anatomy.md#111-prefill-and-decode)

## J

- **Jailbreak**: prompt crafted to bypass a model's safety training. [L §5](ai-landscape.md#5-safety-security-and-alignment)
- **Jinja2**: template language used for chat templates; llama.cpp applies it with `--jinja`. [A §2](llm-anatomy.md#2-tokenizer)

## K

- **K-means**: clustering into k groups by alternately assigning points to the nearest centroid and moving each centroid to the mean of its points. [ML §13](machine-learning-algorithms.md#13-k-means)
- **k-NN** (k-nearest neighbors): predicts from the k closest training examples; the same idea, on embeddings, powers vector search. [ML §11](machine-learning-algorithms.md#11-k-nearest-neighbors-k-nn)
- **keep_alive** (Ollama): how long an idle model stays loaded (default 5m). [P §4](model-parameters.md#4-context-and-memory-load-time)
- **K-quant**: GGUF quantization family (Q2_K–Q6_K) with super-blocks of 256 and nested scales; `_S/_M/_L` suffixes are mixes. [A §10](llm-anatomy.md#10-quantization)
- **Kernel trick**: computing inner products in a high-dimensional feature space through a kernel function, without building the features; lets an SVM draw non-linear boundaries. [ML §10](machine-learning-algorithms.md#10-support-vector-machine-svm)
- **KV cache** (key-value cache): stored keys and values of past tokens in every attention layer; grows with context and concurrency. [A §8](llm-anatomy.md#8-context-window-and-kv-cache)
- **KV cache quantization**: storing the KV cache in 8 or 4 bits (`-ctk q8_0`, `kv_cache_dtype=fp8`) to save memory. [A §8](llm-anatomy.md#8-context-window-and-kv-cache) [P](model-parameters.md#4-context-and-memory-load-time)

## L

- **LAM** (Large Action Model): label for models trained to produce actions (function calls, GUI operations); real for Salesforce xLAM, marketing for Rabbit. [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **Latency**: time to answer; for LLMs split into TTFT and ITL. [A §11.1](llm-anatomy.md#111-prefill-and-decode)
- **Layer**: one stage of a network; in LLMs a Transformer block. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **LCM** (Large Concept Model): Meta FAIR research model predicting the next sentence embedding in the SONAR space. [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **LCM** (Latent Consistency Model): diffusion model distilled to generate images in about 1–4 steps. [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **Learning rate**: step size of gradient descent; the most sensitive hyperparameter. [FT §8](training-and-fine-tuning.md#8-hyperparameters-and-evaluation)
- **License class** (project): the catalog's classification of a model license (permissive, restricted-use, non-commercial, needs-review...). [catalog.md §3](../models/catalog.md#3-security-policy-d-09)
- **Linear attention**: attention variant with a fixed-size recurrent state (for example Gated DeltaNet). [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **Linear regression**: predicts a number as a weighted sum of features, fitted by least squares. [ML §5](machine-learning-algorithms.md#5-linear-regression)
- **llama.cpp**: C/C++ inference engine for GGUF models on CPUs and all major GPUs; the project's default runtime (`llama-server`). [runtimes.md](../administration/runtimes.md#llamacpp-llama-server-router-mode)
- **LLM** (Large Language Model): neural network, usually a decoder-only Transformer, trained to predict the next token on large text corpora. [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **LLM-as-judge**: using a strong model to grade or compare outputs. [FT §8.2](training-and-fine-tuning.md#82-evaluation)
- **LNN** (Liquid Neural Network): continuous-time recurrent network with input-dependent time constants (Hasani et al., 2021). [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **load_mode** (project / llama.cpp `--load-mode`): how weights are loaded: mmap, mlock, both, none or direct I/O. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **Load-time parameter**: engine setting read when the runtime starts (context size, KV type, slots); changing it restarts the runtime. [P §1](model-parameters.md#1-two-kinds-of-parameters-four-places-to-set-them)
- **Logistic regression**: classifier that passes a weighted sum of features through the sigmoid to get a probability. [ML §6](machine-learning-algorithms.md#6-logistic-regression)
- **Logit bias**: fixed offset added to chosen tokens' logits, or a ban; token ids are tokenizer-specific. [P §2.2](model-parameters.md#22-parameter-reference)
- **Logits**: raw scores over the vocabulary produced by the output head, before softmax. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling)
- **Logprobs**: log-probabilities of generated (and alternative) tokens returned by the API; useful for confidence estimates and classifiers (vLLM `max_logprobs`).
- **LoRA** (Low-Rank Adaptation): fine-tuning that trains two small low-rank matrices per adapted weight while the base stays frozen. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **Loss**: number measuring how wrong predictions are; training minimizes it. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Lost in the middle**: models use information at the start and end of a long context better than in the middle (Liu et al., 2023). [P §6.4](model-parameters.md#64-context-overflow-and-lost-in-the-middle)
- **LRM** (Large Reasoning Model): LLM trained (usually with RL) to generate a reasoning trace before answering. [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **LSTM** (Long Short-Term Memory): gated RNN (1997) that keeps long-range information. [F §6](ai-fundamentals.md#6-history-in-fifteen-steps)

## M

- **Machine learning (ML)**: systems whose behavior is learned from data. [F §1](ai-fundamentals.md#1-ai-machine-learning-deep-learning-generative-ai)
- **Mamba**: selective state space model architecture (Gu and Dao, 2023). [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **max_model_len** (vLLM): maximum context per sequence. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **max_num_seqs** (vLLM): maximum concurrent sequences per engine. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **Max tokens**: limit on generated tokens per request; must cover reasoning traces. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **MCP** (Model Context Protocol): open protocol connecting agents to tool and data servers; current revision `2026-07-28`. [AP §3](agent-protocols.md#3-mcp-model-context-protocol-agent--tools)
- **Memory bandwidth**: bytes per second between memory and compute units; limits decode speed. [L §8](ai-landscape.md#8-energy-and-hardware)
- **Memory planner** (project): console page and `models inspect` estimate of weights + KV cache + overhead per GPU. [catalog.md §4](../models/catalog.md#4-memory-estimator-d-10)
- **Merge (adapter)**: adding a LoRA adapter's product B·A into the base weights to produce a standalone model. [FT §10](training-and-fine-tuning.md#10-serving-a-fine-tuned-model-on-this-server)
- **Min-p**: sampling that keeps tokens with probability ≥ min_p × the top token's probability. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **Mirostat**: adaptive sampler keeping the text's perplexity near a target τ (`mirostat`, `mirostat_tau`, `mirostat_eta` in llama.cpp). [P §2.2](model-parameters.md#22-parameter-reference)
- **Mixed precision**: training with 16-bit computations and 32-bit master weights.
- **MLA** (Multi-head Latent Attention): DeepSeek's attention that caches a compressed latent per token. [A §5.1](llm-anatomy.md#51-self-attention)
- **MLLM** (Multimodal Large Language Model): LLM accepting several modalities (image, audio, video). [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **MLM** (Masked Language Model / Modeling): objective of predicting hidden tokens from both sides, and the encoder models trained with it (BERT, RoBERTa). [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **mlock**: pinning a model's memory pages in RAM so the OS cannot page them out. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **MLP** (Multi-Layer Perceptron): see *Feed-forward network*.
- **mmap** (memory mapping): mapping a file into memory without copying; llama.cpp maps GGUF files.
- **mmproj** (project / llama.cpp): separate GGUF file with a VLM's vision encoder and projector. [A §15](llm-anatomy.md#15-multimodal-adapters)
- **Model**: architecture + learned weights + tokenizer + configuration; on disk, safetensors or GGUF files. [F §3](ai-fundamentals.md#3-what-a-model-is-concretely)
- **Model card**: documentation published with a model (intended use, training, evaluation, license, limits); the `README.md` of a Hugging Face repo.
- **models.lock** (project): file recording installed models, pinned SHAs, file hashes and license acceptance. [catalog.md §3](../models/catalog.md#3-security-policy-d-09)
- **MoE** (Mixture of Experts): architecture where a router activates a few expert FFNs per token in each MoE layer. [A §9](llm-anatomy.md#9-mixture-of-experts-routing)
- **MQA** (Multi-Query Attention): all query heads share one key/value head. [A §5.1](llm-anatomy.md#51-self-attention)
- **MRTR** (Multi Round-Trip Request): MCP `2026-07-28` pattern where the server answers `input_required` and the client retries the request with the answers. [AP §3.5](agent-protocols.md#35-when-the-server-needs-more-input-elicitation-and-mrtr)
- **MTP** (Multi-Token Prediction): extra heads predicting several future tokens; used for training signal and speculative decoding. [A §11.3](llm-anatomy.md#113-speculative-decoding)
- **Multi-agent system**: several specialized agents coordinated by an orchestrator, a pipeline or handoffs, sharing memory and tools. [AG §5](agentic-systems.md#5-from-one-agent-to-a-team)
- **Multi-head attention (MHA)**: attention split into several independent heads. [A §5.1](llm-anatomy.md#51-self-attention)
- **Multimodal**: handling more than one modality (text, image, audio, video). [A §15](llm-anatomy.md#15-multimodal-adapters)

## N

- **Naive Bayes**: probabilistic classifier applying Bayes' theorem with the assumption that features are independent given the class. [ML §12](machine-learning-algorithms.md#12-naive-bayes)
- **Neural network**: function built from layers of weighted sums and non-linear activations, trained by gradient descent. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Neuron (unit)**: weighted sum of inputs plus bias, followed by an activation function. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Next-token prediction**: the self-supervised objective of LLM pretraining. [F §2](ai-fundamentals.md#2-learning-paradigms)
- **NF4** (4-bit NormalFloat): 4-bit format for normally distributed weights, introduced with QLoRA. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **n_gpu_layers** (llama.cpp `--n-gpu-layers`, `-ngl`): number of layers placed on the GPU (`all`, `auto` or a number). [P §4](model-parameters.md#4-context-and-memory-load-time)
- **Non-determinism**: different outputs for the same request, from sampling, batching (no batch invariance) or prefix-cache reuse. [P §6.7](model-parameters.md#67-non-determinism)
- **Normalization**: rescaling vectors between layers for stable training (LayerNorm, RMSNorm). [A §5.3](llm-anatomy.md#53-normalization-and-residuals)
- **n_predict** (llama.cpp): maximum generated tokens; `-1` unlimited. [P §2.2](model-parameters.md#22-parameter-reference)
- **NPU** (Neural Processing Unit): low-power AI accelerator in client devices. [L §8](ai-landscape.md#8-energy-and-hardware)

## O

- **Ollama**: Go application wrapping llama.cpp-derived inference with its own model registry; an operator-installed runtime in this project. [runtimes.md](../administration/runtimes.md#ollama-existing-installation-hardened)
- **OpenAI-compatible API**: HTTP API following OpenAI's `/v1/chat/completions` and related schemas; exposed by all three runtimes and the API front.
- **Open Source AI Definition (OSAID)**: OSI definition v1.0 (2024-10-28) requiring weights, code and training-data information under open terms. [L §6](ai-landscape.md#6-licenses-open-weights-versus-open-source)
- **Open weights**: weights downloadable by anyone; says nothing about usage rights. [L §6](ai-landscape.md#6-licenses-open-weights-versus-open-source)
- **Optimizer**: algorithm that turns gradients into weight updates (SGD, AdamW). [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Orchestrator**: the agent (or code) that plans a goal, delegates sub-tasks to worker agents and merges their results. [AG §5.2](agentic-systems.md#52-anatomy-of-an-agent-team)
- **Overfitting**: memorizing the training data at the expense of generalization. [F §4.2](ai-fundamentals.md#42-generalization-overfitting-underfitting)
- **OWASP Top 10 for LLM Applications**: list of the main LLM application risks (2025 edition, LLM01–LLM10). [L §5](ai-landscape.md#5-safety-security-and-alignment)

## P

- **PagedAttention**: vLLM's block-based KV-cache management, like virtual-memory pages. [A §11.2](llm-anatomy.md#112-batching-and-memory-management)
- **Parallel slots** (llama.cpp `--parallel`, Ollama `OLLAMA_NUM_PARALLEL`): sequences served concurrently per model; in llama.cpp each slot gets ctx-size / N tokens. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **Parameter**: a learned number (weight or bias); model size is counted in parameters. [F §3](ai-fundamentals.md#3-what-a-model-is-concretely)
- **PCA** (principal component analysis): projects data onto the directions of largest variance (eigenvectors of the covariance matrix) to reduce dimensions. [ML §16](machine-learning-algorithms.md#16-principal-component-analysis-pca)
- **PEFT** (Parameter-Efficient Fine-Tuning): methods training a small fraction of parameters (LoRA, adapters); also Hugging Face's library. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **Perceptron**: Rosenblatt's 1958 single-layer trainable neuron. [F §6](ai-fundamentals.md#6-history-in-fifteen-steps)
- **Perplexity**: exponential of the average cross-entropy; lower means the model predicts the text better. Useful to compare quantizations of the same model.
- **Pickle**: Python serialization format that can execute code when loaded; refused by the project's download policy. [catalog.md §3](../models/catalog.md#3-security-policy-d-09)
- **Pipeline parallelism**: splitting a model's layers across GPUs.
- **Positional encoding**: injecting token position into the model (sinusoidal, learned, RoPE). [A §4](llm-anatomy.md#4-positional-encoding-rope)
- **PPO** (Proximal Policy Optimization): RL algorithm used in classic RLHF. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **Prefill**: processing the whole prompt in parallel before generation; compute bound, sets TTFT. [A §11.1](llm-anatomy.md#111-prefill-and-decode)
- **Prefix caching**: reusing the KV cache of a shared prompt prefix across requests. [A §8](llm-anatomy.md#8-context-window-and-kv-cache) [P](model-parameters.md#4-context-and-memory-load-time)
- **Preset** (project): per-model generation defaults and enforced keys applied by the API front. [ai-console.md](../administration/ai-console.md#presets-and-limits-data-flow) [P](model-parameters.md#1-two-kinds-of-parameters-four-places-to-set-them)
- **Pretraining**: initial self-supervised training on a large corpus, producing a base model. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **Projector**: layer mapping vision-encoder outputs into the LLM's embedding space. [A §15](llm-anatomy.md#15-multimodal-adapters)
- **Prompt**: the input text (messages) sent to a model.
- **Prompt injection**: input that overrides the developer's instructions, directly or hidden in retrieved content (indirect). [L §5](ai-landscape.md#5-safety-security-and-alignment)
- **Provenance label** (project): `official-api`, `official-card`, `community`, `estimated` or `unverified`, attached to every catalog fact. [catalog.md §1](../models/catalog.md#1-data-model)
- **Pruning**: removing weights or structures from a trained model to shrink it.

## Q

- **Q4_K_M**: common GGUF quantization mix (≈ 4.8–5.0 bpw) and the project's default quant when available. [A §10](llm-anatomy.md#10-quantization)
- **QAT** (Quantization-Aware Training): training that simulates quantization so the model tolerates low precision. [A §10](llm-anatomy.md#10-quantization)
- **QLoRA** (Quantized LoRA): LoRA on a base model loaded in 4-bit NF4. [FT §4](training-and-fine-tuning.md#4-ways-to-adapt-the-weights)
- **Quantization**: storing weights, activations or KV cache with fewer bits to save memory and bandwidth. [A §10](llm-anatomy.md#10-quantization)
- **Query, key, value (Q, K, V)**: the three projections of each token used by attention. [A §5.1](llm-anatomy.md#51-self-attention)

## R

- **RAG** (Retrieval-Augmented Generation): retrieving relevant passages and adding them to the prompt. [A §12](llm-anatomy.md#12-embeddings-rag-and-reranking)
- **Random forest**: many decision trees trained on bootstrap samples with random feature subsets, averaged. [ML §8](machine-learning-algorithms.md#8-random-forest)
- **ReAct** (reason + act): agent pattern that interleaves a reasoning step, a tool call and an observation. [AG §3.2](agentic-systems.md#32-react-reason-then-act-then-observe)
- **Reasoning effort**: request parameter controlling how long a reasoning model thinks (`reasoning_effort`). [A §14](llm-anatomy.md#14-reasoning-traces) [P](model-parameters.md#33-reasoning-effort-and-thinking-budget)
- **Reasoning trace (thinking)**: intermediate text generated by a reasoning model before its answer. [A §14](llm-anatomy.md#14-reasoning-traces)
- **Red teaming**: adversarial testing for harmful or insecure behavior.
- **Reflection** (self-critique, Reflexion): the agent reviews its own output or failure and retries with the critique in context. [AG §3.4](agentic-systems.md#34-reflection-and-self-critique)
- **Regularization**: techniques reducing overfitting (weight decay, dropout, early stopping). [F §4.2](ai-fundamentals.md#42-generalization-overfitting-underfitting)
- **Reinforcement learning (RL)**: learning a policy from rewards obtained by acting. [F §2](ai-fundamentals.md#2-learning-paradigms)
- **Repetition loop**: generation repeating a pattern until the token limit. [P §6.2](model-parameters.md#62-repetition-loops)
- **Repetition / presence / frequency penalty**: sampling adjustments lowering the scores of tokens already generated. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **Request-time parameter**: parameter read from each request (sampling, max tokens, schema); no restart needed. [P §1](model-parameters.md#1-two-kinds-of-parameters-four-places-to-set-them)
- **Reranker**: model that rescores (query, document) pairs to reorder search results. [T §2.1](model-taxonomy.md#21-function-categories-the-users-list-did-not-cover)
- **Residual connection**: adding a sub-layer's output back to its input (`h + f(h)`). [A §5.3](llm-anatomy.md#53-normalization-and-residuals)
- **Residual stream (hidden states)**: the per-token vectors passed from block to block. [A §3](llm-anatomy.md#3-embeddings)
- **response_format**: OpenAI-style request field asking for JSON output, optionally with a JSON schema. [P §3.1](model-parameters.md#31-structured-output-json-schemas-grammars)
- **Reward model**: model trained on human preferences to score answers; used in RLHF. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **RLHF** (Reinforcement Learning from Human Feedback): reward model from preferences + RL optimization of the policy. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **RLVR** (Reinforcement Learning with Verifiable Rewards): RL on tasks whose answers a program can check. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **RMSNorm** (Root Mean Square Normalization): cheaper LayerNorm variant used by most LLMs. [A §5.3](llm-anatomy.md#53-normalization-and-residuals)
- **RNN** (Recurrent Neural Network): network processing sequences step by step with a hidden state. [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **ROCm** (Radeon Open Compute): AMD's GPU compute stack. [gpu-stacks.md](../research/gpu-stacks.md#2-amd)
- **RoPE** (Rotary Position Embedding): rotates queries and keys by position so attention depends on relative distance. [A §4](llm-anatomy.md#4-positional-encoding-rope)
- **RoPE scaling**: rescaling RoPE frequencies to extend the context window (YaRN, NTK). [A §4](llm-anatomy.md#4-positional-encoding-rope)
- **Router (gating network)**: the MoE component choosing which experts process each token. [A §9](llm-anatomy.md#9-mixture-of-experts-routing)
- **Router mode** (project / llama.cpp): `llama-server` mode that spawns one child per model listed in `models.ini`. [runtimes.md](../administration/runtimes.md#llamacpp-llama-server-router-mode)

## S

- **Safetensors**: tensor file format with a JSON header and no executable code. [F §3.1](ai-fundamentals.md#31-the-two-file-formats-this-project-uses)
- **SAM** (Segment Anything Model): Meta's promptable segmentation models (SAM 2023, SAM 2 2024, SAM 3 2025). [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **Sampler chain (sampler order)**: the sequence in which penalties, truncation and temperature are applied; llama.cpp's default is dry, top_k, typ_p, top_p, min_p, xtc, temperature (`samplers` field). [P §2.1](model-parameters.md#21-the-sampling-chain)
- **Sampling**: choosing the next token from the predicted distribution. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling)
- **Scaling laws**: power-law relations between loss and parameters, data and compute. [F §5](ai-fundamentals.md#5-data-compute-and-scaling-laws)
- **Seed**: random-number seed making sampling reproducible under identical conditions. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **Self-attention**: attention of a sequence over itself. [A §5.1](llm-anatomy.md#51-self-attention)
- **Self-supervised learning**: training with labels derived from the data itself. [F §2](ai-fundamentals.md#2-learning-paradigms)
- **SentencePiece**: tokenizer library training BPE or Unigram vocabularies on raw text. [A §2](llm-anatomy.md#2-tokenizer)
- **SFT** (Supervised Fine-Tuning): training on (prompt, response) examples; instruction tuning. [FT §2](training-and-fine-tuning.md#2-the-life-cycle-of-a-model)
- **SGD** (Stochastic Gradient Descent): gradient descent on random mini-batches. [F §4](ai-fundamentals.md#4-how-a-neural-network-learns)
- **Shared expert**: MoE expert used by every token in addition to the routed ones. [A §9](llm-anatomy.md#9-mixture-of-experts-routing)
- **SigLIP**: Google image-text encoder (sigmoid-loss CLIP variant) used as the vision encoder of many VLMs.
- **Silhouette score**: clustering quality from -1 to 1, comparing each point's distance to its own cluster with the nearest other cluster. [ML §4.6](machine-learning-algorithms.md#46-evaluation-metrics)
- **Sliding-window attention (SWA)**: attention limited to the last W tokens; caps KV growth for those layers. [A §5.1](llm-anatomy.md#51-self-attention)
- **SLM** (Small Language Model): informal label for LLMs small enough for local or on-device use; no fixed threshold. [T §4](model-taxonomy.md#4-axis-3-by-size-and-by-how-the-model-was-trained)
- **Softmax**: function turning scores into probabilities that sum to 1. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling)
- **Special tokens**: reserved tokens with control meaning (BOS, EOS, role markers, tool and thinking delimiters). [A §2](llm-anatomy.md#2-tokenizer)
- **Speculative decoding**: a draft model proposes tokens that the main model verifies in parallel. [A §11.3](llm-anatomy.md#113-speculative-decoding)
- **SSM** (State Space Model): sequence layer with a fixed-size recurrent state and linear cost (S4, Mamba). [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **Stop sequence**: string that ends generation when produced. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **Streamable HTTP**: MCP's HTTP transport: one POST endpoint whose responses are JSON or an SSE stream. [AP §3.6](agent-protocols.md#36-transports)
- **Structured output**: output constrained to a JSON Schema or grammar. [A §13](llm-anatomy.md#13-tool-calling-and-structured-output) [P](model-parameters.md#31-structured-output-json-schemas-grammars)
- **Supervised learning**: learning from inputs paired with labels. [F §2](ai-fundamentals.md#2-learning-paradigms)
- **SVM** (support vector machine): classifier that finds the boundary with the largest margin between classes, non-linear through kernels. [ML §10](machine-learning-algorithms.md#10-support-vector-machine-svm)
- **SwiGLU**: gated feed-forward variant with SiLU (Swish) activation used by most current LLMs. [A §5.2](llm-anatomy.md#52-feed-forward-network-ffn-mlp)
- **Sycophancy**: a model's tendency to agree with or flatter the user rather than be accurate. [P §6.6](model-parameters.md#66-sycophancy)
- **Synthetic data**: training data generated by models. [FT §5](training-and-fine-tuning.md#5-data-preparation)
- **Systemic risk** (AI Act): category of GPAI models with high-impact capabilities, presumed above 10²⁵ training FLOPs. [L §7](ai-landscape.md#7-regulation-eu-ai-act)
- **System prompt**: first, developer-written message setting the model's role and rules; not a security boundary. [A §2](llm-anatomy.md#2-tokenizer)

## T

- **Temperature**: divisor of the logits before softmax; lower is more deterministic. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **Tensor**: multi-dimensional array of numbers; weights and activations are tensors.
- **Tensor parallelism**: splitting each weight matrix across GPUs (vLLM `--tensor-parallel-size`).
- **Test-time compute**: spending more inference compute (longer reasoning, more samples) for better answers. [F §5](ai-fundamentals.md#5-data-compute-and-scaling-laws)
- **Thinking budget** (`thinking_token_budget` in vLLM, `--reasoning-budget` in llama.cpp): hard cap on reasoning tokens. [P §3.3](model-parameters.md#33-reasoning-effort-and-thinking-budget)
- **Threads** (llama.cpp `threads`, `threads_batch`): CPU threads for generation and prompt processing. [P §4](model-parameters.md#4-context-and-memory-load-time)
- **Throughput**: total tokens per second across all users. [A §11.2](llm-anatomy.md#112-batching-and-memory-management)
- **Token**: unit of text a model reads and writes (word piece, byte, punctuation). [A §2](llm-anatomy.md#2-tokenizer)
- **Tokenizer**: component converting text to token ids and back. [A §2](llm-anatomy.md#2-tokenizer)
- **Tool calling (function calling)**: the model emits a structured call to a client-provided tool; the client executes it. [A §13](llm-anatomy.md#13-tool-calling-and-structured-output)
- **Tool poisoning**: prompt injection hidden in an MCP tool description or result. [AP §3.7](agent-protocols.md#37-security)
- **tool_choice**: request field controlling whether the model must, may or must not call tools (`auto`, `none`, `required`, a named function). [P §3.2](model-parameters.md#32-tool-calling)
- **Top-k**: sampling restricted to the k most probable tokens. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **Top-p (nucleus sampling)**: sampling restricted to the smallest set of tokens with cumulative probability ≥ p. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)
- **TPOT** (Time Per Output Token): see *ITL*.
- **Training**: adjusting weights by gradient descent on data. [F §3.2](ai-fundamentals.md#32-training-versus-inference)
- **Transfer learning**: reusing a model trained on one task as the starting point for another. [F §2](ai-fundamentals.md#2-learning-paradigms)
- **Transformer**: architecture of attention and feed-forward blocks (Vaswani et al., 2017), the basis of LLMs. [A §5](llm-anatomy.md#5-the-transformer-block)
- **TRL** (Transformer Reinforcement Learning): Hugging Face library for SFT, DPO, GRPO. [FT §7](training-and-fine-tuning.md#7-tools)
- **TRM** (Tiny Recursive Model): 7M-parameter successor to HRM (2025). [T §3](model-taxonomy.md#3-axis-2-by-how-the-model-is-built-architecture)
- **Truncation (output)**: an answer cut by the token limit (`finish_reason: length`). [P §6.3](model-parameters.md#63-truncation)
- **TTFT** (Time To First Token): delay before the first output token; dominated by prefill. [A §11.1](llm-anatomy.md#111-prefill-and-decode)
- **TTS** (Text-To-Speech): speech synthesis. [T §2.1](model-taxonomy.md#21-function-categories-the-users-list-did-not-cover)
- **Typical-p**: sampling keeping tokens whose information content is close to the expected value. [A §7](llm-anatomy.md#7-output-head-logits-and-sampling) [P](model-parameters.md#22-parameter-reference)

## U

- **Underfitting**: the model fails to capture the pattern even on training data. [F §4.2](ai-fundamentals.md#42-generalization-overfitting-underfitting)
- **Unified memory**: CPU and GPU sharing one memory pool (Apple silicon, some AMD APUs). [L §8](ai-landscape.md#8-energy-and-hardware)
- **Unsupervised learning**: finding structure in unlabeled data. [F §2](ai-fundamentals.md#2-learning-paradigms)

## V

- **Validation set (held-out set)**: data excluded from training and used to measure generalization. [FT §8.2](training-and-fine-tuning.md#82-evaluation)
- **Vector database (vector store)**: storage with approximate nearest-neighbor search over embeddings. [A §12](llm-anatomy.md#12-embeddings-rag-and-reranking)
- **Vision encoder**: network turning an image into vectors (ViT, CLIP, SigLIP). [A §15](llm-anatomy.md#15-multimodal-adapters)
- **ViT** (Vision Transformer): Transformer applied to image patches (2020).
- **VLA** (Vision-Language-Action model): model mapping camera images and instructions to robot actions. [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **vLLM**: high-throughput inference engine (PagedAttention, continuous batching) for safetensors and GPU quant formats; deployed as a container in this project. [runtimes.md](../administration/runtimes.md#vllm-container)
- **VLM** (Vision-Language Model): model taking images and text, producing text. [T §2](model-taxonomy.md#2-axis-1-by-what-the-model-does-inputs--outputs)
- **Vocabulary**: fixed set of tokens a tokenizer can produce. [A §2](llm-anatomy.md#2-tokenizer)
- **VRAM** (Video RAM): GPU memory; holds weights, KV cache and buffers. [A §8](llm-anatomy.md#8-context-window-and-kv-cache)
- **Vulkan**: cross-vendor GPU API; a portable llama.cpp backend. [gpu-stacks.md](../research/gpu-stacks.md#4-vendor-neutral-compute-apis)

## W

- **Weight decay**: regularization shrinking weights a little at each step. [FT §8](training-and-fine-tuning.md#8-hyperparameters-and-evaluation)
- **Weights**: the learned parameters of a model; what model files mostly contain. [F §3](ai-fundamentals.md#3-what-a-model-is-concretely)
- **Word2vec**: 2013 method learning word embeddings from raw text. [F §6](ai-fundamentals.md#6-history-in-fifteen-steps)

## X

- **XTC** (Exclude Top Choices sampler): llama.cpp sampler that sometimes removes the most probable tokens to increase creativity (`xtc_probability`, `xtc_threshold`). [P §2.2](model-parameters.md#22-parameter-reference)

## Y

- **YaRN** (Yet another RoPE extensioN): RoPE scaling method for extending context. [A §4](llm-anatomy.md#4-positional-encoding-rope)

## Z

- **ZeRO** (Zero Redundancy Optimizer): DeepSpeed's sharding of optimizer states, gradients and weights across GPUs. [FT §6](training-and-fine-tuning.md#6-hardware-estimates)
- **Zero-shot**: performing a task from instructions alone, without examples.

## Sources

Definitions summarize the chapters of this guide, whose sources sections cite the primary
papers and official documentation (checked 2026-12-16). Project-specific terms come from
[catalog.md](../models/catalog.md), [runtimes.md](../administration/runtimes.md),
[ai-console.md](../administration/ai-console.md) and the code in `src/local_ai_infra/`.
