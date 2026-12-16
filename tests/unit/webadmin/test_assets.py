"""Vendored assets: pinned SRI, license, and templates compatible with the strict CSP."""

from __future__ import annotations

import base64
import hashlib
import re
import tomllib
from pathlib import Path

from local_ai_infra import webadmin
from local_ai_infra.webadmin import caddy

PKG = Path(webadmin.__file__).parent


def test_htmx_sri_matches_vendored_file() -> None:
    data = (PKG / "static" / "js" / "htmx.min.js").read_bytes()
    sri = "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode()
    versions = tomllib.loads((caddy.data_dir() / "web-versions.toml").read_text())
    assert versions["htmx"]["sri"] == sri
    assert f'integrity="{sri}"' in (PKG / "templates" / "base.html").read_text()
    assert (PKG / "static" / "js" / "htmx.LICENSE").is_file()


def test_templates_have_no_inline_script_or_style() -> None:
    for template in (PKG / "templates").rglob("*.html"):  # includes templates/ai/
        text = template.read_text()
        # External scripts only; the JSON data block of the translations is never executed.
        assert not re.search(r'<script(?![^>]*\bsrc=)(?! type="application/json")', text), (
            template.name
        )
        assert "<style" not in text, template.name
        assert " style=" not in text, template.name
        assert not re.search(r"\son[a-z]+=", text), template.name  # no inline handlers
        assert "hx-on" not in text, template.name
        assert "js:" not in text, template.name


def test_caddy_pins() -> None:
    versions = caddy.load_versions()
    assert versions["caddy"]["version"] == "2.11.9"
    for arch in ("amd64", "arm64"):
        assert re.fullmatch(r"[0-9a-f]{64}", versions["caddy"]["sha256"][arch])
