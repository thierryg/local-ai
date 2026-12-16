# Manuals (PDF)

These are PDF versions of the guides built into the web UIs. They are generated from the guide
sources, which stay the single source of truth:

- **Admin manual**: the console's admin guide (`/admin/guide`), from
  `src/local_ai_infra/webadmin/guide/`.
- **User manual**: the web chat's user guide (`/_auth/guide`), from
  `src/local_ai_infra/webchat/guide/`.

| Manual | English | Other languages |
|---|---|---|
| Admin manual | [local-ai-admin-manual-en.pdf](local-ai-admin-manual-en.pdf) | [Français](local-ai-admin-manual-fr.pdf) |
| User manual | [local-ai-user-manual-en.pdf](local-ai-user-manual-en.pdf) | [Français](local-ai-user-manual-fr.pdf) · [Español](local-ai-user-manual-es.pdf) · [Português](local-ai-user-manual-pt.pdf) · [Italiano](local-ai-user-manual-it.pdf) · [Nederlands](local-ai-user-manual-nl.pdf) · [Deutsch](local-ai-user-manual-de.pdf) · [繁體中文](local-ai-user-manual-zh-Hant.pdf) · [Русский](local-ai-user-manual-ru.pdf) · [日本語](local-ai-user-manual-ja.pdf) · [한국어](local-ai-user-manual-ko.pdf) · [Bahasa Indonesia](local-ai-user-manual-id.pdf) |

Pages that have no translation yet appear in English, as they do in the web UIs. When this
happens, the cover says so.

The web chat shows a section such as two-factor authentication or personal API tokens only
when that feature is enabled on the server. The user manual keeps every such section and
frames it with a note that names the feature it depends on.

## Regenerate

```sh
make docs-pdf                                                  # every PDF, documentation included
.venv/bin/python scripts/docs_to_pdf.py manuals                # all manuals
.venv/bin/python scripts/docs_to_pdf.py manuals --kind user --lang ja
.venv/bin/python scripts/docs_to_pdf.py manuals --check        # links and anchors only
```

Installation, engine choice and troubleshooting are covered in
[documentation-pdf.md](../development/documentation-pdf.md).
