"""Country of the publishing organization (flags on the console's Models page)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from local_ai_infra.models.origin import (
    COUNTRY_NAMES,
    ORGANIZATION_COUNTRY,
    country_name,
    organization_country,
)

FLAGS = Path(__file__).resolve().parents[3] / "src/local_ai_infra/webadmin/static/img/flags"
SEED = Path(__file__).resolve().parents[3] / "config/catalog/seed.yaml"


@pytest.mark.parametrize(
    ("organization", "code"),
    [
        ("Qwen (Alibaba)", "CN"),
        ("Mistral AI", "FR"),
        ("mistral ai", "FR"),
        ("Microsoft (intfloat)", "US"),
        ("TII", "AE"),
        ("Jina AI", "DE"),
        ("BigCode", None),  # collaboration: no single country
        ("hexgrad", None),  # individual publisher
        ("", None),
        (None, None),
    ],
)
def test_organization_country(organization: str | None, code: str | None) -> None:
    assert organization_country(organization) == code


def test_every_country_has_a_name_and_a_flag() -> None:
    for code in set(ORGANIZATION_COUNTRY.values()):
        assert country_name(code) == COUNTRY_NAMES[code]
        assert (FLAGS / f"{code.lower()}.svg").is_file()
    assert (FLAGS / "xx.svg").is_file()  # neutral marker


def test_seed_organizations_are_mapped_or_known_collaborations() -> None:
    data = yaml.safe_load(SEED.read_text(encoding="utf-8"))
    entries = data["entries"] if isinstance(data, dict) else data
    unmapped = {e["organization"] for e in entries if not organization_country(e["organization"])}
    assert unmapped <= {"BigCode", "hexgrad"}, unmapped
