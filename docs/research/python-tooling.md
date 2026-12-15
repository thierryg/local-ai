# Python tooling and documentation toolchain: research and audit

**Status:** Phase 1 research. **Accessed / verified:** 2026-12-15.
**Scope:**
1. Libraries for the `local-ai-infra` CLI and agent.
2. Development and quality tooling.
3. The Markdown → PDF pipeline for the reference documentation.

**Method.** Versions, dates, licenses, and `Requires-Python` come from the PyPI JSON API (`https://pypi.org/pypi/<pkg>/json`). GitHub-only tools come from `releases.atom` and the GitHub API. Confidence scale:
- **H:** primary source read on 2026-12-15.
- **M:** partial primary source, or a reputable secondary source.
- **L:** conflicting sources or secondary only.

**Python baseline.** Several candidates now require Python ≥3.11: Typer, pydantic-settings, pre-commit, Python-Markdown. **Target Python ≥3.11.**

---

## 1. CLI, UI, and configuration

| Package | Version (date) | License | Requires-Python | Maintenance | Role / notes | Conf. |
|---|---|---|---|---|---|---|
| **Typer** | 0.29.3 (2026-11-26) | MIT | ≥3.11 | Active (repo `fastapi/typer`) | Type-hint-driven CLI on top of Click; Rich integration for help and errors. Still 0.x, so pin the minor version | H |
| **Click** | 8.5.1 (2026-11-06) | BSD-3-Clause | ≥3.10 | Active (Pallets) | Typer's foundation. Use directly only for things Typer doesn't expose | H |
| **Rich** | 15.0.0 (2026-04-12) | MIT | ≥3.9 | Repo active (push 2026-12-14); last release 8 months ago | Tables, progress bars, logging handler, tracebacks | H |
| **Textual** | 8.2.8 (2026-06-30) | MIT | ≥3.9, <4.0 | Repo active (push 2026-12-14); no release in about 6 months | Full-screen TUI. **Optional** (e.g. a `local-ai-infra top` view); do not make it a core dependency | H |
| **pydantic** | 2.14.4 (2026-11-19) | MIT | ≥3.10 | Very active | Config and API schemas, validation | H |
| **pydantic-settings** | 2.16.4 (2026-12-03) | MIT | ≥3.11 | Active | Layered config: env vars, `.env`, TOML, secrets dir | H |
| **httpx** | 0.29.0 (2026-11-26) | BSD-3-Clause | ≥3.10 | Active (last push 2026-11-26); still 0.x | Sync and async HTTP client with streaming. Used for SSE token streaming in synthetic probes (TTFT measurement) | H |
| **structlog** | 26.1.0 (2026-06-06) | MIT OR Apache-2.0 | ≥3.10 | Active | Structured JSON logs (journald-friendly), with Rich console rendering in dev | H |

**Recommendation.**
- Use **Typer + Rich** for the CLI, **pydantic v2 + pydantic-settings** for configuration (one typed `Settings` model, with TOML file → env → CLI flag precedence), **httpx** for all HTTP, and **structlog** for logging.
- Keep **Textual** optional (an extra like `local-ai-infra[tui]`).

---

## 2. System and GPU telemetry bindings

| Package | Version (date) | License | Notes | Conf. |
|---|---|---|---|---|
| **psutil** | 7.2.2 (2026-01-28) | BSD-3-Clause | Per-PID CPU, RSS, IO, connections; host totals. Use it for per-process attribution only; host metrics come from node_exporter | H |
| **nvidia-ml-py** | 13.620.70 (2026-12-10) | BSD (classifier: "BSD License") | **The official NVIDIA NVML binding.** The wheel ships a single module named **`pynvml.py`**, so the import is `import pynvml` | H (wheel contents listed) |
| **pynvml** (PyPI project) | 13.0.1 (2025-09-05) | BSD-3-Clause | **Deprecated.** Its own description says: "This project has been deprecated" and "The `pynvml` module is NOT developed or maintained in this project!" It now ships only `pynvml_utils` and depends on `nvidia-ml-py`. **Do not depend on the `pynvml` distribution.** Depend on `nvidia-ml-py` | H |
| **amdsmi** | 27.2.0 (2026-11-17) | MIT-style permissive text, "Copyright (c) 2026 Advanced Micro Devices" (no SPDX expression on PyPI) | AMD's official Python library for AMD GPU monitoring (source: `ROCm/rocm-systems/projects/amdsmi`). The Python package wraps the native `libamd_smi`, so the ROCm or amdsmi library version must match the installed driver stack. Verify this pairing in Phase 2 | H (version, license text); M (library pairing) |
| **prometheus-client** | 0.26.0 (2026-07-24) | Apache-2.0 AND BSD-2-Clause | Agent `/metrics` exposition, and textfile output (`write_to_textfile`) | H |
| **opentelemetry-sdk** | 1.46.1 (2026-12-04) | Apache-2.0 | Optional OTLP export. GenAI semconv is still Development (see `observability.md`) | H |

**Rule:** never parse `nvidia-smi` or `rocm-smi` text output in the agent. Use NVML or amdsmi, guard the imports, and degrade gracefully when there is no GPU or the library is missing.

---

## 3. Model download: Hugging Face Hub

| Package | Version (date) | License | Notes | Conf. |
|---|---|---|---|---|
| **huggingface_hub** | 2.7.0 (2026-12-10) | Apache-2.0 | Download API: `hf_hub_download()` (single file, cached); `snapshot_download()` (whole repo, concurrent, with `allow_patterns`, `ignore_patterns`, `revision`, `local_dir`, `cache_dir`); `dry_run=True` returns sizes and cache status. CLI: `hf download …`, including `hf://` URIs and `--dry-run`. **Major version 2**, so review the 1.x → 2.x API changes before coding | H |
| **hf_xet** | 1.8.2 (2026-12-08) | Apache-2.0 | Rust `xet-core` binding for Xet storage: chunk-level dedup, faster transfers. **Installed automatically with `huggingface_hub` since 0.32.0** | H |
| **hf_transfer** | 0.1.9 (2025-01-07) | (no license string on PyPI) | **Deprecated.** HF docs say it "was formerly used with the LFS storage backend and is now deprecated; use `hf_xet` instead." Do not use, and do not set `HF_HUB_ENABLE_HF_TRANSFER` | H |

**Recommendation.**
- Use `snapshot_download(repo_id, revision=<full commit SHA>, allow_patterns=[...])`. Pin by full commit SHA (the docs require the full-length hash) for reproducibility, and record the SHA in the agent's `*_info` metric.
- Support `HF_HOME` / `cache_dir` so model storage can live on a dedicated NVMe volume.
- Use `dry_run=True` to pre-check disk space before downloading.

---

## 4. Development and quality tooling

| Tool | Version (date) | License | Role / notes | Conf. |
|---|---|---|---|---|
| **uv** | 0.13.15 (2026-12-12) | MIT OR Apache-2.0 | Project and dependency manager, lockfile (`uv.lock`), Python installer, `uv build`, `uv tool`. Still 0.x | H |
| **ruff** | 0.17.7 (2026-12-10) | MIT | Linter and formatter. Replaces flake8, isort, black, and pyupgrade. Enable the `S` (flake8-bandit) rules too | H |
| **mypy** | 2.4.1 (2026-10-28) | MIT (PyPI) | Reference type checker; pydantic plugin available | H |
| **pyright** | upstream 1.1.415 (2026-11-18). The PyPI `pyright` 1.1.414 is a **third-party wrapper** (RobertCraigie/pyright-python) that downloads the Node-based checker | MIT (PyPI) | Fast and strict. The PyPI wrapper pulls Node at runtime; this is a supply-chain and offline consideration | H |
| **ty** (Astral) | 1.4.0 (2026-12-10), classifier "Production/Stable" | (no license expression on PyPI; **unverified**) | Rust type checker from the uv/ruff vendor. Worth evaluating; not recommended as the sole gate until its pydantic support is verified | M |
| **pytest** | 9.2.0 (2026-10-27) | MIT | Test runner | H |
| **pytest-cov** | 7.1.0 (2026-03-21) | MIT | Coverage (coverage.py) | H |
| **bandit** | 1.9.4 (2026-02-25) | Apache-2.0 | Security static analysis. Overlaps with ruff `S` rules; keep bandit in CI for its reporting and baseline | H |
| **pip-audit** | 2.10.1 (2026-06-10) | Apache-2.0 (classifier) | Vulnerability audit against PyPA advisory DB / OSV. Run it on the exported lock (`uv export --format requirements-txt` → `pip-audit -r`) | H |
| **pre-commit** | 4.7.0 (2026-10-12) | MIT | Git hooks: ruff, mypy, end-of-file fixers, etc. | H |

**Recommendation.**
- Build: `uv` with a committed `uv.lock`, hash-pinned. The LiteLLM 2026 compromises (see `api-gateways.md`) show why hash pinning matters.
- Style: `ruff check` + `ruff format`.
- Types: **mypy --strict** as the CI gate (Python-native, pydantic plugin, no Node). Pyright or ty as optional editor feedback.
- Tests: `pytest` + `pytest-cov`, with a coverage threshold.
- Security: `bandit` plus ruff `S` rules; `pip-audit` on every CI run and nightly.
- Hooks: `pre-commit` mirrors CI.
- Supply-chain check in `local-ai-infra doctor`: list unexpected `*.pth` and `sitecustomize.py` files in the target venv.

---

## 5. Markdown → PDF toolchain

| Tool | Version (date) | License | Capabilities relevant here | Conf. |
|---|---|---|---|---|
| **Pandoc** | 3.14 (2026-11-12) | GPL-2.0 (GitHub SPDX; upstream states GPL-2.0-or-later, **M**) | Best-in-class Markdown parser and AST: footnotes, tables, cross-refs via filters, Lua filters, templates. `--pdf-engine` accepts `pdflatex`, `lualatex`, `xelatex`, `latexmk`, `tectonic`, `wkhtmltopdf`, **`weasyprint`**, `pagedjs-cli`, `prince`, `context`, `groff`, `pdfroff`, `typst`. The default for LaTeX output is `pdflatex`; **for HTML output the default PDF engine is `weasyprint`**. Invoked as an external binary, so GPL does not affect the Python tool's license | H |
| **pypandoc** | 1.17 (2026-03-14) | MIT | Thin Python wrapper around the pandoc binary | H |
| **WeasyPrint** | 70.0 (2026-09-08) | BSD-3-Clause | HTML+CSS → PDF, pure Python plus Pango. **Paged media:** `@page` with `:left`/`:right`/`:first`/`:blank`, `:nth()`, margin boxes; named pages; **running headers** via `string-set`/`string()` and running elements; **page-based counters** (known limitations, upstream issue #93; `counter(page)`/`counter(pages)` work in practice but the page doesn't name them, **M**); **`target-counter(attr(href), page)`** for TOC page numbers; **PDF bookmarks** via `bookmark-level`/`bookmark-label`/`bookmark-state`, with h1–h6 bookmarked by default; footnotes. **PDF variants:** PDF/A (1b–4f), **PDF/UA-1, PDF/UA-2**, PDF/X; the docs warn the output is "not guaranteed to be valid", so validate externally (e.g. veraPDF). **Not supported:** `writing-mode`, `box-decoration-break: slice`, `color-mix()`, column/region breaks, `element()` `start` parameter | H |
| **ReportLab** | 5.1.3 (2026-12-01) | BSD (open-source toolkit; commercial "ReportLab PLUS" is separate, **M**) | Programmatic PDF canvas and Platypus layout. No Markdown or CSS input. Wrong abstraction for prose documentation; useful only for generated reports such as benchmark tables | H (version) |
| **Python-Markdown** | 3.11.4 (2026-11-25) | BSD-3-Clause | Extension-based Markdown (toc, tables, fenced_code, codehilite, attr_list). Not CommonMark-strict | H |
| **markdown-it-py** | 4.3.0 (2026-11-10) | MIT | CommonMark-compliant parser with plugins; an alternative pure-Python parser | H |
| **Pygments** | 2.21.0 (2026-08-17) | BSD-2-Clause | Syntax highlighting to HTML/CSS. Pandoc has its own highlighter (skylighting), so use one or the other | H |
| **mermaid-cli (`mmdc`)** | 12.2.0 (2026-11-02) | MIT | Renders `.mmd` to SVG/PNG/PDF. Needs **Node ≥22.13** and **puppeteer ^25**, which downloads a headless Chromium. Has known Linux sandbox issues (documented upstream). Official container images: `minlag/mermaid-cli`, `ghcr.io/mermaid-js/mermaid-cli/mermaid-cli` | H |

### 5.1 Recommended architecture

```
docs/*.md
  │  (1) diagrams: ```mermaid blocks extracted → mmdc in pinned container → SVG
  │      (content-hash cache; SVGs committed or cached so PDF builds need no Chromium)
  ▼
Pandoc 3.x  ──(Markdown → HTML5, custom template, Lua filters:
  │            mermaid→<img src=svg>, admonitions, cross-refs, TOC with <a href="#id">)
  ▼
HTML + print.css  (inspectable intermediate artifact; also published as web docs)
  │
  ▼
WeasyPrint (Python API or `--pdf-engine=weasyprint`)
  • @page margin boxes: running chapter title via string-set, "Page N of M"
  • TOC page numbers: a::after { content: leader('.') target-counter(attr(href), page) }
  • bookmarks: bookmark-level on h1–h3
  • optional --pdf-variant pdf/ua-1 (+ external veraPDF validation)
  ▼
local-ai-infra.pdf
```

**Rationale.**
- **Pandoc as the parser.** It is the most robust Markdown implementation (tables, footnotes, attributes, Lua filters), and it can still produce LaTeX or Typst if a different engine is needed later.
- **WeasyPrint as the renderer.** It is pure Python (BSD), has no TeX Live install (multiple GB), and uses CSS paged media. It covers every required feature: running headers, page counters, `target-counter` TOC page numbers, bookmarks, and PDF/UA tagging.
- **The HTML intermediate** doubles as the web version and makes layout bugs debuggable in a browser.
- **Mermaid isolated** behind a cached, containerized pre-render step. Chromium/puppeteer is the most fragile dependency, so it stays out of the critical PDF path, and CI renders only diagrams whose hash changed.
- **Highlighting:** Pandoc's built-in highlighter (`--highlight-style`) is the simplest choice. Use Pygments only if the project switches to the pure-Python path below.
- **Pure-Python fallback** (no Haskell binary): markdown-it-py or Python-Markdown + Pygments → HTML → WeasyPrint. It is less capable for cross-references and footnotes, but fully pip-installable.
- **Rejected:**
  - ReportLab: no Markdown or CSS input.
  - wkhtmltopdf: upstream unmaintained, **M**, not re-verified today.
  - A LaTeX engine as the default: heavy install, and the CSS theme would not be shared with the web docs.

---

## 6. Proposed dependency set (summary)

- **Runtime (core):** typer, rich, pydantic, pydantic-settings, httpx, structlog, psutil, prometheus-client, huggingface_hub (brings hf_xet).
- **Runtime extras:**
  - `[nvidia]`: nvidia-ml-py
  - `[amd]`: amdsmi (version matched to ROCm)
  - `[otel]`: opentelemetry-sdk and exporter
  - `[tui]`: textual
- **Dev:** uv, ruff, mypy, pytest, pytest-cov, bandit, pip-audit, pre-commit.
- **Docs:** pandoc (system binary, ≥3.x), weasyprint, mermaid-cli (container).

## 7. Unverified or open items

- `ty` license expression. ReportLab exact open-source vs PLUS split. Pandoc's precise "or-later" wording.
- WeasyPrint `counter(pages)` behavior with the issue #93 limitations: test in Phase 2.
- amdsmi Python ↔ ROCm library version pairing rules.
- huggingface_hub 2.x breaking changes relative to 1.x: not reviewed.

---

## Sources

All accessed 2026-12-15.

| Org | Title | URL | Type | Date |
|---|---|---|---|---|
| PyPI | JSON API (all package versions, licenses, Requires-Python in §1–§5) | https://pypi.org/pypi/<package>/json | Package index | per table |
| FastAPI org | typer | https://github.com/fastapi/typer | Repo | 2026-11-26 |
| Pallets | click | https://github.com/pallets/click | Repo | 2026-11-06 |
| Textualize | rich / textual | https://github.com/Textualize/rich , https://github.com/Textualize/textual | Repo | 2026-04-12 / 2026-06-30 |
| Pydantic | pydantic / pydantic-settings | https://pypi.org/project/pydantic/ , https://pypi.org/project/pydantic-settings/ | Package index | 2026-11-19 / 2026-12-03 |
| Encode | httpx | https://github.com/encode/httpx | Repo | 2026-11-26 |
| G. Rodola | psutil | https://github.com/giampaolo/psutil | Repo | 2026-01-28 |
| NVIDIA | nvidia-ml-py (wheel contents: pynvml.py) | https://pypi.org/project/nvidia-ml-py/ | Package index | 2026-12-10 |
| pynvml project | pynvml (deprecation notice) | https://pypi.org/project/pynvml/ | Package index | 2025-09-05 |
| AMD | amdsmi | https://pypi.org/project/amdsmi/ ; https://rocm.docs.amd.com/projects/amdsmi/en/latest/ | Package index / docs | 2026-11-17 |
| Hugging Face | Download files from the Hub (v2.7.0) | https://huggingface.co/docs/huggingface_hub/guides/download | Official docs | 2026-12-10 |
| Hugging Face | hf_xet / hf_transfer | https://pypi.org/project/hf-xet/ , https://pypi.org/project/hf-transfer/ | Package index | 2026-12-08 / 2025-01-07 |
| H. Schlawack | structlog | https://github.com/hynek/structlog | Repo | 2026-06-06 |
| Astral | uv / ruff / ty | https://github.com/astral-sh/uv , https://github.com/astral-sh/ruff , https://pypi.org/project/ty/ | Repo / index | 2026-12-12 / 2026-12-10 / 2026-12-10 |
| Python | mypy | https://github.com/python/mypy | Repo | 2026-10-28 |
| Microsoft | pyright releases | https://github.com/microsoft/pyright/releases | GitHub releases | 2026-11-18 |
| R. Craigie | pyright-python (PyPI wrapper) | https://github.com/RobertCraigie/pyright-python | Repo | 2026-09-10 |
| pytest-dev | pytest / pytest-cov | https://pypi.org/project/pytest/ , https://pypi.org/project/pytest-cov/ | Package index | 2026-10-27 / 2026-03-21 |
| PyCQA | bandit | https://github.com/PyCQA/bandit | Repo | 2026-02-25 |
| PyPA | pip-audit | https://github.com/pypa/pip-audit | Repo | 2026-06-10 |
| pre-commit | pre-commit | https://pypi.org/project/pre-commit/ | Package index | 2026-10-12 |
| J. MacFarlane | Pandoc User's Guide (`--pdf-engine`) | https://pandoc.org/MANUAL.html | Official docs | n/a |
| J. MacFarlane | pandoc releases | https://github.com/jgm/pandoc/releases | GitHub releases | 2026-11-12 |
| CourtBouillon | WeasyPrint 70.0 API reference / supported features | https://doc.courtbouillon.org/weasyprint/stable/api_reference.html | Official docs | 2026-09-08 |
| ReportLab | reportlab | https://pypi.org/project/reportlab/ | Package index | 2026-12-01 |
| Python-Markdown | markdown | https://pypi.org/project/Markdown/ | Package index | 2026-11-25 |
| Executable Books | markdown-it-py | https://pypi.org/project/markdown-it-py/ | Package index | 2026-11-10 |
| Pygments | pygments | https://pypi.org/project/Pygments/ | Package index | 2026-08-17 |
| Mermaid | mermaid-cli (README, package.json) | https://github.com/mermaid-js/mermaid-cli | Repo | 2026-11-02 |
