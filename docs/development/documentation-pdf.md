# Documentation to PDF

`scripts/docs_to_pdf.py` converts the Markdown documentation into one PDF,
[`docs/local-ai-documentation.pdf`](../local-ai-documentation.pdf). It also converts the guides
built into the web console and the web chat into the admin and user manuals in
[`docs/manuals/`](../manuals/README.md), and the AI chapters into a thematic book,
[`docs/local-ai-ai-knowledge.pdf`](../local-ai-ai-knowledge.pdf). `make docs-pdf` builds all
of them.

| Output | Source | Languages |
|---|---|---|
| `docs/local-ai-documentation.pdf` | `README.md`, `docs/**/*.md`, `CONTRIBUTING.md`, in the order of `docs/pdf-order.txt` | English |
| `docs/local-ai-ai-knowledge.pdf` | The AI knowledge book: how LLMs, VLMs and other models work, agents and their protocols, classical ML, the ecosystem; the files placed by `docs/pdf-knowledge.txt` | English |
| `docs/manuals/local-ai-admin-manual-<lang>.pdf` | `src/local_ai_infra/webadmin/guide/` (`/admin/guide` in the console) | en, fr |
| `docs/manuals/local-ai-user-manual-<lang>.pdf` | `src/local_ai_infra/webchat/guide/` (`/_auth/guide` in the chat) | en, fr, es, pt, it, nl, de, zh-Hant, ru, ja, ko, id |

The PDFs are committed, so readers do not need the toolchain. Regenerate them after you change
the documentation or a guide. The cover shows the commit the PDFs were built from.

## 1. Install

The converter is a development tool. Its Python dependencies are in the optional `docs`
extra, which pins exact versions. They never become dependencies of the server.

```sh
uv pip install -p .venv -e '.[web,docs]'      # web: the manuals reuse the guides' modules
```

### 1.1 PDF engine: WeasyPrint (primary)

WeasyPrint is a Python package (BSD-3-Clause), but it needs the **Pango** system library.
The fonts listed below cover Latin, Cyrillic and CJK text: the user manual is translated into
Chinese, Japanese, Korean and Russian.

| Distribution | Command |
|---|---|
| Debian, Ubuntu | `sudo apt install libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-noto-cjk fonts-liberation fonts-dejavu-core` |
| Fedora, RHEL, Rocky, Alma | `sudo dnf install pango harfbuzz google-noto-sans-cjk-fonts liberation-sans-fonts dejavu-sans-mono-fonts` |
| Arch Linux | `sudo pacman -S pango harfbuzz noto-fonts-cjk ttf-liberation ttf-dejavu` |
| openSUSE | `sudo zypper install libpango-1_0-0 libharfbuzz-subset0 noto-sans-cjk-fonts liberation-fonts dejavu-fonts` |

### 1.2 Fallback engine: headless Chromium

If WeasyPrint cannot be imported (the package or Pango is missing), the converter prints Chrome
or Chromium to PDF instead (`google-chrome`, `chromium`, `chromium-browser`, or the binary
that `$CHROME` names). The fallback output has PDF bookmarks and page numbers in the footer.
It has no page numbers in the table of contents and no chapter title in the page header,
because Chromium supports neither `target-counter()` nor `string-set`. To force an engine,
use `--engine weasyprint|chromium`.

### 1.3 Mermaid diagrams: mermaid-cli (optional)

Mermaid diagrams are rendered to PNG by
[mermaid-cli](https://github.com/mermaid-js/mermaid-cli) (`mmdc`), a Node.js tool that drives
a Chromium-family browser. The converter looks for `mmdc` in this order: `--mmdc`, `$MMDC`,
`PATH`, then the per-user install below. That install pins the version and skips puppeteer's
browser download, so the system Chrome or Chromium is used:

```sh
mkdir -p ~/.local/share/local-ai-infra/mermaid-cli
cd ~/.local/share/local-ai-infra/mermaid-cli
PUPPETEER_SKIP_DOWNLOAD=1 npm install --prefix . --ignore-scripts --save-exact \
    @mermaid-js/mermaid-cli@12.2.0
```

`node` comes from `$NODE`, from `PATH`, or from the newest `~/.nvm` version, so `make` works
without loading nvm. mermaid-cli 12 declares Node.js 22 or later. It was tested with Node.js
20.20. The browser comes from `$PUPPETEER_EXECUTABLE_PATH`, `$CHROME`, or `PATH`. Snap
packages are tried last.

Without mermaid-cli, or with `--no-mermaid`, each diagram is printed as its Mermaid source with
a note. A diagram that mermaid-cli rejects falls back the same way, and the build continues.

## 2. Use

```sh
make docs-pdf                                     # documentation PDF, AI knowledge book, all manuals
make docs-check                                   # links and anchors only (CI), no rendering

.venv/bin/python scripts/docs_to_pdf.py                       # documentation PDF only
.venv/bin/python scripts/docs_to_pdf.py --check               # check it
.venv/bin/python scripts/docs_to_pdf.py --include 'architecture/*' --output /tmp/arch.pdf
.venv/bin/python scripts/docs_to_pdf.py --exclude 'research/*' --title "Operator handbook"
.venv/bin/python scripts/docs_to_pdf.py knowledge                 # AI knowledge book only
.venv/bin/python scripts/docs_to_pdf.py manuals --kind user --lang ja --lang ko
.venv/bin/python scripts/docs_to_pdf.py all --no-mermaid
```

| Option | Effect |
|---|---|
| `--docs DIR` | Documentation folder (default `docs`) |
| `--output FILE` | Documentation PDF (default `<docs>/local-ai-documentation.pdf`) |
| `--include GLOB`, `--exclude GLOB` | Filter files, relative to `--docs`; repeatable |
| `--title TEXT` | Cover title and page header |
| `--no-mermaid` | Print diagrams as source; do not run mermaid-cli |
| `--check` | Validate links, anchors, images and the order file; render nothing; exit 1 on problems |
| `--engine auto\|weasyprint\|chromium` | PDF engine (default: WeasyPrint, else Chromium) |
| `--mmdc PATH` | mermaid-cli executable |
| `knowledge --output FILE` | AI knowledge book (default `<docs>/local-ai-ai-knowledge.pdf`) |
| `manuals --kind admin\|user --lang CODE --output-dir DIR` | Manuals to build (default: all kinds and languages, `<docs>/manuals`) |

Exit status: `0` on success, `1` when `--check` finds problems, `2` when no engine is
available or the usage is invalid. A normal build reports broken links as warnings and still
writes the PDF.

For a reproducible build, set `SOURCE_DATE_EPOCH`. The cover date and the PDF metadata then
use that date, and the PDF identifier is a hash of the content:

```sh
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) make docs-pdf
```

## 3. What goes into the documentation PDF

[`docs/pdf-order.txt`](../pdf-order.txt) sets the parts and the order. Its format is
documented at the top of the file. Without that file, the converter follows the docs index
(`docs/index.md` or `docs/README.md`): first the files in the order of their links, then the
other folders, each folder's `README.md` first. A Markdown file that the order file does not
place is still included under "Other documents", and `--check` reports it.

Decisions:

- `README.md` (project introduction) and `CONTRIBUTING.md` are included. `PROGRESS.md` is
  not: it is a status journal that changes every day. Links to it, and to source or
  configuration files, are printed as plain text. The PDF carries no repository URL, so
  they cannot be links.
- The AI primer (`docs/concepts/`) comes right after the introduction. Its glossary is the
  last part, as an appendix.
- `docs/manuals/` is excluded. The manuals are separate PDFs.

### 3.1 The AI knowledge book

[`docs/pdf-knowledge.txt`](../pdf-knowledge.txt) selects and orders the chapters of
`docs/local-ai-ai-knowledge.pdf` with the same syntax, in **strict** mode: only the files it
places are in the book (there is no "Other documents" part), and a missing order file is an
error. It gathers the knowledge about how models work, spread over `docs/concepts/`,
`docs/research/` (model families, runtimes, GPU stacks, agent protocols, licenses, AI
security), `docs/models/catalog.md` (memory estimates) and two administration pages
(performance tuning, LoRA adapters). Links to pages outside the book are printed as text.
When you write a new chapter about AI itself (not about operating the product), add it to
both order files.

## 4. How the PDF is built

| Feature | Implementation |
|---|---|
| Markdown | markdown-it-py: CommonMark with GFM tables and strikethrough |
| Raw HTML | Disabled: a tag in Markdown is printed as text, never interpreted |
| Cover | Title, version (`local_ai_infra.__version__`), date, git commit (`+ local changes` when tracked files differ) |
| Table of contents | Parts and documents (manuals: chapters and sections), with page numbers |
| Bookmarks | Parts > documents > `##` > `###` (manuals: chapters > `##` > `###`) |
| Header and footer | Chapter title, PDF title, `page / pages` |
| Internal links | `file.md`, `file.md#anchor`, `#anchor` and `folder/` rewritten to PDF destinations; anchors follow GitHub's slug rules (Unicode letters kept, `-1` suffixes for duplicates) |
| External links | `http`, `https` and `mailto` links stay clickable. Nothing is fetched |
| Code | Monospaced, wrapped (`pre-wrap`, breaks anywhere), Pygments colors |
| Tables | Repeated header row. Tables of 5 or more columns use a smaller font, 8 or more a smaller one again. Cells wrap |
| Admonitions | GitHub alerts (`> [!NOTE]`, `[!WARNING]`...) and blockquotes |
| Images | Only files under `docs/`. Remote images are never fetched; `--check` reports them |
| Fonts | Liberation Sans or DejaVu, plus Noto Sans CJK (JP, KR or TC, depending on the language) |

**Offline by design.** WeasyPrint's URL fetcher only accepts `file:` URLs under the
documentation folder (manuals: the guide folder) and the diagram cache. Chromium (the fallback
engine, and the browser mermaid-cli drives) runs behind a dead proxy (`127.0.0.1:9`). The
build fetches nothing from the network, so it is reproducible and works offline.

Diagram PNGs are cached under `~/.cache/local-ai-infra/docs-pdf/mermaid/`, keyed by a hash of
the source, the mermaid-cli version and the settings. Only new or changed diagrams are
rendered again. A failed batch is split in half until the broken diagram is isolated.

### 4.1 Manuals

The manuals read the guide files where they live. No text is copied into `docs/`. They follow
the web UIs: the chapter order of the admin guide is `webadmin/guide_view.SECTIONS`, the user
guide is `webchat/guide.guide_files()` (file name order), and a page without a translation
falls back to English, with the console's notice on the cover. Heading anchors use the
guides' own rules (`core/markdown.slugify` and `{#id}`), so `#anchor` and
`/admin/guide/<section>` links become PDF links. Other server paths (`/_auth/account`) are
printed as text.

The web chat shows a conditional block (`<!-- if mfa -->` ... `<!-- endif -->`) only when
the server has that feature enabled. A manual has to describe every configuration, so it
keeps **every** block. Each block gets a side bar and a note that names the feature, for
example *Two-factor authentication (Enabled)*. The note is translated when the i18n catalogs
have the words. The cover title is translated from the existing `Admin guide` message. The
user manual has no matching message, so its title stays "User manual", followed by the native
language name. No catalog entry was added.

## 5. Code and tests

The logic lives in `src/local_ai_infra/docs_pdf/`. It is not called by the server; it sits in
the package so that `make lint` (ruff, mypy strict) covers it and so it can import the
guides' ordering and the i18n catalogs. `scripts/docs_to_pdf.py` is a thin wrapper.
WeasyPrint and pypdf are imported only when needed.

`tests/unit/docs_pdf/test_docs_to_pdf.py` covers ordering, slugs, link rewriting, HTML
escaping, the Mermaid fallback and batching, tables and code, the engine choice and error
message, the fetcher scope, manual ordering and conditions, and the packaged guides' links. It
also renders a small three-document book with WeasyPrint and checks it with pypdf (page count,
outline, CJK and Cyrillic text). That test is skipped when the `docs` extra is not installed.

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| `No PDF engine is available` | Install the `docs` extra and Pango (section 1.1), or a Chromium |
| `WeasyPrint cannot load its system libraries` | Pango is missing (section 1.1) |
| Warning `HarfBuzz-Subset will be required` | Install `libharfbuzz-subset0` (Debian/Ubuntu) or `harfbuzz` |
| Diagrams printed as source with "mermaid-cli (mmdc) not found" | Install mermaid-cli (section 1.3) or set `MMDC` |
| "no Chromium-family browser found" | Install Chrome or Chromium, or set `CHROME` |
| `Could not find chrome-headless-shell` from mermaid-cli | You ran `mmdc` yourself without `-p`. The converter writes the puppeteer configuration that points it at the system browser |
| One diagram printed as source with "mermaid-cli: Parse error" | Fix the diagram. The note quotes mermaid's error |
| Boxes instead of CJK characters | Install the Noto CJK fonts (section 1.1), then run `fc-cache -f` |
| `X is not placed by pdf-order.txt` | Add the new document to `docs/pdf-order.txt` |
| Snap Chromium cannot open the page | Use a non-snap Chrome or Chromium (`CHROME=/usr/bin/google-chrome`) |
| First build is slow | Every diagram is rendered once (a few minutes). Later builds use the cache |
