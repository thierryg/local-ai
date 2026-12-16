"""Installer directory stage: ``/etc/local-ai/secrets`` and ``/etc/local-ai/security`` are
0750 and owned by the service account (the console writes 0600 integration secrets there)."""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_infra.services import installer as installer_mod
from tests.unit.services.conftest import Harness

DIRS = ("etc/local-ai/secrets", "etc/local-ai/security")


@pytest.fixture
def chowns(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    calls: list[tuple[str, str, str]] = []

    def record(self: object, path: Path, user: str, group: str) -> None:
        calls.append((str(path), user, group))

    monkeypatch.setattr(installer_mod.Installer, "_chown", record)
    return calls


def test_created_0750_and_owned_by_the_service_account(
    harness: Harness, chowns: list[tuple[str, str, str]]
) -> None:
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    for rel in DIRS:
        path = harness.root / rel
        assert path.is_dir()
        assert path.stat().st_mode & 0o777 == 0o750
        assert (str(path), "local-ai", "local-ai") in chowns


def test_existing_dirs_upgraded_files_untouched(
    harness: Harness, chowns: list[tuple[str, str, str]]
) -> None:
    secrets = harness.root / DIRS[0]
    secrets.mkdir(parents=True)
    secrets.chmod(0o700)  # created by an older version (root only)
    secret = secrets / "smtp.password"
    secret.write_text("pw\n")
    secret.chmod(0o600)
    harness.first_run_script()
    harness.run(models=("org/tiny-model",))
    assert secrets.stat().st_mode & 0o777 == 0o750
    assert (str(secrets), "local-ai", "local-ai") in chowns
    assert secret.stat().st_mode & 0o777 == 0o600


def test_rollback_removes_created_dirs(harness: Harness) -> None:
    harness.first_run_script()
    harness.http_status["/health"] = 500
    with pytest.raises(Exception):  # noqa: B017, PT011 - verification failure, rolled back
        harness.run(models=("org/tiny-model",))
    for rel in DIRS:
        assert not (harness.root / rel).exists()
