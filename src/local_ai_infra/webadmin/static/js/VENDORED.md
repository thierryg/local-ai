# Vendored front-end assets

| File | Project | Version | License | Source | Integrity |
|---|---|---|---|---|---|
| `htmx.min.js` | htmx (bigskysoftware/htmx) | 2.0.11 (2026-11-01) | 0BSD (`htmx.LICENSE`) | npm `htmx.org@2.0.11` tarball `dist/htmx.min.js` | file `sha384-2OatzQy1H+Zd/IIrjr1TcuDGqLXeHhbooAyJY1KdQMKnr4LZ22k31GBLdYKHmVjg` (SRI in `base.html`); tarball `sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==` matched the npm registry `dist.integrity` |

Verified 2026-12-15. The 2.0.x line is used rather than 4.0.x (released 2026-08) because
the 2.x attribute semantics are the ones the templates rely on; 2.0.x still receives
maintenance releases. Upgrade procedure: download the tarball, check `dist.integrity`,
copy `dist/htmx.min.js`, update the SRI hash in `templates/base.html`, this table and
`config/web-versions.toml`; `tests/unit/webadmin/test_assets.py` re-checks the hash.

## Pico.css (stylesheets)

| File | Project | Version | License | Source | Integrity |
|---|---|---|---|---|---|
| `../css/pico.min.css` and `webchat/static/pico.min.css` (identical) | Pico CSS (picocss/pico) | 2.1.1 (2025-03-15) | MIT (`pico.LICENSE.md` next to each copy) | npm `@picocss/pico@2.1.1` tarball `css/pico.min.css` | file SHA-256 `fbc9a63fc9fc9f72d12fd7fc9806e11fa9f77ae4f9cad146b27003a1119ba3db` (pinned in `config/web-versions.toml`); tarball `sha512-kIDugA7Ps4U+2BHxiNHmvgPIQDWPDU4IeU6TNRdvXQM1uZX+FibqDQT2xUOnnO2yq/LUHcwnGlu1hvf4KfXnMg==` matched the npm registry `dist.integrity` |

Verified 2026-12-16. The class-based build is used (not `pico.classless`): the templates
keep their classes, and the classless build would force a centered container on every
`<body>` child. Pico's icons (`--pico-icon-*`) are `data:` URIs, refused by the CSP; the
same Feather drawings are served as `css/icons/pico-*.svg` (and `webchat/static/icons/`),
wired by `lai-theme.css`. Upgrade procedure: download the tarball, check `dist.integrity`,
copy `css/pico.min.css` to both places, update the SHA-256 in `config/web-versions.toml`
and this table; `tests/unit/webadmin/test_assets.py` re-checks the hash, that both copies
are identical and that every Pico `data:` icon is redefined.

No asset is loaded from a CDN at runtime (offline servers).
