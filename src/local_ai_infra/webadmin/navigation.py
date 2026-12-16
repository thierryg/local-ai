"""Grouped, collapsible sidebar of the admin console (built in Python, rendered by base.html).

Every page module registers its own entry with :func:`register_nav`; nothing else has to
edit a shared list::

    from local_ai_infra.i18n import N_
    from local_ai_infra.webadmin.navigation import register_nav

    register_nav("smtp", N_("SMTP"), "/admin/smtp", section="settings", order=10)

``key`` is the ``page=`` value the page passes to ``render`` (it marks the current entry).
Registering the same key again replaces the entry (idempotent: ``create_app`` may run
several times in one process, e.g. in tests). Sections are fixed (:data:`SECTIONS`) so the
sidebar keeps a stable, professional order; an unknown section raises ``ValueError``.

Labels and section titles are English message keys marked with ``N_`` (translated by
``base.html``).

The template receives :data:`SIDEBAR` (falsy pages such as the login form pass ``()``).
Iterating it yields :class:`NavGroup` objects in section order, entries sorted by
``order`` then label. Groups are ``<details>`` elements: collapsible without JavaScript;
``admin.js`` remembers collapsed groups in ``localStorage``.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, field

from local_ai_infra.i18n import N_

SECTIONS: tuple[tuple[str, str], ...] = (
    ("overview", N_("Overview")),
    ("inference", N_("Inference")),
    ("hardware", N_("Hardware")),
    ("access", N_("Users & access")),
    ("operations", N_("Operations")),
    ("observability", N_("Observability")),
    ("security", N_("Security")),
    ("settings", N_("Settings")),
)
_SECTION_TITLES = dict(SECTIONS)


@dataclass(frozen=True)
class NavItem:
    key: str
    label: str
    href: str
    section: str
    order: int = 100
    external: bool = False


@dataclass(frozen=True)
class NavGroup:
    key: str
    title: str
    items: tuple[NavItem, ...] = field(default_factory=tuple)

    def contains(self, page: str | None) -> bool:
        return any(item.key == page for item in self.items)


class Sidebar:
    """Thread-safe registry of navigation entries."""

    def __init__(self) -> None:
        self._items: dict[str, NavItem] = {}
        self._lock = threading.Lock()

    def register(
        self,
        key: str,
        label: str,
        href: str,
        *,
        section: str,
        order: int = 100,
        external: bool = False,
    ) -> NavItem:
        if section not in _SECTION_TITLES:
            raise ValueError(f"unknown navigation section {section!r}")
        if not href.startswith("/admin") and not external:
            raise ValueError(f"navigation target must be a console path: {href!r}")
        item = NavItem(key, label, href, section, order, external)
        with self._lock:
            self._items[key] = item
        return item

    def unregister(self, key: str) -> None:
        with self._lock:
            self._items.pop(key, None)

    def groups(self) -> list[NavGroup]:
        with self._lock:
            items = list(self._items.values())
        result = []
        for key, title in SECTIONS:
            members = sorted(
                (i for i in items if i.section == key), key=lambda i: (i.order, i.label)
            )
            if members:
                result.append(NavGroup(key, title, tuple(members)))
        return result

    def section_of(self, page: str | None) -> str | None:
        with self._lock:
            item = self._items.get(page or "")
        return item.section if item else None

    def items(self) -> list[NavItem]:
        return [i for g in self.groups() for i in g.items]

    def __iter__(self) -> Iterator[NavGroup]:
        return iter(self.groups())

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)

    def __bool__(self) -> bool:
        return True


SIDEBAR = Sidebar()


def register_nav(
    key: str,
    label: str,
    href: str,
    *,
    section: str,
    order: int = 100,
    external: bool = False,
) -> NavItem:
    """Add (or replace) a sidebar entry. See the module docstring."""
    return SIDEBAR.register(key, label, href, section=section, order=order, external=external)


# Built-in pages of webadmin/app.py and the pages of the other console modules that already
# exist. Modules added later call register_nav themselves.
_BUILTIN: tuple[tuple[str, str, str, str, int], ...] = (
    ("dashboard", N_("Dashboard"), "/admin/", "overview", 10),
    ("inventory", N_("Inventory"), "/admin/inventory", "hardware", 40),
    ("models", N_("Models"), "/admin/models", "inference", 20),
    ("runtimes", N_("Runtimes"), "/admin/runtimes", "inference", 10),
    ("gpu", N_("GPU"), "/admin/gpu", "hardware", 10),
    ("usage", N_("Usage & probes"), "/admin/usage", "observability", 10),
    ("clients", N_("Tokens & clients"), "/admin/clients", "access", 40),
    ("chat-users", N_("Chat users & groups"), "/admin/chat-users", "access", 10),
    ("credentials", N_("Credentials"), "/admin/credentials", "access", 30),
    ("security", N_("CVE & SBOM"), "/admin/security", "security", 10),
    ("certificates", N_("Certificates"), "/admin/certificates", "security", 20),
    ("jobs", N_("Jobs"), "/admin/jobs", "operations", 10),
    ("system", N_("Logs & journal"), "/admin/system", "operations", 20),
    ("settings", N_("Console"), "/admin/settings", "settings", 20),
)
for _key, _label, _href, _section, _order in _BUILTIN:
    register_nav(_key, _label, _href, section=_section, order=_order)


__all__ = ["SECTIONS", "SIDEBAR", "NavGroup", "NavItem", "Sidebar", "register_nav"]
