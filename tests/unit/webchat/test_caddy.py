"""Caddy site of the web chat: rendering, header hygiene, validation with a real Caddy."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from local_ai_infra.core.errors import ConfigError
from local_ai_infra.settings.chat import ChatSettings
from local_ai_infra.settings.web import WebSettings
from local_ai_infra.webchat.caddy import STRIPPED_HEADERS, render_chat_site


def caddy_binary() -> str | None:
    """``LOCAL_AI_TEST_CADDY`` (pinned release downloaded by the developer) or ``caddy``."""
    candidate = os.environ.get("LOCAL_AI_TEST_CADDY") or shutil.which("caddy")
    return candidate if candidate and Path(candidate).is_file() else None


CADDY = caddy_binary()
WEB = WebSettings(domain="ai.example.org", extra_names=("192.0.2.10",))


def test_builtin_site_proxies_everything_to_the_chat_service() -> None:
    text = render_chat_site(WEB, ChatSettings(public_port=443))
    assert text.splitlines()[2] == "https://ai.example.org:443, https://192.0.2.10:443 {"
    assert "\ttls internal" in text
    assert "\treverse_proxy 127.0.0.1:8091 {\n\t\tflush_interval -1" in text
    assert "forward_auth" not in text
    assert "max_size 4MB" in text
    for name in STRIPPED_HEADERS:
        assert f"\trequest_header -{name}\n" in text
    assert "encode" not in text  # no compression of event streams


def test_third_party_site_uses_forward_auth_in_order() -> None:
    text = render_chat_site(WEB, ChatSettings(frontend="openwebui", public_port=8444))
    assert "handle /_auth/* {\n\t\treverse_proxy 127.0.0.1:8091\n\t}" in text
    route = text[text.index("route {") :]
    order = [
        route.index("forward_auth 127.0.0.1:8091"),
        route.index("uri /_auth/verify"),
        route.index("copy_headers X-Local-AI-User X-Local-AI-Email X-Local-AI-Name"),
        route.index("request_header Cookie"),
        route.index("reverse_proxy 127.0.0.1:8092"),
    ]
    assert order == sorted(order)
    assert text.index("request_header -X-Local-AI-*") < text.index("handle /_auth/*")
    assert "__Host\\-lai_session" in text  # the console cookie never reaches the container


def test_letsencrypt_and_provided_modes() -> None:
    le = WebSettings(tls_mode="letsencrypt", domain="ai.example.org", acme_email="ops@example.org")
    assert "issuer acme" in render_chat_site(le, ChatSettings())
    provided = WebSettings(
        tls_mode="provided", cert_file="/etc/local-ai/caddy/tls/c.pem",
        key_file="/etc/local-ai/caddy/tls/k.pem",
    )  # fmt: skip
    assert "tls /etc/local-ai/caddy/tls/c.pem /etc/local-ai/caddy/tls/k.pem" in render_chat_site(
        provided, ChatSettings()
    )


def test_port_clash_is_refused() -> None:
    with pytest.raises(ConfigError):
        render_chat_site(WebSettings(public_port=9443), ChatSettings(public_port=9443))
    with pytest.raises(ConfigError):
        render_chat_site(WebSettings(), ChatSettings(public_port=80))


@pytest.mark.skipif(CADDY is None, reason="caddy binary not installed (LOCAL_AI_TEST_CADDY)")
@pytest.mark.parametrize("frontend", ["builtin", "openwebui", "librechat"])
def test_site_validates_with_caddy(tmp_path: Path, frontend: str) -> None:
    site = render_chat_site(WEB, ChatSettings(frontend=frontend, public_port=8444))  # type: ignore[arg-type]
    path = tmp_path / "Caddyfile"
    path.write_text("{\n\tadmin off\n}\n\n" + site)
    env = {**os.environ, "XDG_DATA_HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)}
    result = subprocess.run(
        [CADDY or "caddy", "adapt", "--config", str(path), "--adapter", "caddyfile"],
        capture_output=True, text=True, timeout=60, check=False, env=env,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    dumped = json.dumps(config)
    assert '"X-Local-AI-*"' in dumped
    if frontend != "builtin":
        assert '"/_auth/verify"' in dumped or "/_auth/verify" in dumped
