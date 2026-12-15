# Runtime administration

local-ai manages three inference runtimes (decision D-01): **llama.cpp** (reference engine),
**vLLM** (NVIDIA production throughput) and **Ollama** (hardened compatibility target). All
of them listen on **loopback only** (decision D-02); clients reach them through the
authenticated API front. Versions and digests are pinned in `config/runtime-versions.toml`
(verified 2026-12-15; sources: `docs/research/runtimes.md`, `docs/research/ai-security.md`).

```bash
local-ai runtime list                     # supported runtimes + detected status
local-ai runtime status llama.cpp         # unit, port, health (exit 14 if degraded)
sudo local-ai runtime restart llama.cpp   # start | stop | restart
local-ai runtime logs llama.cpp -n 500    # journalctl of the runtime unit(s)
```

## Summary

| | llama.cpp | vLLM | Ollama |
|---|---|---|---|
| Install method | Official GitHub release tarball, SHA-256 pinned | Official container image, pinned by digest | Not installed by local-ai (detect + harden) |
| Pinned / minimum version | 1.1.1 (build b12977) / 1.0.0 | 0.35.0 / 0.35.0 | latest seen 0.40.22 / **0.35.0** |
| Unit(s) | `local-ai-llama.service` | `local-ai-vllm-<model>.service` (one per model) | `ollama.service` + drop-in `50-local-ai.conf` |
| Port | 127.0.0.1:9931 | 127.0.0.1:8000, 8001, ... | 127.0.0.1:11434 |
| Auth | `--api-key-file` via `LoadCredential=` | `VLLM_API_KEY` (env file 0600) | none (front only) |
| Health | `/health` (503 while loading) | `/health` | `/api/version` |
| Metrics | `/metrics` (`--metrics`; router mode needs `?model=`) | `/metrics` | none (proxy-side exporter) |
| Models | GGUF, router mode (several models, LRU) | safetensors etc., one model per process | Ollama store (`ollama pull`) |

## llama.cpp (`llama-server`, router mode)

**Install.** The release asset matching the CPU architecture and the backend is downloaded
from `https://github.com/ggml-org/llama.cpp/releases/download/<build>/<asset>`. The semver
release v1.1.1 carries no binaries itself; its `nightly-tag.txt` names build `b12977` (same
commit `1579b025`), whose assets are pinned with their SHA-256 (GitHub API `assets[].digest`).
Backend: `runtimes.llama_cpp.backend` (`auto` picks cuda > rocm > vulkan > cpu from the device
nodes present). Pinned assets: x86_64 cpu/cuda/vulkan/rocm/sycl, aarch64 cpu/cuda/vulkan.
CUDA builds also install the `cudart-*` archive, merged next to `llama-server` (RUNPATH
`$ORIGIN`). Archives are extracted with Python's `tarfile` *data* filter (no absolute paths,
no `..`, no device files, no links escaping the tree).

```
/opt/local-ai/llama.cpp/1.1.1-cpu/          release (+ .local-ai-release.json)
/opt/local-ai/llama.cpp/current -> 1.1.1-cpu
/etc/local-ai/llama.cpp/models.ini          router presets (0640)
/var/lib/local-ai/runtime-cache/llama.cpp/  writable working directory
```

Upstream binaries are built on Ubuntu runners. On EL9/EL10, SUSE and Arch they rely on glibc
backward compatibility of the host, which has not been verified on every Tier 1/2 target;
integration tests (Phase 5) cover it.

**Configuration.** Router mode: the server starts without a model and spawns one child per
model listed in `--models-preset` (one INI section per API model name: `model`, optional
`mmproj`, `ctx-size`), with `--models-max` (setting `runtimes.llama_cpp.models_max`, default 4,
LRU). Additional flags: `runtimes.llama_cpp.extra_args`, checked against an allowlist
(context size, GPU layers, threads, batch sizes, KV cache types, flash attention, split mode,
memory margin...). Flags changing the binding, the authentication, RPC offload or the web UI
are refused. The tuning profile chosen at install time adds its arguments and environment the
same way.

**Unit.** `ExecStart=/opt/local-ai/llama.cpp/current/llama-server --host 127.0.0.1 --port 9931
--metrics --no-webui --models-preset ... --models-max N --api-key-file %d/api-key`. The token
file `/etc/local-ai/tokens/api.token` stays `0600 root`; `LoadCredential=api-key:...` gives
the service a private copy in `$CREDENTIALS_DIRECTORY` (`%d`). `--api-key-file` was confirmed
present in the v1.1.1 build by inspecting its libraries.

**Hardening** (ai-security.md §7.5; check with `systemd-analyze security local-ai-llama.service`):
`User=local-ai`, `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`,
`DevicePolicy=closed` + `DeviceAllow=` for the detected GPU nodes only (NVIDIA:
`/dev/nvidiactl`, `/dev/nvidia[0-9]*`, `/dev/nvidia-uvm*`, `/dev/nvidia-modeset`,
`/dev/nvidia-caps/*`; ROCm: `/dev/kfd` + `/dev/dri/renderD*`; Vulkan/SYCL: `/dev/dri/renderD*`
with `SupplementaryGroups=render video`), `ReadOnlyPaths=/var/lib/local-ai/models`,
`ReadWritePaths=` the cache only, kernel/cgroup/clock/hostname protection, `RestrictNamespaces`,
`RestrictSUIDSGID`, `LockPersonality`, `RestrictRealtime`, `RestrictAddressFamilies=AF_UNIX
AF_INET AF_INET6`, `IPAddressDeny=any` + `IPAddressAllow=localhost` (no egress),
`SystemCallFilter=@system-service ~@mount @swap @reboot @raw-io @debug @obsolete`, empty
capability sets, `UMask=0077`, `TasksMax=512`. `MemoryDenyWriteExecute` is not set (breaks
GPU JIT). The `rpc-server` binary is never started (CVE-2026-34159).

**Upgrade.** Update `version`, `build`, `commit` and the asset digests in
`config/runtime-versions.toml` (GitHub API `releases/tags/v<version>` then
`releases/tags/<build>`), then `sudo local-ai install`. The new release is extracted beside the
old one and `current` is switched atomically; the unit restarts. If verification fails, the
installer points `current` back to the previous release.

**Uninstall.** The unit and presets are removed by `local-ai rollback <op-id>` of the
installation, or manually (`systemctl disable --now local-ai-llama.service`, remove the unit,
`daemon-reload`). Release directories under `/opt/local-ai/llama.cpp/` are kept for a
possible switch back; remove them when no longer needed.

## vLLM (container)

**Install.** NVIDIA hosts only: the ROCm image is not pinned, so AMD hosts are refused rather
than guessed. Engine: Podman (preferred) or Docker. With Podman, the NVIDIA CDI spec
(`/var/run/cdi/nvidia.yaml`, written by `nvidia-cdi-refresh` since NVIDIA Container Toolkit
1.18) is required. The image `docker.io/vllm/vllm-openai` v0.35.0 is pulled **by digest**
(`sha256:626d4b15...`, multi-arch manifest list from the Docker Hub API); a tag-only pull
requires `--allow-unverified-download`. Images are never removed by a rollback.

**Configuration and units.** One unit and one container per model (vLLM serves one base model
per process). Model *n* gets port `runtimes.vllm.port + n`. Container options: `--read-only`,
`--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--pids-limit`, tmpfs for `/tmp` and
caches, model directory mounted `:ro`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, usage
statistics disabled, GPU via CDI (`--device nvidia.com/gpu=all`) or `--gpus=all` (Docker),
`--publish=127.0.0.1:<port>:8000`. Inside its own network namespace vLLM listens on 0.0.0.0,
reachable only through that loopback publication. `--trust-remote-code` is never passed
(D-09); `extra_args` are checked against an allowlist. The token reaches vLLM as
`VLLM_API_KEY` from `/etc/local-ai/tokens/vllm.env` (0600 root, read by the engine CLI).
State: `/var/lib/local-ai/runtimes/vllm.json` (units, ports, models).

**Upgrade.** Update `version` and `digest` in the pin file, then `sudo local-ai install
--runtime vllm`: the new image is pulled and the units restart.

**Uninstall.** `systemctl disable --now local-ai-vllm-<model>.service` for each unit, remove the
unit files and the env file, `daemon-reload`; or roll back the installation operation.

## Ollama (existing installation, hardened)

**Install.** local-ai **never runs** the upstream `curl ... | sh` script. Install Ollama
yourself, from the distribution package when it is recent enough, or from the release tarball
on GitHub after checking its SHA-256 against the release page, with the upstream
`ollama.service` unit. `install_method: official-script` is refused with these instructions;
`container` is not implemented. The detected version must be ≥ **0.35.0**
(CVE-2026-103663, `/api/pull` path traversal → root RCE); `security.enforce_min_versions:
false` downgrades the refusal to a warning.

**Hardening drop-in** `/etc/systemd/system/ollama.service.d/50-local-ai.conf` (a distinct name,
so `systemctl edit ollama` / `override.conf` stays yours):

```ini
[Service]
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_ORIGINS=http://127.0.0.1:11434,http://localhost:11434"
Environment="OLLAMA_KEEP_ALIVE=5m"          # runtimes.ollama.keep_alive
Environment="OLLAMA_MAX_LOADED_MODELS=2"    # runtimes.ollama.max_loaded_models
Environment="OLLAMA_NO_CLOUD=1"             # no remote inference / web search
NoNewPrivileges=yes
PrivateTmp=yes
ProtectKernelTunables=yes ...
```

Tuning-profile variables (for example `OLLAMA_FLASH_ATTENTION`, `OLLAMA_KV_CACHE_TYPE`,
`OLLAMA_NUM_PARALLEL`) are appended; `OLLAMA_HOST`, `OLLAMA_ORIGINS` and `OLLAMA_NO_CLOUD` can
never be overridden by a profile. Ollama has **no authentication and no `/metrics`**: it is
reachable only through the API front, and its metrics come from the proxy-side exporter.

**Upgrade.** Upgrade Ollama with the method you installed it with, then `sudo local-ai install
--runtime ollama` to re-check the version and the drop-in.

**Uninstall (hardening only).** Remove the drop-in, `systemctl daemon-reload`, `systemctl
try-restart ollama`. Ollama itself is left in place.

## Version policy

`min_version` values are security floors (ai-security.md §5, §7.4) and are enforced at
installation; `local-ai runtime list` shows installed and minimum versions side by side. Every
pin change must update the verification date and source comments in
`config/runtime-versions.toml`, and re-run the API/metrics conformance tests, because endpoint
sets changed significantly during 2026 (runtimes.md §18.3).
