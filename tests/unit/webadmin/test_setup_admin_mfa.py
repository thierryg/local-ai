"""``collect_web_setup(admin_mfa=...)``: explicit policy, kept on re-run, written to web.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest

from local_ai_infra.core.context import AppContext
from local_ai_infra.core.errors import ConfigError
from local_ai_infra.webadmin.setup import collect_web_setup

from .test_setup import password_file


def _collect(ctx: AppContext, tmp_path: Path, **kw: object) -> object:
    return collect_web_setup(
        ctx, port=9443, domain=None, tls_mode="internal", acme_email=None, cert=None,
        key=None, admin_user="admin", admin_password_file=password_file(tmp_path),
        environ={}, **kw,  # type: ignore[arg-type]
    )  # fmt: skip


def test_default_policy_is_optional(app_ctx: AppContext, tmp_path: Path) -> None:
    answers = _collect(app_ctx, tmp_path)
    assert answers.settings().admin_mfa == "optional"  # type: ignore[attr-defined]


def test_explicit_policy(app_ctx: AppContext, tmp_path: Path) -> None:
    answers = _collect(app_ctx, tmp_path, admin_mfa="required")
    assert answers.settings().admin_mfa == "required"  # type: ignore[attr-defined]


def test_rerun_keeps_the_current_policy(app_ctx: AppContext, tmp_path: Path) -> None:
    web_yaml = app_ctx.paths.etc / "web.yaml"
    web_yaml.parent.mkdir(parents=True, exist_ok=True)
    web_yaml.write_text("web:\n  public_port: 9443\n  admin_mfa: required\n")
    answers = _collect(app_ctx, tmp_path)
    assert answers.admin_mfa == "required"  # type: ignore[attr-defined]


def test_invalid_policy_rejected(app_ctx: AppContext, tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        _collect(app_ctx, tmp_path, admin_mfa="always")
