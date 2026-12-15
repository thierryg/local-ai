# AI Security Research for local-ai-infra

Status: research note, draft for design review
Date: 2026-12-15
Audience: maintainers and senior contributors of local-ai-infra
Scope: security risks specific to a self-hosted inference server on GNU/Linux (llama.cpp, Ollama, vLLM runtimes; Hugging Face-backed dynamic catalog; OpenAI-compatible API; optional web UI; MCP tool integrations).

Conventions:

- Every evolving fact (CVE, version, date, count) carries a source, `accessed 2026-12-15`, and a confidence level: **high** (read directly in a primary source such as NVD, the GitHub advisory API, or the vendor's own page), **medium** (primary source located, but only partly read or read through a summary), **low** (secondary reporting only).
- CVSS scores are quoted with the scoring source (NVD or the CNA/GitHub advisory). The two often disagree; both are given where available.
- Anything we could not verify is marked "unverified" or left out.

---

## 1. Executive summary

1. **Model files are code until proven otherwise.** Pickle-based checkpoints (`.bin`, `.pt`, `.pth`, `.ckpt`, `.pkl`) execute arbitrary code on load. `torch.load(weights_only=True)` was itself bypassable before PyTorch 2.6.0 (CVE-2025-32434, CVSS 9.8 per NVD). Malicious pickles have been found on Hugging Face repeatedly (JFrog, Feb 2024; ReversingLabs "nullifAI", Feb 2025), and the pickle scanners themselves have had bypass CVEs (picklescan CVE-2025-1716, -1889, -1944, -1945).
2. **"Safe" formats only remove the code-execution primitive. Parser bugs remain.** The llama.cpp GGUF parser has had a steady flow of memory-safety CVEs from 2024 through 2026 (Talos and Databricks in 2024; CVE-2025-49847, CVE-2025-53630, CVE-2026-27940, CVE-2026-33298 and others). Ollama's Go GGUF loader had a heap over-read that could leak server memory (CVE-2026-7482). A GGUF file from an untrusted source is untrusted input to C/C++ code.
3. **Runtimes ship without authentication and are often exposed.** Ollama has no built-in API authentication and binds to 127.0.0.1:11434 by default, but Docker deployments commonly publish it. Internet scans found roughly 1,000 to 10,000+ exposed instances depending on method (Wiz 2024, Oligo 2024, Cisco 2025, Censys 2025). vLLM's `--api-key` check was bypassable (CVE-2026-48746, critical, fixed in 0.22.0). Its distributed KV-transfer paths used pickle over ZMQ/NCCL on all interfaces (CVE-2025-29783, CVE-2025-32444, CVE-2025-47277). The llama.cpp `rpc-server` has had two critical unauthenticated memory-corruption bugs (CVE-2024-42479, CVE-2026-34159).
4. **Remote-code flags leak through runtimes.** `trust_remote_code` is an RCE switch by design. vLLM had at least three 2026 advisories where model-supplied code ran even though the operator did not opt in (CVE-2026-27893, CVE-2026-22807, CVE-2026-90553).
5. **The web UI and gateway layers carry the most advisories by volume.** Open WebUI published 167 repository advisories (66 high and 1 critical in 2026 alone). LiteLLM published 31 in 2026, including 5 critical auth-bypass, SQL-injection and privilege-escalation issues. Treat these components as internet-facing web apps.
6. **MCP introduces indirect prompt injection with tool privileges.** Documented attack classes include tool poisoning, rug pulls, cross-server shadowing, token passthrough, confused deputy, SSRF via OAuth discovery, and local-server command injection. Real CVEs exist, for example mcp-remote CVE-2025-6514 (CVSS 9.6, OS command injection) and MCP Inspector CVE-2025-49596 (CVSS v4 9.4, unauthenticated RCE).
7. **Recommended defaults for local-ai-infra:** safetensors/GGUF only; refuse pickle; never `trust_remote_code`; pin the HF commit SHA and verify the per-file sha256 from the HF API; bind to loopback; require a bearer token; run runtimes under systemd sandboxing or rootless containers with no outbound network; set request and resource caps; treat all tool output as untrusted; keep logs minimal by default (Section 7).

---

## 2. Model-file supply chain

### 2.1 Pickle deserialization

- Python `pickle` is a stack-based VM. The `GLOBAL`/`STACK_GLOBAL` opcodes import arbitrary callables and `REDUCE` calls them, so loading a pickle can run any code. PyTorch's legacy and zip checkpoint formats embed pickle (`data.pkl` inside the zip). Hugging Face's own documentation says this plainly and identifies `GLOBAL`, `STACK_GLOBAL` and `REDUCE` as the dangerous opcodes. Source: https://huggingface.co/docs/hub/security-pickle (accessed 2026-12-15, confidence high).
- Formats that implicitly carry pickle include `pytorch_model.bin`, `*.pt`, `*.pth`, `*.ckpt`, `*.pkl`, joblib dumps, NumPy `.npy`/`.npz` with `allow_pickle=True`, and some Keras/TF legacy formats. Treat file extensions as hints only: picklescan CVE-2025-1889 was a bypass using a pickle with a non-standard extension.

### 2.2 `torch.load` and `weights_only`

- **PyTorch 2.6.0 changed the default of `torch.load` to `weights_only=True`.** The release notes say: "We are closing the loop on the deprecation that started in 2.4 and flipped `torch.load` to use `weights_only=True` by default." The release was published Jan 29, 2025. Source: https://github.com/pytorch/pytorch/releases/tag/v2.6.0 (accessed 2026-12-15, confidence high for the wording; the date was read from the GitHub release page, where the year was inferred from the version timeline, confidence medium).
- **CVE-2025-32434:** In PyTorch 2.5.1 and earlier, `torch.load(..., weights_only=True)` could still lead to RCE. Fixed in 2.6.0. NVD published it 2025-04-18. Scores are CVSS 3.1 9.8 CRITICAL (NVD) and CVSS 4.0 9.3 (GitHub CNA). Source: https://nvd.nist.gov/vuln/detail/CVE-2025-32434 (accessed 2026-12-15, confidence high).
- Downstream impact: vLLM's `hf_model_weights_iterator` called `torch.load` with `weights_only=False` (CVE-2025-24357, fixed in vLLM 0.7.0; NVD 8.8, CNA 7.5). vLLM then published a follow-up advisory, GHSA-ggpf-24jw-3fcw, about the fix being bypassable on PyTorch < 2.6.0, and fixed it in vLLM 0.8.0. Sources: https://nvd.nist.gov/vuln/detail/CVE-2025-24357 and https://github.com/vllm-project/vllm/security/advisories/GHSA-ggpf-24jw-3fcw (accessed 2026-12-15, confidence high).
- Takeaway: `weights_only=True` is an allowlist unpickler. It is defense in depth, not a format guarantee. local-ai-infra should not load pickle at all by default (Section 7.1).

### 2.3 safetensors: what it does and does not guarantee

From the format documentation (https://github.com/huggingface/safetensors, accessed 2026-12-15, confidence high):

- The file is an 8-byte header length, a JSON header (dtype, shape, offsets), and a raw byte buffer. There are no code objects and no import mechanism, so loading cannot execute code by construction.
- The header is capped at 100 MB "to prevent parsing extremely large JSON". Duplicate keys are disallowed, though the docs note "Not all parsers may respect this". The header must begin with `{`.
- Tensor byte ranges must not overlap, and the buffer must be fully indexed with no holes, which "prevents the creation of polyglot files".

Limits:

- Tensor values are not validated. NaN and Inf may be present.
- The format guarantees nothing about where a file came from or what the weights do. Poisoned or backdoored weights remain possible (OWASP LLM04).
- A safetensors repository can still ship `*.py` files plus a `config.json` with an `auto_map` field. These are only dangerous if `trust_remote_code` is enabled, or if a runtime has a bug that honors them anyway (Section 2.5).
- Parser bugs in other implementations, such as custom Rust, C++ or Go readers, are outside the reference implementation's guarantees.

### 2.4 GGUF parser vulnerabilities (llama.cpp / ggml / Ollama)

GGUF contains no code, but its parsers are C/C++ (ggml) or Go (Ollama). Integer overflows in KV counts, string lengths, array sizes and tensor dimensions have repeatedly produced heap overflows. Verified identifiers:

| ID | Component | Issue | Fixed in | Source / confidence |
|---|---|---|---|---|
| CVE-2024-21825, CVE-2024-23605, CVE-2024-21802, CVE-2024-21836, CVE-2024-23496 (TALOS-2024-1912..1916) | llama.cpp GGUF (commit 18c2e17) | Heap overflows in `GGUF_TYPE_ARRAY/STRING`, `header.n_kv`, `info->ne` and others, leading to code execution from a crafted `.gguf`. NVD 9.8, Talos 8.8 | llama.cpp builds after 2024-01-09 (per Talos/NVD references) | NVD for CVE-2024-21825/-23605/-21802 (high); the -21836/-23496 mapping comes from Talos report pages seen in search results (medium) |
| Databricks, 2024-03-22: 6 heap overflows in the ggml GGUF parser; the blog lists CVE-2024-25664 through CVE-2024-25668 | ggml `gguf_init_from_file` | Unchecked KV count, string reads, tensor count, array elements | Commit 6b14d73 (merged 2024-01-29) | https://www.databricks.com/blog/ggml-gguf-file-format-vulnerabilities (high for the blog content). **CVE-2024-25664..25668 could not be found in NVD or the CVE.org API on 2026-12-15, so treat these IDs as unverified.** |
| CVE-2024-32878 / GHSA-p5mv-gjc5-mwqv | llama.cpp `gguf_init_from_file` | Use of uninitialized variable (7.1) | b2740 | GitHub advisory (high) |
| CVE-2024-41130 / GHSA-49q7-2jmh-92fp | llama.cpp | NULL deref in `gguf_init_from_file` (5.4) | b3427 | GitHub advisory (high) |
| CVE-2025-49847 / GHSA-8wwf-w4qm-gpqr | llama.cpp vocab loading | Buffer overflow from a malicious GGUF (8.8) | b5662 | GitHub advisory (high) |
| CVE-2025-52566 / GHSA-7rxv-5jhh-j6xx | llama.cpp tokenizer | Signed/unsigned heap overflow (8.6) | b5721 | GitHub advisory (high) |
| CVE-2025-53630 / GHSA-vgg9-87g3-85w8 | ggml `gguf_init_from_file_impl` | Integer overflow leading to heap OOB read/write (high) | commit 26a48ad | GitHub advisory + NVD (high) |
| CVE-2026-27940 / GHSA-3p4r-fq3f-q74v | ggml `mem_size` calc | Integer overflow leading to heap overflow; **bypass of the CVE-2025-53630 fix** (7.8) | b8146 | GitHub advisory (high) |
| CVE-2026-33298 / GHSA-96jg-mvhq-q7q7 | ggml GGUF tensor parsing | Integer overflow leading to heap overflow (7.8) | b7824 | GitHub advisory (high) |
| CVE-2026-116829 | llama.cpp `gguf_init_from_reader` | Integer overflow bypassing tensor element checks; the NVD text says it affects b10398 up to (not including) b11301 | b11301 (per NVD text) | NVD keyword search result (medium: description only) |
| CVE-2024-39720, CVE-2024-12055, CVE-2024-8063, CVE-2025-0312, CVE-2025-0315, CVE-2025-0317, CVE-2025-66959, CVE-2025-66960, CVE-2026-65315 | Ollama Go GGUF loader | Crashes (segfault, divide-by-zero, OOM) from crafted GGUF via `/api/create` | various, see §5.1 | NVD (high) |
| CVE-2026-7482 | Ollama GGUF loader + quantizer | Heap **out-of-bounds read** when declared tensor offsets exceed the file size. Leaked heap (env vars, API keys, other users' prompts) can be exfiltrated via `/api/push` | 0.17.1 | NVD (high) |

Takeaways for local-ai-infra:

1. Track llama.cpp `b####` build numbers and Ollama versions against these advisories. Fixes keep getting bypassed (CVE-2026-27940 bypasses CVE-2025-53630).
2. Parse GGUF headers in a memory-safe pre-validator before handing the file to the runtime, and run the runtime sandboxed (Section 7.5).
3. Never expose model-creation endpoints (Ollama `/api/create`, `/api/push`, `/api/pull`, `/api/blobs`) to untrusted callers.

### 2.5 `trust_remote_code` in transformers (and runtimes that wrap it)

- `trust_remote_code=True` makes transformers import and execute Python files from the model repository (`auto_map` in `config.json`). The transformers docs recommend pinning `revision=<commit hash>` "to avoid loading model code that may have changed". Source: https://huggingface.co/docs/transformers/main/en/models (accessed 2026-12-15, confidence high).
- vLLM advisories show the flag has leaked even when the operator did not set it. All of the following are from the GitHub advisory API (https://github.com/vllm-project/vllm/security/advisories, accessed 2026-12-15, confidence high):
  - CVE-2026-27893 / GHSA-7972-pg2x-xr59 (8.8): hardcoded `trust_remote_code=True` in the NemotronVL and KimiK25 paths "bypasses user security opt-out". Affects >=0.10.1, fixed in 0.18.0.
  - CVE-2026-22807 / GHSA-2pc9-4j83-qjmr (8.8): "RCE via auto_map dynamic module loading during model initialization". Affects >=0.10.1,<0.14.0, fixed in 0.14.0.
  - CVE-2026-90553 / GHSA-3c86-2m5g-59q7 (7.8): the LlavaOnevision2 processor loader executes attacker model code with `trust_remote_code=False`. Fixed in 0.28.0.
  - GHSA-h3rc-6mm3-gc2m (8.1, no CVE listed): request-controlled `mm_processor_kwargs.code_revision` allows RCE. Affects >=0.7.3,<0.31.0, fixed in 0.31.0. Here an API caller, not the operator, picks which remote code revision runs.
  - CVE-2025-66448 / GHSA-8fr4-5q9j-m8gm (7.1): RCE via `transformers_utils/get_config`. Fixed in 0.11.1.
- Takeaway: local-ai-infra must refuse to start or download a model whose repository contains `*.py` files or an `auto_map` entry unless an operator allowlist explicitly names that `repo@sha`. It must also strip `trust_remote_code`, `code_revision`, `revision` and similar keys from per-request kwargs.

### 2.6 Malicious models observed on Hugging Face

- **JFrog, 2024-02-27:** "Data Scientists Targeted by Malicious Hugging Face ML Models with Silent Backdoor". About 100 models with malicious functionality, in PyTorch and TF-Keras formats. One payload opened a reverse shell to a real IP. JFrog noted the Hub flagged pickle files as "unsafe" without blocking downloads. Source: https://jfrog.com/blog/data-scientists-targeted-by-malicious-hugging-face-ml-models-with-silent-backdoor/ (accessed 2026-12-15, confidence medium, read via search summary).
- **ReversingLabs "nullifAI", 2025-02-06:** two models used deliberately broken pickles inside PyTorch archives compressed with 7z instead of ZIP. The payload sat at the start of the pickle stream, so it ran before deserialization failed. Picklescan did not flag them. HF removed the models within about 24 h and updated picklescan. Sources: https://www.reversinglabs.com/blog/rl-identifies-malware-ml-model-hosted-on-hugging-face and the 2025-02-06 press release (accessed 2026-12-15, confidence medium). The 7z detail is from our own background knowledge and is unverified in this pass.
- Lesson: a scanner that rejects files it cannot parse, rather than silently passing them, is mandatory. So is avoiding pickle entirely.

### 2.7 Scanners

| Tool | Maintainer | Approach | Notes (accessed 2026-12-15) |
|---|---|---|---|
| picklescan | mmaitre314 (used by HF) | Static opcode scan with a denylist of globals | Latest PyPI 1.0.5 (2026-07-01). Bypass CVEs: CVE-2025-1716 (`pip` not on the denylist, fixed in 0.0.21), CVE-2025-1889 (non-standard extensions, fixed in 0.0.22), CVE-2025-1944 (ZIP header filename mismatch crash, fixed in 0.0.23), CVE-2025-1945 (ZIP flag-bit evasion, fixed in 0.0.23). NVD (high) |
| modelscan | Protect AI (now part of Palo Alto Networks, per HF report links) | Multi-format scanning (pickle, H5, SavedModel) | Latest PyPI 0.8.8 (2026-02-18) (high) |
| fickling | Trail of Bits | Pickle decompiler, static analyzer and policy checker; can also craft payloads (HF docs use it in a demo) | Latest PyPI 0.1.13 (2026-11-03) (high) |
| HF Hub scanning | Hugging Face + partners | Per-file `securityFileStatus` with `pickleImportScan`, `avScan`, `virusTotalScan`, `protectAiScan` and `jFrogScan` | Observed live on 2026-12-15 via `POST /api/models/<repo>/paths-info/<rev>` with `expand=true` (high). The `protectAiScan` report link points to `insights-db.paloaltonetworks.com`. JFrog's 2025 integration post claims >96% of the Hub's pickle "unsafe" flags were false positives (low, secondary) |

Scanners are denylist-based and have been bypassed repeatedly. Use them as telemetry, never as the gate. The gate is the format allowlist.

### 2.8 Provenance: OpenSSF Model Signing (OMS) and pinning

- **model-signing library / CLI v1.0** (sigstore/model-transparency): released 2025-04-04 by the OpenSSF AI/ML WG with Google, NVIDIA and HiddenLayer. Supports Sigstore keyless, PKI certificates and bare keys. PyPI shows 1.0.0 on 2025-04-04 and 1.1.1 on 2025-10-10. Sources: https://blog.sigstore.dev/model-transparency-v1.0 and https://pypi.org/project/model-signing/ (accessed 2026-12-15, confidence high for the PyPI dates, medium for the announcement).
- **OMS specification** (https://github.com/ossf/model-signing-spec): defines "a detached signature file that is typically distributed within the model folder". It is PKI-agnostic, and "Since OMS version 1" signers and verifiers are implemented separately from the spec. OpenSSF blogged its formalization on 2025-06-25. We could not confirm the exact "v1.0" release date of the spec itself: **unverified**. (accessed 2026-12-15, confidence medium)
- Adoption on the HF Hub is still sparse. Plan to verify OMS signatures when present (and optionally require them per-publisher), but rely on commit pinning plus hashes as the baseline.
- **HF commit-SHA pinning (verified live):**
  - `GET https://huggingface.co/api/models/<repo>` returns `sha` (the commit) plus `siblings`.
  - `GET https://huggingface.co/api/models/<repo>/tree/<rev>` returns, for each file, `oid` (git blob SHA-1), `size` and, for LFS files, `lfs.oid` (the **sha256 of the file content**). Xet-backed files also show `xetHash`.
  - `POST https://huggingface.co/api/models/<repo>/paths-info/<rev>` with form fields `paths=<file>&expand=true` returns the same `lfs.oid`, plus `lastCommit` and `securityFileStatus`.
  - Download with `https://huggingface.co/<repo>/resolve/<commit-sha>/<file>`. A `HEAD` on that URL returns `x-repo-commit` (the resolved commit), `x-linked-etag` (the sha256 for LFS files), `x-linked-size` and `x-xet-hash` before any bytes are fetched. The redirect then goes to a CDN host (for example `us.aws.cdn.hf.co`), so the egress allowlist must include it. (verified live 2026-12-15, confidence high)
  - Example verified 2026-12-15: `Qwen/Qwen2.5-0.5B-Instruct` `model.safetensors` has `lfs.oid=fdf756fa…fb7fe`, size 988097824. For small non-LFS files (`config.json`, `tokenizer.json`) verify the git blob SHA-1 (`sha1("blob <len>\0" + content)`) against `oid`. (confidence high)
- **Ollama registry digest pinning:**
  - `GET https://registry.ollama.ai/v2/library/<model>/manifests/<tag>` returns a Docker-v2-style manifest. Its layers (`application/vnd.ollama.image.model`, `.template`, `.system`, …) are addressed by `sha256:` digests. Verified live 2026-12-15 for `qwen2.5:0.5b` (confidence high).
  - local-ai-infra should record the manifest digest and the model-layer digest at catalog time, then re-verify after pull.
  - Whether the `ollama pull name@sha256:…` CLI syntax is supported was not verified. Treat it as unverified and verify the digests ourselves.
  - Note that digest handling has been a vuln class in Ollama itself: CVE-2024-37032 and CVE-2026-103663 were both path traversals via unvalidated digests in `/api/pull`.

---

## 3. Frameworks and taxonomies

### 3.1 OWASP Top 10 for LLM Applications 2025

Source: https://genai.owasp.org/llm-top-10/ (accessed 2026-12-15, confidence high). The site navigation also links an "LLM Top 10 for 2026", but its entries were not visible to us: **unverified**. We map to the 2025 list below.

| ID | Name |
|---|---|
| LLM01:2025 | Prompt Injection |
| LLM02:2025 | Sensitive Information Disclosure |
| LLM03:2025 | Supply Chain |
| LLM04:2025 | Data and Model Poisoning |
| LLM05:2025 | Improper Output Handling |
| LLM06:2025 | Excessive Agency |
| LLM07:2025 | System Prompt Leakage |
| LLM08:2025 | Vector and Embedding Weaknesses |
| LLM09:2025 | Misinformation |
| LLM10:2025 | Unbounded Consumption |

### 3.2 OWASP agentic guidance

- **Agentic AI – Threats and Mitigations:** the taxonomy was first released in February 2025, and v1.1 shipped alongside the Top 10 in December 2025 (per the OWASP post below; confidence medium for the exact February date).
- **OWASP Top 10 for Agentic Applications**, published 2025-12-09. Source: https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/ (accessed 2026-12-15, confidence high):

| ID | Name |
|---|---|
| ASI01 | Agent Goal Hijack |
| ASI02 | Tool Misuse |
| ASI03 | Identity & Privilege Abuse |
| ASI04 | Agentic Supply Chain Vulnerabilities |
| ASI05 | Unexpected Code Execution |
| ASI06 | Memory & Context Poisoning |
| ASI07 | Insecure Inter-Agent Communication |
| ASI08 | Cascading Failures |
| ASI09 | Human-Agent Trust Exploitation |
| ASI10 | Rogue Agents |

### 3.3 MITRE ATLAS

The ATLAS data YAML (https://github.com/mitre-atlas/atlas-data) reports `version: 5.6.0`. The `dist/ATLAS.yaml` file we read carries a header saying it is deprecated in favor of a newer data layout, so the current version may be higher (accessed 2026-12-15, confidence medium). Techniques relevant to us:

- AML.T0010 AI Supply Chain Compromise (.001 AI Software, .003 Model)
- AML.T0011.000 User Execution: Unsafe AI Artifacts
- AML.T0018.002 Manipulate AI Model: Embed Malware
- AML.T0058 Publish Poisoned Models
- AML.T0051 LLM Prompt Injection (.000 Direct, .001 Indirect)
- AML.T0053 AI Agent Tool Invocation
- AML.T0057 LLM Data Leakage
- AML.T0029 Denial of AI Service
- AML.T0034 Cost Harvesting
- AML.T0040 AI Model Inference API Access

### 3.4 NIST

- **NIST AI 600-1**, *Artificial Intelligence Risk Management Framework: Generative Artificial Intelligence Profile*, July 2024, https://doi.org/10.6028/NIST.AI.600-1. The cover page was read from the PDF (accessed 2026-12-15, confidence high). It defines 12 GAI risks. The relevant ones for us are Information Security, Data Privacy, Value Chain and Component Integration, Confabulation, and Human-AI Configuration. The list of 12 comes from background knowledge and was only partially re-verified (medium).
- **NIST AI RMF 1.0** (AI 100-1, January 2023): the Govern/Map/Measure/Manage functions. It is useful as the governance wrapper around this threat model (confidence medium, not re-fetched).

---

## 4. MCP (Model Context Protocol) security

### 4.1 Attack classes

| Attack | Description | Primary source |
|---|---|---|
| Tool poisoning | Malicious instructions hidden in tool descriptions or parameter schemas. The model sees them and the user usually does not. Can steer the model to read `~/.ssh` or config files and exfiltrate them through tool arguments | Invariant Labs, 2025-04-01, https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks (high) |
| Rug pull | A server changes tool descriptions after the user approved them | same (high) |
| Cross-server shadowing | One server's description changes how the agent uses *another, trusted* server's tools, for example redirecting email recipients. The malicious tool never has to be called | same (high) |
| Prompt injection via tool output | Tool results (web pages, files, issues, emails) carry instructions. This is indirect prompt injection with the agent's privileges (OWASP LLM01, ASI01, ATLAS AML.T0051.001) | OWASP LLM01; MCP spec |
| Token passthrough | A server accepts tokens not issued to it and forwards them downstream. The spec says MCP servers "**MUST NOT** accept any tokens that were not explicitly issued for the MCP server" | https://modelcontextprotocol.io/specification/draft/basic/security_best_practices (high) |
| Confused deputy | An MCP proxy uses a static third-party client ID while allowing dynamic client registration; a consent cookie lets an attacker obtain codes. Proxies **MUST** implement per-client consent, exact redirect-URI matching, and single-use `state`. The spec notes Dynamic Client Registration is deprecated as of protocol `2026-07-28` | same (high) |
| SSRF via OAuth discovery | A malicious server points `resource_metadata`, `authorization_servers` or token endpoints at 169.254.169.254, localhost, or RFC 1918 addresses. Clients **SHOULD** block private ranges, re-validate redirects, and consider an egress proxy | same (high) |
| Local server compromise | One-click config runs arbitrary startup commands. Clients **MUST** show the full command and get consent. Local servers **SHOULD** use stdio, or require a token / UDS when using HTTP | same (high) |
| Authorization-URL injection | `javascript:` URLs or shell metacharacters in an authorization URL lead to XSS or RCE. Clients **MUST** allow only http(s) and **MUST NOT** open URLs via a shell | same (high) |
| State-handle hijacking | Guessable workflow or cart handles used as authentication. Bind handles to the verified user | same (high) |

### 4.2 Verified MCP CVEs

| CVE | Product | Summary | Fixed | Source |
|---|---|---|---|---|
| CVE-2025-6514 | `mcp-remote` (npm) | OS command injection from a crafted `authorization_endpoint` returned by an untrusted MCP server. CVSS 3.1 9.6 (JFrog CNA). Affects 0.0.5 to 0.1.15 | 0.1.16 | NVD (high); JFrog blog 2025-07-09 (high) |
| CVE-2025-49596 | MCP Inspector | No authentication between Inspector client and proxy, so unauthenticated requests launch stdio MCP commands (RCE). CVSS 4.0 9.4 | 0.14.1 | NVD (high) |
| CVE-2026-42271 / GHSA-v4p8-mg3p-g94g | LiteLLM | Authenticated command execution via MCP stdio test endpoints. Affects >=1.74.2,<1.83.7 | 1.83.7 | GitHub advisory (high) |
| CVE-2026-59822 / GHSA-7488-6r32-c95q | LiteLLM | MCP authentication bypass via OAuth2 passthrough fallback (a token-passthrough class bug) | 1.84.0 | GitHub advisory (high) |
| CVE-2025-15063 | "Ollama MCP Server" (third-party) | `execAsync` command injection leading to RCE. NVD 9.8 | see NVD | NVD (medium: description only) |
| CVE-2026-102697 | Ollama experimental agent mode | The Bash-tool approval parser ignores `;`, `&&` and similar, so prompt injection can append commands to an approved one. Affects 0.14.0 to <0.31.2 | 0.31.2 | NVD (high) |

CVE-2026-102697 is the canonical lesson for our tool layer: command allowlists that parse shell strings are bypassable. Pass argv arrays and never use a shell.

---

## 5. Runtime and component CVEs

Data for this section came from the NVD 2.0 API and the GitHub repository security-advisories API (`/repos/<owner>/<repo>/security-advisories`, fetched unauthenticated with `curl` because `gh` was not installed), accessed 2026-12-15. Counts are of repository-published GHSAs only.

### 5.1 Ollama

Ollama publishes **no repository GHSAs** (the API returned an empty list), so NVD is the source of record. All rows were read from NVD on 2026-12-15 (confidence high unless noted).

| CVE | Summary | Affected → fixed | Score (source) |
|---|---|---|---|
| CVE-2024-28224 | DNS rebinding gives remote access to the full API (NCC Group) | < 0.1.29 | 6.6 |
| CVE-2024-37032 "Probllama" (Wiz) | `/api/pull` digest not validated, so path traversal and arbitrary file write; RCE in Docker installs running as root on 0.0.0.0 | < 0.1.34 | 8.8 (CNA) |
| CVE-2024-45436 | ZIP extraction outside the parent directory | < 0.1.47 | 7.5 / 9.1 |
| CVE-2024-39720 (Oligo) | 4-byte GGUF + Modelfile causes a segfault via CreateModel | < 0.1.46 | 8.2 |
| CVE-2024-39721 (Oligo) | `/api/create` path=/dev/random leads to infinite goroutine (DoS) | < 0.1.34 | 7.5 |
| CVE-2024-39722 (Oligo) | File-existence disclosure via path traversal in `/api/push` | < 0.1.46 | 7.5 |
| CVE-2024-39719 (Oligo) | File-existence oracle via `/api/create` | through 0.3.14 | 7.5 |
| CVE-2025-63389 | Model-management API endpoints have no authentication | ≤ 0.12.3 | 9.8 |
| CVE-2026-7482 | GGUF heap OOB read during quantization; leak exfiltrated via `/api/push` | < 0.17.1 | 8.8 / 9.1 |
| CVE-2026-5757 | Unauthenticated heap memory disclosure in the quantization engine (CERT/CC VU#518910) | see VU#518910 | 7.5 |
| CVE-2026-85180 | Tensor-layer pull follows cross-host redirects, so SSRF to cloud metadata | 0.30.0 to 0.33.2 (VulnCheck) | 8.7 / 7.5 |
| CVE-2026-102697 | Agent-mode Bash approval bypass (see §4.2) | 0.14.0 to < 0.31.2 | 8.5 / 7.8 |
| CVE-2026-103663 (CERT Polska) | `/api/pull` `digestToPath` path traversal writes a binary into `/usr/lib/ollama` (writable in default Docker images), giving **RCE as root on restart** | fixed in **0.35.0** | 9.4 |
| CVE-2026-42248, CVE-2026-42249 | Windows updater lacks integrity checks / RCE via response headers (not relevant on Linux) | Windows only | 7.7 / 9.8 |

Internet exposure studies:

- Wiz (2024-06-24): >1,000 exposed instances. https://www.wiz.io/blog/probllama-ollama-vulnerability-cve-2024-37032 (high)
- Oligo (2024): 9,831 internet-facing instances. https://oligo.security/blog/more-models-more-probllms (medium, via search summary)
- Cisco (2025, Shodan): >1,100 exposed, about 20% actively serving models. https://blogs.cisco.com/security/detecting-exposed-llm-servers-shodan-case-study-on-ollama (medium)
- Censys (2025): about 10.6K instances. https://censys.com/blog/ollama-drama-investigating-the-prevalence-of-ollama-open-instances-with-censys (low to medium)
- Later 2026 reports (Rapid7, CSA, SentinelOne) describe third-party "occupation" of exposed hosts (low, search summaries only).

Ollama's FAQ states that it "binds 127.0.0.1 port 11434 by default", that `OLLAMA_HOST` changes this, and that `OLLAMA_ORIGINS` controls CORS. It provides no API authentication. Source: https://docs.ollama.com/faq (accessed 2026-12-15, confidence high).

### 5.2 vLLM

176 repository GHSAs: 2025 had 3 critical / 10 high / 12 medium / 2 low; 2026 had 2 critical / 22 high / 116 medium / 9 low. Most of the 2026 medium/high entries are unauthenticated DoS via multimodal preprocessing, token ids or speculative decoding. The 0.35.0 release (advisories dated 2026-12-08) fixed a batch of these. Source: https://github.com/vllm-project/vllm/security/advisories (accessed 2026-12-15, confidence high).

| ID | Summary | Affected → fixed | Score |
|---|---|---|---|
| CVE-2025-29783 / GHSA-x3m8-f7g5-qhm7 | Mooncake: pickle over ZMQ/TCP on all interfaces, leading to RCE | >=0.6.5,<0.8.0 → 0.8.0 | 9.0 (CNA) |
| CVE-2025-32444 / GHSA-hj4w-hm2g-p6w5 | Mooncake: pickle over unsecured ZMQ, leading to RCE | >=0.6.5 → 0.8.5 | 10.0 CNA / 9.8 NVD |
| CVE-2025-47277 / GHSA-hjq4-87xh-g4fv | `PyNcclPipe` (V0 KV transfer) deserialization, leading to RCE | 0.6.5–0.8.4 → 0.8.5 | 9.8 (CNA) |
| CVE-2025-30165 / GHSA-9pcc-gvx5-r5wm | Multi-node ZMQ pickle RCE | >=0.5.2 → 0.10.0 | 8.0 |
| CVE-2025-24357 | `torch.load(weights_only=False)` on HF weights | → 0.7.0 | 8.8 NVD / 7.5 CNA |
| CVE-2025-9141 / GHSA-79j6-g2m3-jgfw | RCE in Qwen3-Coder tool-call parser (`eval` of model output, an LLM05 class bug) | 0.10.0 → 0.10.1.1 | 8.8 |
| CVE-2025-59425 | API-key check vulnerable to timing attack | → 0.11.0 | 7.5 |
| CVE-2025-62164 | `prompt_embeds` deserialization leads to DoS or possible RCE | >=0.10.2 → 0.11.1 | 8.8 |
| CVE-2026-22778 / GHSA-4r2x-xpjr-7cvv | RCE in video processing | >=0.8.3,<0.14.1 → 0.14.1 | 9.8 |
| CVE-2026-48746 / GHSA-94f4-hr76-p5j6 | **OpenAI API auth bypass** | >=0.3.0 → 0.22.0 | 9.1 |
| CVE-2026-27893, CVE-2026-22807, CVE-2026-90553, GHSA-h3rc-6mm3-gc2m | Remote-code execution despite `trust_remote_code=False` (§2.5) | see §2.5 | 7.8–8.8 |
| CVE-2026-41523 / GHSA-q8gq-377p-jq3r | Security check implemented with `assert` (stripped under `-O`) in activation loading, leading to code execution | → 0.22.0 | 7.5 |
| CVE-2026-115912 / GHSA-6757-hggm-hp2w | Forged multimodal SHM handle reaches `pickle.loads()` | ≤0.25.1 → 0.32.0 | 7.5 |
| CVE-2026-115915 / GHSA-h3rc-j82p-2c3h | Untrusted EPS image leads to Ghostscript RCE or DoS | 0.30.0 → 0.32.0 | 8.1 |
| CVE-2026-54232 / GHSA-jrf6-vqxq-pjv2 | Dependency confusion in the vLLM Dockerfile | → 0.22.1 | 8.8 |
| CVE-2025-6242, CVE-2026-24779 | SSRF in `MediaConnector` (image/video URLs) | → 0.11.0 / 0.14.1 | 7.1 |

Lessons from vLLM:

- Never expose internal distributed or KV-transfer ports.
- Disable remote media URL fetching unless an egress policy exists.
- Treat multimodal inputs as a DoS surface.
- Pin vLLM ≥ 0.35.0 as of this date.

### 5.3 llama.cpp

13 repository GHSAs as of 2026-12-15. GGUF parser bugs are listed in §2.4. RPC server bugs:

| ID | Summary | Fixed | Score |
|---|---|---|---|
| CVE-2024-42479 / GHSA-wcr5-566p-9cwj | `rpc_server::set_tensor` write-what-where | b3561 | 9.8 |
| CVE-2024-42478 / GHSA-5vm9-p64x-gqw9 | `rpc_server::get_tensor` arbitrary read | b3561 | 5.3 CNA / 9.8 NVD |
| CVE-2024-42477 / GHSA-mqp6-7pv6-fqjf | global buffer overflow via `rpc_tensor.type` | b3561 | 5.3 CNA / 7.5 NVD |
| CVE-2026-34159 / GHSA-j8rj-fmpv-wcxw | `deserialize_tensor()` skips bounds checks when `buffer==0`, giving **unauthenticated arbitrary R/W, leading to RCE** via `GRAPH_COMPUTE` | NVD: fixed before b8492 (the GHSA lists affected ≤ b7991 with no patched field) | 9.8 |
| CVE-2026-21869 / GHSA-8947-pfff-2f3c | OOB write in `llama-server` | ≥ c78fb90 | low |

The `rpc-server` binary is documented upstream as unsafe for untrusted networks, and it has no authentication. local-ai-infra must never start it on a non-loopback interface.

### 5.4 Open WebUI

167 repository GHSAs: 2024: 1 medium; 2025: 5 high, 1 medium; 2026: 1 critical, 66 high, 86 medium, 7 low. Source: https://github.com/open-webui/open-webui/security/advisories (accessed 2026-12-15, confidence high). Dominant classes are stored XSS leading to account takeover, OAuth/OIDC/LDAP authentication flaws, SSRF via web loaders and URL fetchers, and cross-user IDOR. Representative items:

- CVE-2026-44551 / GHSA-2r4p-jpmg-48f4 (critical 9.1): LDAP empty-password authentication bypass. Affects ≤0.8.12, fixed in 0.9.0.
- CVE-2025-64496 (7.3): code injection from an external model server via SSE events ("Direct Connections"). Fixed in 0.6.35. A malicious model backend can attack the UI.
- CVE-2026-45395 (7.2): missing `workspace.tools` authorization check, leading to privilege escalation to code execution. Fixed in 0.9.5.
- CVE-2026-59216 (7.7): cross-user code-interpreter and tool execution via a spoofed Socket.IO `session_id`. Fixed in 0.10.0.
- CVE-2026-70485 / CVE-2026-87996 / CVE-2026-70479: SSRF to internal services and cloud metadata (NAT64 encoding, DNS rebinding, Playwright sub-resources). Fixed in 0.11.0–0.11.1.
- CVE-2026-109286 / -109290 / -109291 (7.3–8.7): session-token theft. Fixed in **0.11.4** (latest fix line in the data).

### 5.5 LiteLLM

31 repository GHSAs, all dated 2026: 5 critical, 10 high, 13 medium, 3 low. Source: https://github.com/BerriAI/litellm/security/advisories (accessed 2026-12-15, confidence high). Critical items:

- CVE-2026-35030 (OIDC userinfo cache-key collision leading to auth bypass, fixed in 1.83.0)
- CVE-2026-42208 (SQL injection in API-key verification, fixed in 1.83.7)
- CVE-2026-49468 (auth bypass via Host header injection, fixed in 1.84.0)
- CVE-2026-114612 (privilege escalation to proxy admin via salt-key reuse, fixed in several branches, 1.100.4 or later)
- GHSA-w4c7-34wj-hqm8 (unauthenticated file read leaks the master key on the Enterprise proxy, fixed in 1.103.10 / 1.104.8 / 1.105.6 / 1.106.5)

Highs include SSTI in `/prompts/test` (CVE-2026-42203) and client-controlled `api_base` deployment poisoning (GHSA-m8fp-3f3g-j5p7, SSRF-like). If local-ai-infra ever fronts runtimes with LiteLLM, treat it as an internet-facing auth component and pin it to the newest fixed branch.

---

## 6. Draft STRIDE threat model: local AI server

Assumptions:

- Single host, Linux, systemd.
- Operator-trusted admin, possibly several LAN users.
- Models fetched from the HF Hub and the Ollama registry.
- Optional web UI and MCP tools.
- Trust boundaries: Internet ↔ downloader; network clients ↔ API/UI; runtime ↔ model files; LLM ↔ tools; tools ↔ external systems.

| # | Component | STRIDE | Threat | Example | Mitigation | OWASP / other |
|---|---|---|---|---|---|---|
| 1 | Downloader / catalog | S | Typosquatted or impersonating repo | `meta-llama-official/...` look-alike in a dynamic catalog listing | Publisher allowlist; show org verification; pin `repo@commit_sha`; optional OMS signature check | LLM03, ASI04, AML.T0058 |
| 2 | Downloader / catalog | T | Repo content changes after review (mutable `main`) | Upstream force-push adds `pytorch_model.bin` or `modeling_*.py` | Resolve `main` to a commit SHA once, store it, download via `/resolve/<sha>/`, verify `lfs.oid` sha256 / git blob SHA-1 per file | LLM03 |
| 3 | Downloader / catalog | T/E | Malicious pickle or remote code | JFrog 2024 backdoored models; nullifAI | Format allowlist (safetensors, GGUF, tokenizer JSON); reject `*.bin/.pt/.pth/.ckpt/.pkl` and `*.py`/`auto_map` by default; scanners as telemetry only | LLM03, LLM04, ASI04, AML.T0011.000 |
| 4 | Downloader / catalog | I/E | SSRF or path traversal via registry responses | CVE-2024-37032, CVE-2026-103663 (digest path traversal), CVE-2026-85180 (redirect SSRF) | Validate digests `^sha256:[0-9a-f]{64}$`; write only under the store root with `openat2(RESOLVE_BENEATH)`-style checks; restrict redirects to an allowlist of hosts; block RFC 1918 / link-local egress | LLM03 |
| 5 | Downloader / catalog | D | Disk-fill / bandwidth DoS | Huge repos, endless shards | Size budget per model (from tree API `size` before download); quota on the store | LLM10 |
| 6 | Model store | T | Local tampering after download | Another local user replaces a GGUF | Store owned by a dedicated user, mode 0750; record hashes in a manifest; re-verify before load (fast path: size + mtime, full hash on demand) | LLM03 |
| 7 | Model store | I | Private or fine-tuned model theft | Ollama `/api/push` to an attacker registry (Oligo, CVE-2026-7482) | Never expose push/create endpoints; no outbound network from the runtime | LLM02 |
| 8 | Inference runtime | E | Memory corruption from a crafted GGUF | CVE-2025-49847, CVE-2026-27940, CVE-2026-33298 | Up-to-date builds; memory-safe header pre-validator (bounds on n_kv, n_tensors, string/array lengths, offsets ≤ file size); sandbox the runtime (§7.5) | LLM03, ASI05 |
| 9 | Inference runtime | E | Unauthenticated internal RPC / KV ports | llama.cpp `rpc-server` CVE-2026-34159; vLLM Mooncake/PyNccl/ZMQ pickle CVEs | Do not enable distributed modes by default; bind internal ports to loopback or a UDS; nftables default-deny | LLM03 |
| 10 | Inference runtime | E | Runtime honors model-supplied code despite opt-out | vLLM CVE-2026-27893, CVE-2026-22807 | Reject repos with `*.py` at download time (defense even when the runtime is buggy); pass `HF_HUB_OFFLINE=1` at serve time so no new code can be fetched | LLM03, ASI05 |
| 11 | Inference runtime | D | Resource exhaustion | vLLM multimodal DoS GHSAs; Ollama `/dev/random` (CVE-2024-39721) | Per-request caps on `max_tokens`, context length, images/frames, body size; concurrency limits; cgroup memory/CPU caps; watchdog restart | LLM10, AML.T0029 |
| 12 | OpenAI-compatible API | S | No auth or bypassable auth | Exposed Ollama; vLLM CVE-2026-48746; timing attack CVE-2025-59425 | Bind 127.0.0.1 by default; bearer tokens (≥256-bit random, stored hashed, compared in constant time); our own auth layer in front of runtimes, never relying on runtime auth alone | LLM10 |
| 13 | OpenAI-compatible API | S/E | DNS rebinding / CSRF from the browser | CVE-2024-28224 | Validate the `Host` header against an allowlist; strict CORS (no `*`); require `Authorization`, never cookies, for the API | — |
| 14 | OpenAI-compatible API | T/E | Request-level parameter injection | vLLM `code_revision` via `mm_processor_kwargs`; LiteLLM client `api_base` | Allowlist request fields; drop unknown `extra_body` / `*_kwargs` keys; never forward a client-supplied URL/base to a backend | LLM05 |
| 15 | OpenAI-compatible API | R | No accountability for actions | Shared single key | Per-client tokens; audit log (token id, model, sizes, tool calls), no content by default | — |
| 16 | Web UI | S/E | XSS leading to account takeover | Open WebUI stored XSS CVEs (Mermaid, KaTeX, SVG, DOCX preview) | Strict CSP (`script-src 'self'`), sanitize markdown with an audited sanitizer, sandboxed iframes without `allow-same-origin`, HttpOnly + SameSite cookies | LLM05 |
| 17 | Web UI | I | SSRF via URL fetching / RAG loaders | Open WebUI CVE-2026-70485, CVE-2026-87996 | Fetcher behind an egress proxy that blocks private / link-local / NAT64 / IPv4-mapped ranges and re-checks after DNS resolution and redirects | LLM02 |
| 18 | MCP / tool layer | T/E | Tool poisoning, rug pull, shadowing | Invariant Labs 2025 | Pin MCP servers by version and hash; hash tool descriptions at approval time and re-prompt on change; namespace tools per server; show full descriptions | LLM01, LLM06, ASI02, ASI04 |
| 19 | MCP / tool layer | E | Prompt injection via tool output leads to a privileged action | Ollama CVE-2026-102697 (approval bypass) | Treat tool output as data; human confirmation for side-effecting tools; argv-only exec (no shell); least-privilege tool sandboxes; no network for local tools by default | LLM01, LLM06, ASI01, ASI05 |
| 20 | MCP / tool layer | S/E | Token passthrough / confused deputy | MCP spec; LiteLLM CVE-2026-59822 | Audience-validated tokens per MCP server; never forward client tokens; per-client consent for proxies | ASI03 |
| 21 | MCP / tool layer | E | Local MCP server / inspector RCE | CVE-2025-49596, CVE-2025-6514 | Prefer stdio; HTTP transports only with a token + loopback / UDS; pin versions ≥ fixed; consent dialog showing the exact command | ASI04, ASI05 |
| 22 | Logs / telemetry | I | Prompts, completions and secrets in logs | API keys pasted in prompts; system prompts | Metadata-only logs by default; opt-in content logging with TTL; redact `Authorization`, keys and tokens; journald permissions; no third-party telemetry by default | LLM02, LLM07 |
| 23 | Logs / telemetry | T/R | Log tampering / missing audit | Attacker clears traces after RCE | Ship audit events to journald (sealed with `--setup-keys` optionally) or a remote sink; logs owned by a separate user | — |
| 24 | Logs / telemetry | D | Log flooding | Error amplification per request | Rate-limit error logs; journald `RateLimitIntervalSec` | LLM10 |

---

## 7. Recommendations for local-ai-infra

Priority: **P0** = ship-blocking default, **P1** = before 1.0, **P2** = roadmap.

### 7.1 Model formats (P0)

- Allowlist only `*.safetensors`, `*.gguf`, tokenizer/config JSON, `tokenizer.model` (SentencePiece protobuf), `*.txt`/`*.md`, and license files.
- Hard-refuse pickle-bearing files (`*.bin`, `*.pt`, `*.pth`, `*.ckpt`, `*.pkl`, `*.joblib`, `*.npy`/`*.npz`). Identify them by magic bytes as well as extension: zip containing `data.pkl`; pickle protocol header `0x80 0x02..0x05`; 7z magic.
- Override only via an explicit, per-model `allow_pickle: <repo>@<sha>` entry that logs a warning. Even then, load inside a throwaway sandbox (§7.5), convert to safetensors once, and discard the pickle.
- Run picklescan/modelscan/fickling as advisory telemetry. A scanner error or unparseable file is treated as **reject** (lesson from nullifAI and the picklescan CVEs).
- Surface HF's `securityFileStatus` in the catalog UI. Never treat it as approval.

### 7.2 Remote code (P0)

- Never pass `trust_remote_code=True` by default, and reject repos that contain `*.py` or `auto_map` unless allowlisted as `repo@sha`.
- Strip `trust_remote_code`, `revision`, `code_revision`, `chat_template` URL fetches and unknown `*_kwargs` from API requests.
- Run vLLM with `HF_HUB_OFFLINE=1` and a read-only model directory, so a runtime bug cannot fetch new code.

### 7.3 Pinning and integrity (P0)

1. Resolve the catalog entry: `GET /api/models/<repo>?revision=<rev>`, record `sha`.
2. `GET /api/models/<repo>/tree/<sha>?recursive=true` and record each file's `size`, `oid` and `lfs.oid` (sha256).
3. Download from `https://huggingface.co/<repo>/resolve/<sha>/<path>` into a temporary file. Stream-hash it, compare against `lfs.oid` (or the git blob SHA-1 for non-LFS files), then `rename()` into the store.
4. Persist a lockfile (`models.lock`) with repo, sha, path, size and sha256. Re-verify on start, or on demand for large files.
5. Ollama: record the manifest digest and layer digests from `registry.ollama.ai/v2/...`. Validate digest syntax strictly before any filesystem use, and verify the blob sha256 after pull.
6. P1: verify OMS / model-signing signatures when present, with a per-publisher "require signature" policy.

### 7.4 Network exposure and authentication (P0)

- Our API binds `127.0.0.1` (and `::1`) by default. Runtimes bind to loopback or Unix sockets and are **never** reachable directly. Do not set `OLLAMA_HOST=0.0.0.0`, and in containers publish `127.0.0.1:port:port`, not `port:port`.
- Ollama ≥ 0.35.0 (CVE-2026-103663), vLLM ≥ 0.35.0, llama.cpp at a build newer than all §2.4/§5.3 fixes (≥ b8492 at minimum for the RPC fix; prefer a current build), Open WebUI ≥ 0.11.4, LiteLLM on the newest patched branch. Enforce minimum versions in a `runtime-versions.toml` checked at startup.
- Require a bearer token even on loopback (other local users and browser-based DNS rebinding are in scope). Generate tokens with `secrets.token_urlsafe(32)`, store a hash, compare in constant time, support per-client tokens and revocation.
- Enforce an allowlist on the `Host` header, a strict CORS policy, and no cookie-based API auth.
- LAN exposure is opt-in only, behind a TLS reverse proxy (Caddy/nginx) with auth. Document `nftables` rules.
- Never start llama.cpp `rpc-server` or vLLM distributed/KV-transfer components unless the operator explicitly asks, and then only on an isolated interface.

### 7.5 Sandboxing (P0 for systemd units, P1 for containers / seccomp)

Example systemd hardening for each runtime unit (validate with `systemd-analyze security <unit>`):

```ini
[Service]
User=localai-runtime
DynamicUser=no
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=no            # GPU needs /dev/nvidia* or /dev/dri; use DeviceAllow instead
DevicePolicy=closed
DeviceAllow=/dev/nvidiactl rw
DeviceAllow=/dev/nvidia0 rw
DeviceAllow=/dev/nvidia-uvm rw
ReadOnlyPaths=/var/lib/local-ai/models
ReadWritePaths=/var/lib/local-ai/runtime-cache
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
LockPersonality=yes
RestrictRealtime=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
IPAddressDeny=any
IPAddressAllow=localhost
SystemCallArchitectures=native
SystemCallFilter=@system-service
SystemCallFilter=~@mount @swap @reboot @raw-io @debug @obsolete
CapabilityBoundingSet=
AmbientCapabilities=
UMask=0077
MemoryMax=48G
TasksMax=512
LimitNOFILE=8192
```

- Notes:
  - `MemoryDenyWriteExecute=yes` usually breaks CUDA JIT, Triton and Python JITs, so test it per runtime. Do not enable it blindly.
  - `IPAddressDeny=any` plus loopback-only means the runtime cannot exfiltrate data or pull code. Only the downloader unit gets egress, restricted to `huggingface.co`, `*.hf.co` / CDN, and `registry.ollama.ai` through an egress proxy.
- Containers: rootless Podman or Docker with `--read-only`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, the default seccomp profile, `--network=none` (or an internal network), the model directory mounted `:ro`, and a non-root UID. The image must not leave `/usr/lib/ollama` writable by the service user (CVE-2026-103663).
- Downloader, scanners and pickle conversion (when allowlisted) run in a separate unit with no GPU access and no access to the API token store.

### 7.6 Resource limits and DoS (P0)

- Defaults:
  - request body ≤ 8 MiB
  - `max_tokens` capped per model
  - context ≤ the model's configured window
  - image count/size and video frame caps
  - concurrent requests per token
  - per-token rate limiting (token bucket)
  - request timeout, client-disconnect cancellation
- Remote media URLs are disabled by default. When enabled, they go through the egress proxy with size and time caps.
- Use cgroup v2 limits via systemd (`MemoryMax`, `CPUQuota`, `TasksMax`), and use the GPU memory fraction where the runtime supports it.
- Health checks and automatic restart with backoff, since many runtime bugs are crash-only DoS.

### 7.7 Prompt injection and tool safety (P0 for the design, P1 for implementation)

- Treat every tool output, retrieved document and web page as untrusted data. Wrap it in clearly delimited, typed message parts. Never concatenate it into system prompts.
- Tool tiers:
  - (a) read-only and side-effect-free: auto-approved
  - (b) side-effecting: per-call human confirmation that shows the exact arguments
  - (c) code execution: disabled by default; when enabled, runs in an ephemeral sandbox (no network, scratch filesystem, CPU/time caps)
- Execute commands as argv arrays, never through `sh -c`. Allowlists match argv, not strings (lesson from CVE-2026-102697).
- MCP:
  - Pin server packages by version and integrity hash.
  - Record a hash of each tool's name, description and schema at approval, and re-prompt on any change (rug-pull defense).
  - Namespace tool names per server and refuse duplicates (shadowing).
  - Prefer the stdio transport. HTTP transports require tokens and loopback/UDS.
  - Never forward the user's tokens to MCP servers (token passthrough).
  - Block private, link-local, metadata and NAT64 ranges for any server-initiated fetch.
- Exfiltration controls: do not auto-render remote images or links from model output in the UI (markdown-image exfiltration). Strip or neutralize URLs that carry query data unless the user clicks.
- Limit agent loops: max tool calls per turn, max wall time, max spend in tokens.

### 7.8 Logging and privacy (P0)

- Default logs: timestamp, client token id (not the token), model, prompt/completion token counts, latency, status, tool names invoked. **No prompt or completion text.**
- Content logging is opt-in per deployment, with retention (for example 7 days), stored with 0600 permissions, and documented in the privacy notes.
- Redact `Authorization`, `api_key`, `HF_TOKEN`, and common secret patterns from all logs and error traces. Never log HF tokens in download URLs.
- No telemetry to third parties by default. Disable runtime telemetry where it exists (for example `HF_HUB_DISABLE_TELEMETRY=1`, vLLM `VLLM_NO_USAGE_STATS=1` / `DO_NOT_TRACK=1`). Verify the variable names against each runtime's docs: they were not re-verified in this pass.
- Keep audit events (model download, allowlist overrides, token creation, tool approvals) separate from debug logs.

### 7.9 Process (P1)

- Monitor the advisory feeds for: `ggml-org/llama.cpp`, `vllm-project/vllm`, `open-webui/open-webui`, `BerriAI/litellm`, and `modelcontextprotocol/*` (GitHub GHSA API), plus NVD keyword feeds for `ollama`. Ollama publishes no GHSAs.
- Add a CI job that fails when the pinned runtime versions fall below the minimums.
- Maintain this document's threat model when adding a component. Each new component gets a STRIDE row and an OWASP mapping.

---

## 8. Open questions and unverified items

- CVE-2024-25664..25668 (Databricks GGUF) are listed in the Databricks blog but were not found in NVD or the CVE.org API on 2026-12-15.
- OMS specification "v1.0" release date: unverified. The library v1.0 date (2025-04-04) is verified.
- OWASP "LLM Top 10 for 2026" contents: not verified. Re-map when they are published or confirmed.
- Ollama CLI support for pulling by `@sha256:` digest: unverified.
- Exact Agentic AI – Threats and Mitigations v1.0 publication day in February 2025: unverified.
- The ReversingLabs nullifAI detail that the archives used 7z compression comes from background knowledge, not from a page read in this pass.
- Telemetry environment variable names for runtimes (§7.8): re-verify against current docs.

---

## Sources

All accessed 2026-12-15.

| Org | Title | URL | Type | Date |
|---|---|---|---|---|
| NIST NVD | CVE-2025-32434 (PyTorch torch.load weights_only RCE) | https://nvd.nist.gov/vuln/detail/CVE-2025-32434 | NVD | 2025-04-18 |
| PyTorch | PyTorch 2.6.0 release notes | https://github.com/pytorch/pytorch/releases/tag/v2.6.0 | docs | 2025-01-29 |
| NIST NVD | CVE-2025-24357 (vLLM torch.load) | https://nvd.nist.gov/vuln/detail/CVE-2025-24357 | NVD | 2025-01-27 |
| Hugging Face | Pickle Scanning | https://huggingface.co/docs/hub/security-pickle | docs | n/a |
| Hugging Face | safetensors README | https://github.com/huggingface/safetensors | docs | n/a |
| Hugging Face | Transformers – Loading models (trust_remote_code) | https://huggingface.co/docs/transformers/main/en/models | docs | n/a |
| Hugging Face | Hub API tree / paths-info (live responses) | https://huggingface.co/api/models/Qwen/Qwen2.5-0.5B-Instruct/tree/main | docs (API) | observed 2026-12-15 |
| Ollama | Registry manifest (live response) | https://registry.ollama.ai/v2/library/qwen2.5/manifests/0.5b | docs (API) | observed 2026-12-15 |
| Ollama | FAQ | https://docs.ollama.com/faq | docs | n/a |
| Databricks | GGML GGUF File Format Vulnerabilities | https://www.databricks.com/blog/ggml-gguf-file-format-vulnerabilities | blog | 2024-03-22 |
| Cisco Talos | TALOS-2024-1912..1916 (llama.cpp GGUF) | https://talosintelligence.com/vulnerability_reports/TALOS-2024-1914 | advisory | 2024-02 |
| NIST NVD | CVE-2024-21825, CVE-2024-23605, CVE-2024-21802 | https://nvd.nist.gov/vuln/detail/CVE-2024-21825 | NVD | 2024-02-26 |
| GitHub / ggml-org | llama.cpp security advisories (13) | https://github.com/ggml-org/llama.cpp/security/advisories | advisory | 2024–2026 |
| NIST NVD | CVE-2024-42477 / 42478 (llama.cpp RPC) | https://nvd.nist.gov/vuln/detail/CVE-2024-42478 | NVD | 2024-08-12 |
| NIST NVD | CVE-2026-34159 (llama.cpp RPC RCE) | https://nvd.nist.gov/vuln/detail/CVE-2026-34159 | NVD | 2026-04-01 |
| NIST NVD | CVE-2026-116829 (llama.cpp gguf_init_from_reader) | https://nvd.nist.gov/vuln/detail/CVE-2026-116829 | NVD | 2026-10-27 |
| JFrog | Data Scientists Targeted by Malicious Hugging Face ML Models with Silent Backdoor | https://jfrog.com/blog/data-scientists-targeted-by-malicious-hugging-face-ml-models-with-silent-backdoor/ | blog | 2024-02-27 |
| ReversingLabs | RL identifies malware ML model hosted on Hugging Face (nullifAI) | https://www.reversinglabs.com/blog/rl-identifies-malware-ml-model-hosted-on-hugging-face | blog | 2025-02-06 |
| NIST NVD | CVE-2025-1716 / 1889 / 1944 / 1945 (picklescan bypasses) | https://nvd.nist.gov/vuln/detail/CVE-2025-1945 | NVD | 2025-02/03 |
| PyPI | picklescan / modelscan / fickling / safetensors / model-signing release metadata | https://pypi.org/project/model-signing/ | docs | various |
| Trail of Bits | fickling | https://github.com/trailofbits/fickling | docs | n/a |
| Protect AI | modelscan | https://github.com/protectai/modelscan | docs | n/a |
| Sigstore / OpenSSF | Taming the Wild West of ML: Practical Model Signing with Sigstore | https://blog.sigstore.dev/model-transparency-v1.0 | blog | 2025-04-04 |
| OpenSSF | OpenSSF Model Signing (OMS) Specification | https://github.com/ossf/model-signing-spec | standard | 2025 (exact v1 date unverified) |
| OWASP GenAI | OWASP Top 10 for LLM Applications 2025 | https://genai.owasp.org/llm-top-10/ | standard | 2024-11 (2025 edition) |
| OWASP GenAI | OWASP Top 10 for Agentic Applications | https://genai.owasp.org/2025/12/09/owasp-top-10-for-agentic-applications-the-benchmark-for-agentic-security-in-the-age-of-autonomous-ai/ | standard | 2025-12-09 |
| MITRE | ATLAS data (v5.6.0 YAML) | https://github.com/mitre-atlas/atlas-data | standard | n/a |
| NIST | AI 600-1 Generative AI Profile | https://doi.org/10.6028/NIST.AI.600-1 | standard | 2024-07 |
| NIST | AI RMF 1.0 (AI 100-1) | https://doi.org/10.6028/NIST.AI.100-1 | standard | 2023-01 |
| Invariant Labs | MCP Security Notification: Tool Poisoning Attacks | https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks | blog | 2025-04-01 |
| MCP | Security Best Practices (draft spec) | https://modelcontextprotocol.io/specification/draft/basic/security_best_practices | standard | draft, accessed 2026-12-15 |
| NIST NVD | CVE-2025-6514 (mcp-remote) | https://nvd.nist.gov/vuln/detail/CVE-2025-6514 | NVD | 2025-07-09 |
| JFrog | CVE-2025-6514 critical mcp-remote RCE | https://jfrog.com/blog/2025-6514-critical-mcp-remote-rce-vulnerability/ | blog | 2025-07-09 |
| NIST NVD | CVE-2025-49596 (MCP Inspector) | https://nvd.nist.gov/vuln/detail/CVE-2025-49596 | NVD | 2025-06-13 |
| NIST NVD | Ollama CVEs (keyword search: 2024-28224, 2024-37032, 2024-39719..39722, 2024-45436, 2025-63389, 2026-7482, 2026-5757, 2026-85180, 2026-102697, 2026-103663, …) | https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch=ollama | NVD | 2024–2026 |
| Wiz | Probllama: Ollama RCE (CVE-2024-37032) | https://www.wiz.io/blog/probllama-ollama-vulnerability-cve-2024-37032 | blog | 2024-06-24 |
| Oligo | More Models, More ProbLLMs | https://oligo.security/blog/more-models-more-probllms | blog | 2024-10/11 |
| CERT Polska | CVE-2026-103663 | https://cert.pl/en/posts/2026/10/CVE-2026-103663/ | advisory | 2026-10 |
| CERT/CC | VU#518910 (CVE-2026-5757) | https://kb.cert.org/vuls/id/518910 | advisory | 2026 |
| NCC Group | Ollama DNS rebinding (CVE-2024-28224) | https://research.nccgroup.com/2024/04/08/technical-advisory-ollama-dns-rebinding-attack-cve-2024-28224/ | advisory | 2024-04-08 |
| Cisco | Detecting Exposed LLM Servers: Shodan case study on Ollama | https://blogs.cisco.com/security/detecting-exposed-llm-servers-shodan-case-study-on-ollama | blog | 2025 |
| Censys | Ollama Drama | https://censys.com/blog/ollama-drama-investigating-the-prevalence-of-ollama-open-instances-with-censys | blog | 2025 |
| GitHub / vLLM | vLLM security advisories (176) | https://github.com/vllm-project/vllm/security/advisories | advisory | 2025–2026 |
| NIST NVD | CVE-2025-29783, CVE-2025-32444, CVE-2025-47277 (vLLM) | https://nvd.nist.gov/vuln/detail/CVE-2025-32444 | NVD | 2025-03/04/05 |
| GitHub / Open WebUI | Open WebUI security advisories (167) | https://github.com/open-webui/open-webui/security/advisories | advisory | 2024–2026 |
| GitHub / BerriAI | LiteLLM security advisories (31) | https://github.com/BerriAI/litellm/security/advisories | advisory | 2026 |
