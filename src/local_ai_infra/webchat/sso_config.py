"""Where the SSO settings and secrets of the chat live (``docs/administration/sso.md``).

* ``/etc/local-ai/chat/sso.yaml`` (0640, no secret): the ``sso:`` mapping, written by the
  console (``/admin/sso``), the CLI (``local-ai chat sso set``) and Ansible. It overrides
  ``chat.sso`` of ``config.yaml`` key by key (nested ``sync``/``logout`` merged), like
  ``web.yaml`` overrides ``web:``. A separate file because the console and the chat service
  run as ``local-ai`` and must be able to write it without touching ``config.yaml``; the chat
  service re-reads it when it changes (no restart).
* ``chat.sso.client_secret_file`` (default ``/etc/local-ai/secrets/chat-sso-client-secret``)
  and ``chat.sso.sync.client_secret_file`` (default ``.../chat-sso-sync-secret``): 0600,
  write-only from the console, read at each use (rotation needs no restart).
* ``/var/lib/local-ai/chat/sso-sync.json``: report of the last pull synchronization.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from pydantic import ValidationError

from local_ai_infra.core.errors import ConfigError, UsageError
from local_ai_infra.settings.chat import SsoSettings
from local_ai_infra.webchat.users import chat_dir

if TYPE_CHECKING:
    from local_ai_infra.core.paths import Paths
    from local_ai_infra.core.transaction import Transaction

SETTINGS_FILE_MODE = 0o640
SECRET_FILE_MODE = 0o600
MAX_SECRET_LENGTH = 4096
NESTED = ("sync", "logout")


def sso_settings_file(paths: Paths) -> Path:
    return chat_dir(paths) / "sso.yaml"


def sync_report_file(paths: Paths) -> Path:
    return paths.state / "chat" / "sso-sync.json"


def host_path(paths: Paths, value: str) -> Path:
    """An absolute path of the settings, relocated under ``LOCAL_AI_ROOT`` (tests)."""
    return paths.host(value) if value.startswith("/") else Path(value)


def merge_settings(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if key in NESTED and isinstance(value, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = {**merged[key], **value}
        else:
            merged[key] = value
    return merged


def validation_text(exc: ValidationError, prefix: str = "chat.sso") -> str:
    return "; ".join(
        f"{prefix}.{'.'.join(str(p) for p in err['loc']) or '-'}: {err['msg']}"
        for err in exc.errors()
    )


def parse_sso_settings(data: Mapping[str, Any], *, source: str = "chat.sso") -> SsoSettings:
    try:
        return SsoSettings.model_validate(dict(data))
    except ValidationError as exc:
        raise ConfigError(
            f"invalid SSO configuration: {validation_text(exc)}", hint=f"fix {source}"
        ) from exc


def read_sso_file(paths: Paths) -> dict[str, Any]:
    """The ``sso:`` mapping of ``sso.yaml`` (empty when the file does not exist)."""
    path = sso_settings_file(paths)
    if not path.exists():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path}: unreadable: {exc}") from exc
    if not isinstance(loaded, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    section = loaded.get("sso", loaded)
    if not isinstance(section, dict):
        raise ConfigError(f"{path}: 'sso' must be a mapping")
    return section


def load_sso_settings(paths: Paths, base: SsoSettings | None = None) -> SsoSettings:
    """``chat.sso`` of config.yaml (``base``) overridden by ``sso.yaml``."""
    data = (base or SsoSettings()).model_dump()
    return parse_sso_settings(
        merge_settings(data, read_sso_file(paths)), source=str(sso_settings_file(paths))
    )


def file_stamp(path: Path) -> tuple[int, int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def dump_settings(settings: SsoSettings) -> dict[str, Any]:
    """YAML-friendly representation (tuples as lists)."""
    data: dict[str, Any] = json.loads(settings.model_dump_json())
    return data


def save_sso_settings(tx: Transaction, paths: Paths, settings: SsoSettings) -> None:
    path = sso_settings_file(paths)
    body = (
        "# Managed by local-ai (console /admin/sso, 'local-ai chat sso set', Ansible).\n"
        "# No secret here: see client_secret_file. docs/administration/sso.md\n"
        + yaml.safe_dump({"sso": dump_settings(settings)}, sort_keys=True)
    )
    tx.mkdir(path.parent, mode=0o750)
    tx.write_file(path, body.encode("utf-8"), mode=SETTINGS_FILE_MODE, inherit_owner=True)


def set_nested(data: dict[str, Any], dotted: str, value: Any) -> None:
    """``set_nested(d, "sync.realm", "x")`` (CLI ``KEY=VALUE``)."""
    keys = dotted.split(".")
    if not all(keys) or len(keys) > 2:
        raise UsageError(f"invalid setting name: {dotted!r}")
    node = data
    for key in keys[:-1]:
        child = node.setdefault(key, {})
        if not isinstance(child, dict):
            raise UsageError(f"{key} is not a section")
        node = child
    node[keys[-1]] = value


# -- secrets ------------------------------------------------------------------------------
def check_secret(value: str) -> str:
    value = value.strip()
    if not value or len(value) > MAX_SECRET_LENGTH or any(c in value for c in "\r\n\x00"):
        raise UsageError(f"the secret must be one line of 1 to {MAX_SECRET_LENGTH} characters")
    return value


def write_secret(tx: Transaction, path: Path, value: str | None) -> None:
    """Write (or with ``None`` remove) a secret file, 0600; never logged nor displayed."""
    if value is None:
        tx.remove_file(path)
        return
    tx.mkdir(path.parent, mode=0o700)
    tx.write_file(
        path, check_secret(value).encode("utf-8") + b"\n", mode=SECRET_FILE_MODE, inherit_owner=True
    )


def read_secret(path: Path) -> str | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text or None


def secret_set(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def secret_mode(path: Path) -> str | None:
    try:
        return f"{path.stat().st_mode & 0o777:04o}"
    except OSError:
        return None


# -- sync report --------------------------------------------------------------------------
def write_sync_report(paths: Paths, report: Mapping[str, Any]) -> None:
    """Atomic write of the last sync report (no secret, no token)."""
    path = sync_report_file(paths)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o640)
    if os.geteuid() == 0:  # the CLI as root: keep the file the chat service's
        st = path.parent.stat()
        os.chown(tmp, st.st_uid, st.st_gid)
    tmp.replace(path)


def read_sync_report(paths: Paths) -> dict[str, Any] | None:
    try:
        data = json.loads(sync_report_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None
