"""Country of the organization that publishes a catalog model (shown with a flag).

The catalog records the publishing organization (``CatalogEntry.organization``); this module
maps it to the ISO 3166-1 alpha-2 code of the organization's headquarters, as stated on the
organization's own site (retrieved 2026-12-16). It is informational: a model's weights, its
training data and its contributors can come from anywhere. Collaborations and individual
publishers have no single country: ``None`` (the console shows a neutral marker).

Matching is by the leading organization name, case-insensitive: ``"Qwen (Alibaba)"`` and
``"Microsoft (intfloat)"`` resolve through their parenthesized parent too.
"""

from __future__ import annotations

import re

# organization (lower case) -> ISO 3166-1 alpha-2 of its headquarters
ORGANIZATION_COUNTRY: dict[str, str] = {
    "ai2": "US",  # Allen Institute for AI, Seattle
    "alibaba": "CN",  # Hangzhou
    "anthropic": "US",
    "baai": "CN",  # Beijing Academy of Artificial Intelligence
    "cohere": "CA",  # Toronto
    "deepseek": "CN",  # Hangzhou
    "google": "US",
    "ibm": "US",
    "jina ai": "DE",  # Berlin
    "meta": "US",
    "microsoft": "US",
    "mistral ai": "FR",  # Paris
    "moonshot ai": "CN",
    "nvidia": "US",
    "openai": "US",
    "opengvlab": "CN",  # Shanghai AI Laboratory
    "qwen": "CN",  # Alibaba Cloud
    "stability ai": "GB",
    "tii": "AE",  # Technology Innovation Institute, Abu Dhabi
    "z.ai": "CN",  # Zhipu AI, Beijing
    "zhipu ai": "CN",
}

COUNTRY_NAMES: dict[str, str] = {
    "AE": "United Arab Emirates",
    "CA": "Canada",
    "CN": "China",
    "DE": "Germany",
    "FR": "France",
    "GB": "United Kingdom",
    "US": "United States",
}

_PAREN = re.compile(r"^(?P<head>[^()]+?)\s*(?:\((?P<inner>[^()]+)\))?\s*$")


def organization_country(organization: str | None) -> str | None:
    """ISO code of the organization's headquarters, or ``None`` (unknown, collaboration)."""
    if not organization:
        return None
    match = _PAREN.match(organization.strip())
    names = [organization.strip()]
    if match:
        names += [match.group("head") or "", match.group("inner") or ""]
    for name in names:
        code = ORGANIZATION_COUNTRY.get(name.strip().lower())
        if code:
            return code
    return None


def country_name(code: str | None) -> str | None:
    return COUNTRY_NAMES.get(code or "")
