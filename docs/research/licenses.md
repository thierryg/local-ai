# License analysis for open-weight AI models

Status: research note for the `local-ai-infra` dynamic catalog.
Research date: 2026-12-15. All URLs below were accessed 2026-12-15 unless stated otherwise.

> **Not legal advice.** This document is an engineering analysis that helps the
> catalog classify models and show the right warnings. It is not legal advice and
> does not replace review by counsel. License texts change, and the Hugging Face
> (HF) metadata can be wrong or incomplete. The license text shipped in the model
> repository (or linked from it) at download time is authoritative. The HF tag is
> not.

---

## 1. Purpose and scope

The catalog fetches model metadata from the HF Hub API
(`GET https://huggingface.co/api/models/<org>/<repo>`). It must map the license
fields to a **policy class**, which drives UI warnings, acceptance prompts and
filtering. The fields are:

- `tags[]` entries of the form `license:<id>`
- `cardData.license`, `cardData.license_name` and `cardData.license_link` (from the model card YAML)
- `gated` (`false`, `"auto"` or `"manual"`)

This note covers:

1. The terminology: open source, open weights and restricted. (§2)
2. A survey of the licenses in actual use, with verified HF tags. (§3–§5)
3. A policy-class taxonomy and mapping tables the catalog can use directly. (§6)
4. Recommended catalog behavior. (§7)

**Method.** License tags were read from the public HF API without authentication,
and no weights were downloaded. License texts were read from the HF repos
(`/raw/main/LICENSE`), from `github.com/meta-llama/llama-models`, and from vendor
sites. A fact marked "verified" was checked against a primary source on
2026-12-15. Anything not checked is marked **unverified**. Confidence ratings
(high / medium / low) describe how far the fact can be trusted over time, not
whether it was checked.

---

## 2. Terminology: available weights do not mean freedom to use

| Term | Meaning | Who defines it |
|---|---|---|
| **Open source (software)** | Software under a license that meets the Open Source Definition (OSD), in practice an OSI-approved license such as Apache-2.0, MIT, BSD-3-Clause or GPL-3.0. The OSD forbids discrimination against fields of endeavor and against persons or groups. | Open Source Initiative (OSI) |
| **Open Source AI** | An AI system that meets the OSI **Open Source AI Definition (OSAID) v1.0**. It must grant the four freedoms (Use, Study, Modify, Share) and make available "the preferred form for making modifications": **Data Information** ("Sufficiently detailed information about the data used to train the system"), **Code** ("The complete source code used to train and run the system") and **Parameters** ("The model parameters, such as weights or other configuration settings"), each under OSI-approved terms. Publishing the training data itself is **not** required; detailed data information is. | OSI. The board approved v1.0 on 2024-10-27, and the public release was announced 2024-10-28 at All Things Open (verified, high). |
| **Open weights** | The parameters can be downloaded. This says **nothing** about the rights granted. Weights can be under Apache-2.0, a custom community license, a non-commercial license or a research-only license. | Informal industry usage |
| **Restricted / source-available / proprietary-open-weights** | The weights can be downloaded, but the license restricts field of use, users (MAU or revenue thresholds, geography), purpose (non-commercial, research) or naming, or it carries an acceptable use policy (AUP). None of these meet the OSD or the OSAID. | n/a |

Practical consequences for the catalog:

- **A permissive weight license does not make a model OSAID "Open Source AI".**
  Apache-2.0 weights without training code and data information meet the
  "Parameters" requirement only. The catalog should **never** label a model
  "open source" based on the license tag alone. Use the wording "license:
  Apache-2.0 (permissive)".
- **Any AUP, use-based restriction (RAIL), MAU or revenue threshold,
  non-commercial clause or geographic exclusion makes the terms non-OSD.**
  Llama, Gemma (≤ Gemma 3), the Qwen License, the RAIL family, the NVIDIA Open
  Model License, Falcon TII and similar licenses are **open weights, not open
  source**.
- "Modified MIT" licenses (Kimi, MiniMax M2, Mistral) are **not MIT**. They add
  conditions such as attribution display, revenue caps or Model-as-a-Service
  bans, and must be classified on their own text.

---

## 3. Standard OSI licenses applied to weights

### 3.1 Apache-2.0 (`apache-2.0`)
- Permissive. Includes an express patent grant with a patent-litigation
  termination clause, a NOTICE-file propagation requirement, and a statement
  of changes for modified files.
- It is the most common permissive tag among major open-weight releases.
  Verified examples (HF tag `license:apache-2.0`, 2026-12-15):
  - Qwen2.5 0.5B/1.5B/7B/14B/32B-Instruct, Qwen3-8B, Qwen3-235B-A22B, QwQ-32B, all Qwen3.5 sizes, Qwen3.8-27B and Qwen4-35B-A3B
  - Mistral-7B-Instruct-v0.3, Mixtral-8x7B-Instruct-v0.1, Mistral-Nemo-Instruct-2407, Mistral-Small-24B-2501, Mistral-Small-3.1-24B-2503, Magistral-Small-2506, Devstral-Small-2505/2507, Devstral-Small-2-24B-2512, Ministral-3 (3B/8B/14B), Mistral-Small-4-119B-2603, Mistral-Large-3-675B-2512 and Voxtral-Mini/Small
  - **Gemma 4** (E2B, E4B, 12B, 26B-A4B, 31B; see §4.2)
  - gpt-oss-20b/120b and gpt-oss-safeguard-20b/120b
  - IBM Granite 3.3 / 4.x
  - OLMo 2 and Olmo 3
  - FLUX.1 [schnell] and FLUX.2 [klein] 4B
  - Falcon-7B and Falcon-40B
  - MiniMax-M1-40k/80k
  - Cohere command-a-plus-05-2026
  - Whisper-large-v3
- Confidence: high for the license; medium for any given model, because a repo
  can be relicensed.

### 3.2 MIT (`mit`)
- Permissive. Requires keeping the copyright and permission notice. No express
  patent grant.
- Verified examples:
  - DeepSeek-R1 and its R1-Distill models (MIT is the tag; see §4.5 for the upstream Llama/Qwen terms)
  - DeepSeek-V3-0324, V3.1 and the V4 / V4.1 instruct models
  - Microsoft Phi-3-mini, Phi-4 and Phi-4-mini
  - GLM-4.5, GLM-5, GLM-5.1, GLM-5.2 and GLM-5.3-Flash
  - Kimi-VL, Kimi-Audio, Kimi-Dev-72B and Kimi-Linear
- Watch for look-alikes: `license:other` with `license_name: modified-mit`
  marks a **different** license (§4.10).

### 3.3 BSD-3-Clause (`bsd-3-clause`)
- Permissive. Adds a non-endorsement clause to the MIT-style terms. It is
  uncommon for flagship LLM weights. No prominent LLM using it was verified in
  this pass, so it is listed for completeness. Map it to `permissive`. HF also
  defines `bsd`, `bsd-2-clause` and `bsd-3-clause-clear`.

### 3.4 Copyleft: GPL family and AGPL (`gpl-2.0`, `gpl-3.0`, `lgpl-*`, `agpl-3.0`)

Copyleft licenses are **unusual on weights** for several reasons. This is
engineering analysis, not settled law:

1. **The "source code" definition does not map cleanly onto weights.** GPL-3.0
   defines source as "the preferred form of the work for making modifications
   to it." For a trained model, that form arguably includes the training code,
   the data or data recipe, and the hyperparameters, not only the weights. A
   licensor who ships GPL weights without these may not comply with its own
   license's spirit. A licensee cannot easily tell what it must re-publish.
2. **The derivative-work boundary is unclear.** It is not settled whether a
   fine-tune, a quantization, a LoRA adapter, an application that loads the
   weights, or the outputs are "based on" the GPL work. Commercial adopters
   avoid that uncertainty.
3. **AGPL-3.0 §13 (network interaction) applies directly to inference
   servers.** If `local-ai-infra` serves an AGPL-licensed **modified** model
   over a network, users interacting with it must be offered the
   corresponding source. Serving an unmodified model is a gray area.
   Treat AGPL as a hard warning for any network-exposed deployment.
4. **Dual licensing is the business model.** The main real-world AGPL case is
   Ultralytics YOLO (`ultralytics/YOLO11`, tag `license:agpl-3.0`, verified).
   Its README says: "Request an Enterprise License for commercial use at
   Ultralytics Licensing." The AGPL works mainly as a lever to sell commercial
   licenses.

Catalog class: `copyleft` with the `network_copyleft` flag for `agpl-3.0`.
CC-BY-SA-* and MPL-2.0 also go to `copyleft`, with weaker obligations.

### 3.5 Creative Commons
- **CC-BY-4.0** (`cc-by-4.0`) allows commercial use and requires attribution.
  NVIDIA uses it for most Parakeet ASR models. Verified:
  parakeet-tdt-0.6b-v2, parakeet-tdt-0.6b-v3, parakeet-rnnt/ctc-0.6b/1.1b and
  canary-1b-flash. The parakeet-tdt-0.6b-v2 card says: "GOVERNING TERMS: Use
  of this model is governed by the CC-BY-4.0 license." Newer Parakeet
  variants do **not** all use CC-BY. Verified: `nvidia/parakeet-unified-en-0.6b`
  (2026-04-07) is `other` with `nvidia-open-model-license`, and several
  others are `license:other`. Classify per repo, never per family name.
- **CC-BY-NC-4.0** (`cc-by-nc-4.0`) is non-commercial. Verified users:
  - Cohere: c4ai-command-r-v01, c4ai-command-r7b-12-2024, c4ai-command-a-03-2025, command-a-vision-07-2025, command-a-reasoning-08-2025, command-a-translate-08-2025 and the tiny-aya family (2026)
  - Mistral Voxtral-4B-TTS-2603
  - jinaai/jina-embeddings-v3

  **Change in 2026:** `CohereLabs/command-a-plus-05-2026-*` is tagged
  `apache-2.0`, and its card says "License: Apache 2.0" (verified). Cohere
  is no longer uniformly non-commercial.
- **CC-BY-NC-SA-4.0** appears on `ibm-granite/granite-speech-5.0-470m-turboctc-nc`
  (verified). This IBM model is **not** Apache, unlike the rest of Granite.
- CC licenses were designed for creative works and are not OSI-approved for
  software. CC-BY-NC is clearly non-commercial in any case.

### 3.6 OpenMDW (`openmdw-1.0`, `openmdw-1.1`): a new permissive model license
- The **Open Model, Data & Weights License Agreement** appears in the HF list
  as `openmdw-1.0` and `openmdw-1.1` (verified). openmdw.ai says the Linux
  Foundation and PyTorch Foundation "introduced OpenMDW in 2025." The page
  gives no release dates for 1.0 or 1.1. Version dates and OSI status:
  **unverified**.
- Verified text, as shipped in `nvidia/Nemotron-3.5-Parse`:
  - Grant: "permission is hereby granted, free of charge, to deal in the Model Materials without restriction, including under all copyright, patent, database, and trade secret rights"
  - Obligations: retain the agreement and notices on distribution
  - Patent/copyright-suit termination
  - Outputs: "This agreement does not impose any restrictions or obligations with respect to any use, modification, or sharing of any outputs"
  - No AUP and no thresholds
- **NVIDIA moved part of its 2026 Nemotron line to OpenMDW-1.1.** The tagging
  is inconsistent:
  - Some repos use `license:openmdw-1.1`, for example `NVIDIA-Nemotron-3.5-Lightning-30B-A3B-SoloSpec`, `Nemotron-3.5-Parse` and `Nemotron-3-Diarization`.
  - Others use `license:other` with `license_name: openmdw-1.1`, for example `NVIDIA-Nemotron-3-Ultra-550B-A55B-BF16`, `NVIDIA-Nemotron-3.5-Super-VL-120B-A12B-NVFP4` and `NVIDIA-Nemotron-3.5-Bolt-E2B-BF16`.
  - Others still use the NVIDIA Open Model License, for example `Nemotron-Cascade-2-30B-A3B`.

  The catalog **must** normalize `license_name` (§7).
- Class: `permissive`. Confidence: medium, because the license is new and its
  ecosystem interpretation is still forming.

---

## 4. Vendor licenses (by family)

### 4.1 Meta Llama Community Licenses (Llama 3.1, 3.2, 3.3, 4)

Texts were verified from `github.com/meta-llama/llama-models/main/models/<ver>/LICENSE`
and `USE_POLICY.md`.

| Version | Date in text | HF tag on Meta repos (verified) | `gated` |
|---|---|---|---|
| Llama 2 | n/a | `llama2` | manual |
| Llama 3 | n/a | `llama3` | manual |
| Llama 3.1 | "Release Date: July 23, 2024" | `llama3.1` | manual |
| Llama 3.2 | "Release Date: September 25, 2024" | `llama3.2` | manual |
| Llama 3.3 | "Release Date: December 6, 2024" | `llama3.3` | manual |
| Llama 4 | "Effective Date: April 5, 2025" | **`other`** + `license_name: llama4` (even though HF defines the `llama4` identifier) | manual |

No Llama 5 repo existed under `meta-llama` on HF as of 2026-12-15 (verified by
listing; the newest repos date from April 2025).

The key clauses are identical in substance in 3.1, 3.2, 3.3 and 4 (verified verbatim):

- **700M MAU threshold (§2 "Additional Commercial Terms"):** "If, on the Llama
  4 version release date, the monthly active users of the products or services
  made available by or for Licensee, or Licensee's affiliates, is greater than
  700 million monthly active users in the preceding calendar month, you must
  request a license from Meta, which Meta may grant to you in its sole
  discretion…" The threshold is measured **on the release date**. It is not a
  rolling test.
- **Attribution (§1.b.i):** "prominently display "Built with Llama" on a
  related website, user interface, blogpost, about page, or product
  documentation."
- **Naming of derivative models:** "If you use the Llama Materials or any
  outputs or results of the Llama Materials to create, train, fine tune, or
  otherwise improve an AI model, which is distributed or made available, you
  shall also include "Llama" at the beginning of any such AI model name." This
  covers **models trained on Llama outputs**, not only fine-tunes.
- **AUP:** use must comply with the Acceptable Use Policy, which is
  incorporated by reference (`USE_POLICY.md`).

**EU multimodal restriction (verified wording, Llama 3.2 AUP):**

> "With respect to any multimodal models included in Llama 3.2, the rights
> granted under Section 1(a) of the Llama 3.2 Community License Agreement are
> not being granted to you if you are an individual domiciled in, or a company
> with a principal place of business in, the European Union. This restriction
> does not apply to end users of a product or service that incorporates any
> such multimodal models."

- **Llama 3.1 AUP:** no such clause (verified; no "European" match).
- **Llama 3.3 AUP:** contains the **same clause**, with "Llama 3.3" substituted,
  even though Llama 3.3 70B is text-only. The clause therefore has no
  practical effect there unless a multimodal 3.3 model exists.
- **Llama 4 AUP: kept** ("With respect to any multimodal models included in
  Llama 4 …"). Llama 4 Scout and Maverick are natively multimodal, so the
  exclusion applies to the flagship Llama 4 models themselves. An EU-domiciled
  individual or company operating `local-ai-infra` gets **no §1(a) grant** for
  them. The exception covers only "end users of a product or service that
  incorporates" them.

Catalog class: `restricted-commercial-threshold`, with the flags `aup`,
`attribution_display`, `naming_prefix`, `gated` and, for 3.2 Vision / 3.3 / 4,
`geo_exclusion_eu_multimodal`. The flag is on for 3.3 because the clause is
present, but it is low-impact there. Confidence: high (verified texts);
medium over time (Meta can revise the AUP).

### 4.2 Google Gemma: Terms of Use (Gemma 1–3n) vs Apache-2.0 (Gemma 4)

- **Gemma Terms of Use** (`gemma`): "Last modified: April 1, 2026" (verified at
  https://gemma.ai/resources/terms/, the redirect target of `ai.google.dev/gemma/terms`).
  Key verified points:
  - "Model Derivatives" includes distillation: "methods based on the generation of synthetic data Outputs by Gemma for training that model". Also: "For clarity, Outputs are not deemed Model Derivatives."
  - §3.2 incorporates the **Gemma Prohibited Use Policy** and states: "Google reserves the right to restrict (remotely or otherwise) usage" of Gemma Services that Google reasonably believes violate the terms.
  - §3.3: "Google claims no rights in Outputs you generate using Gemma."
  - The appendix lists covered models, including Gemma 3, Gemma 3n and FunctionGemma. The page says: "For Gemma 4 terms, see the Gemma 4 license."
- **Gemma Prohibited Use Policy:** "Last modified: February 21, 2024." Its
  categories are rights infringement; dangerous, illegal or malicious
  activities; misinformation and misrepresentation; and sexually explicit
  content.
- **Verified HF tags:** gemma-7b, gemma-2-9b-it, gemma-3-4b/27b-it,
  gemma-3n-E4B-it, gemma-3-270m and embeddinggemma-300m are all `gemma`, with
  `gated: manual`.
- **Gemma 4 is Apache-2.0.** This contradicts the common assumption that "Gemma
  = custom terms." Verified:
  - All `google/gemma-4-*` repos (E2B, E4B, 12B, 26B-A4B, 31B; created 2026-03 to 2026-06) carry `license:apache-2.0`, with `license_link: https://ai.google.dev/gemma/docs/gemma_4_license`.
  - That link redirects to `gemma.ai/resources/apache-2/`, which contains the plain Apache License 2.0 text.
  - The model card says "License: Apache 2.0".
  - The repos have `gated: false`; Gemma 1–3n are gated.
  - The Apache page does not reference the Prohibited Use Policy. Whether
    Google applies any additional policy to Gemma 4 through other channels is
    **unverified**.
- **Specialized Gemma variants can use other terms.** For example,
  `google/medgemma-4b-it` is `other` / `health-ai-developer-foundations`
  (verified).
- Class: `gemma` maps to `restricted-use` (commercial use allowed, with AUP,
  remote-restriction clause and distillation-derivative scope). Gemma 4 maps to
  `permissive`. Confidence: high (verified); Gemma terms change often (last
  revision 2026-04-01).

### 4.3 Alibaba Qwen: Qwen License, Qwen Research License, Apache-2.0, and 2026 licenses

| Model(s) | HF tag / `license_name` (verified) | License |
|---|---|---|
| Qwen2.5-0.5B/1.5B/7B/14B/32B(-Instruct), Qwen3 (all checked), QwQ-32B, Qwen3.5 (all sizes), Qwen3.8-27B, Qwen4-35B-A3B | `apache-2.0` | Apache-2.0 |
| **Qwen2.5-3B(-Instruct)**, **Qwen2.5-Coder-3B-Instruct** | `other` / `qwen-research` | Qwen RESEARCH License (Release Date: September 19, 2024) |
| **Qwen2.5-VL-3B-Instruct** | **no `license:` tag at all**; `license_name: qwen-research` only | Qwen RESEARCH License |
| **Qwen2.5-72B(-Instruct)**, **Qwen2.5-VL-72B-Instruct** | `other` / `qwen` | Qwen LICENSE AGREEMENT (Release Date: September 19, 2024) |
| Qwen-Image-2.1 (2026-09) | `other` / `qwen-research` | Qwen RESEARCH License (Release Date: September 20, 2026) |
| Qwen3.8-Flash-Next (2026-08) | `other` / `qwen-community-1.0` | Qwen Community License 1.0 |
| Qwen3.8-2.4T-A95B (2026-08) | `other` / `qwen3.8-max` | Qwen3.8-Max License |

Verified clauses:
- **Qwen License (72B):** "If you are commercially using the Materials, and
  your product or service has more than 100 million monthly active users, you
  shall request a license from us." The attribution clause appears in both the
  Qwen and Qwen Research licenses: "you shall prominently display "Built with
  Qwen" or "Improved using Qwen" in the related product documentation" (it
  applies to models created or trained with the Materials or their outputs).
- **Qwen Research License (3B):** "FOR NON-COMMERCIAL PURPOSES ONLY," where
  "Non-Commercial" means "for research or evaluation purposes only."
- **Qwen Community License 1.0 (2026):** MIT-style grant plus:
  - Display the model name above 100,000,000 MAU or US$20M monthly revenue.
  - "If the licensee or any of its affiliates conducts a Model as a Service or
    AI Work Assistant business, the licensee shall obtain a separate license
    from Qwen before Using the Software … for any commercial purpose." There
    is **no** revenue floor; internal use is exempt.
- **Qwen3.8-Max License:** same text, except that the separate license is
  required only when MaaS / AI-Work-Assistant aggregate revenue exceeds
  US$50M over 12 months.

Classes:
- `qwen` maps to `restricted-commercial-threshold`.
- `qwen-research` maps to `research-only`.
- `qwen-community-1.0` and `qwen3.8-max` map to `restricted-commercial-threshold` with the `maas_restriction` flag.
- Apache Qwen models map to `permissive`.

Do **not** infer the license from the "Qwen" family name: size and generation
decide. Confidence: high (verified).

### 4.4 DeepSeek

| Model | HF tag (verified) | Terms |
|---|---|---|
| DeepSeek-V2, DeepSeek-Coder-V2-Instruct | `other` / `deepseek`, `deepseek-license` | Code under MIT; **model under the DEEPSEEK LICENSE AGREEMENT, Version 1.0, 23 October 2023** (OpenRAIL-style). The README says: "DeepSeek-V2 series (including Base and Chat) supports commercial use." |
| **DeepSeek-V3 (original, Dec 2024)** | **no `license:` tag** | README: "This code repository is licensed under the MIT License. The use of DeepSeek-V3 Base/Chat models is subject to the Model License." This is the same DeepSeek License v1.0. **V3 weights are not MIT**, contrary to a common assumption. |
| DeepSeek-V3-0324, DeepSeek-V3.1 | `mit` | MIT |
| DeepSeek-R1 | `mit` | README: "This code repository and the model weights are licensed under the MIT License." |
| DeepSeek-R1-Distill-Qwen-* / -Llama-* | `mit` (tag) | README: Distill-Qwen models "are derived from Qwen-2.5 series, which are originally licensed under Apache 2.0." Distill-Llama-8B is "originally licensed under llama3.1 license." Distill-Llama-70B is "originally licensed under llama3.3 license." **The tag understates the obligations**: Llama terms still apply to the Llama-based distills, including the naming and "Built with Llama" requirements. |
| DeepSeek-V4-Flash/-Pro and V4.1-Flash instruct models (2026) | `mit` | MIT (tag verified; text not separately reviewed) |
| DeepSeek-V4-Flash-Base, DeepSeek-V4-Pro-Base | **no `license:` tag** | **unverified**. Treat as `unknown`. |

The DeepSeek License v1.0 includes Attachment A use restrictions (for example,
"For military use in any way"). Its §7 states "DeepSeek reserves the right to
restrict (remotely or otherwise) usage of the Model in violation of this
License." The governing law is PRC law. Class: `restricted-use`.

### 4.5 Base-model inheritance (applies everywhere)
The fine-tune's tag does **not** reliably reflect upstream terms. Examples:
the DeepSeek R1-Distill-Llama models above, and OLMo 2. The OLMo 2 card says
"OLMo 2 is licensed under the Apache 2.0 license" but adds: "This model has
been fine-tuned using a dataset mix with outputs generated from third party
models and are subject to additional terms: Gemma Terms of Use." The HF
`base_model:` tags (for example `base_model:finetune:google/gemma-4-31B`)
should be walked recursively. Take the **most restrictive** class in the
chain (§7).

### 4.6 Mistral AI: Apache-2.0, MRL, MNPL and the 2025–2026 licenses

| License | HF `license_name` | Verified models | Effect |
|---|---|---|---|
| Apache-2.0 | `apache-2.0` | See §3.1 (7B, Mixtral, Nemo, Small 3/3.1/4, Magistral Small, Devstral Small 1/2, Ministral-3, **Mistral-Large-3**, Voxtral Mini/Small) | Permissive |
| **Mistral AI Research License (MRL-0.1)** | `mrl` (link `mistral.ai/licenses/MRL-0.1.md`) | Mistral-Large-Instruct-2407, Mistral-Large-Instruct-2411, Pixtral-Large-Instruct-2411, **Ministral-8B-Instruct-2410** | "You shall only use the Mistral Models, Derivatives … and Outputs for Research Purposes". Research Purposes means "solely for (a) personal, scientific or academic research, and (b) for non-profit and non-commercial purposes", and explicitly excludes use by company staff in daily tasks or any proof of concept intended to generate revenue. Class: `research-only`. |
| **Mistral AI Non-Production License (MNPL-0.1)** | `mnpl` (link `mistral.ai/licences/MNPL-0.1.md`) | Codestral-22B-v0.1 | "only use … for testing, research, Personal, or evaluation purposes in Non-Production Environments"; no supply "in the course of a commercial activity". Class: `non-commercial`. |
| **"Modified MIT License" (Mistral)** | `other`, no `license_name` | Devstral-2-123B-Instruct-2512, Mistral-Medium-3.5-128B | "You are not authorized to exercise any rights under this license if the global consolidated monthly revenue of your company (or that of your employer) exceeds $20 million … for the preceding month." This is a **revenue cap on all rights**, not only commercial use. Class: `restricted-commercial-threshold`. |
| **Mistral Ecosystem Open-Weight License** | `other`, no `license_name` | Mistral-Large-4-1T-A52B (2026-09) | MIT-style grant, but "If the Licensee or any of its affiliates operates a Model as a Service business, the Licensee must enter into a separate commercial license with Mistral". Internal use is exempt. Class: `restricted-commercial-threshold` + `maas_restriction`. |
| CC-BY-NC-4.0 | `cc-by-nc-4.0` | Voxtral-4B-TTS-2603 | `non-commercial` |

Note: the MNPL link uses the British spelling `licences`, and the MRL link uses
`licenses` (both verified). For the two new Mistral licenses, the
`license_name` is **absent**, so the catalog must fall back to `needs-review`
or to a repo allow-list. Confidence: high for the texts. The Mistral-Large-3
(Apache) versus Large-4 (MaaS-restricted) split is verified.

### 4.7 NVIDIA

| License | HF form | Verified examples |
|---|---|---|
| NVIDIA Open Model License (OML) | `other` / `nvidia-open-model-license` | Nemotron-4-340B-Instruct (links the June 2024 PDF), Llama-3.1-Nemotron-Nano-8B-v1, NVIDIA-Nemotron-Nano-9B-v2, Nemotron-Cascade-2-30B-A3B, parakeet-unified-en-0.6b |
| OpenMDW-1.1 | `openmdw-1.1`, or `other` / `openmdw-1.1` | Nemotron-3 Ultra, Nemotron-3.5 (Lightning, Super-VL, Bolt, Parse), Nemotron-3-Diarization, Alpamayo2-Edge* |
| CC-BY-4.0 | `cc-by-4.0` | Parakeet TDT/RNNT/CTC 0.6b/1.1b, parakeet-tdt-0.6b-v2/v3, canary-1b-flash |

Verified points of the **NVIDIA Open Model License** (current page "Last
Modified: October 24, 2025"):
- "Models are commercially usable."
- The grant is "perpetual, worldwide, non-exclusive, no-charge, royalty-free, **revocable**". The word "revocable" is unusual.
- Guardrail clause: bypassing or circumventing a safety guardrail without a substantially similar substitute means "your rights under this Agreement will automatically terminate."
- Required notice: "Licensed by NVIDIA Corporation under the NVIDIA Open Model License."
- "NVIDIA claims no ownership rights in outputs."

NVIDIA models fine-tuned from Llama (for example Llama-3.1-Nemotron-*) also
inherit Llama terms (§4.5). Class: OML maps to `restricted-use` +
`attribution_notice` + `guardrail_termination`.

### 4.8 OpenRAIL family (RAIL = Responsible AI License)

| HF id | Name | Verified example |
|---|---|---|
| `creativeml-openrail-m` | CreativeML Open RAIL-M (2022) | CompVis/stable-diffusion-v1-4 |
| `openrail++` | CreativeML Open RAIL++-M ("dated July 26, 2023") | stabilityai/stable-diffusion-xl-base-1.0, SDXL refiner, x4-upscaler |
| `bigcode-openrail-m` | BigCode OpenRAIL-M v1 | bigcode/starcoder, starcoder2-15b |
| `bigscience-bloom-rail-1.0` | BigScience BLOOM RAIL 1.0 | bigscience/bloom |
| `openrail`, `bigscience-openrail-m` | family / variant | n/a |

These licenses allow commercial use but carry **use-based restrictions**
(Attachment A) that propagate downstream. Verified CreativeML text: "Use-based
restrictions as referenced in paragraph 5 MUST be included as an enforceable
provision by You in any type of legal agreement … governing the use and/or
distribution of the Model or Derivatives of the Model". The preamble adds that
derivatives "will always have to include - at minimum - the same use-based
restrictions." Not OSD-compliant, because they discriminate against fields of
endeavor. Class: `restricted-use` + `aup_propagates`. The BigCode text was not
re-read in this pass; its structure is assumed to be the same as CreativeML's
(medium confidence).

### 4.9 Image models: FLUX (Black Forest Labs) and Stability AI

- **FLUX.1 [dev]**: "FLUX.1 [dev] Non-Commercial License v1.1.1" (verified on
  GitHub; no date shown). The HF tag is `other` /
  `flux-1-dev-non-commercial-license`. FLUX.1-Kontext-dev uses the same tag.
  "Non-Commercial Purpose" excludes "(a) revenue-generating activity, (b) …
  direct interactions with or that has impact on end users … (c) to train,
  fine tune or distill other models for commercial use". Outputs: "You may use
  Output for any purpose (including for commercial purposes), except as
  expressly prohibited herein". The same section adds: "You may not use the
  Output to train, fine-tune or distill a model that is competitive with the
  FLUX.1 [dev] Model".
  Class: `non-commercial` (with the note that outputs are commercially usable).
- **FLUX.1 [schnell]**: `apache-2.0` (verified). The HF repo is nonetheless
  `gated: auto`, which shows that **gating is not a license signal**.
- **FLUX.2 (2025–2026)**:
  - FLUX.2-dev and FLUX.2-klein-9B (+ base, fp8, nvfp4, kv): `other` / `flux-non-commercial-license`. The text was not reviewed (gated). Class `non-commercial`, medium confidence.
  - FLUX.2-klein-4B (+ base, fp8, nvfp4) and FLUX.2-small-decoder: `apache-2.0`.
- **Stability AI Community License** (`other` / `stabilityai-ai-community`;
  SD3-medium, SD3.5-medium/large/large-turbo): "Last Updated: July 5, 2024"
  (verified). Free for research, non-commercial use, and commercial use by
  entities with **≤ USD 1,000,000 annual revenue**. Above that threshold an
  enterprise license is needed. Commercial use requires registration.
  Distribution requires "Powered by Stability AI". Class:
  `restricted-commercial-threshold`.
- SDXL is `openrail++` and SD 1.x is `creativeml-openrail-m` (§4.8). Stable
  Video Diffusion and SDXL 0.9 are `other` and were not reviewed (classify as
  `needs-review`).

### 4.10 "Modified MIT" and MIT-derived custom licenses (Moonshot Kimi, MiniMax, Z.ai GLM)

These licenses look like MIT and are **not** MIT. Each must be read on its own text.

- **Kimi K2** (`other` / `modified-mit`; K2-Base, K2-Instruct, K2-Instruct-0905,
  K2-Thinking). Verified text: "if the Software (or any derivative works
  thereof) is used for any of your commercial products or services that have
  more than 100 million monthly active users, or more than 20 million US
  dollars … in monthly revenue, you shall prominently display "Kimi K2" on the
  user interface of such product or service." Class:
  `permissive-attribution` (display above a threshold).
  - Kimi-K2.5 and K2.6 are also tagged `modified-mit`; their text was not
    separately reviewed (**unverified** whether it is identical).
- **Kimi K3 / K3.1-Pro** (`other` / `kimi-k3`, `kimi-k3.1-pro`; 2026). The two
  texts are identical apart from the model name (verified by diff). They have:
  - The MAU/revenue display clause.
  - A MaaS clause: "If the Licensee or any of its affiliates operates a Model as a Service business, and the aggregate revenue … exceeds 20 million US dollars … over any consecutive 12 months, the Licensee must enter into a separate agreement with Moonshot AI".
  - An exemption for internal use.

  Class: `restricted-commercial-threshold` + `maas_restriction`. Other Kimi
  models (Kimi-VL, Kimi-Audio, Kimi-Dev-72B, Kimi-Linear) are plain `mit`.
- **MiniMax**:
  - MiniMax-Text-01 and MiniMax-VL-01 have no tag; the README badges link a "Model Agreement" (LICENSE-MODEL), with code under MIT. Text not reviewed; `needs-review`.
  - MiniMax-M1: `apache-2.0`.
  - MiniMax-M2 (`other` / `modified-mit`): MIT plus display of "MiniMax M2" above 100M MAU or US$30M annual recurring revenue (verified). Class `permissive-attribution`. M2.5 and M2.7 are tagged `modified-mit`; their text is unverified.
  - **MiniMax-M3 / M3.1-Flash** (`other` / `minimax-community`, 2026): "MINIMAX COMMUNITY LICENSE". The base grant is "for non-commercial purposes". Commercial Use requires displaying "Built with MiniMax M3", plus a one-time notice email, or **prior written authorization above US$20M yearly revenue**. An appendix lists prohibited uses, including "any military purpose". Class: `restricted-commercial-threshold` + `aup` + `registration`.
- **Z.ai GLM**:
  - glm-4-9b-chat: `other` / `glm-4` (custom; not reviewed).
  - GLM-4.5, GLM-5, 5.1, 5.2 and 5.3-Flash: `mit` (GLM-4.5 card: "released under the MIT open-source license and can be used commercially").
  - **GLM-5.3** (`other` / `glm-5.3`): MIT-style, but a MaaS operator with aggregate revenue above **US$10 billion** over 12 months "must pass Z.AI's security review before using the Software … for any commercial purpose." Class: `restricted-commercial-threshold` (the threshold is high and irrelevant for nearly all users).

### 4.11 TII Falcon

| Model | HF tag (verified) | Terms |
|---|---|---|
| falcon-7b, falcon-40b | `apache-2.0` | Apache-2.0 |
| falcon-180B | **`unknown`** | "Falcon 180B TII License Version 1.0" (September 2023), §9.3: "you are not licensed to use the Work or Derivative Work under this license for Hosting Use" |
| falcon-11B (Falcon 2) | **`unknown`** | The README says "TII Falcon License 2.0"; the TII terms page titles it "Falcon 2 11B TII License Version 1.0" (May 2024). The naming is inconsistent. |
| Falcon3-*, Falcon-H1-* | `other` / `falcon-llm-license`, link `falconllm.tii.ae/falcon-terms-and-conditions.html` | "TII Falcon License" (December 2024; the page shows no version number). Falcon3's README calls it "TII Falcon-LLM License 2.0". |

Verified common traits: "This license is, in part, based on the Apache
License Version 2.0." AUP compliance is mandatory, and "The Acceptable Use
Policy may be updated from time to time." That makes this a moving target.
Derivative works require an attribution statement. Class: `restricted-use`
(the AUP can change unilaterally); `restricted-commercial-threshold` with a
`no_hosting` flag for Falcon 180B. Confidence: medium (version naming is
inconsistent across TII sources).

### 4.12 OpenAI gpt-oss
- `apache-2.0` (verified for 20b, 120b and the safeguard variants).
- The repos also ship a `USAGE_POLICY` file whose full verified content is: "We
  aim for our tools to be used safely, responsibly, and democratically, while
  maximizing your control over how you use them. By using OpenAI gpt-oss-20b,
  you agree to comply with all applicable law."
- The launch blog (2025-08-05) says: "Available under the flexible Apache 2.0
  license".
- The usage policy adds no field-of-use restrictions beyond applicable law.
  Class: `permissive`. Show the usage policy as informational.

### 4.13 Others (verified tags)
- **Microsoft Phi** (Phi-3-mini, Phi-4, Phi-4-mini): `mit`.
- **IBM Granite** (3.3, 4.0, 4.2, speech 4.1, vision 5.0): `apache-2.0`. Exception: `granite-speech-5.0-470m-turboctc-nc` is `cc-by-nc-sa-4.0`.
- **AllenAI OLMo 2 / Olmo 3**: `apache-2.0`, but see the Gemma-output caveat in §4.5. `OlmoEarth-v1_3-Base` is `other`.
- **Google MedGemma**: `other` / `health-ai-developer-foundations`.
- **Grok 2**: HF defines the `grok2-community` identifier. Not reviewed.
- **HF research-only identifiers** (all map to `research-only`): `fair-noncommercial-research-license`, `apple-amlr`, `h-research`, `intel-research` and `deepfloyd-if-license`.

---

## 5. HF license identifiers: facts the catalog must handle

Source: https://huggingface.co/docs/hub/repositories-licenses (accessed 2026-12-15, high).

- The list contains standard SPDX-like ids, plus model-specific ids:
  - RAIL family: `openrail`, `bigscience-openrail-m`, `creativeml-openrail-m`, `bigscience-bloom-rail-1.0`, `bigcode-openrail-m` and `openrail++`
  - Meta: `llama2`, `llama3`, `llama3.1`, `llama3.2`, `llama3.3` and `llama4`
  - `gemma` and `grok2-community`
  - OpenMDW: `openmdw-1.0` and `openmdw-1.1`
  - Research-only: `deepfloyd-if-license`, `fair-noncommercial-research-license`, `apple-amlr`, `h-research` and `intel-research`
  - `unknown` and `other`
- For `other`, the docs say: "please add the license's text to a `LICENSE` file
  inside your repo … and set a name for it in `license_name`." The
  `license_name` is **free text chosen by the uploader**. It is not
  validated or namespaced.
- Observed metadata anomalies, all verified 2026-12-15:
  1. Meta uses `other` + `license_name: llama4` instead of the defined `llama4` id.
  2. NVIDIA uses both `openmdw-1.1` and `other` + `license_name: openmdw-1.1`.
  3. Some repos have **no license tag at all**: DeepSeek-V3, DeepSeek-V4-*-Base, MiniMax-Text-01 and Qwen2.5-VL-3B-Instruct. The last has `license_name` without `license`.
  4. `unknown` is used even where a license exists (falcon-11B, falcon-180B).
  5. New Mistral licenses use `other` with **no** `license_name`.
  6. `license_link` can be relative (`LICENSE`, `LICENSE.md`), an HF blob URL, or an external URL.
- `gated` is independent of the license. `manual` (Meta, Gemma ≤3) needs a
  per-user approval. `auto` (FLUX incl. Apache schnell, Stability, Cohere,
  MedGemma) accepts on click. Both need an HF token with access. Gemma 4 is
  `false`.

---

## 6. Policy classes for the catalog

### 6.1 Class definitions

| Class | Meaning | Commercial use | Default UI behavior |
|---|---|---|---|
| `permissive` | OSI-approved permissive license or equivalent (Apache-2.0, MIT, BSD, ISC, Zlib, CC0, Unlicense, OpenMDW). No AUP, thresholds or field-of-use limits. | Yes | Show the license badge. No prompt. |
| `permissive-attribution` | Permissive, plus an attribution or display duty beyond keeping notices (CC-BY-4.0, Kimi K2 / MiniMax M2 modified-mit display clauses). | Yes | Badge plus an attribution note. No prompt. |
| `copyleft` | GPL-2.0/3.0, LGPL, AGPL-3.0, MPL-2.0, EPL, CC-BY-SA. Flag `network_copyleft` for AGPL. | Yes, with reciprocity obligations | Warning. Prompt if the server is network-exposed and the license is AGPL. |
| `restricted-use` | Commercial use allowed, but subject to an AUP, use-based restrictions (RAIL), guardrail or remote-restriction clauses, or unilaterally updatable policies (Gemma ToU, DeepSeek License v1.0, OpenRAIL-M family, NVIDIA OML, TII Falcon). | Yes, with conditions | Require explicit acceptance once per license version. |
| `restricted-commercial-threshold` | Commercial use limited by MAU, revenue, MaaS, hosting, or geography (Llama, Qwen License, Qwen Community, Qwen3.8-Max, Kimi K3, Mistral Modified-MIT and Ecosystem, Stability Community, MiniMax Community, GLM-5.3, Falcon-180B). | Conditional | Require explicit acceptance. Show the thresholds and flags. |
| `non-commercial` | No commercial use (CC-BY-NC-*, MNPL, FLUX dev / FLUX non-commercial). | No | Require explicit acceptance. Show a "non-commercial" badge. Hide by default under a `--commercial` profile. |
| `research-only` | Research/evaluation only (MRL, Qwen Research, FAIR NC Research, Apple AMLR, DeepFloyd IF, H Research, Intel Research). | No | Same as `non-commercial`, with a stronger wording. |
| `needs-review` | `other` with an unknown or empty `license_name`, `unknown`, or a missing tag. | Unknown | Do not auto-install in unattended mode. Show "license not recognized; read LICENSE". |

Orthogonal **flags**, which can be combined with any class:
- Terms and use: `aup`, `aup_propagates`, `guardrail_termination`, `remote_restriction`
- Attribution and naming: `attribution_display`, `attribution_notice`, `naming_prefix` (Llama)
- Commercial limits: `maas_restriction`, `no_hosting`, `registration`
- `geo_exclusion_eu_multimodal`
- `network_copyleft`
- `inherits_base_model` (when a `base_model` chain is present)
- `gated`

### 6.2 Mapping table (license tag / `license_name` to class)

Match on `cardData.license` / the `license:` tag first. When the value is
`other` (or missing), match on a normalized `cardData.license_name`
(lowercased and trimmed).

| HF `license` | `license_name` (if `other`) | Class | Flags | Confidence |
|---|---|---|---|---|
| `apache-2.0`, `mit`, `bsd`, `bsd-2-clause`, `bsd-3-clause`, `bsd-3-clause-clear`, `isc`, `zlib`, `unlicense`, `cc0-1.0`, `bsl-1.0`, `postgresql`, `ncsa`, `afl-3.0`, `ecl-2.0`, `pddl` | n/a | `permissive` | n/a | high |
| `openmdw-1.0`, `openmdw-1.1` | `openmdw-1.0`, `openmdw-1.1` | `permissive` | `attribution_notice` | medium |
| `cc-by-4.0`, `cc-by-3.0`, `cc-by-2.0`, `cc-by-2.5`, `odc-by` | n/a | `permissive-attribution` | `attribution_notice` | high |
| `other` | `modified-mit` | `permissive-attribution` (**verify the text**: the same name covers Kimi K2 and MiniMax M2/M2.5 variants) | `attribution_display` | medium |
| `gpl`, `gpl-2.0`, `gpl-3.0`, `lgpl`, `lgpl-2.1`, `lgpl-3.0`, `mpl-2.0`, `epl-1.0`, `epl-2.0`, `cc-by-sa-3.0`, `cc-by-sa-4.0`, `osl-3.0`, `eupl-1.1`, `eupl-1.2` | n/a | `copyleft` | n/a | high |
| `agpl-3.0` | n/a | `copyleft` | `network_copyleft` | high |
| `gemma` | `gemma` | `restricted-use` | `aup`, `remote_restriction`, `gated` | high |
| `openrail`, `creativeml-openrail-m`, `openrail++`, `bigscience-openrail-m`, `bigcode-openrail-m`, `bigscience-bloom-rail-1.0` | n/a | `restricted-use` | `aup`, `aup_propagates` | high |
| `other` | `deepseek`, `deepseek-license` | `restricted-use` | `aup`, `aup_propagates`, `remote_restriction` | high |
| `other` | `nvidia-open-model-license` | `restricted-use` | `guardrail_termination`, `attribution_notice` | high |
| `other` | `falcon-llm-license` | `restricted-use` | `aup`, `attribution_display` | medium |
| `other` | `health-ai-developer-foundations` | `restricted-use` | `aup` (text not reviewed) | low |
| `llama2`, `llama3`, `llama3.1` | n/a | `restricted-commercial-threshold` | `aup`, `attribution_display`, `naming_prefix`, `gated` | high (3.1); medium (2, 3: texts not re-read) |
| `llama3.2`, `llama3.3` | n/a | `restricted-commercial-threshold` | same as above + `geo_exclusion_eu_multimodal` | high |
| `llama4`, or `other` | `llama4` | `restricted-commercial-threshold` | same as above + `geo_exclusion_eu_multimodal` | high |
| `other` | `qwen` | `restricted-commercial-threshold` | `attribution_display` | high |
| `other` | `qwen-community-1.0`, `qwen3.8-max` | `restricted-commercial-threshold` | `maas_restriction`, `attribution_display` | high |
| `other` | `kimi-k3`, `kimi-k3.1-pro` | `restricted-commercial-threshold` | `maas_restriction`, `attribution_display` | high |
| `other` | `minimax-community` | `restricted-commercial-threshold` | `aup`, `registration`, `attribution_display` | high |
| `other` | `glm-5.3` | `restricted-commercial-threshold` | `maas_restriction` | high |
| `other` | `stabilityai-ai-community` | `restricted-commercial-threshold` | `registration`, `attribution_display` | high |
| `cc-by-nc-*`, `cc-by-nc-sa-*`, `cc-by-nc-nd-*`, `cc-by-nd-4.0` (non-NC ND: `permissive-attribution` with a no-derivatives note) | n/a | `non-commercial` | n/a | high |
| `other` | `mnpl` | `non-commercial` | n/a | high |
| `other` | `flux-1-dev-non-commercial-license`, `flux-non-commercial-license` | `non-commercial` | `gated` | high / medium |
| `other` | `mrl` | `research-only` | n/a | high |
| `other` | `qwen-research` | `research-only` | `attribution_display` | high |
| `fair-noncommercial-research-license`, `apple-amlr`, `deepfloyd-if-license`, `h-research`, `intel-research` | n/a | `research-only` | n/a | medium (texts not reviewed) |
| `grok2-community` | n/a | `needs-review` | n/a | low (not reviewed) |
| `other` | `glm-4` and any other unrecognized name | `needs-review` | n/a | n/a |
| `other` | *(empty)* | `needs-review` (Mistral-Large-4, Mistral-Medium-3.5 and Devstral-2-123B land here; add them to the repo override list in §6.3) | n/a | n/a |
| `unknown`, missing, or unparseable | n/a | `needs-review` | n/a | n/a |

### 6.3 Repo-level overrides (metadata known to be wrong or incomplete)

Keep a small, versioned override file. These entries come from verified repo contents:

| Repo | HF metadata | Override class | Reason |
|---|---|---|---|
| `deepseek-ai/DeepSeek-V3` | no tag | `restricted-use` | README: model under the DeepSeek Model License |
| `mistralai/Mistral-Large-4-1T-A52B*` | `other`, no name | `restricted-commercial-threshold` + `maas_restriction` | Mistral Ecosystem Open-Weight License |
| `mistralai/Mistral-Medium-3.5-128B*`, `mistralai/Devstral-2-123B-Instruct-2512` | `other`, no name | `restricted-commercial-threshold` | Modified MIT, US$20M monthly-revenue cap |
| `tiiuae/falcon-180B` | `unknown` | `restricted-commercial-threshold` + `no_hosting` | Falcon 180B TII License §9.3 |
| `tiiuae/falcon-11B` | `unknown` | `restricted-use` | README: TII Falcon License 2.0 |
| `Qwen/Qwen2.5-VL-3B-Instruct` | `license_name: qwen-research` only | `research-only` | Qwen Research License |
| `deepseek-ai/DeepSeek-R1-Distill-Llama-*` | `mit` | `restricted-commercial-threshold` | README: derived from Llama 3.1 / 3.3 |
| `allenai/OLMo-2-*` | `apache-2.0` | `permissive` + note | README: data subject to Gemma ToU |

---

## 7. Recommended catalog behavior

1. **Always display the license**: the raw tag, the `license_name`, a resolved
   `license_link` (absolute URL; resolve relative links against
   `https://huggingface.co/<repo>/blob/main/`), and the computed class with its
   flags. Never display "open source" based on the tag. Use "permissive
   license" instead.
2. **Classification algorithm**:
   1. Read `cardData.license`, falling back to the `license:` tag.
   2. If the value is `other`, missing or `unknown`, use the normalized `license_name`.
   3. Apply the §6.3 repo overrides.
   4. Walk `base_model` (from `cardData.base_model` or the `base_model:*` tags) recursively, with a cycle guard and a depth limit of about 5. Take the **most restrictive** class and the union of flags. The order is `needs-review` > `research-only` > `non-commercial` > `restricted-commercial-threshold` > `restricted-use` > `copyleft` > `permissive-attribution` > `permissive`. Treat `needs-review` as its own blocking state rather than as "most restrictive".
3. **Explicit acceptance** is required for `restricted-use`,
   `restricted-commercial-threshold`, `non-commercial`, `research-only` and
   AGPL-over-network:
   - Show the license text, or at least its link plus a summary of the flags.
   - Store an acceptance record: `{repo, revision sha, license id/name, sha256 of LICENSE file, timestamp, user}`.
   - Re-prompt if the LICENSE file hash changes. Licenses do change in place: Gemma ToU was revised 2026-04-01, and the TII AUP "may be updated from time to time".
4. **`needs-review`**: never auto-pull in unattended or CI mode. Interactive mode
   requires the user to confirm that they have read the LICENSE.
5. **Gated models** (`gated: auto|manual`): require `HF_TOKEN`. Detect the 401/403
   response and explain that the user must accept the terms on the HF website.
   The catalog cannot accept on the user's behalf. Do not treat `gated: false`
   as permissive (Mistral MRL models are not gated), and do not treat gated as
   restrictive (FLUX.1-schnell is gated and Apache-2.0).
6. **Geography flag** (`geo_exclusion_eu_multimodal`): show a specific notice for
   Llama 3.2 Vision and Llama 4. Do not geo-detect. Let the operator declare
   their jurisdiction in config, and warn when it is EU.
7. **Commercial profile**: a config switch (`catalog.profile: commercial`) that
   hides `non-commercial`, `research-only` and `needs-review` models by
   default, and shows threshold flags prominently.
8. **Attribution helper**: for `attribution_display` / `naming_prefix`, show
   the required string ("Built with Llama", "Built with Qwen", "Powered by
   Stability AI", "Kimi K2", "Built with MiniMax M3", and so on). Warn if a
   user-published fine-tune of a Llama model is not named starting with
   "Llama".
9. **Refresh**: re-fetch metadata on each catalog sync and diff the license
   fields. Log reclassifications, for example a model moving from Apache to a
   custom license or the reverse, as with the Gemma 3 to Gemma 4 and Cohere
   Command A to Command A Plus changes.
10. **Never download weights to classify.** Only fetch the API JSON, `README.md`
    and `LICENSE*` files.

---

## 8. Evolving facts: summary with confidence

| Fact | Source | Accessed | Confidence |
|---|---|---|---|
| OSAID v1.0 approved 2024-10-27, announced 2024-10-28 | opensource.org (press release, OSAID page) | 2026-12-15 | high |
| Llama 3.1/3.2/3.3/4: 700M MAU, "Built with Llama", "Llama" name prefix | github.com/meta-llama/llama-models | 2026-12-15 | high |
| EU multimodal exclusion in the 3.2, 3.3 and 4 AUPs; absent from 3.1 | same | 2026-12-15 | high |
| Llama 4 on HF tagged `other`/`llama4` | HF API | 2026-12-15 | high |
| Gemma ToU last modified 2026-04-01; PUP 2024-02-21 | gemma.ai/resources/terms, /prohibited-use | 2026-12-15 | high |
| Gemma 4 under Apache-2.0, not gated | HF API, gemma.ai/resources/apache-2 | 2026-12-15 | high |
| Qwen2.5 3B = Qwen Research, 72B = Qwen License, others Apache | HF API + LICENSE files | 2026-12-15 | high |
| Qwen Community 1.0 / Qwen3.8-Max MaaS clauses | HF LICENSE files | 2026-12-15 | high |
| DeepSeek-V3 (original) model under DeepSeek License, not MIT; 0324+ MIT | HF README / LICENSE-MODEL | 2026-12-15 | high |
| Mistral MRL / MNPL / Modified-MIT / Ecosystem license assignments | HF API + LICENSE files + mistral.ai | 2026-12-15 | high |
| NVIDIA OML version 2025-10-24, "revocable", guardrail clause | nvidia.com | 2026-12-15 | high |
| NVIDIA Nemotron 3 / 3.5 on OpenMDW-1.1 | HF API + LICENSE | 2026-12-15 | high |
| OpenMDW stewardship (LF + PyTorch Foundation, 2025) | openmdw.ai | 2026-12-15 | medium |
| Parakeet v2/v3 CC-BY-4.0; parakeet-unified on OML | HF API | 2026-12-15 | high |
| Cohere Command R/A CC-BY-NC-4.0; Command A Plus 05-2026 Apache-2.0 | HF API | 2026-12-15 | high |
| Falcon license naming ("TII Falcon License 2.0" vs "Falcon 2 11B TII License Version 1.0") | HF README vs falconllm.tii.ae | 2026-12-15 | medium |
| FLUX.1 [dev] NC License v1.1.1; schnell Apache | GitHub BFL, HF API | 2026-12-15 | high |
| FLUX.2-dev / klein-9B non-commercial terms | HF API (text gated, not read) | 2026-12-15 | medium |
| Stability Community License: US$1M threshold, last updated 2024-07-05 | stability.ai | 2026-12-15 | high |
| gpt-oss Apache-2.0 + one-sentence usage policy | HF repo, openai.com | 2026-12-15 | high |
| Kimi K2 modified MIT display clause; K3 MaaS clause | HF LICENSE files | 2026-12-15 | high |
| MiniMax M2 modified MIT; M3 Community License | HF / GitHub LICENSE | 2026-12-15 | high |
| GLM-5.3 security-review clause (> US$10B MaaS revenue) | HF LICENSE | 2026-12-15 | high |
| Grok 2 community license, DeepFloyd, Apple AMLR texts | not reviewed | n/a | unverified |
| Gemma 4 subject to any additional Google policy beyond Apache | n/a | n/a | unverified |

---

## Sources

All accessed 2026-12-15.

| Org | Title | URL | Type | Date (if known) |
|---|---|---|---|---|
| Hugging Face | Licenses (Hub docs) | https://huggingface.co/docs/hub/repositories-licenses | docs | n/a |
| Hugging Face | Hub model API (per-repo metadata) | https://huggingface.co/api/models/<org>/<repo> | docs/API | n/a |
| OSI | The Open Source AI Definition 1.0 | https://opensource.org/ai/open-source-ai-definition | docs | v1.0 |
| OSI | OSI announces the release of the industry's first Open Source AI Definition | https://opensource.org/blog/the-open-source-initiative-announces-the-release-of-the-industrys-first-open-source-ai-definition | blog | 2024-10-28 |
| Meta | Llama 3.1 Community License | https://github.com/meta-llama/llama-models/blob/main/models/llama3_1/LICENSE | license text | 2024-07-23 |
| Meta | Llama 3.1 Acceptable Use Policy | https://github.com/meta-llama/llama-models/blob/main/models/llama3_1/USE_POLICY.md | license text | n/a |
| Meta | Llama 3.2 Community License | https://github.com/meta-llama/llama-models/blob/main/models/llama3_2/LICENSE | license text | 2024-09-25 |
| Meta | Llama 3.2 Acceptable Use Policy | https://github.com/meta-llama/llama-models/blob/main/models/llama3_2/USE_POLICY.md | license text | n/a |
| Meta | Llama 3.3 Community License | https://github.com/meta-llama/llama-models/blob/main/models/llama3_3/LICENSE | license text | 2024-12-06 |
| Meta | Llama 3.3 Acceptable Use Policy | https://github.com/meta-llama/llama-models/blob/main/models/llama3_3/USE_POLICY.md | license text | n/a |
| Meta | Llama 4 Community License | https://github.com/meta-llama/llama-models/blob/main/models/llama4/LICENSE | license text | 2025-04-05 |
| Meta | Llama 4 Acceptable Use Policy | https://github.com/meta-llama/llama-models/blob/main/models/llama4/USE_POLICY.md | license text | n/a |
| Google | Gemma Terms of Use | https://gemma.ai/resources/terms/ (from https://ai.google.dev/gemma/terms) | license text | 2026-04-01 |
| Google | Gemma Prohibited Use Policy | https://gemma.ai/resources/prohibited-use/ (from https://ai.google.dev/gemma/prohibited_use_policy) | license text | 2024-02-21 |
| Google | Gemma 4 license (Apache 2.0) | https://gemma.ai/resources/apache-2/ (from https://ai.google.dev/gemma/docs/gemma_4_license) | license text | n/a |
| Google | gemma-4-31B-it model card | https://huggingface.co/google/gemma-4-31B-it | docs | 2026-03-11 (repo created) |
| Alibaba Qwen | Qwen LICENSE AGREEMENT (Qwen2.5-72B-Instruct) | https://huggingface.co/Qwen/Qwen2.5-72B-Instruct/blob/main/LICENSE | license text | 2024-09-19 |
| Alibaba Qwen | Qwen RESEARCH LICENSE (Qwen2.5-3B-Instruct) | https://huggingface.co/Qwen/Qwen2.5-3B-Instruct/blob/main/LICENSE | license text | 2024-09-19 |
| Alibaba Qwen | Qwen RESEARCH LICENSE (Qwen-Image-2.1) | https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE | license text | 2026-09-20 |
| Alibaba Qwen | Qwen Community License 1.0 | https://huggingface.co/Qwen/Qwen3.8-Flash-Next/blob/main/LICENSE | license text | 2026 |
| Alibaba Qwen | Qwen3.8-Max License | https://huggingface.co/Qwen/Qwen3.8-2.4T-A95B/blob/main/LICENSE | license text | 2026 |
| DeepSeek | DeepSeek-V3 README (license section) | https://huggingface.co/deepseek-ai/DeepSeek-V3 | docs | n/a |
| DeepSeek | DEEPSEEK LICENSE AGREEMENT v1.0 | https://huggingface.co/deepseek-ai/DeepSeek-V3/blob/main/LICENSE-MODEL | license text | 2023-10-23 |
| DeepSeek | DeepSeek-V2 model license | https://github.com/deepseek-ai/DeepSeek-V2/blob/main/LICENSE-MODEL | license text | 2023-10-23 |
| DeepSeek | DeepSeek-R1 README (license section) | https://huggingface.co/deepseek-ai/DeepSeek-R1 | docs | n/a |
| DeepSeek | DeepSeek-V3-0324 README | https://huggingface.co/deepseek-ai/DeepSeek-V3-0324 | docs | n/a |
| Mistral AI | Mistral AI Research License (MRL-0.1) | https://mistral.ai/licenses/MRL-0.1.md | license text | n/a |
| Mistral AI | Mistral AI Non-Production License (MNPL-0.1) | https://mistral.ai/licences/MNPL-0.1.md | license text | n/a |
| Mistral AI | Mistral Ecosystem Open-Weight License (Mistral-Large-4) | https://huggingface.co/mistralai/Mistral-Large-4-1T-A52B/blob/main/LICENSE | license text | 2026 |
| Mistral AI | Modified MIT License (Mistral-Medium-3.5) | https://huggingface.co/mistralai/Mistral-Medium-3.5-128B/blob/main/LICENSE | license text | 2026 |
| Mistral AI | Modified MIT License (Devstral-2-123B) | https://huggingface.co/mistralai/Devstral-2-123B-Instruct-2512/blob/main/LICENSE | license text | 2025 |
| NVIDIA | NVIDIA Open Model License Agreement | https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/ | license text | 2025-10-24 |
| NVIDIA | Nemotron-3.5-Parse LICENSE (OpenMDW-1.1) | https://huggingface.co/nvidia/Nemotron-3.5-Parse/blob/main/LICENSE | license text | 2026 |
| NVIDIA | parakeet-tdt-0.6b-v2 model card | https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2 | docs | n/a |
| Linux Foundation / PyTorch Foundation | OpenMDW | https://openmdw.ai/ | docs | page updated 2026-08-31 |
| CompVis / Stability | CreativeML Open RAIL-M | https://huggingface.co/spaces/CompVis/stable-diffusion-license | license text | 2022 |
| Stability AI | CreativeML Open RAIL++-M (SDXL) | https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/blob/main/LICENSE.md | license text | 2023-07-26 |
| Stability AI | Stability AI Community License | https://stability.ai/community-license-agreement | license text | 2024-07-05 |
| BigCode | starcoder2-15b model card (BigCode OpenRAIL-M v1) | https://huggingface.co/bigcode/starcoder2-15b | docs | n/a |
| Black Forest Labs | FLUX.1 [dev] Non-Commercial License v1.1.1 | https://github.com/black-forest-labs/flux/blob/main/model_licenses/LICENSE-FLUX1-dev | license text | n/a |
| TII | Falcon terms and conditions | https://falconllm.tii.ae/falcon-terms-and-conditions.html | license text | 2023-09 / 2024-05 / 2024-12 |
| TII | falcon-11B model card | https://huggingface.co/tiiuae/falcon-11B | docs | n/a |
| Cohere | command-a-plus-05-2026-bf16 model card | https://huggingface.co/CohereLabs/command-a-plus-05-2026-bf16 | docs | 2026-05-11 (repo created) |
| OpenAI | Introducing gpt-oss | https://openai.com/index/introducing-gpt-oss/ | blog | 2025-08-05 |
| OpenAI | gpt-oss-20b USAGE_POLICY | https://huggingface.co/openai/gpt-oss-20b/blob/main/USAGE_POLICY | license text | n/a |
| Moonshot AI | Kimi K2 Modified MIT License | https://huggingface.co/moonshotai/Kimi-K2-Instruct/blob/main/LICENSE | license text | 2025 |
| Moonshot AI | Kimi K3 License | https://huggingface.co/moonshotai/Kimi-K3/blob/main/LICENSE | license text | 2026 |
| Moonshot AI | Kimi K3.1-Pro License | https://huggingface.co/moonshotai/Kimi-K3.1-Pro/blob/main/LICENSE | license text | 2026 |
| MiniMax | MiniMax-M2 LICENSE | https://github.com/MiniMax-AI/MiniMax-M2/blob/main/LICENSE | license text | 2025 |
| MiniMax | MiniMax Community License (M3) | https://huggingface.co/MiniMaxAI/MiniMax-M3/blob/main/LICENSE | license text | 2026 |
| Z.ai | GLM-4.5 model card | https://huggingface.co/zai-org/GLM-4.5 | docs | n/a |
| Z.ai | GLM-5.3 License | https://huggingface.co/zai-org/GLM-5.3/blob/main/LICENSE | license text | 2026 |
| Microsoft | Phi-4 LICENSE (MIT) | https://huggingface.co/microsoft/phi-4/blob/main/LICENSE | license text | n/a |
| AllenAI | OLMo-2-1124-7B-Instruct model card | https://huggingface.co/allenai/OLMo-2-1124-7B-Instruct | docs | n/a |
| Ultralytics | YOLO11 model card (AGPL-3.0 / Enterprise) | https://huggingface.co/ultralytics/YOLO11 | docs | n/a |
