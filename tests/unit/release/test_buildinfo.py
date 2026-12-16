"""Build provenance (local_ai_infra.buildinfo) and the git-based release build."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from local_ai_infra import buildinfo

REPO = Path(__file__).resolve().parents[3]


class _Files:
    def __init__(self, text: str | None) -> None:
        self.text = text

    def __truediv__(self, name: str) -> _Files:
        assert name == buildinfo.BUILD_INFO
        return self

    def read_text(self, encoding: str = "utf-8") -> str:
        if self.text is None:
            raise FileNotFoundError(buildinfo.BUILD_INFO)
        return self.text


def _with(monkeypatch: pytest.MonkeyPatch, text: str | None) -> None:
    monkeypatch.setattr(buildinfo.resources, "files", lambda _pkg: _Files(text))


INFO = {
    "commit": "5bd0920de40b6aed93853c8e0c0a461c059b9928",
    "describe": "v0.2.0-3-g5bd0920de40b",
    "committed": "2026-12-16T19:00:36+01:00",
    "built": "2026-12-16T18:02:23Z",
    "ref": "HEAD",
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, {}),
        ("not json", {}),
        ("[1, 2]", {}),
        (json.dumps(INFO | {"extra": "ignored"}), INFO),
    ],
)
def test_build_info(monkeypatch: pytest.MonkeyPatch, text: str | None, expected: Any) -> None:
    _with(monkeypatch, text)
    assert buildinfo.build_info() == expected


def test_version_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _with(monkeypatch, None)
    assert buildinfo.version_line("1.0") == "local-ai 1.0"
    _with(monkeypatch, json.dumps(INFO))
    assert buildinfo.version_line("1.0") == (
        "local-ai 1.0 (commit v0.2.0-3-g5bd0920de40b, built 2026-12-16T18:02:23Z)"
    )
    _with(monkeypatch, json.dumps({"commit": INFO["commit"]}))
    assert buildinfo.version_line("1.0") == "local-ai 1.0 (commit 5bd0920de40b)"


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.skipif(not shutil.which("git") or not shutil.which("uv"), reason="git and uv needed")
def test_release_build_holds_the_commit_only(tmp_path: Path) -> None:
    """The wheel is built from ``git archive``: an uncommitted file never enters it."""
    repo = tmp_path / "repo"
    shutil.copytree(REPO / "scripts", repo / "scripts")
    pkg = repo / "src" / "demo_pkg"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text('"""demo."""\n')
    (repo / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "demo-pkg"\nversion = "1.0"\n'
        '[tool.hatch.build.targets.wheel]\npackages = ["src/demo_pkg"]\n'
    )
    _git(tmp_path, "init", "-q", "repo")
    for key, value in (("user.name", "t"), ("user.email", "t@example.invalid")):
        _git(repo, "config", key, value)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    (pkg / "uncommitted.py").write_text("SECRET = 1\n")
    script = repo / "scripts" / "build_release.py"
    out = tmp_path / "out"
    run = subprocess.run(
        [sys.executable, str(script), "--out", str(out), "--package", "demo_pkg"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    assert "uncommitted changes" in run.stderr
    wheel = Path(run.stdout.strip())
    names = zipfile.ZipFile(wheel).namelist()
    assert "demo_pkg/uncommitted.py" not in names
    info = json.loads(zipfile.ZipFile(wheel).read("demo_pkg/_build_info.json"))
    assert info["commit"] == _git(repo, "rev-parse", "HEAD")
    sums = (out / "SHA256SUMS").read_text().split()
    assert sums[1] == wheel.name
    assert len(sums[0]) == 64
