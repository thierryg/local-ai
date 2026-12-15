"""SBOM generation: inventory, CycloneDX 1.7 / SPDX 2.3 schema validity, storage."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7
from typer.testing import CliRunner

from local_ai_infra.cli import security
from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import LocalAIError
from local_ai_infra.security import SbomFormat, generate_sbom, latest_results, list_sboms, ospkg
from local_ai_infra.security.config import data_dir
from local_ai_infra.security.inventory import collect_inventory
from tests.conftest import FakeRunner

SCHEMAS = data_dir() / "schemas"

OS_RELEASE = (
    'PRETTY_NAME="Ubuntu 22.04.5 LTS"\nNAME="Ubuntu"\nVERSION_ID="22.04"\nID=ubuntu\n'
    "ID_LIKE=debian\nVERSION_CODENAME=jammy\n"
)
DPKG_OUT = (
    "openssh-client\t1:8.9p1-3ubuntu0.6\tamd64\topenssh\t1:8.9p1-3ubuntu0.6\tii \n"
    "libssl3\t3.0.2-0ubuntu1.18\tamd64\topenssl\t\tii \n"
    "removed-pkg\t1.0-1\tamd64\t\t\trc \n"
)
RPM_OUT = (
    "bash\t(none)\t5.1.8\t9.el9\tx86_64\tbash-5.1.8-9.el9.src.rpm\tGPLv3+\tRed Hat, Inc.\n"
    "wpa_supplicant\t1\t2.9\t5.el9\tx86_64\twpa_supplicant-2.9-5.el9.src.rpm\tBSD\tRed Hat\n"
    "gpg-pubkey\t(none)\tfd431d51\t4ae0493b\t(none)\t(none)\tpubkey\t(none)\n"
)
HARDWARE = {
    "os": {
        "kernel_release": "6.8.0-149-generic",
        "arch": "x86_64",
        "ai_modules": {"nvidia": "580.196.07"},
    },
    "accelerators": [
        {"vendor": "nvidia", "name": "RTX", "driver": "nvidia", "driver_version": "580.196.07"}
    ],
}


def validator(name: str) -> jsonschema.Draft7Validator:
    resources = []
    for path in SCHEMAS.glob("*.json"):
        doc = json.loads(path.read_text())
        resource = Resource.from_contents(doc, default_specification=DRAFT7)
        resources.append((path.name, resource))
        if doc.get("$id"):
            resources.append((doc["$id"], resource))
    schema = json.loads((SCHEMAS / name).read_text())
    return jsonschema.Draft7Validator(schema, registry=Registry().with_resources(resources))


def assert_valid(name: str, doc: dict[str, Any]) -> None:
    errors = [f"{list(e.path)}: {e.message[:200]}" for e in validator(name).iter_errors(doc)]
    assert errors == []


def install_model(ctx: AppContext) -> str:
    repo, sha = "Qwen/Qwen2.5-0.5B-Instruct", "7ae557604adf67be50417f59c2c2f167def9a775"
    base = ctx.paths.models / "Qwen" / "Qwen2.5-0.5B-Instruct" / sha
    base.mkdir(parents=True)
    weights = b"GGUF" + b"\x00" * 60
    (base / "model.gguf").write_bytes(weights)
    (base / "config.json").write_text('{"model_type": "qwen2"}')
    lock = {
        "version": 1,
        "models": [
            {
                "id": "qwen2.5-0.5b",
                "source": "hf",
                "repo": repo,
                "sha": sha,
                "files": [
                    {
                        "path": "model.gguf",
                        "size": len(weights),
                        "sha256": hashlib.sha256(weights).hexdigest(),
                    },
                    {
                        "path": "config.json",
                        "size": 23,
                        "sha256": hashlib.sha256(b'{"model_type": "qwen2"}').hexdigest(),
                    },
                ],
                "license": "apache-2.0",
                "installed_at": "2026-12-01T00:00:00Z",
            }
        ],
    }
    ctx.paths.models_lock.parent.mkdir(parents=True, exist_ok=True)
    ctx.paths.models_lock.write_text(json.dumps(lock))
    return sha


@pytest.fixture
def host(app_ctx: AppContext, fake_runner: FakeRunner) -> AppContext:
    app_ctx.paths.os_release.parent.mkdir(parents=True, exist_ok=True)
    app_ctx.paths.os_release.write_text(OS_RELEASE)
    status = app_ctx.paths.host("/var/lib/dpkg/status")
    status.parent.mkdir(parents=True)
    status.write_text("")
    fake_runner.available.add("dpkg-query")
    fake_runner.script[("dpkg-query",)] = (0, DPKG_OUT, "")
    install_model(app_ctx)
    return app_ctx


def test_parse_dpkg_and_rpm() -> None:
    deb = ospkg.parse_dpkg(DPKG_OUT, ospkg.Distro("ubuntu", "22.04", "jammy", "debian"))
    assert [c.name for c in deb] == ["openssh-client", "libssl3"]
    assert deb[0].source_package == "openssh"
    assert deb[1].source_version == "3.0.2-0ubuntu1.18"
    assert deb[0].purl == (
        "pkg:deb/ubuntu/openssh-client@1%3A8.9p1-3ubuntu0.6?arch=amd64&distro=jammy"
    )
    rpm = ospkg.parse_rpm(RPM_OUT, ospkg.Distro("rhel", "9.4", None, "redhat"))
    assert [c.name for c in rpm] == ["bash", "wpa_supplicant"]
    assert rpm[1].version == "1:2.9-5.el9"
    assert rpm[0].source_package == "bash"


def test_collect_uses_argv_and_admindir(host: AppContext, fake_runner: FakeRunner) -> None:
    inv = collect_inventory(host, hardware=lambda ctx: HARDWARE)
    call = next(c for c in fake_runner.calls if c[0] == "dpkg-query")
    assert call[1].startswith("--admindir=")
    kinds = {c.kind.value for c in inv.components}
    assert {"tool", "python", "os-package", "kernel", "driver", "model", "model-file"} <= kinds
    assert inv.distro["codename"] == "jammy"
    assert any(k.startswith("local-ai:host:hostname-sha256") for k in inv.host)


def test_cyclonedx_valid_with_ml_bom(host: AppContext) -> None:
    result = generate_sbom(host, hardware=lambda ctx: HARDWARE)
    assert result.format == "cyclonedx"
    assert result.path.name.endswith(".cdx.json")
    assert (result.path.stat().st_mode & 0o777) == 0o640
    doc = json.loads(result.path.read_text())
    assert_valid("bom-1.7.schema.json", doc)
    assert doc["specVersion"] == "1.7"
    assert doc["serialNumber"].startswith("urn:uuid:")
    assert hashlib.sha256(result.path.read_bytes()).hexdigest() == result.sha256
    model = next(c for c in doc["components"] if c["type"] == "machine-learning-model")
    assert model["purl"].startswith("pkg:huggingface/Qwen/Qwen2.5-0.5B-Instruct@7ae5576")
    assert "modelCard" in model
    files = [c for c in doc["components"] if c["type"] == "file"]
    assert files
    assert all(c["hashes"][0]["alg"] == "SHA-256" for c in files)
    kernel = next(c for c in doc["components"] if c["name"] == "linux-kernel")
    assert kernel["version"] == "6.8.0-149-generic"
    refs = {c["bom-ref"] for c in doc["components"]}
    for dep in doc["dependencies"]:
        assert dep["ref"] in refs | {"host"}
        assert set(dep.get("dependsOn", [])) <= refs


def test_spdx_valid(host: AppContext) -> None:
    result = generate_sbom(
        host, SbomFormat.SPDX, include_os_packages=False, hardware=lambda ctx: HARDWARE
    )
    assert result.format == "spdx"
    doc = json.loads(result.path.read_text())
    assert_valid("spdx-2.3.schema.json", doc)
    assert doc["spdxVersion"] == "SPDX-2.3"
    assert not any("deb" in p.get("SPDXID", "") for p in doc["packages"])


def test_list_and_latest(host: AppContext, tmp_path: Path) -> None:
    out = tmp_path / "copy.cdx.json"
    generate_sbom(host, include_os_packages=False, hardware=lambda ctx: HARDWARE, output=out)
    generate_sbom(host, "spdx", include_os_packages=False, hardware=lambda ctx: HARDWARE)
    assert out.exists()
    listed = list_sboms(host)
    assert {r.format for r in listed} == {"cyclonedx", "spdx"}
    latest = latest_results(host)
    assert latest["sbom"]["format"] == "spdx"
    assert latest["report"] == {}


def test_unknown_engine_and_missing_syft(host: AppContext) -> None:
    with pytest.raises(LocalAIError, match="unknown SBOM engine"):
        generate_sbom(host, engine="trivy")
    with pytest.raises(LocalAIError, match="syft"):
        generate_sbom(host, engine="syft", hardware=lambda ctx: HARDWARE)


def test_cli_sbom(host: AppContext, console_stream: io.StringIO) -> None:
    result = CliRunner().invoke(security.app, ["sbom", "--no-os-packages", "-f", "spdx"], obj=host)
    assert result.exit_code == 0, result.output
    assert "SBOM written" in console_stream.getvalue()
    bad = CliRunner().invoke(security.app, ["sbom", "-f", "xml"], obj=host)
    assert bad.exit_code == 2
