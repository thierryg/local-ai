"""integrations/ is generated from the adapters and must stay in sync with them."""

from __future__ import annotations

from pathlib import Path

from local_ai_infra.clients.examples import expected_tree, readme
from local_ai_infra.clients.registry import all_adapters, get_adapter

INTEGRATIONS = Path(__file__).resolve().parents[3] / "integrations"
REGENERATE = "python -m local_ai_infra.clients.examples integrations"


def test_integrations_tree_is_up_to_date() -> None:
    expected = expected_tree()
    actual = {
        str(p.relative_to(INTEGRATIONS)): p.read_text(encoding="utf-8")
        for p in INTEGRATIONS.rglob("*")
        if p.is_file()
    }
    stale = sorted(k for k in expected if actual.get(k) != expected[k])
    extra = sorted(set(actual) - set(expected))
    assert not stale, f"outdated files (run `{REGENERATE}`): {stale}"
    assert not extra, f"unexpected files under integrations/: {extra}"


def test_every_client_has_a_readme_with_required_sections() -> None:
    for adapter in all_adapters():
        text = readme(adapter)
        assert "Support level" in text
        assert "## Sources" in text
        if adapter.supported:
            for section in (
                "## Install",
                "## Adaptation steps",
                "## Generated files",
                "## Environment",
                "## Verification",
                "## Limitations",
                "## Unverified",
            ):
                assert section in text, (adapter.name, section)


def test_gemini_readme_explains_why() -> None:
    text = readme(get_adapter("gemini-cli"))
    assert "## Not supported" in text
    assert "GOOGLE_GEMINI_BASE_URL" in text
