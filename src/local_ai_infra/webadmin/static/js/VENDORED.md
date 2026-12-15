# Vendored front-end assets

| File | Project | Version | License | Source | Integrity |
|---|---|---|---|---|---|
| `htmx.min.js` | htmx (bigskysoftware/htmx) | 2.0.11 (2026-11-01) | 0BSD (`htmx.LICENSE`) | npm `htmx.org@2.0.11` tarball `dist/htmx.min.js` | file `sha384-2OatzQy1H+Zd/IIrjr1TcuDGqLXeHhbooAyJY1KdQMKnr4LZ22k31GBLdYKHmVjg` (SRI in `base.html`); tarball `sha512-Thx/WtpeOQqSrqBCw/A1cwGJGg4UrVa3+sW0GmrM3p4gJgO89ecH4qtbnyzDDWFvBTqjnIMCgELTNt636dtamA==` matched the npm registry `dist.integrity` |

Verified 2026-12-15. The 2.0.x line is used rather than 4.0.x (released 2026-08) because
the 2.x attribute semantics are the ones the templates rely on; 2.0.x still receives
maintenance releases. Upgrade procedure: download the tarball, check `dist.integrity`,
copy `dist/htmx.min.js`, update the SRI hash in `templates/base.html`, this table and
`config/web-versions.toml`; `tests/unit/webadmin/test_assets.py` re-checks the hash.

No asset is loaded from a CDN at runtime (offline servers).
