"""Automatic OS updates against the real native tools, in disposable containers.

Run with ``pytest -m integration tests/integration/test_updates_live.py``. Needs Docker or
Podman, the ``debian:13`` and ``rockylinux:9`` images (pulled when absent, removed afterwards
only then) and access to the distribution mirrors from the container.

Debian 13 (the source tree is mounted read-only, the dependencies come from Debian packages):

1. the drop-ins rendered by ``plan_updates`` are written with ``apply_updates_config``
   (files only: there is no systemd in the container);
2. ``apt-config dump`` shows that our origins replaced the defaults (``#clear``), that the
   holds are in ``Package-Blacklist`` and that ``APT::Periodic::Unattended-Upgrade`` is 0;
3. ``unattended-upgrade --dry-run -v`` accepts the configuration and prints our blacklist;
4. ``needrestart -b`` accepts the ``conf.d`` drop-in;
5. ``local-ai updates run --dry-run --json`` goes through every phase and reports ``dry-run``.

Rocky Linux 9: ``dnf-automatic`` reads the private configuration rendered by
:class:`~local_ai_infra.updates.backends.DnfBackend` (``--no-installupdates``).

Hygiene: containers are named ``localai-updates-test-*`` and removed in a ``finally``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
import uuid
from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.distributions.detect import Distribution, Family, Tier
from local_ai_infra.settings.updates import UpdatesSettings
from local_ai_infra.updates.backends import DnfBackend

pytestmark = pytest.mark.integration

PREFIX = "localai-updates-test-"
REPO = Path(__file__).resolve().parents[2]

DRIVER = textwrap.dedent(
    """
    # `local-ai` with the updates commands (registered by cli/main.py once wired).
    from local_ai_infra.cli import main, updates

    main.app.add_typer(updates.app, name="updates")
    main.app()
    """
)

WRITE_FILES = textwrap.dedent(
    """
    from local_ai_infra.core.console import Console
    from local_ai_infra.core.context import AppContext
    from local_ai_infra.settings.updates import UpdatesSettings
    from local_ai_infra.updates import apply_updates_config, plan_updates

    ctx = AppContext(console=Console(no_color=True))
    settings = UpdatesSettings(hold=("postgresql*",))
    plan = [
        c for c in plan_updates(ctx, settings)
        if c.kind == "file" and not c.target.startswith("/etc/systemd/")
    ]
    with ctx.transaction("updates-test") as tx:
        for line in apply_updates_config(ctx, tx, plan):
            print(line)
    """
)

DEBIAN_SCRIPT = textwrap.dedent(
    """
    set -eux
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq unattended-upgrades needrestart python3 python3-typer python3-rich \\
        python3-pydantic python3-httpx python3-psutil python3-yaml python3-packaging >/dev/null
    export PYTHONPATH=/tree/src NO_COLOR=1
    python3 /work/write_files.py > /out/write.txt
    ls /etc/apt/apt.conf.d/ /etc/needrestart/conf.d/ > /out/files.txt
    apt-config dump > /out/apt-config.txt
    unattended-upgrade --dry-run -v > /out/uu.txt 2>&1 || echo "rc=$?" >> /out/uu.txt
    needrestart -b > /out/needrestart.txt 2>&1 || echo "rc=$?" >> /out/needrestart.txt
    python3 /work/driver.py --json updates run --dry-run > /out/run.json 2> /out/run.err || true
    """
)

ROCKY_SCRIPT = textwrap.dedent(
    """
    set -eux
    dnf -q -y install dnf-automatic >/dev/null
    dnf-automatic /work/dnf-automatic.conf --no-installupdates --no-downloadupdates \\
        > /out/dnf-automatic.txt 2>&1
    echo "rc=$?" >> /out/dnf-automatic.txt
    """
)


def _engine() -> str | None:
    for name in ("podman", "docker"):
        path = shutil.which(name)
        if (
            path
            and subprocess.run([path, "info"], capture_output=True, check=False).returncode == 0
        ):
            return path
    return None


def _run(engine: str, image: str, script: str, volumes: dict[Path, str]) -> None:
    pulled = (
        subprocess.run([engine, "image", "inspect", image], capture_output=True, check=False)
    ).returncode != 0
    name = PREFIX + uuid.uuid4().hex[:8]
    argv = [engine, "run", "--rm", "--name", name, "--network", "host"]
    for host, target in volumes.items():
        argv += ["-v", f"{host}:{target}"]
    try:
        proc = subprocess.run(
            [*argv, image, "bash", "-c", script],
            capture_output=True,
            text=True,
            check=False,
            timeout=1800,
        )
        assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-5000:]
    finally:
        subprocess.run([engine, "rm", "-f", name], capture_output=True, check=False)
        if pulled:
            subprocess.run([engine, "rmi", image], capture_output=True, check=False)


@pytest.fixture
def engine() -> str:
    found = _engine()
    if found is None:
        pytest.skip("no usable container engine (podman or docker)")
    return found


def test_debian13_unattended_upgrades(engine: str, tmp_path: Path) -> None:
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    out.mkdir()
    out.chmod(0o777)
    (work / "driver.py").write_text(DRIVER)
    (work / "write_files.py").write_text(WRITE_FILES)
    # A copy: the container engine may not see the checkout (e.g. a home directory mount).
    tree = tmp_path / "tree"
    shutil.copytree(
        REPO / "src" / "local_ai_infra",
        tree / "src" / "local_ai_infra",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for folder in ("systemd", "config"):
        shutil.copytree(REPO / folder, tree / folder)
    _run(
        engine,
        "debian:13",
        DEBIAN_SCRIPT,
        {tree: "/tree:ro", work: "/work:ro", out: "/out"},
    )
    files = (out / "files.txt").read_text()
    assert "52local-ai-unattended-upgrades" in files
    assert "50-local-ai.conf" in files
    dump = (out / "apt-config.txt").read_text()
    assert 'APT::Periodic::Unattended-Upgrade "0";' in dump
    origins = [
        ln for ln in dump.splitlines() if ln.startswith("Unattended-Upgrade::Origins-Pattern")
    ]
    assert origins, dump[-2000:]
    assert all("security" in ln.lower() or ln.endswith(' "";') for ln in origins[1:]), origins
    assert 'Unattended-Upgrade::Package-Blacklist:: "^nvidia\\-.*$";' in dump
    assert 'Unattended-Upgrade::Package-Blacklist:: "^postgresql.*$";' in dump
    uu = (out / "uu.txt").read_text()
    assert "rc=" not in uu, uu[-2000:]
    assert "^nvidia" in uu  # "Initial blacklist: ..."
    needrestart = (out / "needrestart.txt").read_text()
    assert "NEEDRESTART-KSTA" in needrestart, needrestart
    raw = (out / "run.json").read_text()
    assert raw.strip(), (out / "run.err").read_text()[-3000:]
    report = json.loads(raw)["report"]
    assert report["result"] == "dry-run", report["errors"]
    assert report["mechanism"] == "unattended-upgrades"


def test_rocky9_dnf_automatic_reads_our_config(
    engine: str, tmp_path: Path, app_ctx: AppContext
) -> None:
    work, out = tmp_path / "work", tmp_path / "out"
    work.mkdir()
    out.mkdir()
    out.chmod(0o777)
    rocky = Distribution("rocky", ("rhel",), "9.6", "Rocky Linux 9.6", Family.REDHAT, Tier.TIER1)
    content = DnfBackend(app_ctx, rocky).config_text(UpdatesSettings(hold_kernel=True))
    assert "excludepkgs = " in content
    (work / "dnf-automatic.conf").write_text(content)
    _run(engine, "rockylinux:9", ROCKY_SCRIPT, {work: "/work:ro", out: "/out"})
    text = (out / "dnf-automatic.txt").read_text()
    assert "rc=0" in text, text[-3000:]
