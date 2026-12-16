"""Credential policy of the Ansible IaC, enforced statically (docs/deployment/ansible.md §4).

(b) no plaintext secret in ``ansible/`` (inventories, group/host vars, role defaults and vars,
    examples) or in the Molecule scenarios; every ``*vault*.yml`` file is encrypted;
(c) every task that uses a secret value is ``no_log: true``;
(d) secrets reach the host only as files: never on a command line (``argv``/``cmd``) or in
    a task ``environment`` (both visible in ``ps``/``/proc``).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
ANSIBLE = REPO / "ansible"
MOLECULE = REPO / "tests/iac/molecule"
SECRET_KEY = re.compile(r"(?i)(password|passwd|secret|token|api_key|private_key|credential)")
# Keys that name a secret's file, path or policy (not the secret itself).
NOT_A_SECRET = re.compile(
    r"(?i)(_file|_files|_path|_dir|_from_host|_policy|_check|no_log|_scopes)$"
)
# A secret value used as data: the value of a secret variable, or `<item>.password`.
SECRET_USE = re.compile(
    r"\b(localai_(?:web_admin_password|smtp_password|hf_token|nvd_api_key|web_tls_key_content)"
    r"|[a-z_]+\.password)\b(?!_)"
)
# Uses that only test presence (no value leaves the controller).
PRESENCE = re.compile(
    r"(localai_\w+|[a-z_]+\.password)(\s*\|\s*default\([^)]*\))*\s*\|\s*(trim\s*\|\s*)?length"
    r"|(localai_\w+|[a-z_]+\.password)\s+is\s+(not\s+)?(defined|vault_encrypted)"
    r"|'password',\s*'truthy'|attribute='password'"
)
MODULE_KEYS = {"name", "when", "tags", "become", "register", "loop", "loop_control", "vars",
               "no_log", "changed_when", "failed_when", "check_mode", "notify", "delegate_to",
               "run_once", "environment", "block", "rescue", "always", "until", "retries",
               "delay", "ignore_errors", "listen", "become_user", "args"}  # fmt: skip


class _Loader(yaml.SafeLoader):
    pass


class Vaulted(str):
    """An inline ``!vault`` value."""


_Loader.add_constructor("!vault", lambda loader, node: Vaulted(loader.construct_scalar(node)))
_Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def _yaml_files(*roots: Path) -> Iterator[Path]:
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file() and (
                path.suffix in (".yml", ".yaml") or path.name.endswith(".yml.example")
            ):
                yield path


def _load(path: Path) -> list[Any]:
    text = path.read_text(encoding="utf-8")
    if text.startswith("$ANSIBLE_VAULT;"):
        return []
    return [doc for doc in yaml.load_all(text, Loader=_Loader)]


def _walk(node: Any, path: str = "") -> Iterator[tuple[str, str, Any]]:
    if isinstance(node, dict):
        for key, value in node.items():
            yield path, str(key), value
            yield from _walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, item in enumerate(node):
            yield from _walk(item, f"{path}[{index}]")


def plaintext_secrets(path: Path) -> list[str]:
    """``file: key`` of every literal secret value in a variables / scenario file."""
    example = path.name.endswith(".example")
    found = []
    for doc in _load(path):
        for where, key, value in _walk(doc):
            if not SECRET_KEY.search(key) or NOT_A_SECRET.search(key):
                continue
            if not isinstance(value, str) or isinstance(value, Vaulted) or value == "":
                continue
            if "vault_" in value or (example and key.startswith("vault_")):
                continue
            if "{{" in value and "/roles/" in str(path):
                continue  # role internals: references to other variables, not literals
            if "description" in where.rsplit(".", 1)[-1]:
                continue
            found.append(f"{path.relative_to(REPO)}: {where}.{key}".replace(":.", ": "))
    return found


def _variables_files() -> list[Path]:
    files = [p for p in _yaml_files(ANSIBLE) if "/tasks/" not in str(p) and "/meta/" not in str(p)
             and "/templates/" not in str(p) and "/playbooks/" not in str(p)]  # fmt: skip
    return files + list(_yaml_files(MOLECULE))


@pytest.mark.parametrize("path", _variables_files(), ids=lambda p: str(p.relative_to(REPO)))
def test_no_plaintext_secret(path: Path) -> None:
    assert plaintext_secrets(path) == []


def test_vault_files_are_encrypted() -> None:
    vaults = [p for p in _yaml_files(ANSIBLE, REPO / "tests/iac") if "vault" in p.name
              and not p.name.endswith(".example") and ".cache" not in p.parts
              and ".venv" not in p.parts]  # fmt: skip
    clear = [str(p.relative_to(REPO)) for p in vaults
             if not p.read_text(encoding="utf-8").startswith("$ANSIBLE_VAULT;")]  # fmt: skip
    assert clear == []


def _tasks(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, list):
        for item in node:
            yield from _tasks(item)
    elif isinstance(node, dict):
        if any(k in node for k in ("block", "rescue", "always")):
            for k in ("block", "rescue", "always"):
                yield from _tasks(node.get(k) or [])
            return
        if (
            "tasks" in node
            or "hosts" in node
            or "import_playbook" in node.get("ansible.builtin.import_playbook", {})
        ):
            yield from _tasks(node.get("tasks") or [])
            return
        if set(node) - MODULE_KEYS:
            yield node


def _task_files() -> list[Path]:
    return [p for p in _yaml_files(ANSIBLE / "collections", ANSIBLE / "playbooks", MOLECULE)
            if "/tasks/" in str(p) or "/playbooks/" in str(p)
            or (p.parent.parent == MOLECULE and p.name != "molecule.yml")]  # fmt: skip


def _uses_secret(text: str) -> bool:
    return SECRET_USE.search(PRESENCE.sub("", text)) is not None


def secret_tasks(path: Path) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for doc in _load(path):
        for task in _tasks(doc):
            body = {k: v for k, v in task.items() if k not in ("name", "when", "no_log")}
            if _uses_secret(yaml.safe_dump(body, default_flow_style=True, width=10**6)):
                out.append((str(task.get("name", "?")), task))
    return out


TASK_FILES = _task_files()


@pytest.mark.parametrize("path", TASK_FILES, ids=lambda p: str(p.relative_to(REPO)))
def test_tasks_using_secrets_are_no_log(path: Path) -> None:
    missing = [name for name, task in secret_tasks(path) if task.get("no_log") is not True]
    assert missing == []


@pytest.mark.parametrize("path", TASK_FILES, ids=lambda p: str(p.relative_to(REPO)))
def test_secrets_never_on_a_command_line(path: Path) -> None:
    exposed = []
    for doc in _load(path):
        for task in _tasks(doc):
            for module in ("ansible.builtin.command", "ansible.builtin.shell", "command", "shell"):
                args = task.get(module)
                if args is not None and _uses_secret(yaml.safe_dump(args, width=10**6)):
                    exposed.append(f"{task.get('name')}: {module}")
            if task.get("environment") and _uses_secret(str(task["environment"])):
                exposed.append(f"{task.get('name')}: environment")
    assert exposed == []


# -- the checks themselves catch what they must --------------------------------------------------
def test_detects_plaintext() -> None:
    bad = REPO / "tests/iac/.cache"
    bad.mkdir(parents=True, exist_ok=True)
    sample = bad / "sample-vars.yml"
    sample.write_text(
        "localai_smtp_password: hunter2\n"
        'localai_hf_token: "{{ vault_localai_hf_token }}"\n'
        "localai_hf_token_file: /etc/x\n"
        "localai_chat_users:\n  - {username: a, password: plain}\n"
        "localai_web_admin_password: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  3133\n"
    )
    try:
        found = plaintext_secrets(sample)
    finally:
        sample.unlink()
    assert len(found) == 2
    assert any("localai_smtp_password" in f for f in found)
    assert any("password" in f and "[0]" in f for f in found)


def test_detects_secret_use() -> None:
    assert _uses_secret("content: '{{ localai_smtp_password }}'")
    assert _uses_secret("argv: ['--pw', '{{ localai_chat_user.password }}']")
    assert not _uses_secret("when: localai_smtp_password | length > 0")
    assert not _uses_secret("dest: '{{ localai_smtp_password_file }}'")
    assert not _uses_secret("when: localai_web_tls_key_path | trim | length > 0")


def test_finds_the_known_secret_tasks() -> None:
    config = ANSIBLE / "collections/ansible_collections/localai/infra/roles/config/tasks/main.yml"
    names = {name for name, _ in secret_tasks(config)}
    assert {"Write the SMTP password", "Write the Hugging Face token"} <= names
