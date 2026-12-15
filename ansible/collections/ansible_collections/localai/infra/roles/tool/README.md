# Role `localai.infra.tool`

Python >= 3.11 (distribution or uv), virtual environment and the local-ai-infra wheel.

Generated from `meta/argument_specs.yml` by `tests/iac/gen_vars_doc.py`; Ansible validates
these arguments before the role runs. Shared variables (paths, runtimes, models, web,
tuning) belong to the `common` role. Full guide: `docs/deployment/ansible.md`.

## `tool`

Install the local-ai CLI in its own virtual environment

| Variable | Type | Default | Description |
|---|---|---|---|
| `localai_python_provider` | str (`distro`, `uv`) | `distro` | Source of the Python >= 3.11 interpreter (distribution packages or a pinned uv release). |
| `localai_python_min_version` | str | `'3.11'` | Minimum interpreter version (pyproject requires-python). |
| `localai_uv_version` | str | see defaults/main.yml | uv release used by the uv provider. |
| `localai_uv_sha256` | dict | see defaults/main.yml | sha256 of the uv tarball per architecture (x86_64, aarch64). |
| `localai_uv_url` | str | see defaults/main.yml | Download URL of the uv tarball. |
| `localai_uv_python_version` | str | `'3.12'` | Interpreter version installed by uv. |
| `localai_tool_source` | str (`local`, `url`, `index`) | `local` | Wheel built on the controller, pinned artifact URL (sha256 mandatory), or package index. |
| `localai_tool_wheel_path` | path | `''` | Controller path of the wheel (source local; `uv build --wheel`). |
| `localai_tool_wheel_url` | str | `''` | Artifact URL of the wheel (source url). |
| `localai_tool_wheel_sha256` | str | `''` | Expected sha256 of the wheel (mandatory for url, optional for local). |
| `localai_tool_version` | str | `''` | Expected `local-ai --version`; mandatory for source index. |
| `localai_tool_extras` | list[str] (`web`, `nvidia`) | `[web]` | Optional features installed with the wheel (web console, NVIDIA NVML). |
| `localai_pip_extra_args` | list[str] | `[]` | Extra pip arguments (e.g. --no-index --find-links DIR for air-gapped hosts). |
| `localai_pip_constraints` | str | `''` | Constraints file on the host (hash-pinned dependency set). |
| `localai_tool_cli_symlink` | str | `/usr/local/bin/local-ai` | Symlink to the CLI in PATH; empty disables it. |
