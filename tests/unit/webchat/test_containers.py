"""Shared container plumbing of the third-party chat front ends (FakeRunner, fake root)."""

from __future__ import annotations

import stat
from pathlib import Path

import httpx
import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError, PrecheckError
from local_ai_infra.webchat.frontends import containers as c
from tests.conftest import FakeRunner

PODMAN = "/usr/bin/podman"


def write_config(root: Path, text: str) -> None:
    path = root / "etc" / "local-ai" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# -- pinned images -----------------------------------------------------------------------------
def test_catalog_pins_every_image_by_digest() -> None:
    images = c.load_images()
    assert set(images) == {"openwebui", "librechat", "mongodb"}
    for spec in images.values():
        assert spec.ref == f"{spec.image}@{spec.digest}"
        assert spec.digest.startswith("sha256:")
        assert len(spec.digest) == 71
        assert spec.source.startswith("https://")
        assert spec.verified == "2026-12-15"
    assert images["openwebui"].tag.endswith("-slim")


def test_catalog_refuses_an_unpinned_image(tmp_path: Path) -> None:
    bad = tmp_path / "x.toml"
    bad.write_text(
        '[images.x]\nname="x"\nimage="r/x"\ntag="1"\nversion="1"\ndigest="latest"\n'
        'license="MIT"\nsource="https://x"\nverified="2026-12-15"\n'
    )
    with pytest.raises(ConfigError, match="digest"):
        c.load_images(bad)
    with pytest.raises(ConfigError, match="no pinned image"):
        c.image_spec("nope")


# -- engine ----------------------------------------------------------------------------------
def test_engine_auto_prefers_podman(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    fake_runner.available = {"docker", "podman"}
    assert c.detect_engine(app_ctx) == PODMAN
    fake_runner.available = {"docker"}
    assert c.detect_engine(app_ctx) == "/usr/bin/docker"
    assert c.engine_name("/usr/bin/docker") == "docker"


def test_engine_explicit_choice_and_missing(
    app_ctx: AppContext, fake_runner: FakeRunner, fake_root: Path
) -> None:
    write_config(fake_root, "chat:\n  container_engine: docker\n")
    fake_runner.available = {"podman"}
    with pytest.raises(PrecheckError, match="docker"):
        c.detect_engine(app_ctx)
    fake_runner.available = set()
    with pytest.raises(PrecheckError):
        c.detect_engine(app_ctx)


# -- env files and secrets -------------------------------------------------------------------
def test_env_file_is_literal_key_value() -> None:
    text = c.render_env_file({"A": "x y=z", "B_2": ""}, header="line one\nline two")
    assert text == "# line one\n# line two\nA=x y=z\nB_2=\n"
    with pytest.raises(ConfigError, match="newline"):
        c.render_env_file({"A": "x\ny"})
    for key in ("1A", "A-B", ""):
        with pytest.raises(ConfigError, match="name"):
            c.render_env_file({key: "v"})


def test_secret_generated_once_and_private(app_ctx: AppContext, fake_root: Path) -> None:
    path = fake_root / "etc" / "local-ai" / "chat" / "x" / "secrets" / "s"
    with app_ctx.transaction("t") as tx:
        first = c.ensure_secret(app_ctx, tx, path, nbytes=16)
    assert len(first) == 32
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    with app_ctx.transaction("t") as tx:
        assert c.ensure_secret(app_ctx, tx, path) == first


# -- images we pulled ------------------------------------------------------------------------
def test_pull_only_missing_and_remove_only_ours(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    ours, theirs = "r/a@sha256:" + "a" * 64, "r/b@sha256:" + "b" * 64
    fake_runner.script[(PODMAN, "image", "inspect", ours)] = (1, "", "no such image")
    with app_ctx.transaction("t") as tx:
        assert c.pull_images(app_ctx, tx, PODMAN, "fe", [ours, theirs]) == [ours]
    assert (PODMAN, "pull", ours) in fake_runner.calls
    assert (PODMAN, "pull", theirs) not in fake_runner.calls
    assert c.pulled_images(app_ctx, "fe") == [ours]

    fake_runner.script[(PODMAN, "image", "inspect", ours)] = (0, "", "")
    fake_runner.calls.clear()
    with app_ctx.transaction("t") as tx:
        c.remove_pulled_images(app_ctx, tx, PODMAN, "fe")
    assert (PODMAN, "rmi", ours) in fake_runner.calls
    assert not any(call[:2] == (PODMAN, "rmi") and theirs in call for call in fake_runner.calls)
    assert c.pulled_images(app_ctx, "fe") == []


def test_pull_rolled_back_on_failure(app_ctx: AppContext, fake_runner: FakeRunner) -> None:
    ref = "r/a@sha256:" + "a" * 64
    fake_runner.script[(PODMAN, "image", "inspect", ref)] = (1, "", "")

    class Boom(Exception):
        pass

    def failing_install() -> None:
        with app_ctx.transaction("t") as tx:
            c.pull_images(app_ctx, tx, PODMAN, "fe", [ref])
            raise Boom

    with pytest.raises(Boom):
        failing_install()
    assert fake_runner.calls[-1] == (PODMAN, "rmi", ref)
    assert c.pulled_images(app_ctx, "fe") == []


# -- units -----------------------------------------------------------------------------------
def test_enable_units_restarts_only_running_changed_units(
    app_ctx: AppContext, fake_runner: FakeRunner
) -> None:
    fake_runner.script[("systemctl", "is-active", "--quiet", "b.service")] = (3, "", "")
    with app_ctx.transaction("t") as tx:
        c.enable_units(app_ctx, tx, ["a.service", "b.service"], changed=True)
    assert ("systemctl", "restart", "a.service") in fake_runner.calls
    assert ("systemctl", "restart", "b.service") not in fake_runner.calls
    fake_runner.calls.clear()
    with app_ctx.transaction("t") as tx:
        c.enable_units(app_ctx, tx, ["a.service"], changed=False)
    assert not any(call[1] == "restart" for call in fake_runner.calls)


def test_render_unit_requires_every_placeholder() -> None:
    with pytest.raises(ConfigError, match="placeholder"):
        c.render_unit("local-ai-openwebui.service", {"ENGINE": PODMAN})


# -- checks ----------------------------------------------------------------------------------
def test_login_gate(app_ctx: AppContext) -> None:
    seen: list[httpx.Request] = []

    def redirect(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": "/_auth/login?next=%2F"})

    check = c.check_login_gate(app_ctx, transport=httpx.MockTransport(redirect))
    assert check.ok
    assert seen[0].url.host == "127.0.0.1"
    assert seen[0].headers["host"] == "localhost"
    assert seen[0].extensions["sni_hostname"] == "localhost"
    open_site = httpx.MockTransport(lambda r: httpx.Response(200, text="chat"))
    assert not c.check_login_gate(app_ctx, transport=open_site).ok


def test_gateway_models_probe(app_ctx: AppContext) -> None:
    def api(request: httpx.Request) -> httpx.Response:
        assert request.url.port == 8081
        assert request.headers["authorization"] == "Bearer tok"
        assert request.headers["x-local-ai-user"] == "alice"
        return httpx.Response(200, json={"object": "list", "data": []})

    transport = httpx.MockTransport(api)
    common = {"user_header": "X-Local-AI-User", "transport": transport}
    token = "tok"  # noqa: S105 - test value
    assert c.check_gateway_models(app_ctx, token=token, user_value="alice", **common).ok
    no_user = c.check_gateway_models(app_ctx, token=token, user_value=None, **common)
    assert no_user.ok
    assert no_user.warning
    assert not c.check_gateway_models(app_ctx, token=None, user_value="alice", **common).ok


def test_public_url(app_ctx: AppContext, fake_root: Path) -> None:
    assert c.chat_public_url(app_ctx) == "https://localhost"
    write_config(fake_root, "chat:\n  public_port: 8443\nweb:\n  domain: chat.example.org\n")
    ctx = AppContext(console=app_ctx.console, paths=app_ctx.paths, runner=app_ctx.runner)
    assert c.chat_public_url(ctx) == "https://chat.example.org:8443"
