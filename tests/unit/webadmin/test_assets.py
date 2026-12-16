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


CHAT_STATIC = PKG.parent / "webchat" / "static"
ADMIN_STATIC = PKG / "static"
SHARED = {
    # chat copy (webchat/static/...) -> admin copy (webadmin/static/...)
    "pico.min.css": "css/pico.min.css",
    "pico.LICENSE.md": "css/pico.LICENSE.md",
    "lai-theme.css": "css/lai-theme.css",
    "lai-shell.js": "js/lai-shell.js",
    "logo.svg": "img/logo.svg",
    "logo-dark.svg": "img/logo-dark.svg",
    "logo-icon.svg": "img/logo-icon.svg",
    "logo-mono.svg": "img/logo-mono.svg",
    **{f"icons/{p.name}": f"css/icons/{p.name}" for p in (CHAT_STATIC / "icons").glob("*.svg")},
}


def test_pico_matches_pin() -> None:
    versions = tomllib.loads((caddy.data_dir() / "web-versions.toml").read_text())
    pin = versions["pico"]
    assert pin["license"] == "MIT"
    for path in (CHAT_STATIC / "pico.min.css", ADMIN_STATIC / "css" / "pico.min.css"):
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == pin["sha256"], path
        assert f"Pico CSS ✨ v{pin['version']}".encode() in data[:200], path


def test_shared_identity_files_are_identical() -> None:
    assert len(SHARED) > 10
    for chat, admin in SHARED.items():
        assert (CHAT_STATIC / chat).read_bytes() == (ADMIN_STATIC / admin).read_bytes(), chat


def test_theme_icons_cover_every_pico_data_icon() -> None:
    """Pico's data: URI icons are refused by the CSP: every --pico-icon-* is redefined."""
    pico = (CHAT_STATIC / "pico.min.css").read_text(encoding="utf-8")
    theme = (CHAT_STATIC / "lai-theme.css").read_text(encoding="utf-8")
    for name in set(re.findall(r"(--pico-icon-[a-z-]+):url\(\"data:", pico)):
        match = re.search(rf'{name}: url\("(icons/[a-z-]+\.svg)"\)', theme)
        assert match, name
        assert (CHAT_STATIC / match.group(1)).is_file(), name
    assert 'url("data:' not in theme
    assert "url(data:" not in theme
    assert "@import" not in theme
    assert "http" not in theme.replace("http://www.w3.org", "")


def test_logos_are_small_self_contained_svg() -> None:
    for name in ("logo.svg", "logo-dark.svg", "logo-icon.svg", "logo-mono.svg"):
        text = (CHAT_STATIC / name).read_text(encoding="utf-8")
        assert "<svg" in text, name
        assert len(text) < 4096, name
        forbidden_parts = ("<image", "href=", "data:", "<script", "<style", "@import", "<foreign")
        for forbidden in forbidden_parts:
            assert forbidden not in text, (name, forbidden)


def test_pages_link_the_favicon_and_the_theme_in_order() -> None:
    for template, prefix in (
        (PKG / "templates" / "base.html", "/admin/static/css/"),
        (PKG / "templates" / "login.html", "/admin/static/css/"),
        (PKG / "templates" / "login_mfa.html", "/admin/static/css/"),
        (PKG.parent / "webchat" / "templates" / "base.html", "/_auth/static/"),
    ):
        text = template.read_text(encoding="utf-8")
        assert 'rel="icon" type="image/svg+xml"' in text, template
        order = [text.index(prefix + css) for css in ("pico.min.css", "lai-theme.css")]
        assert order == sorted(order), template
        assert "data-theme=" in text, template
