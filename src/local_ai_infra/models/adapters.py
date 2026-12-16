"""LoRA adapters ("fine-tuning" in an inference server): registry, checks, serving plan.

Training is out of scope (docs/concepts/training-and-fine-tuning.md): an adapter trained
elsewhere is brought in, verified and served on top of an installed base model.

* **Registry**: ``models.adapters`` of ``config.yaml`` (:class:`AdapterSettings`), so an
  adapter change goes through the safe-apply workflow (diff, transaction, restart, health
  check, rollback, history, IaC markers) like every other console change.
* **Files**: a directory (PEFT: ``adapter_config.json`` + ``adapter_model.safetensors``,
  served by vLLM) or a GGUF LoRA file (llama.cpp; ``convert_lora_to_gguf.py`` of the
  pinned llama.cpp build converts a PEFT adapter: an operator step). They live under the
  model store: an ``hf:<repo>@<commit>`` source is downloaded by the regular, pinned and
  hash-verified model download (license policy included); a local adapter must already be
  under the store (``local-ai models import`` copies files there). SHA-256 of every file is
  recorded and re-checked before the runtime is reconfigured.
* **Compatibility**: rank / alpha / target modules / declared base model come from
  ``adapter_config.json`` (PEFT) or the GGUF metadata (``general.type = adapter``,
  ``adapter.type = lora``, ``adapter.lora.alpha``, ``general.architecture``). A declared
  base model that is not the served base model, or a GGUF architecture different from the
  base GGUF, is refused.
* **Serving** (facts checked against the pinned runtime sources on 2026-12-16):

  - llama.cpp b12977 router mode: the base model's ``models.ini`` section gets
    ``lora = <files>`` and ``lora-init-without-apply = true`` (adapters loaded with scale
    0); the API front maps the public name ``<base>+<adapter>`` to the base model and adds
    the per-request ``lora: [{"id": i, "scale": s}]`` field (tools/server/README.md:
    ``--lora``, ``--lora-init-without-apply``, request field ``lora``). A ``lora`` field
    sent by a client is always removed.
  - vLLM v0.35.0: ``--enable-lora --max-loras N --max-lora-rank R --lora-modules
    <public>=/adapters/<name>`` (engine_args, ``LoRAConfig``: ranks 1, 8, 16, 32, 64, 128,
    256, 320, 512) with the adapter directory mounted read-only; vLLM lists the adapter in
    ``/v1/models`` itself.
  - Ollama: not managed (``ADAPTER`` of a Modelfile, ``ollama create``: an operator step).
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from local_ai_infra.core.errors import ConfigError, IntegrityError, UsageError
from local_ai_infra.settings.models import AdapterSettings, ModelSelection

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings import Settings

VLLM_LORA_RANKS = (1, 8, 16, 32, 64, 128, 256, 320, 512)
"""``MaxLoRARanks`` of vllm/config/lora.py at v0.35.0."""
SUPPORTED = {"llama.cpp": "gguf", "vllm": "peft"}
PEFT_CONFIG = "adapter_config.json"
PEFT_WEIGHTS = ("adapter_model.safetensors",)
MAX_ADAPTER_BYTES = 8 * 2**30
_SUFFIXES = ("-gguf", "-awq", "-gptq", "-fp8", "-bf16", "-fp16")


# -- names ---------------------------------------------------------------------------------
def served_name(sel: ModelSelection) -> str:
    """Name the runtime serves ``sel`` under (same rule as ``ServedModel.from_installed``)."""
    name = sel.alias or sel.id.rsplit("/", 1)[-1]
    safe = "".join(c if c.isalnum() or c in "._-" else "-" for c in name).strip("-.")
    return safe[:64] or "model"


def base_selection(settings: Settings, base: str) -> ModelSelection | None:
    for sel in settings.models.selected:
        if base in (sel.id, sel.alias):
            return sel
    return None


def runtime_of(settings: Settings, sel: ModelSelection) -> str:
    from local_ai_infra.runtimes import get_runtime  # noqa: PLC0415 - heavy import

    return get_runtime(sel.runtime or settings.runtimes.default).name


def public_name(settings: Settings, adapter: AdapterSettings) -> str:
    if adapter.expose_as:
        return adapter.expose_as
    sel = base_selection(settings, adapter.base)
    base = served_name(sel) if sel is not None else adapter.base
    return f"{base}+{adapter.name}"


# -- serving plan ----------------------------------------------------------------------------
@dataclass(frozen=True)
class AdapterMount:
    name: str
    public: str
    path: str
    scale: float
    rank: int | None
    index: int = 0
    """Position in the base model's ``lora`` list (llama.cpp adapter id)."""


@dataclass(frozen=True)
class AdapterRoute:
    """What the API front needs to serve an adapter name."""

    public: str
    base: str
    runtime: str
    lora: tuple[tuple[int, float], ...] = ()
    """llama.cpp only: ``(id, scale)`` pairs injected as the request's ``lora`` field."""
    allowed_users: tuple[str, ...] = ()
    allowed_groups: tuple[str, ...] = ()

    def lora_field(self) -> list[dict[str, Any]]:
        return [{"id": i, "scale": s} for i, s in self.lora]

    def permits(self, user: str | None, groups: Iterable[str]) -> bool:
        if not self.allowed_users and not self.allowed_groups:
            return True
        if user and user in self.allowed_users:
            return True
        return bool(set(groups) & set(self.allowed_groups))


def mounts(settings: Settings, runtime: str) -> dict[str, list[AdapterMount]]:
    """Attached adapters of ``runtime``, keyed by the base model's served name."""
    out: dict[str, list[AdapterMount]] = {}
    for adapter in settings.models.adapters:
        if not adapter.attached:
            continue
        sel = base_selection(settings, adapter.base)
        if sel is None or runtime_of(settings, sel) != runtime:
            continue
        base = served_name(sel)
        items = out.setdefault(base, [])
        items.append(
            AdapterMount(
                adapter.name,
                public_name(settings, adapter),
                adapter.path,
                adapter.scale,
                adapter.rank,
                len(items),
            )
        )
    return out


def routes(settings: Settings) -> dict[str, AdapterRoute]:
    """Public adapter names -> route, for the API front (attached adapters only)."""
    out: dict[str, AdapterRoute] = {}
    by_name = {a.name: a for a in settings.models.adapters}
    for runtime in SUPPORTED:
        for base, items in mounts(settings, runtime).items():
            for m in items:
                adapter = by_name[m.name]
                lora = ((m.index, m.scale),) if runtime == "llama.cpp" else ()
                out[m.public] = AdapterRoute(
                    m.public,
                    base,
                    runtime,
                    lora,
                    adapter.allowed_users,
                    adapter.allowed_groups,
                )
    return out


def vllm_lora_rank(ranks: Iterable[int | None]) -> int:
    """Smallest ``--max-lora-rank`` choice that fits every adapter (16 = vLLM default)."""
    needed = max([r for r in ranks if r] or [16])
    for choice in VLLM_LORA_RANKS:
        if choice >= needed:
            return choice
    raise ConfigError(f"LoRA rank {needed} is larger than vLLM's maximum (512)")


def check_settings(settings: Settings) -> None:
    """Cross-section rules (base runtime, format, name clashes); used by config validation."""
    served = {served_name(s) for s in settings.models.selected}
    seen: dict[str, str] = {}
    for adapter in settings.models.adapters:
        if not adapter.attached:
            continue
        sel = base_selection(settings, adapter.base)
        if sel is None:  # pragma: no cover - ModelsSettings already refuses it
            raise ConfigError(f"adapter {adapter.name}: base {adapter.base} is not selected")
        runtime = runtime_of(settings, sel)
        wanted = SUPPORTED.get(runtime)
        if wanted is None:
            raise ConfigError(
                f"adapter {adapter.name}: {runtime} adapters are not managed",
                hint="Ollama: put ADAPTER in a Modelfile and 'ollama create' (operator step); "
                "or serve the base model with llama.cpp (GGUF LoRA) or vLLM (PEFT)",
            )
        if adapter.format != wanted:
            raise ConfigError(
                f"adapter {adapter.name}: {runtime} serves {wanted} adapters, not {adapter.format}",
                hint="convert a PEFT adapter with convert_lora_to_gguf.py for llama.cpp"
                if runtime == "llama.cpp"
                else "vLLM loads PEFT adapters (adapter_config.json + safetensors)",
            )
        public = public_name(settings, adapter)
        if public in served or public in seen:
            raise ConfigError(f"adapter {adapter.name}: public name {public} is already used")
        seen[public] = adapter.name
        if runtime == "vllm" and adapter.rank and adapter.rank > VLLM_LORA_RANKS[-1]:
            raise ConfigError(f"adapter {adapter.name}: rank {adapter.rank} > 512 (vLLM)")


# -- inspection ------------------------------------------------------------------------------
@dataclass
class AdapterInfo:
    format: str
    base_model: str | None = None
    architecture: str | None = None
    rank: int | None = None
    alpha: float | None = None
    target_modules: tuple[str, ...] = ()
    files: dict[str, str] = field(default_factory=dict)


def read_peft_config(directory: Path) -> AdapterInfo:
    config = directory / PEFT_CONFIG
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UsageError(
            f"{config} not found: not a PEFT adapter directory",
            hint="a PEFT adapter has adapter_config.json and adapter_model.safetensors",
        ) from None
    except (OSError, ValueError) as exc:
        raise UsageError(f"{config}: unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise UsageError(f"{config}: not a JSON object")
    peft_type = str(data.get("peft_type") or "LORA").upper()
    if peft_type != "LORA":
        raise UsageError(f"{config}: peft_type {peft_type} is not LORA")
    modules = data.get("target_modules")
    if isinstance(modules, str):
        modules = [modules]
    rank = data.get("r")
    alpha = data.get("lora_alpha")
    base = data.get("base_model_name_or_path")
    return AdapterInfo(
        "peft",
        base_model=str(base)[:300] if base else None,
        rank=int(rank) if isinstance(rank, int | float) else None,
        alpha=float(alpha) if isinstance(alpha, int | float) else None,
        target_modules=tuple(str(m)[:100] for m in (modules or []))[:64],
    )


_GGUF_SCALARS = {
    0: "<B",
    1: "<b",
    2: "<H",
    3: "<h",
    4: "<I",
    5: "<i",
    6: "<f",
    7: "<?",
    10: "<Q",
    11: "<q",
    12: "<d",
}


def _gguf_read(handle: BinaryIO, size: int) -> bytes:
    data = handle.read(size)
    if len(data) != size:
        raise UsageError("truncated GGUF file")
    return data


def _gguf_string(handle: BinaryIO) -> str:
    (length,) = struct.unpack("<Q", _gguf_read(handle, 8))
    if length > 1 << 24:
        raise UsageError("GGUF string too long")
    return _gguf_read(handle, length).decode("utf-8", "replace")


def _gguf_value(handle: BinaryIO, kind: int) -> Any:
    if kind in _GGUF_SCALARS:
        fmt = _GGUF_SCALARS[kind]
        return struct.unpack(fmt, _gguf_read(handle, struct.calcsize(fmt)))[0]
    if kind == 8:
        return _gguf_string(handle)
    if kind == 9:
        (item, count) = struct.unpack("<IQ", _gguf_read(handle, 12))
        if count > 1 << 24:
            raise UsageError("GGUF array too long")
        values = [_gguf_value(handle, item) for _ in range(count)]
        return values if count <= 64 else None  # large arrays (vocabulary) are skipped
    raise UsageError(f"unknown GGUF value type {kind}")


def read_gguf_metadata(path: Path, wanted: Sequence[str] | None = None) -> dict[str, Any]:
    """Key/values of a GGUF v2/v3 header (stops once every ``wanted`` key was read)."""
    try:
        with path.open("rb") as handle:
            return _gguf_header(handle, wanted)
    except OSError as exc:
        raise UsageError(f"{path}: unreadable: {exc}") from exc
    except UsageError as exc:
        if exc.message.startswith(str(path)):
            raise
        raise UsageError(f"{path}: {exc.message}") from None


def _gguf_header(handle: BinaryIO, wanted: Sequence[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if _gguf_read(handle, 4) != b"GGUF":
        raise UsageError("not a GGUF file")
    (version,) = struct.unpack("<I", _gguf_read(handle, 4))
    if version < 2:
        raise UsageError(f"GGUF version {version} is not supported")
    _tensors, count = struct.unpack("<QQ", _gguf_read(handle, 16))
    if count > 100_000:
        raise UsageError("implausible GGUF key count")
    for _ in range(count):
        key = _gguf_string(handle)
        (kind,) = struct.unpack("<I", _gguf_read(handle, 4))
        out[key] = _gguf_value(handle, kind)
        if wanted and all(k in out for k in wanted):
            break
    return out


def read_gguf_adapter(path: Path) -> AdapterInfo:
    meta = read_gguf_metadata(path)
    if meta.get("general.type") != "adapter" or meta.get("adapter.type") != "lora":
        raise UsageError(
            f"{path}: not a GGUF LoRA adapter (general.type={meta.get('general.type')!r}, "
            f"adapter.type={meta.get('adapter.type')!r})",
            hint="convert a PEFT adapter with convert_lora_to_gguf.py of the pinned llama.cpp",
        )
    alpha = meta.get("adapter.lora.alpha")
    base = meta.get("general.base_model.0.repo_url") or meta.get("general.base_model.0.name")
    return AdapterInfo(
        "gguf",
        base_model=str(base)[:300] if base else None,
        architecture=str(meta.get("general.architecture") or "") or None,
        alpha=float(alpha) if isinstance(alpha, int | float) else None,
    )


def adapter_files(path: Path, fmt: str) -> list[Path]:
    if fmt == "gguf":
        return [path]
    files = [path / PEFT_CONFIG] + [path / w for w in PEFT_WEIGHTS if (path / w).exists()]
    if len(files) < 2:
        raise UsageError(f"{path}: adapter_model.safetensors not found")
    return files


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_files(path: Path, fmt: str) -> dict[str, str]:
    root = path.parent if fmt == "gguf" else path
    out = {}
    total = 0
    for f in adapter_files(path, fmt):
        if f.is_symlink() or not f.is_file():
            raise UsageError(f"{f}: not a regular file (symlinks are refused)")
        total += f.stat().st_size
        if total > MAX_ADAPTER_BYTES:
            raise UsageError(f"{path}: larger than {MAX_ADAPTER_BYTES // 2**30} GiB")
        out[f.relative_to(root).as_posix()] = _sha256(f)
    return out


def inspect(path: Path, fmt: str) -> AdapterInfo:
    info = read_gguf_adapter(path) if fmt == "gguf" else read_peft_config(path)
    info.files = hash_files(path, fmt)
    return info


def verify(adapter: AdapterSettings) -> list[str]:
    """Problems with the files of ``adapter`` (empty = they match the recorded hashes)."""
    path = Path(adapter.path)
    root = path.parent if adapter.format == "gguf" else path
    problems = []
    for rel, digest in adapter.files.items():
        f = root / rel
        if f.is_symlink() or not f.is_file():
            problems.append(f"{f}: missing")
        elif _sha256(f) != digest:
            problems.append(f"{f}: SHA-256 mismatch")
    if not adapter.files:
        problems.append(f"{adapter.name}: no recorded hashes")
    return problems


def _norm(name: str) -> str:
    text = name.rstrip("/").rsplit("/", 1)[-1].lower()
    for suffix in _SUFFIXES:
        text = text.removesuffix(suffix)
    return text


def check_base(
    info: AdapterInfo,
    *,
    base_repo: str | None,
    base_architecture: str | None = None,
    adapter_name: str = "adapter",
) -> None:
    """Refuse an adapter trained for another base model (declared name or architecture)."""
    if info.base_model and base_repo and _norm(info.base_model) != _norm(base_repo):
        raise UsageError(
            f"{adapter_name} was trained on {info.base_model}, not on the base model "
            f"{base_repo}: refused (an adapter only works on its own base model)",
            hint="attach it to a model installed from its base repository",
        )
    if info.architecture and base_architecture and info.architecture != base_architecture:
        raise UsageError(
            f"{adapter_name}: architecture {info.architecture} differs from the base model "
            f"({base_architecture}): refused",
        )


# -- registration ------------------------------------------------------------------------
_HF = re.compile(
    r"^hf:([A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95})@([0-9a-f]{40})$"
)


def parse_source(source: str) -> tuple[str, str] | None:
    """``(repo, sha)`` of ``hf:<org>/<repo>@<40-hex>``; ``None`` for a local path."""
    if source.startswith("hf:"):
        match = _HF.match(source)
        if match is None:
            raise UsageError(
                f"invalid source {source!r}",
                hint="hf:<org>/<repo>@<full 40-hex commit SHA> (adapters are pinned)",
            )
        return match.group(1), match.group(2)
    return None


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=True).relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def _local_path(ctx: AppContext, path: Path, name: str, fmt: str) -> Path:
    """An adapter already in the store is used in place; one in the import directory is
    copied into the store first (hashed while copying)."""
    from local_ai_infra.models import importer  # noqa: PLC0415

    if path.is_symlink():
        raise UsageError(f"{path} is a symbolic link: refused")
    if _inside(path, ctx.paths.models):
        return path
    if not _inside(path, importer.import_dir(ctx)):
        raise UsageError(
            f"{path} is neither in the model store nor in the import directory "
            f"{importer.import_dir(ctx)}",
            hint="copy the adapter into the import directory first",
        )
    plan = importer.plan_import(ctx, path, adapter=True)
    if ctx.dry_run:
        raise UsageError("dry run: nothing copied, nothing registered")
    with ctx.transaction("adapter-import") as tx:
        target, _digest, _files = importer.copy_into_store(ctx, tx, plan, f"adapter-{name}")
    return target / path.name if fmt == "gguf" else target


def base_facts(ctx: AppContext, settings: Settings, base: str) -> tuple[str | None, str | None]:
    """``(repo, gguf architecture)`` of the installed base model (best effort)."""
    from local_ai_infra.models.store import ModelLock  # noqa: PLC0415

    sel = base_selection(settings, base)
    if sel is None:
        raise UsageError(
            f"{base} is not a selected model",
            hint="select and install the base model first (local-ai models switch)",
        )
    entry = ModelLock.load(ctx.paths).active(sel.id)
    if entry is None:
        return None, None
    arch = None
    gguf = next((f.path for f in entry.files if f.path.endswith(".gguf")), None)
    if gguf and entry.store_path and "mmproj" not in gguf.lower():
        try:
            meta = read_gguf_metadata(Path(entry.store_path) / gguf, ("general.architecture",))
            arch = str(meta.get("general.architecture") or "") or None
        except UsageError:
            arch = None
    return entry.repo, arch


def register(
    ctx: AppContext,
    *,
    name: str,
    base: str,
    source: str,
    fmt: str,
    scale: float = 1.0,
    license_id: str | None = None,
    expose_as: str | None = None,
    allowed_users: Sequence[str] = (),
    allowed_groups: Sequence[str] = (),
    file_pattern: str | None = None,
    accept_license: bool = False,
) -> AdapterSettings:
    """Fetch (hf) or locate (local) the adapter, verify it and return its registry entry.

    Nothing is written to ``config.yaml`` here: the caller applies the returned entry
    through the configuration workflow (:func:`config_files`)."""
    from local_ai_infra.models import service  # noqa: PLC0415
    from local_ai_infra.models.licenses import classify_license  # noqa: PLC0415

    settings = ctx.settings
    if any(a.name == name for a in settings.models.adapters):
        raise UsageError(f"adapter {name} is already registered", hint="remove it first")
    if fmt not in ("peft", "gguf"):
        raise UsageError("--format must be peft or gguf")
    pinned = parse_source(source)
    if pinned is not None:
        repo, sha = pinned
        pattern = file_pattern or ("*.gguf" if fmt == "gguf" else "adapter_model.safetensors")
        entry = service.install_model(
            ctx, f"hf:{repo}", revision=sha, file_pattern=pattern, activate=True
        )
        if entry is None or not entry.store_path:  # dry run
            raise UsageError("dry run: nothing downloaded, nothing registered")
        root = Path(entry.store_path)
        if fmt == "gguf":
            gguf = next((f.path for f in entry.files if f.path.endswith(".gguf")), None)
            if gguf is None:
                raise UsageError(f"{repo}@{sha[:12]}: no .gguf file downloaded")
            path = root / gguf
        else:
            path = root
        license_id = license_id or entry.license
        stored_source = f"hf:{repo}@{sha}"
    else:
        path = Path(source)
        if not path.is_absolute():
            raise UsageError("a local adapter path must be absolute")
        if not license_id:
            raise UsageError("a local adapter needs --license (SPDX id or license name)")
        path = _local_path(ctx, path, name, fmt)
        stored_source = "local"
    if license_id:
        info_l = classify_license(license_id, license_id)
        if info_l.needs_acceptance and not accept_license:
            raise UsageError(
                f"license {license_id} is {info_l.license_class}: confirm with --accept-license"
            )
    info = inspect(path, fmt)
    base_repo, base_arch = base_facts(ctx, settings, base)
    check_base(info, base_repo=base_repo, base_architecture=base_arch, adapter_name=name)
    return AdapterSettings(
        name=name,
        base=base,
        format=fmt,
        path=str(path),
        source=stored_source,
        files=info.files,
        base_model=info.base_model,
        architecture=info.architecture,
        rank=info.rank,
        alpha=info.alpha,
        target_modules=info.target_modules,
        scale=scale,
        expose_as=expose_as,
        license=license_id,
        allowed_users=tuple(allowed_users),
        allowed_groups=tuple(allowed_groups),
    )


def updated(
    adapters: Sequence[AdapterSettings], name: str, **changes: Any
) -> tuple[AdapterSettings, ...]:
    """``adapters`` with the entry ``name`` changed (validated again)."""
    out = []
    found = False
    for a in adapters:
        if a.name == name:
            found = True
            data = a.model_dump()
            data.update(changes)
            out.append(AdapterSettings.model_validate(data))
        else:
            out.append(a)
    if not found:
        raise UsageError(f"unknown adapter {name}", hint="local-ai models adapters list")
    return tuple(out)


def without(adapters: Sequence[AdapterSettings], name: str) -> tuple[AdapterSettings, ...]:
    if not any(a.name == name for a in adapters):
        raise UsageError(f"unknown adapter {name}", hint="local-ai models adapters list")
    return tuple(a for a in adapters if a.name != name)


def config_files(current_text: str | None, adapters: Sequence[AdapterSettings]) -> dict[str, str]:
    """New ``config.yaml`` text with ``models.adapters`` replaced (for a ChangeSet)."""
    from local_ai_infra import configstore as cs  # noqa: PLC0415

    data = cs.load_yaml_mapping(current_text, "config.yaml")
    models = dict(data.get("models") or {})
    items = [a.model_dump(mode="json", exclude_defaults=True) for a in adapters]
    for item, adapter in zip(items, adapters, strict=True):
        item.setdefault("format", adapter.format)  # required keys are kept explicit
        item.setdefault("path", adapter.path)
    if items:
        models["adapters"] = items
    else:
        models.pop("adapters", None)
    if models:
        data["models"] = models
    else:
        data.pop("models", None)
    return {cs.CONFIG: cs.dump_config(data)}


def verify_attached(settings: Settings, runtime: str | None = None) -> None:
    """Re-check the hashes of every attached adapter (of ``runtime``) before serving."""
    problems: list[str] = []
    for adapter in settings.models.adapters:
        if not adapter.attached:
            continue
        sel = base_selection(settings, adapter.base)
        if runtime and (sel is None or runtime_of(settings, sel) != runtime):
            continue
        problems += verify(adapter)
    if problems:
        raise IntegrityError(
            "adapter files do not match the recorded hashes: " + "; ".join(problems[:5]),
            hint="re-register the adapter (local-ai models adapters remove/add)",
        )


def to_rows(settings: Settings) -> list[dict[str, Any]]:
    rows = []
    for a in settings.models.adapters:
        sel = base_selection(settings, a.base)
        try:
            runtime = runtime_of(settings, sel) if sel is not None else None
        except (ConfigError, UsageError):
            runtime = None
        rows.append(
            {
                **a.model_dump(mode="json"),
                "public": public_name(settings, a),
                "runtime": runtime,
                "supported": runtime in SUPPORTED and SUPPORTED.get(runtime or "") == a.format,
                "base_selected": sel is not None,
            }
        )
    return rows


def lora_ini_lines(items: Sequence[AdapterMount]) -> list[str]:
    """``models.ini`` keys of a base model with adapters (llama.cpp router presets)."""
    from local_ai_infra.runtimes import systemd  # noqa: PLC0415

    paths = [systemd.safe_token(m.path, "LoRA adapter path") for m in items]
    return [f"lora = {','.join(paths)}", "lora-init-without-apply = true"]


def vllm_args(
    items: Sequence[AdapterMount], extra_args: Sequence[str]
) -> tuple[list[str], list[str]]:
    """(container volume options, vLLM arguments) for the adapters of one vLLM unit."""
    volumes = [f"--volume={m.path}:/adapters/{m.name}:ro" for m in items]
    args = ["--enable-lora"]
    flags = {a.split("=", 1)[0] for a in extra_args}
    if "--max-loras" not in flags:
        args += ["--max-loras", str(max(1, len(items)))]
    if "--max-lora-rank" not in flags:
        args += ["--max-lora-rank", str(vllm_lora_rank(m.rank for m in items))]
    for m in items:
        args += ["--lora-modules", f"{m.public}=/adapters/{m.name}"]
    return volumes, args


def check_vllm_rank(settings: Settings, extra_args: Sequence[str]) -> None:
    """A typed ``--max-lora-rank`` must fit every attached vLLM adapter."""
    items = [m for ms in mounts(settings, "vllm").values() for m in ms]
    args = list(extra_args)
    if "--max-lora-rank" in args and items:
        index = args.index("--max-lora-rank")
        try:
            configured = int(args[index + 1])
        except (IndexError, ValueError):
            return
        needed = max([m.rank or 0 for m in items])
        if needed > configured:
            raise ConfigError(
                f"--max-lora-rank {configured} is smaller than an attached adapter's rank "
                f"({needed})"
            )


__all__ = [
    "SUPPORTED",
    "VLLM_LORA_RANKS",
    "AdapterInfo",
    "AdapterMount",
    "AdapterRoute",
    "check_base",
    "check_settings",
    "config_files",
    "inspect",
    "mounts",
    "parse_source",
    "public_name",
    "read_gguf_metadata",
    "read_peft_config",
    "register",
    "routes",
    "served_name",
    "to_rows",
    "updated",
    "verify",
    "verify_attached",
    "without",
]
