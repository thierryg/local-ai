# Vendored SBOM schemas

Used offline by the tests and by `local-ai security` to validate the SBOMs it writes. Do not edit these files.

| File | Origin | License |
|---|---|---|
| `bom-1.7.schema.json` | https://cyclonedx.org/schema/bom-1.7.schema.json (CycloneDX 1.7, spec release 1.7.2) | Apache-2.0 (`LICENSE-CycloneDX`) |
| `spdx.schema.json` | https://cyclonedx.org/schema/spdx.schema.json (SPDX license ID list used by CycloneDX) | Apache-2.0 (`LICENSE-CycloneDX`) |
| `jsf-0.82.schema.json` | https://cyclonedx.org/schema/jsf-0.82.schema.json | Apache-2.0 (`LICENSE-CycloneDX`) |
| `cryptography-defs.schema.json` | https://cyclonedx.org/schema/cryptography-defs.schema.json | Apache-2.0 (`LICENSE-CycloneDX`) |
| `spdx-2.3.schema.json` | https://github.com/spdx/spdx-spec, branch `support/2.3`, `schemas/spdx-schema.json` | CC-BY-3.0. This comes from the spdx-spec repository license; the file has no header of its own. |

All of these files were downloaded on 2026-12-15. To update them, download them again from the same URLs and run `pytest tests/unit/security`.
