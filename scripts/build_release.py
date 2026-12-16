#!/usr/bin/env python3
"""Build the local-ai wheel from a commit of the reference git repository.

Usage::

    scripts/build_release.py                 # HEAD
    scripts/build_release.py --ref v0.2.0    # a tag, branch or commit
    scripts/build_release.py --out dist/release

The commit is exported with ``git archive`` into an empty directory, so the wheel contains
exactly what the commit holds: uncommitted or untracked files of the working tree never
enter it. ``local_ai_infra/_build_info.json`` (commit, ``git describe``, commit and build
times, requested ref) is written into the export before ``uv build``; ``local-ai --version``
shows it and the installer records it in ``/var/lib/local-ai/tool-build.json``.

The script prints the wheel path and writes ``SHA256SUMS`` next to it: install on a host
with ``pip install --require-hashes`` or check the digest before ``pip install``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        sys.exit(f"error: {name} not found in PATH")
    return path


BUILD_INFO = "_build_info.json"


def git(*args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        [_tool("git"), "-C", str(REPO), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def resolve(ref: str) -> dict[str, str]:
    commit = git("rev-parse", "--verify", f"{ref}^{{commit}}")
    describe = git("describe", "--tags", "--always", "--abbrev=12", commit)
    committed = git("show", "-s", "--format=%cI", commit)
    return {
        "commit": commit,
        "describe": describe,
        "committed": committed,
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ref": ref,
    }


def export(commit: str, dest: Path) -> None:
    archive = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [_tool("git"), "-C", str(REPO), "archive", "--format=tar", commit],
        check=True,
        capture_output=True,
    ).stdout
    with tempfile.TemporaryFile() as tmp:
        tmp.write(archive)
        tmp.seek(0)
        with tarfile.open(fileobj=tmp) as tar:
            tar.extractall(dest, filter="data")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ref", default="HEAD", help="tag, branch or commit (default HEAD)")
    parser.add_argument("--out", type=Path, default=REPO / "dist" / "release")
    parser.add_argument("--package", default="local_ai_infra", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    info = resolve(args.ref)
    if args.ref == "HEAD" and git("status", "--porcelain"):
        print(
            "note: the working tree has uncommitted changes; they are NOT in this build "
            f"(commit {info['commit'][:12]} only)",
            file=sys.stderr,
        )
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="local-ai-release-") as tmp:
        src = Path(tmp) / "src"
        src.mkdir()
        export(info["commit"], src)
        (src / "src" / args.package / BUILD_INFO).write_text(
            json.dumps(info, indent=2) + "\n", encoding="utf-8"
        )
        build = Path(tmp) / "dist"
        subprocess.run(  # noqa: S603 - fixed argv, no shell
            [_tool("uv"), "build", "--quiet", "--wheel", "--out-dir", str(build), str(src)],
            check=True,
        )
        wheels = sorted(build.glob("*.whl"))
        if len(wheels) != 1:
            print(f"error: expected one wheel, got {wheels}", file=sys.stderr)
            return 1
        target = out / wheels[0].name
        shutil.copy2(wheels[0], target)
    digest = sha256(target)
    sums = out / "SHA256SUMS"
    lines = [
        line
        for line in (sums.read_text(encoding="utf-8").splitlines() if sums.exists() else [])
        if not line.endswith(f"  {target.name}")
    ]
    lines.append(f"{digest}  {target.name}")
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / f"{target.name}.build-info.json").write_text(
        json.dumps(info | {"sha256": digest}, indent=2) + "\n", encoding="utf-8"
    )
    print(target)
    print(f"commit {info['describe']} ({info['commit'][:12]}), sha256 {digest}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
