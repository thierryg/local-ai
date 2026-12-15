"""Installer test harness.

* ``FakeModules`` replaces the lazy imports of the hardware, models, monitoring, webadmin and
  tuning packages (owned by other teams), so these tests do not depend on their progress.
* A pinned llama.cpp release is pre-seeded in the fake root (no download).
* HTTP health/smoke checks go to an ``httpx.MockTransport``; socket inspection is faked.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.paths import Paths
from local_ai_infra.runtimes import base, devices, load_versions
from local_ai_infra.services import installer as installer_mod
from local_ai_infra.services.installer import Installer, InstallOptions, InstallReport
from local_ai_infra.settings.web import WebSettings
from tests.conftest import FakeRunner

UBUNTU_2404 = 'ID=ubuntu\nID_LIKE=debian\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04.3 LTS"\n'


@dataclass
class FakeModules:
    """Stand-ins for the other packages' public functions, recording their calls."""

    verdict: str = "READY"
    calls: list[str] = field(default_factory=list)
    missing: set[str] = field(default_factory=set)
    monitoring_ok: bool = True
    web_ok: bool = True
    tuning_ok: bool = True
    model_dir: Path | None = None

    def lazy(self, module: str, *names: str) -> tuple[Callable[..., Any], ...]:
        if module in self.missing:
            raise ImportError(f"No module named {module!r}")
        # Names without a fake (Caddy layout, API site renderer...) use the real code: they
        # only compute paths and text.
        return tuple(
            getattr(self, f"_{n}")
            if hasattr(self, f"_{n}")
            else getattr(importlib.import_module(module), n)
            for n in names
        )

    # hardware
    def _run_system_check(self, ctx: AppContext) -> Any:
        self.calls.append("run_system_check")
        return SimpleNamespace(verdict=self.verdict, to_dict=lambda: {"verdict": self.verdict})

    def _collect_inventory(self, ctx: AppContext) -> Any:
        self.calls.append("collect_inventory")
        return SimpleNamespace(to_dict=lambda: {"gpus": []})

    # models
    def _load_catalog(self, ctx: AppContext) -> Any:
        return {}

    def _select_models_interactively(self, ctx: AppContext, catalog: Any, inv: Any) -> list[Any]:
        self.calls.append("select_models_interactively")
        return []

    def _install_model(self, ctx: AppContext, model_id: str, **kwargs: Any) -> Any:
        """Mimics models.install_model: takes an id, returns a LockEntry-like object."""
        self.calls.append(f"install_model:{model_id}")
        assert self.model_dir is not None
        name = f"{model_id.replace('/', '_')}.gguf"
        return SimpleNamespace(
            id=model_id,
            sha="0" * 40,
            store_path=str(self.model_dir),
            files=[SimpleNamespace(path=name)],
        )

    # monitoring
    def _plan_monitoring_stack(self, ctx: AppContext, inventory: Any) -> list[Any]:
        self.calls.append("plan_monitoring_stack")
        return [
            SimpleNamespace(name="prometheus", version="3.8.0", method="package", port=9090,
                            reason="metrics"),
            SimpleNamespace(name="alloy", version="1.12.0", method="package", port=12345,
                            reason="logs"),
        ]  # fmt: skip

    def _install_monitoring_stack(
        self, ctx: AppContext, tx: Any, components: list[Any], **kwargs: Any
    ) -> None:
        self.calls.append("install_monitoring_stack:" + ",".join(c.name for c in components))
        tx.write_file(ctx.paths.etc / "monitoring.marker", b"x\n", mode=0o640)

    def _verify_monitoring_stack(self, ctx: AppContext, components: list[Any]) -> list[Any]:
        return [SimpleNamespace(name="prometheus", ok=self.monitoring_ok, detail="scrape")]

    # web console
    def _collect_web_setup(self, ctx: AppContext, **kwargs: Any) -> Any:
        self.calls.append("collect_web_setup")
        assert "admin_password" not in kwargs  # only a file path, never the secret
        return SimpleNamespace(**kwargs, settings=WebSettings)

    def _plan_web_console(self, ctx: AppContext, answers: Any) -> list[Any]:
        return [SimpleNamespace(name="web console", detail=f"port {answers.port}")]

    def _install_web_console(self, ctx: AppContext, tx: Any, answers: Any) -> None:
        self.calls.append("install_web_console")

    def _verify_web_console(self, ctx: AppContext, answers: Any) -> list[Any]:
        return [SimpleNamespace(name="web console", ok=self.web_ok, detail="https")]

    # tuning
    def _evaluate_optimizations(
        self, ctx: AppContext, inv: Any, settings: Any, models: Any
    ) -> list[Any]:
        self.calls.append("evaluate_optimizations")
        return [
            SimpleNamespace(id="cpu-governor", title="performance governor", requires_reboot=False),
            SimpleNamespace(id="hugepages", title="transparent hugepages", requires_reboot=True),
        ]

    def _select_optimizations(
        self, ctx: AppContext, proposals: list[Any], **kwargs: Any
    ) -> list[Any]:
        self.calls.append(f"select_optimizations:{kwargs['profile']}")
        return [p for p in proposals if p.id not in kwargs["exclude"]]

    def _apply_optimizations(self, ctx: AppContext, tx: Any, selected: list[Any]) -> None:
        self.calls.append("apply_optimizations")

    def _verify_optimizations(self, ctx: AppContext, selected: list[Any]) -> list[Any]:
        return [SimpleNamespace(name="cpu-governor", ok=self.tuning_ok, detail="performance")]

    def _recommend_runtime_profile(self, facts: Any, settings: Any, models: Any) -> dict[str, Any]:
        return {"llama.cpp": SimpleNamespace(args=["--flash-attn", "on"], env={}, notes=[])}

    _HostFacts = SimpleNamespace(from_inventory_dict=lambda d: SimpleNamespace(**d))


@dataclass
class Harness:
    root: Path
    runner: FakeRunner
    fakes: FakeModules
    make_ctx: Callable[..., AppContext]
    http_status: dict[str, int]

    def run(self, ctx: AppContext | None = None, **options: Any) -> InstallReport:
        ctx = ctx or self.make_ctx()
        options.setdefault("health_timeout", 0.0)
        return Installer(ctx, InstallOptions(**options), sleep=lambda _s: None).run()

    def first_run_script(self) -> None:
        self.runner.script[("getent", "passwd")] = (2, "", "")
        self.runner.script[("getent", "group")] = (2, "", "")
        self.runner.script[("systemctl", "is-enabled")] = (1, "", "")
        self.runner.script[("systemctl", "is-active")] = (3, "", "")

    def installed_script(self) -> None:
        for key in (("getent", "passwd"), ("getent", "group"), ("systemctl", "is-enabled"),
                    ("systemctl", "is-active")):  # fmt: skip
            self.runner.script[key] = (0, "", "")

    @property
    def unit(self) -> Path:
        return self.root / "etc/systemd/system/local-ai-llama.service"


@pytest.fixture
def harness(
    fake_root: Path,
    console: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Harness:
    (fake_root / "etc").mkdir()
    (fake_root / "etc/os-release").write_text(UBUNTU_2404, encoding="utf-8")
    monkeypatch.setattr(devices, "machine_arch", lambda: "x86_64")
    # Pre-seed the pinned llama.cpp release: install() then only switches 'current'.
    pins = load_versions().llama_cpp
    asset = pins.asset_for("x86_64", "cpu")
    assert asset is not None
    release = fake_root / "opt/local-ai/llama.cpp" / f"{pins.version}-cpu"
    release.mkdir(parents=True)
    (release / "llama-server").write_text("#!bin")
    (release / ".local-ai-release.json").write_text(
        json.dumps(
            {
                "version": pins.version,
                "backend": "cpu",
                "files": {f.name: f.sha256 for f in asset.files},
            }
        )
    )
    runner = FakeRunner(console)
    runner.available.add("systemctl")
    runner.script[("dpkg-query",)] = (0, "install ok installed", "")
    fakes = FakeModules(model_dir=tmp_path / "models")
    monkeypatch.setattr(installer_mod, "_lazy", fakes.lazy)
    monkeypatch.setattr(installer_mod, "listening_addresses", lambda ctx, port: ["127.0.0.1"])
    http_status: dict[str, int] = {"/health": 200, "/v1/models": 200, "/readyz": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(http_status.get(request.url.path, 404), json={"data": []})

    monkeypatch.setattr(
        base,
        "http_client",
        lambda timeout=5.0: httpx.Client(transport=httpx.MockTransport(handler)),
    )

    def make_ctx(**kwargs: Any) -> AppContext:
        kwargs.setdefault("assume_yes", True)
        kwargs.setdefault("interactive", False)
        return AppContext(console=console, paths=Paths(fake_root), runner=runner, **kwargs)

    return Harness(fake_root, runner, fakes, make_ctx, http_status)
