"""Write GEDCOM from retained records. Privacy filtering precedes reference traversal and formatting."""

from __future__ import annotations

import os
import re
import secrets
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from ._gedcom_records import _field, _names, _records
from .epistemic import _when_free
from .gedcom import (
    _CALENDAR_ESCAPE_551,
    _LINK_TAGS,
    _NEGATIVE_MARKERS,
    _POINTER_RE,
    _PRIVATE_FLAG_TAGS,
    _VITAL_TAGS,
    MAX_TRACE_GENERATIONS,
    GedcomTree,
    _is_conformant_xref,
    _Node,
    _parse_event,
    _public_part,
    _read_records,
    _restriction,
    parse_genealogy_date,
    resolve_xref,
)
from .privacy import (
    _PLACEHOLDER,
    _effective_reference_year,
    _FamilyLinks,
    _is_restricted,
    _name_words,
    _plain_reading,
    _TreeScrubber,
    _words,
    is_likely_living,
    redact_person,
)

_PREFIX = {"INDI": "I", "FAM": "F", "SOUR": "S", "NOTE": "N", "SNOTE": "N", "OBJE": "O", "REPO": "R", "SUBM": "SUBM"}
_TARGETS = {
    "HUSB": {"INDI"},
    "WIFE": {"INDI"},
    "CHIL": {"INDI"},
    "ASSO": {"INDI"},
    "ALIA": {"INDI"},
    "FAMS": {"FAM"},
    "FAMC": {"FAM"},
    "SOUR": {"SOUR"},
    "OBJE": {"OBJE"},
    "REPO": {"REPO"},
    "NOTE": {"NOTE", "SNOTE"},
    "SNOTE": {"NOTE", "SNOTE"},
    "SUBM": {"SUBM"},
}
_PERSON_TAGS = frozenset(
    {
        "NAME",
        "GIVN",
        "SURN",
        "NPFX",
        "NSFX",
        "SPFX",
        "NICK",
        "SEX",
        "BIRT",
        "CHR",
        "BAPM",
        "DEAT",
        "BURI",
        "CREM",
        "PROB",
        "WILL",
        "CENS",
        "OCCU",
        "RESI",
        "PROP",
        "EMIG",
        "IMMI",
        "NATU",
        "EDUC",
        "GRAD",
        "RETI",
        "EVEN",
        "FACT",
        "DATE",
        "PHRASE",
        "PLAC",
        "MAP",
        "LATI",
        "LONG",
        "FAMC",
        "FAMS",
        "PEDI",
        "STAT",
        "SOUR",
        "PAGE",
        "DATA",
        "TEXT",
        "QUAY",
        "NOTE",
        "SNOTE",
        "OBJE",
        "FILE",
        "FORM",
        "MEDI",
        "TITL",
        "ASSO",
        "RELA",
        "ALIA",
        "REFN",
        "EXID",
        "TYPE",
        "CHAN",
        "TIME",
        "AGE",
        "CAUS",
        "AGNC",
        "RESN",
    }
)
_NAME_PART_TAGS = frozenset({"GIVN", "SURN", "NPFX", "NSFX", "NICK"})
_LABELED_TAGS = frozenset({"TITL", "AUTH", "PUBL", "ABBR", "PLAC"})
_SHARED_RECORD_TAGS = frozenset({"NOTE", "SNOTE", "SOUR", "OBJE", "REPO"})
_VALID_PEDI = frozenset({"adopted", "birth", "foster", "sealing", "other"})
_VALID_FAMC_STAT = frozenset({"challenged", "disproven", "proven"})
_FAMILY_TAGS = _PERSON_TAGS | {"HUSB", "WIFE", "CHIL", "MARR", "DIV", "ENGA", "MARB", "MARL", "MARS", "MARC", "ANUL"}
_SUPPORT_TAGS = _PERSON_TAGS | {"AUTH", "PUBL", "ABBR", "REPO", "CALN", "COPR", "MIME", "LANG"}
_FAMILY_MEMBERS = frozenset({"HUSB", "WIFE", "CHIL"})
_POINTER_ONLY = _LINK_TAGS | {"ASSO", "ALIA", "SNOTE", "SUBM"}
_CALENDARS = {
    "@#DJULIAN@": "JULIAN",
    "@#DFRENCH R@": "FRENCH_R",
    "@#DHEBREW@": "HEBREW",
    "@#DGREGORIAN@": "GREGORIAN",
}
_ESCAPES = {v: k for k, v in _CALENDARS.items()}
_CALENDAR_RE = re.compile(
    r"(^\s*(?:(?:ABT|ABOUT|AFT|BEF|BET|CA|CAL|CIRCA|EST|FROM|INT|TO)\s+)?|(?<!\S)(?:AND|TO)\s+)"
    r"(" + _CALENDAR_ESCAPE_551 + r"|JULIAN|FRENCH_R|HEBREW|GREGORIAN)(?!\S)",
    re.I,
)
_BC_551_RE = re.compile(r"(?:(?<=\d)\s*|\b)(?:B\.?C\.?E\.?|B\.C\.?|BC)(?=$|[\s)])", re.I)
_BCE_70_RE = re.compile(r"\bBCE\b", re.I)
_SEPT_RE = re.compile(r"\bSEPT\b", re.I)
_DUAL_YEAR_TOKEN_RE = re.compile(r"\b(\d{3,4})/(\d{1,4})\b")
_INT_DATE_RE = re.compile(r"^\s*INT\s+(.+?)\s*\((.*)\)\s*$", re.I | re.S)
_PHRASE_DATE_RE = re.compile(r"^\s*\((.*)\)\s*$", re.S)
_QUALIFIED_DATE_PREFIX_RE = re.compile(r"^\s*(?:ABT|ABOUT|AFT|BEF|BET|CA|CAL|CIRCA|EST|FROM|INT|TO)\s+", re.I)
_G7_GREG_MONTH = r"(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)"
_G7_HEB_MONTH = r"(?:TSH|CSH|KSL|TVT|SHV|ADR|ADS|NSN|IYR|SVN|TMZ|AAV|ELL)"
_G7_FR_MONTH = r"(?:VEND|BRUM|FRIM|NIVO|PLUV|VENT|GERM|FLOR|PRAI|MESS|THER|FRUC|COMP)"
_G7_SINGLE = (
    rf"(?:(?:(?:GREGORIAN|JULIAN) )?(?:(?:\d{{1,2}} )?{_G7_GREG_MONTH} )?\d{{1,4}}(?: BCE)?"
    rf"|HEBREW (?:(?:\d{{1,2}} )?{_G7_HEB_MONTH} )?\d{{1,4}}"
    rf"|FRENCH_R (?:(?:\d{{1,2}} )?{_G7_FR_MONTH} )?\d{{1,4}})"
)
_G7_DATE_RE = re.compile(
    rf"^(?:BET {_G7_SINGLE} AND {_G7_SINGLE}"
    rf"|FROM {_G7_SINGLE} TO {_G7_SINGLE}"
    rf"|(?:ABT|CAL|EST|BEF|AFT|FROM|TO) {_G7_SINGLE}"
    rf"|{_G7_SINGLE})$"
)
_AT_RE = re.compile(_CALENDAR_ESCAPE_551 + r"|@", re.I)
_CALENDAR_ESCAPE_RE = re.compile(_CALENDAR_ESCAPE_551, re.I)
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_UNIT_RE = re.compile(_CALENDAR_ESCAPE_551 + r"|@@|.", re.I)
_SCHEMA_BASE = "https://github.com/ParaProServices/open-genealogy-kit#gedcom7-ext-"
_LINE_BYTES = 248

# Messages and tag metadata are fixed here. Neither a raw parser warning nor a vendor tag is safe to quote.
_WARNINGS = {
    "parse_warnings": ("", "The parser reported issues. Review the original file before sharing."),
    "remapped_xref": ("", "Record identifiers were replaced for privacy or target version compatibility."),
    "dropped_pointer": ("", "A pointer without an exported target of the right kind was omitted."),
    "stripped_tags": ("", "Tags outside the export allowlist were stripped."),
    "restricted": ("RESN", "Private structures were withheld."),
    "redacted_individual": ("INDI", "Personal details were replaced with a minimal record."),
    "redacted_family": ("FAM", "Family details were withheld."),
    "redacted_link": ("", "Details on a link to a withheld record were removed."),
    "scrubbed_text": ("", "Identifying text was withheld."),
    "omitted_records": ("", "Records outside the selection or without a public citation were omitted."),
    "header": ("HEAD", "Header fields were replaced or supplied for the target export."),
    "submitter": ("SUBM", "A neutral submitter was supplied."),
    "schema": ("SCHMA", f"See HEAD.SCHMA for generated extension URIs under {_SCHEMA_BASE}"),
    "schema_downgrade": ("SCHMA", "The extension schema was preserved as _SCHMA."),
    "exid_downgrade": ("EXID", "External identifiers were preserved as _EXID."),
    "exid_reference": ("EXID", "External identifiers were exported as standard 5.5.1 reference numbers."),
    "calendar": ("DATE", "An unsupported calendar was preserved as text."),
    "date_converted_to_phrase": ("DATE", "A date outside GEDCOM 7.0 grammar was preserved in PHRASE."),
    "invalid_structure": ("", "An unreadable structure was omitted."),
}


class _Report:
    """Group repeated changes. Never put a source identifier in diagnostics."""

    def __init__(self) -> None:
        self.changes: Counter[tuple[str, str]] = Counter()

    def warn(self, code: str, xref: str = "", count: int = 1) -> None:
        if count:
            self.changes[code, xref] += count

    def warnings(self, remapped: dict[str, str]) -> list[dict[str, Any]]:
        return [
            {
                "code": code,
                "xref": remapped.get(xref, ""),
                "tag": _WARNINGS[code][0],
                "count": count,
                "message": _WARNINGS[code][1],
            }
            for (code, xref), count in self.changes.items()
        ]


def _walk(node: _Node) -> Iterator[_Node]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _walk_pairs(parent: _Node, node: _Node) -> Iterator[tuple[_Node, _Node]]:
    yield parent, node
    for child in node.children:
        yield from _walk_pairs(node, child)


def _restricted(node: _Node) -> bool:
    return _is_restricted({"restriction": _restriction(node)})


def _logical(node: _Node, report: _Report, redact: bool) -> _Node:
    """Reassemble values before matching names, converting dates or computing line lengths. Keep spaces."""
    if not node.children:
        return node
    parts = [node.value]
    children = []
    for child in node.children:
        if not child.tag:
            report.warn("invalid_structure")
        elif child.tag in ("CONT", "CONC"):
            if redact and _restricted(child):
                report.warn("restricted")
                continue
            if child.children:
                report.warn("invalid_structure")
            parts.append(("\n" if child.tag == "CONT" else "") + child.value)
        else:
            children.append(_logical(child, report, redact))
    # A pointer has no continuations. A wrapped literal that looks like a pointer remains text.
    return replace(node, value="".join(parts), children=children, escaped_at=node.escaped_at or len(parts) > 1)


def _pointer(node: _Node) -> str:
    value = node.value.strip()
    if node.escaped_at or value.startswith("@#") or not _POINTER_RE.fullmatch(value):
        return ""
    return value


def _branch(tree: GedcomTree, links: _FamilyLinks, root: str, direction: str, generations: int) -> set[str]:
    """Separate breadth-first walks: descending from an ancestor would also include collateral lines."""
    root = resolve_xref(tree, root)
    if root not in tree.individuals:
        raise ValueError("No individual found for root_xref")
    selected = {root}
    for way in ("ancestors", "descendants"):
        if direction not in ("both", way):
            continue
        upward = way == "ancestors"
        visited = {root}
        traversed: set[str] = set()
        queue = deque([(root, 0)])
        while queue:
            person, depth = queue.popleft()
            if depth >= generations:
                continue
            for family in links.families_of.get(person, ()):
                if family in traversed or family not in tree.families:
                    continue
                children = links.children[family]
                parents = links.spouses[family]
                if person not in (children if upward else parents):
                    continue
                if upward and tree.individuals[person].get("famc_pedi", {}).get(family) == "disproven":
                    continue
                traversed.add(family)
                for relative in parents if upward else children:
                    if relative not in tree.individuals:
                        continue
                    if not upward and tree.individuals[relative].get("famc_pedi", {}).get(family) == "disproven":
                        continue
                    selected.add(family)
                    if relative not in visited:
                        visited.add(relative)
                        selected.add(relative)
                        queue.append((relative, depth + 1))
    return selected


class _Redaction:
    """Decide privacy from the complete tree, including people outside the requested branch."""

    def __init__(  # noqa: C901 - Compute whole-tree redaction state and citation reachability together.
        self,
        tree: GedcomTree,
        records: list[_Node],
        links: _FamilyLinks,
        year: int,
        lifespan: int,
        report: _Report,
        withheld_names: dict[str, set[str]],
    ) -> None:
        self.report = report
        self.links = links
        self.stubs = {
            xref: redact_person(person, year, lifespan, seen_alive=links.seen_alive.get(xref))
            for xref, person in tree.individuals.items()
            if is_likely_living(person, year, lifespan, seen_alive=links.seen_alive.get(xref))
        }
        visible = tree.individuals.keys() - self.stubs.keys()
        self.private_families = {
            xref for xref, family in tree.families.items() if _is_restricted(family) or not links.spouses[xref] <= visible
        }
        self.with_hidden_children = {xref for xref in tree.families if not links.children[xref] <= visible}
        self.disproven_hidden_links: set[tuple[str, str]] = {
            (xref, fxref)
            for xref in self.stubs
            for fxref, pedi in (tree.individuals.get(xref, {}).get("famc_pedi") or {}).items()
            if pedi == "disproven"
        }
        # A malformed record can have a third spouse or a child whose pointer cannot
        # be read. The two normalized partner slots alone cannot establish privacy.
        people = tree.individuals.copy()
        for node in records:
            if node.tag == "FAM":
                for child in node.children:
                    if child.tag in _FAMILY_MEMBERS and _pointer(child) not in visible:
                        target = self.with_hidden_children if child.tag == "CHIL" else self.private_families
                        target.add(node.xref)
            elif node.tag == "INDI" and node.xref in self.stubs:
                for child in node.children:
                    if (
                        child.tag == "FAMC"
                        and (ref := _pointer(child))
                        and any(sub.tag == "STAT" and sub.value.strip().lower() == "disproven" for sub in child.children)
                    ):
                        self.disproven_hidden_links.add((node.xref, ref))
            elif (
                node.tag == "INDI"
                and node.xref in visible
                and any(c.tag == "RESN" or c.tag in _PRIVATE_FLAG_TAGS for c in _walk(node))
            ):
                public = GedcomTree(version=tree.version)
                _read_records(public, [_public_part(node)])
                shown = public.individuals[node.xref]
                for name in _names(people[node.xref]) - _names(shown):
                    withheld_names.setdefault(name, set()).add(node.xref)
                people[node.xref] = shown
        self.tree_scrubber = _TreeScrubber(people, links, set(self.stubs), year, lifespan, withheld_names=withheld_names)
        # Collect visible people who cite each shared record (directly or transitively).
        shared_by_xref = {node.xref: node for node in records if node.tag in _SHARED_RECORD_TAGS and node.xref}
        shared_edges: dict[str, set[str]] = defaultdict(set)
        self.citers: dict[str, set[str]] = defaultdict(set)
        for node in records:
            if not node.xref:
                continue
            if node.tag == "INDI" and node.xref in visible:
                citer_set = {node.xref}
            elif node.tag == "FAM":
                citer_set = links.spouses[node.xref] & visible
            elif node.tag in _SHARED_RECORD_TAGS:
                for sub in _walk(node):
                    if sub is not node and (ref := _pointer(sub)) in shared_by_xref:
                        shared_edges[node.xref].add(ref)
                continue
            else:
                continue
            if citer_set:
                for sub in _walk(node):
                    if sub is not node and (ref := _pointer(sub)) in shared_by_xref:
                        self.citers[ref].update(citer_set)
        queue = deque(self.citers.keys())
        while queue:
            src = queue.popleft()
            for dst in shared_edges.get(src, ()):
                before = len(self.citers[dst])
                self.citers[dst].update(self.citers[src])
                if len(self.citers[dst]) > before:
                    queue.append(dst)
        # Keep unique hidden words solely for camel-case/path-segment scrubbing on FILE and EXID.
        hidden_words = {word for name in withheld_names for word in _name_words(name)}
        shown_words: set[str] = set()
        for xref, person in people.items():
            words = hidden_words if xref in self.stubs else shown_words
            for name in (person.get("name"), person.get("given_name"), person.get("surname"), *(person.get("alt_names") or [])):
                words.update(_name_words(name or ""))
        self.hidden_words = hidden_words - shown_words

    def _text(self, value: str, tag: str, scrub: Callable[[str], str]) -> str:
        if not value:
            return ""
        # A calendar or a month can also be a name. Only a fully parsed date
        # without an interpretation or an unknown escape is free of prose.
        if (
            tag == "DATE"
            and "(" not in value
            and "@" not in _CALENDAR_ESCAPE_RE.sub("", value)
            and parse_genealogy_date(value)["valid"]
        ):
            return value
        clean = scrub(value)
        plain = _plain_reading(clean) if "%" in clean else clean
        # Catch name parts run together in camel-case file paths or external URLs/IDs.
        if tag in ("FILE", "EXID") and self.hidden_words:
            split = _CAMEL_BOUNDARY.sub(" ", plain)
            if (
                not self.hidden_words.isdisjoint(_words(plain))
                or split != plain
                and not self.hidden_words.isdisjoint(_words(split))
            ):
                clean = _PLACEHOLDER
        # Also catch embedded/escaped XREFs and email written with legacy doubling in a 7.0 file.
        if "@" in plain:
            rest = _CALENDAR_ESCAPE_RE.sub("", plain)
            if rest.count("@") > 1 or re.search(r"\S@\S", rest):
                clean = _PLACEHOLDER
        if clean != value:
            self.report.warn("scrubbed_text")
        return clean

    def _famc_details(self, node: _Node) -> tuple[list[_Node], bool]:
        """Keep validated GEDCOM PEDI and STAT on a visible person's FAMC link."""
        kept: list[_Node] = []
        removed = False
        for child in node.children:
            if _restricted(child):
                self.report.warn("restricted")
                removed = True
                continue
            val = child.value.strip().lower()
            if child.tag == "PEDI" and val in _VALID_PEDI:
                if child.children:
                    removed = True
                kept.append(_field("PEDI", child.value.strip()))
            elif child.tag == "STAT" and val in _VALID_FAMC_STAT:
                if child.children:
                    removed = True
                kept.append(_field("STAT", child.value.strip()))
            else:
                removed = True
        return kept, removed

    def _child(  # noqa: C901 - Filter and scrub child nodes according to tag and version rules.
        self,
        node: _Node,
        record: _Node,
        allowed: frozenset[str],
        scrub: Callable[[str], str],
        *,
        direct: bool,
        in_name: bool = False,
        parent_tag: str = "",
    ) -> _Node | None:
        tag = node.tag
        if tag not in allowed or (tag == "STAT" and parent_tag != "FAMC"):
            return None
        if _restricted(node):
            self.report.warn("restricted")
            if direct and record.tag == "INDI" and tag in _VITAL_TAGS:
                if node.value.strip().upper() in _NEGATIVE_MARKERS:
                    return _field(tag, "N")
                return _field(tag, "Y" if _parse_event(node)["occurred"] else "")
            return None
        if parent_tag == "FAMC" and tag == "PEDI" and node.value.strip().lower() not in _VALID_PEDI:
            self.report.warn("redacted_link")
            return None
        if parent_tag == "FAMC" and tag == "STAT" and node.value.strip().lower() not in _VALID_FAMC_STAT:
            self.report.warn("redacted_link")
            return None
        pointer = _pointer(node)
        if not pointer and tag in _POINTER_ONLY:
            self.report.warn("dropped_pointer")
            return None
        if pointer:
            if tag not in _TARGETS:
                self.report.warn("dropped_pointer")
                return None
            if record.tag == "FAM" and tag == "CHIL" and (pointer, record.xref) in self.disproven_hidden_links:
                self.report.warn("redacted_link")
                return None
            if pointer in self.stubs or pointer in self.private_families or pointer in self.with_hidden_children:
                if record.tag == "INDI" and tag == "FAMC":
                    kept, removed = self._famc_details(node)
                    if removed:
                        self.report.warn("redacted_link")
                    return _field(tag, pointer, *kept)
                if node.children:
                    self.report.warn("redacted_link")
                return _field(tag, pointer)
        preserve_own_name = record.tag == "INDI" and ((direct and tag == "NAME") or (in_name and tag in _NAME_PART_TAGS))
        if pointer:
            value = pointer
        elif preserve_own_name:
            value = node.value
        else:
            field_scrub = (
                self.tree_scrubber.scrub_labeled
                if record.tag in _SHARED_RECORD_TAGS and (tag in _LABELED_TAGS or (record.tag == "REPO" and tag == "NAME"))
                else scrub
            )
            value = self._text(node.value, tag, field_scrub)
        if tag == "RESN":
            value = "locked" if "locked" in value.lower() else ""
        next_in_name = in_name or (record.tag == "INDI" and direct and tag == "NAME")
        children = [
            sub
            for c in node.children
            if (sub := self._child(c, record, allowed, scrub, direct=False, in_name=next_in_name, parent_tag=tag))
        ]
        # An event about a living visitor can have a date of its own. Scrubbing the visitor's
        # name from TYPE or PLAC alone would still publish when the visit happened.
        if tag in ("EVEN", "FACT", "OCCU", "RESI", "PROP") and (
            _PLACEHOLDER in value or any(_PLACEHOLDER in c.value for c in children if c.tag in ("TYPE", "PLAC"))
        ):
            return None
        return _field(tag, value, *children)

    def _family(self, node: _Node) -> _Node:
        """Withhold family text. Only public marriages and divorces of visible spouses can carry details."""
        self.report.warn("redacted_family")
        links_only = node.xref in self.private_families
        scrub = self.tree_scrubber.scrub_for(self.links.spouses[node.xref])
        children = []
        for child in node.children:
            if _restricted(child):
                self.report.warn("restricted")
                continue
            if child.tag in _FAMILY_MEMBERS:
                if pointer := _pointer(child):
                    if child.tag == "CHIL" and (pointer, node.xref) in self.disproven_hidden_links:
                        self.report.warn("redacted_link")
                        continue
                    children.append(_field(child.tag, pointer))
            elif not links_only and child.tag == "SOUR" and (pointer := _pointer(child)):
                children.append(_field("SOUR", pointer))
            elif not links_only and child.tag in ("MARR", "DIV"):
                value = child.value if child.value in ("Y", "N") else ""
                event = _field(child.tag, value)
                for detail in child.children:
                    if _restricted(detail):
                        continue
                    if detail.tag in ("DATE", "PLAC") and not _pointer(detail):
                        event.children.append(_field(detail.tag, self._text(detail.value, detail.tag, scrub)))
                    elif detail.tag == "SOUR" and (pointer := _pointer(detail)):
                        event.children.append(_field("SOUR", pointer))
                children.append(event)
        return _Node(0, "FAM", xref=node.xref, children=children)

    def record(self, node: _Node) -> _Node:
        xref = node.xref
        if node.tag == "SUBM":
            return _Node(0, "SUBM", xref=xref, children=[_field("NAME", "Redacted")])
        if xref in self.stubs:
            self.report.warn("redacted_individual")
            stub = self.stubs[xref]
            children = [_field("NAME", stub["name"])]
            if stub["sex"]:
                children.append(_field("SEX", stub["sex"]))
            for tag in ("FAMC", "FAMS"):
                children.extend(
                    _field(tag, ref)
                    for ref in stub[tag.lower()]
                    if not (tag == "FAMC" and (xref, ref) in self.disproven_hidden_links)
                )
            return _Node(0, "INDI", xref=xref, children=children)
        if xref in self.private_families or xref in self.with_hidden_children:
            return self._family(node)
        allowed = {"INDI": _PERSON_TAGS, "FAM": _FAMILY_TAGS}.get(node.tag, _SUPPORT_TAGS)
        stripped = sum(
            (c.tag not in allowed or (c.tag == "STAT" and parent.tag != "FAMC"))
            for child in node.children
            for parent, c in _walk_pairs(node, child)
        )
        self.report.warn("stripped_tags", xref, stripped)
        if node.tag == "INDI":
            scrub = self.tree_scrubber.scrub_for([xref])
        elif node.tag == "FAM":
            scrub = self.tree_scrubber.scrub_for(self.links.spouses[xref])
        elif citers := self.citers.get(xref):
            citer_scrub = self.tree_scrubber.scrub_for(citers)
            shared_scrub = self.tree_scrubber.scrub_shared

            def scrub(text: str) -> str:
                return citer_scrub(shared_scrub(text))
        else:
            scrub = self.tree_scrubber.scrub_shared
        children = [
            sub for c in node.children if (sub := self._child(c, node, allowed, scrub, direct=True, parent_tag=node.tag))
        ]
        value = self._text(node.value, node.tag, scrub) if node.tag in ("NOTE", "SNOTE") else ""
        return _Node(0, node.tag, value, xref, children=children)


def _header(
    original: _Node | None,
    records: list[_Node],
    version: str,
    redact: bool,
    report: _Report,
) -> _Node:
    """Retain applicable header fields, replacing private metadata before it can pull in dependencies."""
    header = _Node(0, "HEAD") if redact or original is None else _logical(original, report, False)

    def required(nodes: list[_Node], tag: str, value: str) -> _Node:
        # Preserve metadata on the field itself, including a CHAR.VERS or an extension.
        existing = next((c for c in nodes if c.tag == tag), None)
        return replace(existing, value=value) if existing else _field(tag, value)

    gedc = required(header.children, "GEDC", "")
    fields = [required(gedc.children, "VERS", version)]
    if version == "5.5.1":
        fields.append(required(gedc.children, "FORM", "LINEAGE-LINKED"))
    fields.extend(c for c in gedc.children if c.tag not in ("VERS", "FORM"))
    gedc = replace(gedc, children=fields)
    children = [c for c in header.children if c.tag not in ("GEDC", "CHAR")]
    if not any(c.tag == "SOUR" for c in children) and (redact or version == "5.5.1"):
        children.insert(0, _field("SOUR", "open-genealogy-kit"))
    if redact or version == "5.5.1":
        submitters = [record.xref for record in records if record.tag == "SUBM" and record.xref]
        if not any(c.tag == "SUBM" and _pointer(c) in submitters for c in children):
            children = [c for c in children if c.tag != "SUBM"]
            if not submitters:
                used = {record.xref for record in records}
                used.update(_pointer(n) for record in records for n in _walk(record) if n.tag == "SUBM")
                number = 1
                while f"@SUBM{number}@" in used:
                    number += 1
                submitters.append(f"@SUBM{number}@")
                name = "Redacted" if redact else "Unknown"
                records.append(_Node(0, "SUBM", xref=submitters[0], children=[_field("NAME", name)]))
            children.append(_field("SUBM", submitters[0]))
            report.warn("submitter")
    if version == "5.5.1":
        # Preserve the order of a complete 5.5.1 header. When converting from
        # 7.0 put GEDC and CHAR after the required source and submitter.
        after = max(i for i, child in enumerate(children) if child.tag in ("SOUR", "SUBM")) + 1
        for field in (gedc, required(header.children, "CHAR", "UTF-8")):
            position = next((i for i, c in enumerate(header.children) if c.tag == field.tag), after)
            children.insert(max(after, position), field)
            after = max(after, position) + 1
        for i, child in enumerate(children):
            if child.tag == "SCHMA":
                children[i] = replace(child, tag="_SCHMA")
                report.warn("schema_downgrade")
    else:
        children.insert(0, gedc)
    if redact or original is None or children != header.children:
        report.warn("header")
    return replace(header, children=children)


def _select(
    header: _Node,
    records: list[_Node],
    branch: set[str] | None,
    privacy: _Redaction | None,
    report: _Report,
) -> list[_Node]:
    """Follow only retained links. Missing targets and the entire descriptions under those links go together."""
    available: dict[str, _Node] = {}
    pending = deque([header])
    for record in records:
        if record.tag in ("INDI", "FAM"):
            if branch is not None and record.xref not in branch:
                continue
            pending.append(record)
        elif privacy:
            if record.tag not in _PREFIX or not record.xref:
                continue
            if record.tag != "SUBM" and _restricted(record):
                report.warn("restricted")
                continue
        elif branch is None:
            pending.append(record)
        if record.xref:
            available[record.xref] = record

    def follow(node: _Node) -> _Node:
        children = []
        for child in node.children:
            pointer = _pointer(child)
            if pointer:
                target = available.get(pointer)
                if target is None or child.tag in _TARGETS and target.tag not in _TARGETS[child.tag]:
                    report.warn("dropped_pointer")
                    continue
                pending.append(target)
                child = replace(child, value=pointer)
            children.append(follow(child) if child.children else child)
        return replace(node, children=children)

    kept: dict[int, _Node] = {}
    while pending:
        raw = pending.popleft()
        if id(raw) not in kept:
            node = privacy.record(raw) if privacy and raw is not header else raw
            kept[id(raw)] = follow(node)
    report.warn("omitted_records", count=len(records) + 1 - len(kept))
    return [kept[id(node)] for node in [header, *records] if id(node) in kept]


def _identifiers(records: list[_Node], version: str, redact: bool, report: _Report) -> dict[str, str]:
    declared = [node for record in records for node in _walk(record) if node.xref]
    taken = {node.xref for node in declared}
    if len(taken) != len(declared):
        raise ValueError("Duplicate GEDCOM identifier. Resolve ambiguous references before exporting.")
    counters: Counter[str] = Counter()
    remapped = {}
    for node in declared:
        if not redact and _is_conformant_xref(node.xref, version) and node.xref != "@VOID@":
            continue
        prefix = _PREFIX[node.tag] if redact else "X"
        counters[prefix] += 1
        new = f"@{prefix}{counters[prefix]}@"
        while not redact and new in taken:
            counters[prefix] += 1
            new = f"@{prefix}{counters[prefix]}@"
        remapped[node.xref] = new
    report.warn("remapped_xref", count=len(remapped))
    return remapped


def _resolve_dual_years(text: str) -> tuple[str, bool]:
    """Replace valid GEDCOM 5.5.1 dual years (e.g. 1731/32, 1799/00, 1731/1732) with the later year."""
    changed = False

    def repl(match: re.Match[str]) -> str:
        nonlocal changed
        y1_str, suffix = match.group(1), match.group(2)
        y1 = int(y1_str)
        if len(suffix) >= len(y1_str):
            y2 = int(suffix)
        else:
            prefix = y1_str[: len(y1_str) - len(suffix)]
            y2 = int(prefix + suffix)
            if y2 < y1:
                y2 += 10 ** len(suffix)
        if y2 != y1 + 1:
            return match.group(0)
        changed = True
        return str(y2)

    return _DUAL_YEAR_TOKEN_RE.sub(repl, text), changed


def _convert_date_tokens(text: str, version: str) -> str:
    calendars = _CALENDARS if version == "7.0" else _ESCAPES
    converted = _CALENDAR_RE.sub(lambda m: m[1] + calendars.get(m[2].upper(), m[2]), text)
    if version == "7.0":
        converted = _BC_551_RE.sub(" BCE", converted)
        converted = _SEPT_RE.sub("SEP", converted)
        converted = re.sub(r"\s+", " ", converted).strip()
        return converted if "@#" in converted else converted.upper()
    return _BCE_70_RE.sub("B.C.", converted)


def _is_valid_gedcom7_date(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if not _G7_DATE_RE.fullmatch(stripped):
        return False
    return bool(parse_genealogy_date(stripped)["valid"])


def _convert_date(node: _Node, version: str, report: _Report) -> tuple[str, list[_Node], _Node | None]:  # noqa: C901 - Convert GEDCOM 5.5.1 and 7.0 date syntax.
    value = node.value
    children = list(node.children)
    if version == "7.0":
        if not value.strip():
            return value, children, None
        phrase_match = _PHRASE_DATE_RE.fullmatch(value)
        if phrase_match:
            phrase = phrase_match.group(1)
            if not any(c.tag == "PHRASE" for c in children):
                children.insert(0, _field("PHRASE", phrase))
            return "", children, None
        int_match = _INT_DATE_RE.fullmatch(value)
        if int_match:
            date_part = _convert_date_tokens(int_match.group(1).strip(), "7.0")
            date_part, dual = _resolve_dual_years(date_part)
            phrase_part = int_match.group(2)
            if _is_valid_gedcom7_date(date_part):
                if not any(c.tag == "PHRASE" for c in children):
                    children.insert(0, _field("PHRASE", phrase_part))
                if dual:
                    report.warn("date_converted_to_phrase")
                return date_part, children, None
            if not any(c.tag == "PHRASE" for c in children):
                children.insert(0, _field("PHRASE", value.strip()))
            report.warn("calendar" if "@#" in date_part else "date_converted_to_phrase")
            return "", children, None
        converted = _convert_date_tokens(value, "7.0")
        resolved, dual = _resolve_dual_years(converted)
        if _is_valid_gedcom7_date(resolved):
            if dual:
                if not any(c.tag == "PHRASE" for c in children):
                    children.insert(0, _field("PHRASE", value.strip()))
                report.warn("date_converted_to_phrase")
            return resolved, children, None
        if not any(c.tag == "PHRASE" for c in children):
            children.insert(0, _field("PHRASE", value.strip()))
        report.warn("calendar" if "@#" in converted else "date_converted_to_phrase")
        return "", children, None

    # Target 5.5.1
    phrase_nodes = [c for c in children if c.tag == "PHRASE"]
    kept_children = [c for c in children if c.tag != "PHRASE"]
    date, separator, phrase = value.partition("(")
    converted = _convert_date_tokens(date, "5.5.1") + separator + phrase
    event_note: _Node | None = None
    if phrase_nodes:
        phrase_text = " ".join(c.value.strip() for c in phrase_nodes if c.value.strip())
        if phrase_text:
            base = converted.strip()
            if not base:
                converted = f"({phrase_text})"
            elif _QUALIFIED_DATE_PREFIX_RE.match(base):
                # GEDCOM 5.5.1 INT only takes a plain single date; keep qualified/range DATE and put phrase in NOTE.
                converted = base
                event_note = _field("NOTE", phrase_text)
            else:
                converted = f"INT {base} ({phrase_text})"
    return converted, kept_children, event_note


def _convert(node: _Node, version: str, redact: bool, report: _Report, *, root: bool) -> _Node:
    tag, value = node.tag, node.value
    raw_children = node.children
    if tag == "NOTE" and version == "7.0" and (root or _pointer(node)):
        tag = "SNOTE"
    elif tag == "SNOTE" and version == "5.5.1":
        tag = "NOTE"
    elif tag == "EXID" and version == "5.5.1":
        # Do not reintroduce a vendor tag after applying the public allowlist.
        tag = "REFN" if redact else "_EXID"
        report.warn("exid_reference" if redact else "exid_downgrade")
    elif tag == "_EXID" and version == "7.0":
        tag = "EXID"
    elif tag in ("DATE", "SDATE"):
        value, raw_children, _ = _convert_date(node, version, report)
    if not raw_children and (tag, value) == (node.tag, node.value):
        return node
    children: list[_Node] = []
    for c in raw_children:
        if c.tag in ("DATE", "SDATE") and version == "5.5.1":
            d_val, d_children, event_note = _convert_date(c, version, report)
            converted_date = replace(
                c,
                value=d_val,
                children=[_convert(sub, version, redact, report, root=False) for sub in d_children],
            )
            children.append(converted_date)
            if event_note is not None:
                children.append(event_note)
        else:
            children.append(_convert(c, version, redact, report, root=False))
    return replace(node, tag=tag, value=value, children=children)


def _schema(records: list[_Node], report: _Report) -> None:
    """Use existing definitions first. Synthesize only for extension tags that actually survived."""
    header = records[0]
    schemas = [
        c
        for c in header.children
        if c.tag == "SCHMA" or (c.tag == "_SCHMA" and not c.value and any(d.tag == "TAG" for d in c.children))
    ]
    schema_ids = {id(c) for c in schemas}
    definitions = [child for schema in schemas for child in schema.children]
    known = {c.value.split()[0] for c in definitions if c.tag == "TAG" and len(c.value.split()) >= 2}
    extensions = {n.tag for record in records for n in _walk(record) if n.tag.startswith("_") and id(n) not in schema_ids}
    missing = sorted(extensions - known)
    if schemas or missing:
        definitions.extend(_field("TAG", f"{tag} {_SCHEMA_BASE}{tag}") for tag in missing)
        position = next((i for i, c in enumerate(header.children) if id(c) in schema_ids), 1)
        header.children = [c for c in header.children if id(c) not in schema_ids]
        header.children.insert(position, _field("SCHMA", "", *definitions))
        report.warn("schema", count=len(missing))


def _line(prefix: str, part: str, continuation: str, version: str) -> Iterator[str]:
    if not part:
        yield prefix
        return
    if version == "7.0":
        yield prefix + " " + ("@" if part.startswith("@") else "") + part
        return
    text = _AT_RE.sub(lambda m: "@@" if m[0] == "@" else m[0], part)
    if len(prefix.encode()) + 1 + len(text.encode()) <= _LINE_BYTES:
        yield prefix + " " + text
        return
    # Split between complete Unicode characters, doubled at-signs and calendar escapes.
    units = [m[0] for m in _UNIT_RE.finditer(text)]
    sizes = [len(u.encode()) for u in units]
    index = 0
    total = len(units)
    while index < total:
        budget = _LINE_BYTES - len(prefix.encode()) - 1
        end = index
        used = 0
        while end < total and used + sizes[end] <= budget:
            used += sizes[end]
            end += 1
        if end < total:
            # GEDCOM 5.5.1 CONC: avoid ending a line with a space or starting CONC with a space.
            cut = end
            while cut > index + 1 and (units[cut - 1] == " " or units[cut] == " "):
                cut -= 1
            if cut > index and units[cut - 1] != " " and units[cut] != " ":
                end = cut
            elif end == index:
                yield prefix
                prefix = continuation
                continue
        chunk = "".join(units[index:end])
        yield prefix + (" " + chunk if chunk else "")
        prefix = continuation
        index = end


def _lines(node: _Node, level: int, version: str, remapped: dict[str, str]) -> Iterator[str]:
    xref = remapped.get(node.xref, node.xref)
    if not re.fullmatch(r"[A-Z0-9_]+", node.tag) or level > 99:
        raise ValueError("Cannot encode a GEDCOM tag or nesting level")
    prefix = f"{level} " + (xref + " " if xref else "") + node.tag
    pointer = _pointer(node) if level else ""
    if pointer:
        line = prefix + " " + remapped.get(pointer, pointer)
        if version == "5.5.1" and len(line.encode()) > _LINE_BYTES:
            raise ValueError("GEDCOM pointer exceeds the 5.5.1 line limit")
        yield line
    else:
        if version == "5.5.1" and len(prefix.encode()) > _LINE_BYTES:
            raise ValueError("GEDCOM tag exceeds the 5.5.1 line limit")
        for i, part in enumerate(node.value.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
            for j, line in enumerate(_line(f"{level + 1} CONT" if i else prefix, part, f"{level + 1} CONC", version)):
                if level == 99 and (i or j):
                    raise ValueError("A continuation would exceed the GEDCOM nesting limit")
                yield line
    for child in node.children:
        yield from _lines(child, level + 1, version, remapped)


def export_gedcom_text(
    tree: GedcomTree,
    *,
    gedcom_version: str = "7.0",
    redact_living: bool = True,
    reference_year: int | None = None,
    max_lifespan: int = 110,
    root_xref: str | None = None,
    direction: str = "both",
    max_generations: int = 20,
) -> dict[str, Any]:
    """Return a GEDCOM string and an export report. Only an explicit False includes private records."""
    if gedcom_version not in ("5.5.1", "7.0"):
        raise ValueError("gedcom_version must be 5.5.1 or 7.0")
    if not isinstance(redact_living, bool):
        raise TypeError("redact_living must be a boolean")
    if not isinstance(max_lifespan, int) or max_lifespan < 110:
        raise ValueError("max_lifespan must be an integer of at least 110")
    if direction not in ("ancestors", "descendants", "both"):
        raise ValueError("direction must be ancestors, descendants or both")
    if type(max_generations) is not int or not 0 <= max_generations <= MAX_TRACE_GENERATIONS:
        raise ValueError(f"max_generations must be an integer from 0 to {MAX_TRACE_GENERATIONS}")
    if root_xref is not None and (not isinstance(root_xref, str) or not root_xref.strip()):
        raise ValueError("root_xref must be a non-empty individual identifier")

    report = _Report()
    report.warn("parse_warnings", count=tree.warning_count)
    withheld_names: dict[str, set[str]] = {}
    records = [_logical(node, report, redact_living) for node in _records(tree, withheld_names if redact_living else None)]
    branch = None
    privacy = None
    if redact_living or root_xref:
        # Edits can leave derived fields (date_parsed, birth_year, alternate names) out of
        # date. Use exactly the events and family links that will go into this export.
        effective = GedcomTree(version=tree.version, renamed_xrefs=tree.renamed_xrefs)
        _read_records(effective, [n for n in records if n.tag in ("INDI", "FAM")])
        links = _FamilyLinks(effective.individuals, effective.families)
        if root_xref:
            branch = _branch(effective, links, root_xref, direction, max_generations)
        if redact_living:
            privacy = _Redaction(
                effective, records, links, _effective_reference_year(reference_year), max_lifespan, report, withheld_names
            )
    header = _header(tree.raw_header, records, gedcom_version, redact_living, report)
    kept = _select(header, records, branch, privacy, report)
    remapped = _identifiers(kept, gedcom_version, redact_living, report)
    converted = [_convert(record, gedcom_version, redact_living, report, root=True) for record in kept]
    if gedcom_version == "7.0":
        _schema(converted, report)
    text = "".join(line + "\n" for record in converted for line in _lines(record, 0, gedcom_version, remapped))
    counts = Counter(record.tag for record in converted)
    return {
        "gedcom": text + "0 TRLR\n",
        "version": gedcom_version,
        "redact_living": redact_living,
        "counts": {
            "individuals": counts["INDI"],
            "families": counts["FAM"],
            "sources": counts["SOUR"],
            "notes": counts["NOTE"] + counts["SNOTE"],
            "media": counts["OBJE"],
            "repositories": counts["REPO"],
            "submitters": counts["SUBM"],
        },
        "redacted_individuals": sum(record.xref in privacy.stubs for record in kept) if privacy else 0,
        "warnings": report.warnings(remapped),
    }


def _check_local_path_str(value: str | Path) -> str:
    raw = os.fspath(value)
    if not isinstance(raw, str):
        raise TypeError("Path must be a string or Path.")
    if "\x00" in raw:
        raise ValueError("Use a local path without NUL bytes.")
    slashed = raw.replace("\\", "/")
    if slashed.startswith(("//", "/??/")) or os.path.normpath(raw).replace("\\", "/").startswith(("//", "/??/")):
        raise ValueError("Use a local path for GEDCOM input and output.")
    return raw


def _require_local_path(value: str | Path) -> tuple[Path, Path]:
    """Reject Windows UNC and NT device paths before touching the filesystem, and again after resolution."""
    path = Path(_check_local_path_str(value))
    resolved = path.resolve()
    _check_local_path_str(resolved)
    return path, resolved


def export_gedcom_file(
    tree: GedcomTree,
    output_path: str | Path,
    *,
    overwrite: bool = False,
    source_path: str | Path | None = None,
    gedcom_version: str = "7.0",
    redact_living: bool = True,
    reference_year: int | None = None,
    max_lifespan: int = 110,
    root_xref: str | None = None,
    direction: str = "both",
    max_generations: int = 20,
) -> dict[str, Any]:
    """Publish one complete UTF-8 file. Pass source_path when the tree came from a file."""
    if not isinstance(overwrite, bool):
        raise TypeError("overwrite must be a boolean")
    _check_local_path_str(output_path)
    if source_path is not None:
        _check_local_path_str(source_path)
    output, output_resolved = _require_local_path(output_path)
    if not output.name or output.name in (".", ".."):
        raise ValueError("Output path must name a file.")
    if source_path is not None:
        source, source_resolved = _require_local_path(source_path)
        if output_resolved == source_resolved or (output.exists() and source.exists() and output.samefile(source)):
            raise ValueError("The output is the GEDCOM source file itself. Choose a different path.")
    if not overwrite and os.path.lexists(output):
        raise FileExistsError("Output already exists. Use overwrite=True or --overwrite to replace it.")
    if output.is_dir():
        raise IsADirectoryError("Output path is a directory. Choose a file path.")
    result = export_gedcom_text(
        tree,
        gedcom_version=gedcom_version,
        redact_living=redact_living,
        reference_year=reference_year,
        max_lifespan=max_lifespan,
        root_xref=root_xref,
        direction=direction,
        max_generations=max_generations,
    )
    data = result.pop("gedcom").encode("utf-8")
    tmp = output.with_name(f".ogk-{secrets.token_hex(12)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(tmp, flags, 0o600)
    cleanup = True
    try:
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
        finally:
            os.close(fd)  # including when constructing the stream failed
        # A file may have appeared since the initial check. Publish without clobbering it.
        if overwrite or os.name == "nt":
            _when_free(os.replace if overwrite else os.rename, tmp, output)
            cleanup = False  # the temporary name no longer belongs to this call
        else:
            os.link(tmp, output)
    finally:
        if cleanup:
            tmp.unlink(missing_ok=True)
    return {**result, "ok": True, "output_path": str(output), "bytes_written": len(data)}
