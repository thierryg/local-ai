"""Import of a local model or LoRA adapter into the verified model store.

``local-ai models import PATH --name ID --license SPDX`` closes the fine-tuning workflow
(train elsewhere -> merge -> convert to GGUF -> quantize -> import -> switch): a GGUF file
or a safetensors directory placed in the **import directory** (``/var/lib/local-ai/import``,
:func:`import_dir`) is copied into the store (``models/local/<name>/<digest>/``), every
file hashed while copying, and recorded in ``models.lock`` (``source: local``) so the
runtime configuration is rendered from it like any downloaded model (hand-placed files in
the store are not: they would be overwritten by the next re-render).

Refused: a source outside the import directory, symlinks (anywhere in the tree), special
files, executable code (``*.py``, ``*.so``) and pickle formats (``*.bin``, ``*.pt``...),
a ``config.json`` with ``auto_map`` (remote code), more than :data:`MAX_IMPORT_BYTES`, an
import that would leave less than ``models.min_free_disk_gib`` free, and a license that
needs acceptance without ``accept_license`` (an unrecognized license is never accepted
implicitly).
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from local_ai_infra.core.errors import PrecheckError, ResourceError, UsageError
from local_ai_infra.models.policy import Decision, classify_path, config_json_has_auto_map
from local_ai_infra.models.schema import utc_now
from local_ai_infra.models.store import LockedFile, LockEntry, ModelLock, store_dir

if TYPE_CHECKING:
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.core.transaction import Transaction

MAX_IMPORT_BYTES = 1024 * 2**30
GIB = 2**30
IMPORT_DIR = "import"
_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def import_dir(ctx: AppContext) -> Path:
    """Where operators (or Ansible) drop files to import: ``<state>/import``."""
    return ctx.paths.state / IMPORT_DIR


@dataclass(frozen=True)
class ImportPlan:
    source: Path
    root: Path
    files: tuple[Path, ...]
    total: int


def check_name(name: str) -> str:
    if not name or len(name) > 64 or not set(name) <= _NAME_CHARS or name[0] in ".-":
        raise UsageError(f"invalid name {name!r}", hint="letters, digits, '.', '_' or '-' (max 64)")
    return name


def plan_import(ctx: AppContext, source: Path, *, adapter: bool = False) -> ImportPlan:
    """Validate ``source`` (inside the import directory, allow-listed regular files)."""
    base = import_dir(ctx)
    if not source.is_absolute():
        source = base / source
    if source.is_symlink():
        raise UsageError(f"{source} is a symbolic link: refused")
    try:
        resolved = source.resolve(strict=True)
        resolved.relative_to(base.resolve())
    except FileNotFoundError:
        raise UsageError(f"{source} does not exist") from None
    except (OSError, ValueError):
        raise UsageError(
            f"{source} is outside the import directory {base}",
            hint=f"copy the files into {base} first (root only)",
        ) from None
    if resolved.is_file():
        files = [resolved]
        root = resolved.parent
    elif resolved.is_dir():
        root = resolved
        files = []
        for path in sorted(resolved.rglob("*")):
            if path.is_symlink():
                raise UsageError(f"{path} is a symbolic link: refused")
            if path.is_dir():
                continue
            if not path.is_file():
                raise UsageError(f"{path} is not a regular file: refused")
            files.append(path)
    else:
        raise UsageError(f"{source} is neither a file nor a directory")
    kept: list[Path] = []
    for path in files:
        rel = path.relative_to(root).as_posix()
        decision = classify_path(rel)
        if decision == Decision.REMOTE_CODE:
            raise PrecheckError(f"{rel}: executable code is never imported")
        if decision == Decision.PICKLE:
            raise PrecheckError(
                f"{rel}: pickle-bearing format (arbitrary code execution risk): refused",
                hint="convert to safetensors or GGUF before importing",
            )
        if decision == Decision.ALLOW or (adapter and path.name == "adapter_config.json"):
            kept.append(path)
    weights = [p for p in kept if p.suffix in (".gguf", ".safetensors")]
    if not weights:
        raise UsageError(f"{source}: no .gguf or .safetensors file to import")
    config = root / "config.json"
    if config in kept and config_json_has_auto_map(config.read_bytes()):
        raise PrecheckError("config.json declares auto_map (remote code): refused")
    total = sum(p.stat().st_size for p in kept)
    if total > MAX_IMPORT_BYTES:
        raise ResourceError(f"{source}: {total / GIB:.1f} GiB is above the import limit")
    return ImportPlan(resolved, root, tuple(kept), total)


def _digest_of(plan: ImportPlan, hashes: dict[str, str]) -> str:
    combined = hashlib.sha256()
    for rel in sorted(hashes):
        combined.update(f"{rel}\0{hashes[rel]}\n".encode())
    return combined.hexdigest()[:40]


def _copy(src: Path, dst: Path, progress: Callable[[int], None] | None = None) -> str:
    digest = hashlib.sha256()
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    with src.open("rb") as fin, part.open("wb") as fout:
        for chunk in iter(lambda: fin.read(1 << 22), b""):
            digest.update(chunk)
            fout.write(chunk)
            if progress:
                progress(len(chunk))
    os.chmod(part, 0o644)
    os.replace(part, dst)
    return digest.hexdigest()


def copy_into_store(
    ctx: AppContext, tx: Transaction, plan: ImportPlan, name: str
) -> tuple[Path, str, list[LockedFile]]:
    """Copy ``plan`` into ``models/local/<name>/<digest>`` (rollback removes it)."""
    free = shutil.disk_usage(ctx.paths.models if ctx.paths.models.exists() else ctx.paths.state)
    reserve = int(ctx.settings.models.min_free_disk_gib * GIB)
    if free.free - plan.total < reserve:
        raise ResourceError(
            f"not enough disk space to import {plan.total / GIB:.1f} GiB "
            f"({free.free / GIB:.1f} GiB free, {reserve / GIB:.0f} GiB must stay free)"
        )
    staging = ctx.paths.models / ".incomplete" / "local" / name / utc_now().replace(":", "")
    hashes: dict[str, str] = {}
    sizes: dict[str, int] = {}
    try:
        for path in plan.files:
            rel = path.relative_to(plan.root).as_posix()
            hashes[rel] = _copy(path, staging / rel)
            sizes[rel] = path.stat().st_size
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    digest = _digest_of(plan, hashes)
    target = store_dir(ctx.paths, f"local/{name}", digest)
    if target.exists():
        shutil.rmtree(staging, ignore_errors=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, target)
        tx.on_rollback(f"remove {target}", lambda: shutil.rmtree(target, ignore_errors=True))
    files = [LockedFile(path=r, size=sizes[r], sha256=hashes[r]) for r in sorted(hashes)]
    return target, digest, files


def import_model(
    ctx: AppContext,
    source: Path,
    *,
    name: str,
    license_id: str | None = None,
    license_file: Path | None = None,
    base_model: str | None = None,
    accept_license: bool = False,
    activate: bool = True,
) -> LockEntry | None:
    """Copy a local model into the store and record it in ``models.lock``."""
    from local_ai_infra.models.estimator import quant_from_filename  # noqa: PLC0415
    from local_ai_infra.models.licenses import NEEDS_REVIEW, classify_license  # noqa: PLC0415

    check_name(name)
    if not license_id and license_file is None:
        raise UsageError("a license is required: --license SPDX-ID or --license-file FILE")
    plan = plan_import(ctx, source)
    # A license file alone is not recognized: it always needs an explicit acceptance.
    info = classify_license(license_id, license_id, has_base_model=bool(base_model))
    label = license_id or f"file {license_file}"
    ctx.console.info(f"license: {label} -> class {info.license_class}")
    accepted = None
    if info.needs_acceptance or info.license_class == NEEDS_REVIEW:
        if not accept_license:
            raise UsageError(
                f"license {label} is {info.license_class}: read it, then re-run with "
                "--accept-license"
            )
        accepted = utc_now()
    weights = [p for p in plan.files if p.suffix == ".gguf"]
    quant = quant_from_filename(weights[0].name) if weights else None
    ctx.console.info(
        f"import {len(plan.files)} file(s), {plan.total / GIB:.2f} GiB from {plan.source}"
    )
    if ctx.dry_run:
        ctx.console.dry(f"would copy into {ctx.paths.models}/local/{name}/<digest>")
        return None
    ctx.start_operation_log("models-import")
    lock = ModelLock.load(ctx.paths)
    with ctx.transaction("models-import") as tx:
        target, digest, files = copy_into_store(ctx, tx, plan, name)
        if license_file is not None:
            if license_file.is_symlink() or not license_file.is_file():
                raise UsageError(f"{license_file}: not a regular file")
            shutil.copyfile(license_file, target / "LICENSE.local")
        entry = LockEntry(
            id=name,
            source="local",
            repo=f"local/{name}",
            sha=digest,
            files=files,
            license=license_id or "see LICENSE.local",
            license_class=info.license_class,
            license_accepted_at=accepted,
            quantization=quant,
            installed_at=utc_now(),
            active=activate,
            store_path=str(target),
            base_model=base_model,
        )
        lock.upsert(entry)
        lock.save(tx)
    ctx.console.ok(f"imported {name} ({digest[:12]}) into {target}")
    return entry


__all__ = [
    "MAX_IMPORT_BYTES",
    "ImportPlan",
    "check_name",
    "copy_into_store",
    "import_dir",
    "import_model",
    "plan_import",
]
