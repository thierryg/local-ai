"""Distribution OVAL feeds (Canonical, Debian, Red Hat): CVEs of installed OS packages.

Why OVAL: it is the format every Tier 1 vendor publishes officially for machine matching
(Canonical CVE OVAL, Debian security team OVAL, Red Hat OVAL v2), so one evaluator serves
Ubuntu, Debian and the RHEL family. The feeds are large (Ubuntu jammy: 15 MB bz2 / 386 MB
XML), so they are cached and parsed with ``iterparse`` (constant memory per element).

Evaluator (subset of OVAL 5.11, documented limits):

* ``dpkginfo_test`` / ``rpminfo_test``: package presence and ``evr`` "less than" comparison
  (Debian policy / rpmvercmp). A state with only ``signature_keyid`` counts as satisfied
  (vendor-signed packages assumed). A test without a state means "package present, no fix
  published" (Ubuntu "may need fixing"): reported as *unfixed*.
* Platform tests (``textfilecontent54_test``, ``family_test``, ``rpmverifyfile_test``) are
  true because the feed was selected for this release; ``check="none satisfy"`` makes them
  false (Red Hat's "must be installed" guard).
* ``uname_test`` without a state is true (Debian "all architectures"); with a state
  (running-kernel checks) and ``variable_test`` it is *not evaluated* (three-valued logic:
  the definition is skipped and counted).
* Debian objects name source packages: names are matched against binary names first, then
  source names (with the source version).
"""

from __future__ import annotations

import bz2
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any
from xml.etree.ElementTree import Element, iterparse

from local_ai_infra.security.versions import compare_deb, compare_rpm

_CVE = re.compile(r"CVE-\d{4}-\d{4,}")

PLATFORM_TESTS = frozenset({"textfilecontent54_test", "family_test", "rpmverifyfile_test"})
PACKAGE_TESTS = frozenset({"dpkginfo_test", "rpminfo_test"})


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


@dataclass
class OvalTest:
    kind: str
    object_ref: str | None
    state_ref: str | None
    check: str
    check_existence: str


@dataclass
class OvalState:
    evr: str | None = None
    operation: str | None = None
    signature_only: bool = False
    other: bool = False


@dataclass
class OvalDefinition:
    id: str
    title: str
    severity: str | None
    cves: list[dict[str, str | None]]
    advisory_refs: list[tuple[str, str]]
    criteria: tuple[Any, ...]
    """Nested tuples: ("criteria", operator, negate, [children]) / ("criterion", test, negate)
    / ("extend", ref, negate)."""


@dataclass
class OvalFeed:
    definitions: list[OvalDefinition] = field(default_factory=list)
    tests: dict[str, OvalTest] = field(default_factory=dict)
    objects: dict[str, tuple[list[str], str | None]] = field(default_factory=dict)
    """object id -> (names, variable ref)."""
    states: dict[str, OvalState] = field(default_factory=dict)
    variables: dict[str, list[str]] = field(default_factory=dict)
    generated: str | None = None
    product: str | None = None

    def object_names(self, ref: str | None) -> list[str]:
        if ref is None or ref not in self.objects:
            return []
        names, var = self.objects[ref]
        return names + (self.variables.get(var, []) if var else [])


def _criteria(elem: Element) -> tuple[Any, ...]:
    children: list[tuple[Any, ...]] = []
    for child in elem:
        tag = _local(child.tag)
        negate = child.get("negate") == "true"
        if tag == "criteria":
            children.append(_criteria(child))
        elif tag == "criterion":
            children.append(("criterion", child.get("test_ref", ""), negate))
        elif tag == "extend_definition":
            children.append(("extend", child.get("definition_ref", ""), negate))
    return ("criteria", elem.get("operator", "AND").upper(), elem.get("negate") == "true", children)


def _definition(elem: Element) -> OvalDefinition | None:
    if elem.get("class") not in ("vulnerability", "patch"):
        return None
    meta = next((c for c in elem if _local(c.tag) == "metadata"), None)
    crit = next((c for c in elem if _local(c.tag) == "criteria"), None)
    if meta is None or crit is None:
        return None
    title = ""
    severity: str | None = None
    cves: dict[str, dict[str, str | None]] = {}
    refs: list[tuple[str, str]] = []
    for node in meta.iter():
        tag = _local(node.tag)
        if tag == "title":
            title = (node.text or "").strip()
        elif tag == "reference":
            source, ref_id, url = (
                node.get("source", ""),
                node.get("ref_id", ""),
                node.get("ref_url", ""),
            )
            if source.upper() == "CVE" and _CVE.fullmatch(ref_id):
                cves.setdefault(ref_id, {"id": ref_id, "url": url})
            elif ref_id:
                refs.append((ref_id, url))
        elif tag == "severity":
            severity = (node.text or "").strip() or None
        elif tag == "cve":
            cve_id = (node.text or "").strip()
            if _CVE.fullmatch(cve_id):
                entry = cves.setdefault(cve_id, {"id": cve_id, "url": None})
                entry["href"] = node.get("href")
                entry["priority"] = node.get("priority") or node.get("impact")
                # Ubuntu: cvss_vector/cvss_score; Red Hat: cvss3="9.8/CVSS:3.1/...".
                if node.get("cvss_vector"):
                    entry["cvss_vector"] = node.get("cvss_vector")
                    entry["cvss_score"] = node.get("cvss_score")
                elif node.get("cvss3") and "/" in node.get("cvss3", ""):
                    score, vector = node.get("cvss3", "").split("/", 1)
                    entry["cvss_vector"], entry["cvss_score"] = vector, score
    if not cves:
        return None
    return OvalDefinition(
        id=elem.get("id", ""),
        title=title,
        severity=severity,
        cves=list(cves.values()),
        advisory_refs=refs,
        criteria=_criteria(crit),
    )


def parse_oval(stream: IO[bytes]) -> OvalFeed:
    """Parse an OVAL definitions document.

    XML safety: the document comes from the distribution vendor over TLS; CPython's bundled
    expat (>= 2.4.1) rejects entity-expansion ("billion laughs") attacks, and no external
    entities or DTDs are resolved by ElementTree.
    """
    feed = OvalFeed()
    section = ""
    for event, elem in iterparse(stream, events=("start", "end")):  # noqa: S314
        tag = _local(elem.tag)
        if event == "start":
            if tag in ("definitions", "tests", "objects", "states", "variables", "generator"):
                section = tag
            continue
        if section == "generator":
            if tag == "timestamp":
                feed.generated = (elem.text or "").strip()
            elif tag == "product_name":
                feed.product = (elem.text or "").strip()
        elif section == "definitions" and tag == "definition":
            definition = _definition(elem)
            if definition is not None:
                feed.definitions.append(definition)
            elem.clear()
        elif section == "tests" and tag.endswith("_test"):
            obj = next((c.get("object_ref") for c in elem if _local(c.tag) == "object"), None)
            ste = next((c.get("state_ref") for c in elem if _local(c.tag) == "state"), None)
            feed.tests[elem.get("id", "")] = OvalTest(
                tag,
                obj,
                ste,
                elem.get("check", "all"),
                elem.get("check_existence", "at_least_one_exists"),
            )
            elem.clear()
        elif section == "objects" and tag.endswith("_object"):
            names: list[str] = []
            var: str | None = None
            for child in elem:
                if _local(child.tag) == "name":
                    if child.get("var_ref"):
                        var = child.get("var_ref")
                    elif child.text:
                        names.append(child.text.strip())
            feed.objects[elem.get("id", "")] = (names, var)
            elem.clear()
        elif section == "states" and tag.endswith("_state"):
            state = OvalState()
            kinds = {_local(c.tag) for c in elem}
            for child in elem:
                if _local(child.tag) == "evr":
                    state.evr = (child.text or "").strip()
                    state.operation = child.get("operation", "equals")
            state.signature_only = (
                kinds <= {"signature_keyid", "arch"} and "signature_keyid" in kinds
            )
            state.other = state.evr is None and not state.signature_only and bool(kinds - {"arch"})
            feed.states[elem.get("id", "")] = state
            elem.clear()
        elif section == "variables" and tag.endswith("_variable"):
            feed.variables[elem.get("id", "")] = [
                (c.text or "").strip() for c in elem if _local(c.tag) == "value" and c.text
            ]
            elem.clear()
    return feed


def load_feed(path: Path) -> OvalFeed:
    opener = bz2.open if path.suffix == ".bz2" or _is_bz2(path) else open
    with opener(path, "rb") as handle:
        return parse_oval(handle)


def _is_bz2(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(3) == b"BZh"


# -- evaluation --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Installed:
    name: str
    version: str
    ref: str
    """SBOM bom-ref of the binary package."""
    source: str | None = None
    source_version: str | None = None


@dataclass
class OvalHit:
    definition: OvalDefinition
    packages: list[tuple[Installed, str | None]]
    """(installed package, fixed evr or None when no fix is published)."""


Hit = tuple[Installed, str | None]
Result = tuple[bool | None, list[Hit]]


class Evaluator:
    def __init__(self, feed: OvalFeed, installed: list[Installed], family: str) -> None:
        self.feed = feed
        self.cmp = compare_rpm if family == "rhel" else compare_deb
        self.by_name: dict[str, list[Installed]] = {}
        self.by_source: dict[str, list[Installed]] = {}
        for pkg in installed:
            self.by_name.setdefault(pkg.name, []).append(pkg)
            if pkg.source:
                self.by_source.setdefault(pkg.source, []).append(pkg)
        self.not_evaluated = 0

    def _packages(self, names: list[str]) -> list[tuple[Installed, str]]:
        """(package, version to compare) for object names (binary first, then source)."""
        out: list[tuple[Installed, str]] = []
        for name in names:
            if name in self.by_name:
                out.extend((p, p.version) for p in self.by_name[name])
            elif name in self.by_source:
                out.extend((p, p.source_version or p.version) for p in self.by_source[name])
        return out

    def _test(self, test_id: str) -> Result:
        test = self.feed.tests.get(test_id)
        if test is None:
            return None, []
        if test.kind in PLATFORM_TESTS:
            return test.check != "none satisfy", []
        if test.kind == "uname_test":
            return (True if test.state_ref is None else None), []
        if test.kind not in PACKAGE_TESTS:
            return None, []
        candidates = self._packages(self.feed.object_names(test.object_ref))
        if test.check_existence == "none_exist":
            return not candidates, []
        if not candidates:
            return False, []
        state = self.feed.states.get(test.state_ref) if test.state_ref else None
        if state is None:
            return True, [(p, None) for p, _ in candidates]
        if state.signature_only:
            return True, []
        if state.other or state.evr is None or state.operation != "less than":
            return None, []
        vulnerable: list[Hit] = []
        for pkg, version in candidates:
            try:
                if self.cmp(version, state.evr) < 0:
                    vulnerable.append((pkg, state.evr))
            except (ValueError, IndexError):
                continue
        if test.check == "none satisfy":
            return not vulnerable, []
        return bool(vulnerable), vulnerable

    def _eval(self, node: tuple[Any, ...]) -> Result:
        kind = node[0]
        hits: list[Hit] = []
        result: bool | None
        if kind == "criterion":
            result, hits = self._test(node[1])
        elif kind == "extend":
            result = True
        else:
            _, operator, _, children = node
            evaluated = [self._eval(child) for child in children]
            values = [value for value, _ in evaluated]
            if operator == "OR":
                result = True if True in values else (None if None in values else False)
                hits = [h for value, sub in evaluated if value is True for h in sub]
            else:  # AND (ONE/XOR are not used by the feeds we read)
                result = False if False in values else (None if None in values else True)
                hits = [h for _, sub in evaluated for h in sub] if result else []
        if node[2] and result is not None:
            return (not result), []
        return result, hits

    def evaluate(self) -> Iterator[OvalHit]:
        for definition in self.feed.definitions:
            result, hits = self._eval(definition.criteria)
            if result is None:
                self.not_evaluated += 1
                continue
            if result and hits:
                unique: dict[str, Hit] = {}
                for pkg, fixed in hits:
                    unique.setdefault(pkg.ref, (pkg, fixed))
                yield OvalHit(definition, list(unique.values()))
