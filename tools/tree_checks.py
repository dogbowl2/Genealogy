"""Extra read-only GEDCOM checks that the vendored validator does not already report.

Living people and private records stay hidden: a hidden person's name, dates, places and raw
line text are never printed, and hidden people are left out of duplicate detection. There is
no option to reveal them.

Date ranges follow the kit: BEF, AFT, ABT and BET flag a problem only when no reading of the
dates is possible.
"""
from __future__ import annotations

import math
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

_KIT = Path(__file__).resolve().parent / "open-genealogy-kit"
if str(_KIT) not in sys.path:
    sys.path.insert(0, str(_KIT))

from open_genealogy.gedcom import decode_gedcom, parse_gedcom, parse_genealogy_date  # noqa: E402
from open_genealogy.privacy import (  # noqa: E402
    _FamilyLinks,
    _effective_reference_year,
    _fold_text,
    _is_restricted,
    is_likely_living,
)

LINE_RE = re.compile(
    r"^[\s\ufeff]*([0-9]{1,2})\s+(?:(@[^@]+@)\s+)?([A-Za-z0-9_]+)(?:\s(.*))?$"
)
POINTER_RE = re.compile(r"@[^@]+@")
LEVEL1_SUBTAGS = frozenset({"PAGE", "QUAY", "DATE", "PLAC"})
HEAD_LEVEL1_OK = frozenset({"DATE", "PLAC"})
PERSON_EVENTS = ("BIRT", "DEAT", "BURI", "CHR", "SEX")
LIFE_AFTER_DEATH = frozenset({"RESI", "CENS", "OCCU", "EDUC", "GRAD", "RETI", "IMMI", "EMIG", "NATU", "ORDN"})
POSTHUMOUS = frozenset({"PROB", "WILL", "BURI", "CREM", "DEAT"})
LONG_BURIAL_YEARS = 1
MOTHER_YOUNG, MOTHER_OLD, FATHER_OLD, MARRIAGE_YOUNG = 13, 52, 75, 14
KIT_MOTHER_YOUNG, KIT_MOTHER_OLD, KIT_FATHER_OLD, KIT_MARRIAGE_YOUNG = 12, 70, 90, 12
LIFESPAN_WARN, KIT_LIFESPAN = 105, 120
BIRTH_NEAR, DEATH_NEAR = 5, 3

Issue = dict[str, Any]


def _issue(severity: str, code: str, xref: str, message: str) -> Issue:
    return {"severity": severity, "code": code, "xref": xref, "message": message}


def _bounds(date: str) -> tuple[float, float] | None:
    """Earliest and latest year, or nothing when the date cannot be read. Open ends stay infinite."""
    parsed = parse_genealogy_date(date or "")
    if not parsed.get("valid"):
        return None
    low, high = parsed.get("gregorian_start_year"), parsed.get("gregorian_end_year")
    if low is None or high is None:
        return None
    qualifier = parsed.get("qualifier")
    if qualifier in ("before", "to"):
        low = -math.inf
    if qualifier in ("after", "from"):
        high = math.inf
    return float(low), float(high)


def _year_text(bounds: tuple[float, float] | None, hidden: bool) -> str:
    if hidden or not bounds:
        return ""
    low, high = bounds
    if low == high and math.isfinite(low):
        return f" ({int(low)})"
    return ""


class _Lines:
    def __init__(self, text: str) -> None:
        self.rows: list[tuple[int, int, str, str, str]] = []  # line, level, xref, tag, value
        for number, raw in enumerate(text.splitlines(), 1):
            if not raw.strip():
                continue
            match = LINE_RE.match(raw)
            if not match:
                self.rows.append((number, -1, "", "", raw))
                continue
            self.rows.append((number, int(match.group(1)), match.group(2) or "", match.group(3).upper(), match.group(4) or ""))


def _records(lines: _Lines) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line, level, xref, tag, value in lines.rows:
        if level == 0:
            current = {"line": line, "xref": xref, "tag": tag, "value": value, "children": []}
            records.append(current)
        elif current is not None:
            current["children"].append((line, level, tag, value))
    return records


def _hidden_people(tree: Any, reference_year: int | None) -> set[str]:
    ref_year = _effective_reference_year(reference_year)
    links = _FamilyLinks(tree.individuals, tree.families)
    hidden = {
        xref
        for xref, person in tree.individuals.items()
        if is_likely_living(person, reference_year=ref_year, max_lifespan=110, seen_alive=links.seen_alive.get(xref))
        or _is_restricted(person)
    }
    return hidden


def _private_family(fam: dict[str, Any], hidden: set[str]) -> bool:
    spouses = {fam.get("husband"), fam.get("wife")} - {None, ""}
    return bool(spouses & hidden) or _is_restricted(fam) or _is_restricted(fam.get("marriage") or {})


def check_file(path: Path, reference_year: int | None = None, already: list[Issue] | None = None) -> list[Issue]:
    """The extra issues for one GEDCOM file. `already` is the kit report, used to avoid double reports."""
    text = decode_gedcom(path.read_bytes())
    tree = parse_gedcom(text)
    hidden = _hidden_people(tree, reference_year)
    lines = _Lines(text)
    records = _records(lines)
    issues: list[Issue] = []
    issues += _structure(records, hidden)
    issues += _duplicates_and_links(records, tree, hidden)
    issues += _reciprocity(tree, hidden)
    issues += _burial_and_after_death(tree, hidden)
    issues += _components(tree, hidden)
    issues += _softer_chronology(tree, hidden)
    issues += _broader_duplicates(tree, hidden, already or [])
    return issues


def _structure(records: list[dict[str, Any]], hidden: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    for record in records:
        owner = record["xref"]
        private = owner in hidden
        previous_level, previous_tag = 0, record["tag"]
        for line, level, tag, value in record["children"]:
            if tag.isdigit():
                said = "A tag is a number" if private else f"Line {line}: the tag is a number"
                issues.append(_issue("error", "numeric_tag", owner, said))
            if level == 1 and tag in LEVEL1_SUBTAGS and not (record["tag"] == "HEAD" and tag in HEAD_LEVEL1_OK):
                said = f"{tag} does not belong at level 1" if private else f"Line {line}: {tag} does not belong at level 1"
                issues.append(_issue("error", "misplaced_subtag", owner, said))
            if tag in ("CONT", "CONC"):
                continues = level == previous_level + 1 or (level == previous_level and previous_tag in ("CONT", "CONC"))
                if level < 1 or not continues:
                    said = f"{tag} is not nested under the line it continues" if private else f"Line {line}: {tag} is not nested under the line it continues"
                    issues.append(_issue("error", "bad_cont_conc", owner, said))
            previous_level, previous_tag = level, tag
        if record["tag"] in ("CONT", "CONC"):
            issues.append(_issue("error", "bad_cont_conc", owner, f"{record['tag']} cannot start a record"))
    return issues


def _duplicates_and_links(records: list[dict[str, Any]], tree: Any, hidden: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    for record in records:
        xref, tag = record["xref"], record["tag"]
        level1 = [(line, child_tag, value) for line, level, child_tag, value in record["children"] if level == 1]
        if tag == "INDI":
            for event in PERSON_EVENTS:
                count = sum(1 for _, child_tag, _ in level1 if child_tag == event)
                if count > 1:
                    issues.append(_issue("warning", "repeated_event", xref, f"{event} appears {count} times"))
            for link in ("FAMC", "FAMS"):
                seen: dict[str, int] = defaultdict(int)
                for _, child_tag, value in level1:
                    if child_tag == link and POINTER_RE.fullmatch(value.strip()):
                        seen[value.strip()] += 1
                for pointer, count in seen.items():
                    if count > 1:
                        shown = "a family" if xref in hidden else pointer
                        issues.append(_issue("warning", "repeated_link", xref, f"{link} repeats {shown}"))
        elif tag == "FAM":
            count = sum(1 for _, child_tag, _ in level1 if child_tag == "MARR")
            if count > 1:
                issues.append(_issue("warning", "repeated_event", xref, f"MARR appears {count} times"))
            seen_chil: dict[str, int] = defaultdict(int)
            for _, child_tag, value in level1:
                if child_tag == "CHIL" and POINTER_RE.fullmatch(value.strip()):
                    seen_chil[value.strip()] += 1
            private = _private_family(tree.families.get(xref) or {}, hidden)
            for pointer, count in seen_chil.items():
                if count > 1:
                    shown = "a child" if private or pointer in hidden else pointer
                    issues.append(_issue("warning", "repeated_link", xref, f"CHIL repeats {shown}"))
    return issues


def _reciprocity(tree: Any, hidden: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    families_of_child: dict[str, set[str]] = defaultdict(set)
    for fxref, fam in tree.families.items():
        private = _private_family(fam, hidden)
        children = list(fam.get("children") or [])
        for cxref in children:
            families_of_child[cxref].add(fxref)
            person = tree.individuals.get(cxref)
            if person is not None and fxref not in (person.get("famc") or []):
                said = "A child is listed in the family but does not name that family" if private or cxref in hidden else f"Child {cxref} is listed in the family but has no matching FAMC"
                issues.append(_issue("warning", "link_not_reciprocal", fxref, said))
        for role, pxref in (("husband", fam.get("husband")), ("wife", fam.get("wife"))):
            if not pxref:
                continue
            person = tree.individuals.get(pxref)
            if person is not None and fxref not in (person.get("fams") or []):
                said = f"The {role} does not name this family" if private or pxref in hidden else f"The {role} {pxref} does not name this family in FAMS"
                issues.append(_issue("warning", "link_not_reciprocal", fxref, said))
    for xref, person in tree.individuals.items():
        private = xref in hidden
        for fxref in person.get("famc") or []:
            families_of_child[xref].add(fxref)
            fam = tree.families.get(fxref)
            if fam is not None and xref not in (fam.get("children") or []):
                said = "FAMC names a family that does not list this person as a child" if private else f"FAMC {fxref} does not list this person as a child"
                issues.append(_issue("warning", "link_not_reciprocal", xref, said))
        for fxref in person.get("fams") or []:
            fam = tree.families.get(fxref)
            if fam is not None and xref not in {fam.get("husband"), fam.get("wife")}:
                said = "FAMS names a family that does not list this person as a spouse" if private else f"FAMS {fxref} does not list this person as a spouse"
                issues.append(_issue("warning", "link_not_reciprocal", xref, said))
    for xref, fams in families_of_child.items():
        if len(fams) > 1:
            said = "This person belongs to more than one family" if xref in hidden else f"This person belongs to {len(fams)} families"
            issues.append(_issue("warning", "child_in_several_families", xref, said))
    return issues


def _event_date(event: dict[str, Any] | None) -> str:
    return str((event or {}).get("date") or "")


def _burial_and_after_death(tree: Any, hidden: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    for xref, person in tree.individuals.items():
        private = xref in hidden
        death = _bounds(_event_date(person.get("death")))
        burial = _bounds(_event_date(person.get("burial")))
        if death and burial:
            if burial[1] < death[0]:
                said = "Burial is before death" + _year_text(burial, private)
                issues.append(_issue("error", "burial_before_death", xref, said if not private else "Burial is before death (dates redacted)"))
            elif burial[0] > death[1] + LONG_BURIAL_YEARS:
                said = "Burial is long after death" if private else f"Burial is more than {LONG_BURIAL_YEARS} year after death"
                issues.append(_issue("warning", "burial_long_after_death", xref, said))
        if not death:
            continue
        for event in person.get("events") or []:
            tag = str(event.get("tag") or "")
            if tag in POSTHUMOUS or tag not in LIFE_AFTER_DEATH:
                continue
            when = _bounds(str(event.get("date") or ""))
            if when and when[0] > death[1] + 1:
                said = f"{tag} is more than a year after death" if private else f"{tag}{_year_text(when, False)} is more than a year after death"
                issues.append(_issue("warning", "event_after_death", xref, said))
    return issues


def _components(tree: Any, hidden: set[str]) -> list[Issue]:
    parent = {xref: xref for xref in tree.individuals}

    def find(xref: str) -> str:
        while parent[xref] != xref:
            parent[xref] = parent[parent[xref]]
            xref = parent[xref]
        return xref

    def union(a: str, b: str) -> None:
        if a in parent and b in parent:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

    links = _FamilyLinks(tree.individuals, tree.families)
    for members in list(links.spouses.values()) + list(links.children.values()):
        group = [xref for xref in members if xref in parent]
        for other in group[1:]:
            union(group[0], other)
    buckets: dict[str, list[str]] = defaultdict(list)
    for xref in tree.individuals:
        buckets[find(xref)].append(xref)
    if not buckets:
        return []
    ordered = sorted(buckets.values(), key=len, reverse=True)
    issues = [_issue("warning", "connected_components", "", f"{len(ordered)} connected group(s) of people; the largest has {len(ordered[0])}")]
    for group in ordered[1:]:
        shown = [("Living" if xref in hidden else xref) for xref in sorted(group)]
        if len(group) == 1:
            issues.append(_issue("warning", "isolated_person", group[0], "This person is not linked to the main family group"))
        else:
            issues.append(_issue("warning", "detached_cluster", group[0], "Detached group: " + ", ".join(shown)))
    if len(ordered) == 1 and len(ordered[0]) == 1:
        only = ordered[0][0]
        issues.append(_issue("warning", "isolated_person", only, "This person is not linked to anyone else"))
    return issues


def _parent_age_bounds(child_birth: tuple[float, float], parent_birth: tuple[float, float]) -> tuple[float, float]:
    """Youngest and oldest possible age of the parent at the child's birth."""
    youngest = child_birth[0] - parent_birth[1]
    oldest = child_birth[1] - parent_birth[0]
    return youngest, oldest


def _softer_chronology(tree: Any, hidden: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    birth = {xref: _bounds(_event_date(person.get("birth"))) for xref, person in tree.individuals.items()}
    death = {xref: _bounds(_event_date(person.get("death"))) for xref, person in tree.individuals.items()}
    for xref, person in tree.individuals.items():
        b, d = birth[xref], death[xref]
        if b and d and math.isfinite(d[0]) and math.isfinite(b[1]):
            span = d[0] - b[1]
            if LIFESPAN_WARN < span <= KIT_LIFESPAN:
                said = "Lifespan is over 105 years" if xref in hidden else f"Lifespan is over 105 years ({int(span)})"
                issues.append(_issue("warning", "long_lifespan", xref, said))
    for fxref, fam in tree.families.items():
        marriage = _bounds(_event_date(fam.get("marriage")))
        private_fam = _private_family(fam, hidden)
        if marriage:
            for role, pxref in (("husband", fam.get("husband")), ("wife", fam.get("wife"))):
                pb = birth.get(pxref or "")
                if not pb or pxref not in tree.individuals:
                    continue
                youngest, _oldest = _parent_age_bounds(marriage, pb)
                if KIT_MARRIAGE_YOUNG <= youngest < MARRIAGE_YOUNG:
                    private = private_fam or pxref in hidden
                    said = f"{role} married under 14" if private else f"{role} {pxref} married under 14"
                    issues.append(_issue("warning", "young_marriage", fxref, said))
        for cxref in fam.get("children") or []:
            if cxref not in tree.individuals or not birth.get(cxref):
                continue
            pedi = (tree.individuals[cxref].get("famc_pedi") or {}).get(fxref, "birth")
            if pedi != "birth":
                continue
            cb = birth[cxref]
            for role, pxref, young, old, kit_young, kit_old in (
                ("Mother", fam.get("wife"), MOTHER_YOUNG, MOTHER_OLD, KIT_MOTHER_YOUNG, KIT_MOTHER_OLD),
                ("Father", fam.get("husband"), None, FATHER_OLD, None, KIT_FATHER_OLD),
            ):
                pb = birth.get(pxref or "")
                if not pb or pxref not in tree.individuals:
                    continue
                youngest, oldest = _parent_age_bounds(cb, pb)
                private = cxref in hidden or pxref in hidden
                if young is not None and kit_young is not None and kit_young <= youngest < young:
                    said = f"{role} was under {young} at the birth" if private else f"{role} {pxref} was under {young} at the birth"
                    issues.append(_issue("warning", "young_parent", cxref, said))
                if old is not None and kit_old is not None and old < oldest <= kit_old:
                    said = f"{role} was over {old} at the birth" if private else f"{role} {pxref} was over {old} at the birth"
                    issues.append(_issue("warning", "old_parent", cxref, said))
    return issues


def _norm_name(person: dict[str, Any]) -> str:
    return _fold_text(person.get("name") or "")


def _parents(tree: Any, xref: str) -> frozenset[str]:
    found: set[str] = set()
    for fxref in tree.individuals[xref].get("famc") or []:
        fam = tree.families.get(fxref) or {}
        found.update(p for p in (fam.get("husband"), fam.get("wife")) if p)
    return frozenset(found)


def _spouses(tree: Any, xref: str) -> frozenset[str]:
    found: set[str] = set()
    for fxref in tree.individuals[xref].get("fams") or []:
        fam = tree.families.get(fxref) or {}
        found.update(p for p in (fam.get("husband"), fam.get("wife")) if p and p != xref)
    return frozenset(found)


def _already_paired(already: list[Issue]) -> set[frozenset[str]]:
    pairs: set[frozenset[str]] = set()
    for issue in already:
        if issue.get("code") != "duplicate_candidate":
            continue
        found = POINTER_RE.findall(f"{issue.get('xref', '')} {issue.get('message', '')}")
        for other in found:
            if other != issue.get("xref"):
                pairs.add(frozenset((issue.get("xref", ""), other)))
    return pairs


def _broader_duplicates(tree: Any, hidden: set[str], already: list[Issue]) -> list[Issue]:
    people = [xref for xref in tree.individuals if xref not in hidden]
    seen = _already_paired(already)
    issues: list[Issue] = []
    reported: set[frozenset[str]] = set()
    for i, left in enumerate(people):
        a = tree.individuals[left]
        name = _norm_name(a)
        if not name or name == "living":
            continue
        for right in people[i + 1 :]:
            b = tree.individuals[right]
            if _norm_name(b) != name:
                continue
            pair = frozenset((left, right))
            if pair in seen or pair in reported:
                continue
            reasons = []
            ab, bb = _bounds(_event_date(a.get("birth"))), _bounds(_event_date(b.get("birth")))
            ad, bd = _bounds(_event_date(a.get("death"))), _bounds(_event_date(b.get("death")))
            if ab and bb and math.isfinite(ab[0]) and math.isfinite(bb[0]) and abs(ab[0] - bb[0]) <= BIRTH_NEAR:
                reasons.append("birth years are close")
            if ad and bd and math.isfinite(ad[0]) and math.isfinite(bd[0]) and abs(ad[0] - bd[0]) <= DEATH_NEAR:
                reasons.append("death years are close")
            if _spouses(tree, left) & _spouses(tree, right):
                reasons.append("they share a spouse")
            if _parents(tree, left) and _parents(tree, left) == _parents(tree, right):
                reasons.append("they share parents")
            if not reasons:
                continue
            reported.add(pair)
            issues.append(_issue("warning", "possible_duplicate", left, f"Possible duplicate of {right}: {', '.join(reasons)}"))
    return issues
