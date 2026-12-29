"""Offline GEDCOM adapters. An export contributes evidence, never a verified conclusion."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from . import workspace as ws
from .gedcom import (
    _LINE_BREAK_RE,
    MAX_GEDCOM_BYTES,
    MAX_MATCH_CANDIDATES,
    GedcomTree,
    _extract_text_with_cont,
    _Node,
    _parse_event,
    _parse_nodes,
    _read_records,
    _restriction,
    decode_gedcom,
    soundex,
)
from .privacy import _FamilyLinks, _fold_text, _is_restricted, redact_person

PLATFORMS = ("auto", "ancestry", "familysearch", "myheritage", "gramps", "webtrees", "gedcom")
MAX_IMPORT_RELATIONSHIPS = 50_000
MAX_RELATIONSHIPS_PER_INDIVIDUAL = 8
MAX_PENDING_DUPLICATES_PER_IMPORT = 5_000
_PLACEHOLDER_NAMES = frozenset({"living", "private", "unknown", "anonymous"})
_PREFIX = {"INDI": "E", "FAM": "F", "SOUR": "S", "REPO": "RP", "NOTE": "N", "OBJE": "M"}
_PEDIGREE = {"birth": "biological", "adopted": "adoptive", "foster": "foster"}
_FS_PID = re.compile(r"[A-Z0-9]{3,8}-[A-Z0-9]{3,4}")
_FS_ARK = re.compile(r"(?:https?://)?(?:www\.)?familysearch\.org/ark:/61903/4:1:([^/?#]*)")
_UID = re.compile(r"[0-9a-fA-F]{32}(?:[0-9a-fA-F]{4})?|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_MATCH = re.compile(r"\b(?:smart|record)[\s_-]*match(?:es)?\b", re.IGNORECASE)
_FACTS = {
    "NAME": "name",
    "SEX": "sex",
    "BIRT": "birth",
    "DEAT": "death",
    "MARR": "marriage",
    "DIV": "divorce",
    "FAMC": "child_of",
    "FAMS": "spouse_in",
    "CHIL": "child",
    "HUSB": "husband",
    "WIFE": "wife",
    "TITL": "title",
    "AUTH": "author",
    "PUBL": "publication",
}
_LINKS = {
    "FAMC": "FAM",
    "FAMS": "FAM",
    "HUSB": "INDI",
    "WIFE": "INDI",
    "CHIL": "INDI",
    "REPO": "REPO",
    "OBJE": "OBJE",
    "NOTE": "NOTE",
    "SNOTE": "NOTE",
}
_METADATA = {"_UID", "_FSFTID", "_APID", "RIN", "_UPD", "EXID", "REFN", "RESN", "CHAN", "CONT", "CONC"}


def _walk(node: _Node) -> Iterator[_Node]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _first(node: _Node, tag: str) -> str:
    return next((_extract_text_with_cont(c) for c in node.children if c.tag == tag), "")


def _platform(header: _Node, requested: str) -> str:
    if requested not in PLATFORMS:
        raise ValueError(f"Choose a platform from {', '.join(PLATFORMS)}.")
    if requested != "auto":
        return requested
    product = _first(header, "SOUR").casefold()
    match = re.match(r"(ancestry|family\s*search|my\s*heritage|gramps|webtrees)\b", product)
    return "".join(match[1].split()) if match else "gedcom"


def _familysearch_key(node: _Node, value: str) -> str | None:
    """Unify a FamilySearch PID and its GEDCOM 7 ARK, preserving exact ID case."""
    if node.tag == "EXID":
        ark = _FS_ARK.fullmatch(value)
        kind = _FS_ARK.fullmatch(_first(node, "TYPE"))
        if ark:
            value = ark[1]
        if not ark and not kind:
            return None
        if kind and kind[1] not in ("", "*", value):
            return None
    if _FS_PID.fullmatch(value) and any(c.isalpha() for c in value):
        return "fs:" + value
    return None


def _identifiers(root: _Node, platform: str) -> dict[tuple[str, str], str | None]:
    """Keep local IDs and citation locators, but give only stable record IDs a matching key."""
    ids: dict[tuple[str, str], str | None] = {}
    for node in root.children:
        if node.tag not in {"_UID", "_FSFTID", "RIN", "EXID", "REFN"}:
            continue
        value = _extract_text_with_cont(node)
        if not value:
            continue
        key = None
        if platform == "familysearch" and root.tag == "INDI" and node.tag in ("_FSFTID", "EXID"):
            key = _familysearch_key(node, value)
        elif platform not in ("familysearch", "gedcom") and node.tag == "_UID" and _UID.fullmatch(value) and value.strip("0-"):
            key = "uid:" + value
        ids[node.tag, value] = key
    for node in _walk(root):
        if node.tag == "_APID" and (value := _extract_text_with_cont(node)):
            ids["_APID", value] = None
        if node.tag == "SOUR":
            for child in node.children:
                if child.tag == "PAGE" and (page := _extract_text_with_cont(child)):
                    ids["SOUR.PAGE", page] = None
    return ids


def _source_type(node: _Node, platform: str) -> str:
    if any(_MATCH.search(_extract_text_with_cont(c)) for c in _walk(node)):
        return "derivative"
    return "authored" if platform == "myheritage" else "unknown"


def _canonical(tree: GedcomTree, node: _Node, platform: str) -> dict[str, Any]:
    xref = node.xref
    if node.tag == "INDI":
        record = tree.individuals[xref]
        if platform == "myheritage":
            record["updated"] = _first(node, "_UPD")
            record["married_names"] = [
                _extract_text_with_cont(c)
                for name in node.children
                if name.tag == "NAME"
                for c in name.children
                if c.tag == "_MARNM"
            ]
        return record
    if node.tag == "FAM":
        return tree.families[xref]
    if node.tag == "SOUR":
        return {**tree.sources[xref], "source_type": _source_type(node, platform)}
    if node.tag == "OBJE":
        return tree.media.get(xref, {"file": _first(node, "FILE"), "title": _first(node, "TITL")})
    if node.tag == "REPO":
        return {"name": _first(node, "NAME")}
    return {"text": _extract_text_with_cont(node)}


@dataclass
class _Record:
    node: _Node
    original_xref: str
    kind: str
    canonical: dict[str, Any]
    ids: dict[tuple[str, str], str | None]
    redaction: str | None = None
    record_id: str = ""
    entity_id: str | None = None

    @property
    def keys(self) -> set[str]:
        return {key for key in self.ids.values() if key is not None}


def _records(tree: GedcomTree, roots: list[_Node], platform: str) -> list[_Record]:
    # Do not let the normalized tree's "keep latest" policy misattribute a citation.
    # Copy the roots so that _read_records can supply missing GEDCOM 7 xrefs.
    nodes = [replace(n) for n in roots]
    _read_records(tree, nodes)
    xrefs = [n.xref for n in nodes if n.xref]
    if len(xrefs) != len(set(xrefs)):
        raise ValueError("Duplicate GEDCOM xref. Resolve ambiguous record pointers before import.")
    links = _FamilyLinks(tree.individuals, tree.families)
    records = []
    for node, root in zip(nodes, roots, strict=True):
        kind = "NOTE" if node.tag == "SNOTE" else node.tag
        canonical = _canonical(tree, node, platform) if kind in _PREFIX else {}
        ids = _identifiers(node, platform) if canonical else {}
        record = _Record(node, root.xref, kind, canonical, ids)
        if kind == "INDI":
            view = redact_person(canonical, seen_alive=links.seen_alive.get(node.xref))
            if view["redacted"]:
                record.redaction = view["name"]
            elif any(
                _is_restricted({"restriction": _restriction(part)})
                for name in node.children
                if name.tag == "NAME"
                for part in _walk(name)
            ):
                record.redaction = "Private"
        records.append(record)
    if not any(record.canonical for record in records):
        raise ValueError("GEDCOM contains no importable records.")
    return records


def _original_text(text: str, roots: list[_Node]) -> Iterator[str]:
    """Keep exact decoded spelling, including separators, escaping and unreadable lines."""
    starts = {root.line for root in roots[1:]}
    start = 0
    for line, separator in enumerate(_LINE_BREAK_RE.finditer(text), 2):
        if line in starts:
            yield text[start : separator.end()]
            start = separator.end()
    yield text[start:]


def _read_export(path: Path) -> tuple[bytes, str, GedcomTree, list[_Node]]:
    with path.open("rb") as source:
        data = source.read(MAX_GEDCOM_BYTES + 1)
    if len(data) > MAX_GEDCOM_BYTES:
        raise ValueError(f"GEDCOM exceeds maximum size of {MAX_GEDCOM_BYTES} bytes.")
    try:
        text = decode_gedcom(data)
    except ValueError as exc:
        # The decoder's message can contain arbitrary input from a CHAR line.
        raise ValueError("Cannot decode the GEDCOM export. Save a copy as UTF-8 and try again.") from exc
    tree, roots = _parse_nodes(text, MAX_GEDCOM_BYTES)
    if not roots or roots[0].tag != "HEAD" or roots[0].level:
        raise ValueError("The export must start with a GEDCOM 0 HEAD record.")
    if tree.version == "unknown":
        tree.warn("Missing GEDCOM version")
    elif tree.version != "5.5.1" and not re.fullmatch(r"7\.0(?:\.\d+)?", tree.version):
        raise ValueError("Only GEDCOM 5.5.1 and 7.0 exports are supported.")
    return data, text, tree, roots


def _name_keys(person: dict[str, Any]) -> tuple[str | None, str | None]:
    name = _fold_text(person.get("name", ""))
    given_full = _fold_text(person.get("given_name", ""))
    # Exporters often replace entire groups of people with one placeholder
    # (whole name or complete given name, e.g. "Living /Smith/"), while
    # multi-word given names like "Private John /Smith/" are real names.
    # Soundex also erases digits, turning "Private 1" and "Private 2" into one key.
    if name in _PLACEHOLDER_NAMES or given_full in _PLACEHOLDER_NAMES:
        return None, None
    if not name or any(c.isdigit() for c in name):
        return name or None, None
    given = given_full.partition(" ")[0]
    surname = _fold_text(person.get("surname", ""))
    sounds = f"{soundex(given) or given}:{soundex(surname) or surname}" if given and surname else None
    return name or None, sounds


@dataclass
class _Batch:
    db: sqlite3.Connection
    platform: str
    batch_id: str
    event_id: str
    by_xref: dict[str, _Record] = field(default_factory=dict)
    citation_ids: list[str] = field(default_factory=list)
    link_citations: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    counts: Counter[str] = field(default_factory=Counter)
    truncated: bool = False

    def _existing(self, record: _Record, key: str) -> list[str]:
        rows = self.db.execute(
            """SELECT DISTINCT i.entity_id FROM entity_external_ids i JOIN entities e USING(entity_id)
               WHERE i.active=1 AND i.verified=1 AND i.platform=? AND i.identity_key=?
               AND e.kind=? AND e.active=1 ORDER BY i.entity_id LIMIT ?""",
            (self.platform, key, record.kind, MAX_MATCH_CANDIDATES + 1),
        )
        return [row[0] for row in rows]

    def _assign_entity(self, record: _Record, key: str | None, unique_in_batch: bool) -> None:
        # A match must be unique on both sides. Two records in this export
        # cannot claim the same entity even if an earlier export used the ID.
        matches = self._existing(record, key) if key else []
        if unique_in_batch and len(matches) == 1:
            record.entity_id = matches[0]
            self.counts["linked_entities"] += 1
            return
        record.entity_id = ws._new_id(self.db, _PREFIX[record.kind])
        self.db.execute(
            """INSERT INTO entities (entity_id, kind, canonical_json, source_type, created_batch_id)
               VALUES (?,?,?,?,?)""",
            (
                record.entity_id,
                record.kind,
                ws._json(record.canonical),
                record.canonical.get("source_type"),
                self.batch_id,
            ),
        )
        self.counts["new_entities"] += 1
        if record.kind == "INDI":
            for other in matches[:MAX_MATCH_CANDIDATES]:
                self._pending(record, other, "ambiguous_external_id")
            self.truncated |= len(matches) > MAX_MATCH_CANDIDATES

    def _pending(self, record: _Record, other_id: str, detector: str, other: sqlite3.Row | None = None) -> None:
        assert record.entity_id is not None
        pair = sorted((record.entity_id, other_id))
        if self.db.execute("SELECT 1 FROM duplicate_resolutions WHERE entity_a=? AND entity_b=? AND active=1", pair).fetchone():
            return
        if self.counts["pending_duplicates"] >= MAX_PENDING_DUPLICATES_PER_IMPORT:
            self.truncated = True
            return
        matches, conflicts = [], []
        # A name starts a review. It never counts as independent corroboration.
        for key in ("birth_year", "death_year"):
            value = record.canonical.get(key)
            if value is not None and other is not None and other[key] is not None:
                if value == other[key]:
                    matches.append(f"{key} {value}")
                else:
                    conflicts.append(f"{key} {other[key]} vs {value}")
        self.db.execute(
            """INSERT INTO duplicate_resolutions
               (res_id, entity_a, entity_b, source_detector, ruling, matching_facts_json,
                conflicting_facts_json, origin_batch_id, event_id)
               VALUES (?,?,?,?,'pending_review',?,?,?,?)""",
            (
                ws._new_id(self.db, "D"),
                *pair,
                detector,
                ws._json(matches),
                ws._json(conflicts),
                self.batch_id,
                self.event_id,
            ),
        )
        self.counts["pending_duplicates"] += 1

    def _namesakes(self, record: _Record, name: str, sounds: str | None) -> None:
        if self.counts["pending_duplicates"] >= MAX_PENDING_DUPLICATES_PER_IMPORT:
            self.truncated = True
            return
        # Separate indexed searches keep a rare name cheap to check in a large tree.
        # Deduplicate by entity_id so repeated linked imports for one person never
        # spend budget slots meant for distinct candidates; prefer exact-name matches.
        rows = self.db.execute(
            """SELECT entity_id,
                      MAX(CASE WHEN name_key=:name THEN 1 ELSE 0 END) AS exact_match,
                      MIN(birth_year) AS birth_year,
                      MIN(death_year) AS death_year
               FROM (
                   SELECT entity_id, name_key, birth_year, death_year FROM import_records
                   WHERE active=1 AND entity_id<>:entity AND name_key=:name
                   UNION ALL
                   SELECT entity_id, name_key, birth_year, death_year FROM import_records
                   WHERE active=1 AND entity_id<>:entity AND name_key<>:name AND phonetic_key=:sounds
                     AND birth_year BETWEEN :born-2 AND :born+2
                   UNION ALL
                   SELECT entity_id, name_key, birth_year, death_year FROM import_records
                   WHERE active=1 AND entity_id<>:entity AND name_key<>:name AND phonetic_key=:sounds
                     AND death_year BETWEEN :died-2 AND :died+2
                     AND (birth_year IS NULL OR :born IS NULL OR birth_year NOT BETWEEN :born-2 AND :born+2)
               )
               GROUP BY entity_id
               ORDER BY exact_match DESC, entity_id ASC
               LIMIT :budget""",
            {
                "entity": record.entity_id,
                "name": name,
                "sounds": sounds,
                "born": record.canonical.get("birth_year"),
                "died": record.canonical.get("death_year"),
                "budget": MAX_MATCH_CANDIDATES + 1,
            },
        )
        for index, other in enumerate(rows):
            if index == MAX_MATCH_CANDIDATES:
                self.truncated = True
                break
            detector = "name" if other["exact_match"] else "soundex_and_date"
            before = self.counts["pending_duplicates"]
            self._pending(record, other["entity_id"], detector, other)
            if self.truncated and self.counts["pending_duplicates"] == before >= MAX_PENDING_DUPLICATES_PER_IMPORT:
                break

    def store_records(self, records: list[_Record], text: str, roots: list[_Node]) -> None:
        uses = Counter((r.kind, key) for r in records for key in r.keys)
        for ordinal, (record, original) in enumerate(zip(records, _original_text(text, roots), strict=True)):
            record.record_id = ws._new_id(self.db, "R")
            node, canonical = record.node, record.canonical
            keys = record.keys
            key = next(iter(keys)) if len(keys) == 1 else None
            if canonical:
                self._assign_entity(record, key, unique_in_batch=key is not None and uses[record.kind, key] == 1)
                if node.xref:
                    self.by_xref[node.xref] = record
            name, sounds = _name_keys(canonical) if record.kind == "INDI" else (None, None)
            raw = ws._json({**asdict(roots[ordinal]), "raw_text": original})
            external = next((v for (_, v), k in record.ids.items() if k), None)
            if not external and record.ids:
                external = next(iter(record.ids))[1]
            self.db.execute(
                """INSERT INTO import_records
                   (record_id, batch_id, platform, ordinal, record_type, original_xref, platform_external_id,
                    entity_id, origin_entity_id, raw_node_json, record_sha256, name_key, phonetic_key,
                    birth_year, death_year, redaction) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    record.record_id,
                    self.batch_id,
                    self.platform,
                    ordinal,
                    node.tag,
                    record.original_xref,
                    external,
                    record.entity_id,
                    record.entity_id,
                    raw,
                    ws._sha256(raw),
                    name,
                    sounds,
                    canonical.get("birth_year"),
                    canonical.get("death_year"),
                    record.redaction,
                ),
            )
            self.db.executemany(
                """INSERT INTO entity_external_ids
                   (entity_id, origin_entity_id, platform, id_type, external_id, batch_id, record_id,
                    identity_key, verified) VALUES (?,?,?,?,?,?,?,?,?)""",
                (
                    (
                        record.entity_id,
                        record.entity_id,
                        self.platform,
                        tag,
                        value,
                        self.batch_id,
                        record.record_id,
                        key if identity else None,
                        bool(identity and key),
                    )
                    for (tag, value), identity in record.ids.items()
                ),
            )
            if name:
                self._namesakes(record, name, sounds)
        self.counts["import_records"] = len(records)

    def _cite(self, record: _Record, node: _Node, scope: str) -> tuple[str, str | None, str]:
        """One citation per SOUR occurrence, resolved only against this transmission."""
        value = _extract_text_with_cont(node)
        source = self.by_xref.get(value) if not node.escaped_at else None
        source_id = None
        source_type = _source_type(node, self.platform)
        if source and source.kind == "SOUR":
            source_id = source.entity_id
            if source_type != "derivative":
                source_type = source.canonical["source_type"]
        fields = {
            "scope": scope,
            "line": node.line,
            "source": value,
            "page": _first(node, "PAGE"),
            "_APID": _first(node, "_APID"),
            "quality": _first(node, "QUAY"),
            "text": [_extract_text_with_cont(c) for c in _walk(node) if c.tag == "TEXT"],
        }
        citation_id = ws._new_id(self.db, "C")
        self.db.execute(
            """INSERT INTO citations (citation_id, source_entity_id, source_type, fields_json,
               origin_record_id, origin_batch_id, created_event_id) VALUES (?,?,?,?,?,?,?)""",
            (citation_id, source_id, source_type, ws._json(fields), record.record_id, self.batch_id, self.event_id),
        )
        self.citation_ids.append(citation_id)
        return citation_id, source_id, source_type

    def _fact(self, record: _Record, node: _Node) -> tuple[dict[str, Any], str | None]:
        value = _extract_text_with_cont(node)
        fact: dict[str, Any] = {"tag": node.tag, "value": value, "line": node.line}
        parent_kind = None
        if node.tag in _LINKS and not node.escaped_at:
            target = self.by_xref.get(value)
            if target and target.kind == _LINKS[node.tag]:
                fact["entity_id"] = target.entity_id
        if node.tag == "FAMC":
            pedi = record.canonical.get("famc_pedi", {}).get(value, "")
            fact["pedigree"] = pedi
            parent_kind = _PEDIGREE.get(pedi, "unknown")
        if node.tag == "NAME":
            fact.update(given=_first(node, "GIVN"), surname=_first(node, "SURN"), married_name=_first(node, "_MARNM"))
        if node.tag in ("BIRT", "DEAT", "MARR", "DIV") or any(c.tag in ("DATE", "PLAC") for c in node.children):
            event = _parse_event(node)
            fact.update(date=event["date"], place=event["place"], year=event["year"])
            if event["place"]:
                fact["place_parts"] = [part.strip() for part in event["place"].split(",")]
        if kind := _first(node, "TYPE"):
            fact["type"] = kind
        return fact, parent_kind

    def store_evidence(self, records: list[_Record]) -> None:
        # Defer until every pointer (including a forward SOUR reference) has a target.
        for record in records:
            if record.entity_id is None:
                continue
            children = record.node.children
            broad = [self._cite(record, c, "record") for c in children if c.tag == "SOUR"]
            for node in children:
                if not node.tag or node.tag == "SOUR" or node.tag in _METADATA:
                    continue
                direct = [self._cite(record, n, node.tag) for n in _walk(node) if n.tag == "SOUR"]
                # A record-level citation is provenance for the whole record.
                # Keep a single fallback reference. Only directly cited evidence
                # belongs in the many-to-many assertion_citations table.
                citations = direct or broad
                citation_id, source_id, source_type = citations[0] if citations else (None, None, None)
                basis = "derivative_index" if source_type == "derivative" else "unverified"
                fact, parent_kind = self._fact(record, node)
                if direct and "entity_id" in fact and node.tag in ("FAMC", "FAMS", "CHIL", "HUSB", "WIFE"):
                    link = record.node.xref, fact["value"]
                    self.link_citations.setdefault(link, []).extend(c[0] for c in direct)
                assertion_id = ws._new_id(self.db, "A")
                self.db.execute(
                    """INSERT INTO assertions
                       (assertion_id, entity_id, origin_entity_id, claim_type, value_json, basis, parent_kind,
                        source_id, citation_id, origin_batch_id, origin_record_id, origin_event_id)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        assertion_id,
                        record.entity_id,
                        record.entity_id,
                        _FACTS.get(node.tag, node.tag.lower()),
                        ws._json(fact),
                        basis,
                        parent_kind,
                        source_id,
                        citation_id,
                        self.batch_id,
                        record.record_id,
                        self.event_id,
                    ),
                )
                self.db.executemany(
                    "INSERT INTO assertion_citations VALUES (?,?)",
                    ((assertion_id, c[0]) for c in direct),
                )
                self.counts["assertions"] += 1
        self.counts["citations"] = len(self.citation_ids)

    def store_relationships(self, tree: GedcomTree) -> None:
        links = _FamilyLinks(tree.individuals, tree.families)
        max_relationships = max(
            MAX_IMPORT_RELATIONSHIPS,
            MAX_RELATIONSHIPS_PER_INDIVIDUAL * len(tree.individuals),
        )
        family_edges: list[tuple[str, list[str], list[tuple[str, str]]]] = []
        total_edges = 0
        for family in tree.families:
            parents = sorted(links.spouses[family] & tree.individuals.keys())
            children = [
                (child, pedi)
                for child in sorted(links.children[family] & tree.individuals.keys())
                if (pedi := tree.individuals[child]["famc_pedi"].get(family, "")) != "disproven"
            ]
            total_edges += len(parents) * len(children)
            if total_edges > max_relationships:
                raise ValueError(f"Import exceeds maximum of {max_relationships} parent-child relationships.")
            family_edges.append((family, parents, children))
        for family, parents, children in family_edges:
            for child, pedi in children:
                for parent in parents:
                    pointers = ((child, family), (family, child), (parent, family), (family, parent))
                    citations = [cid for pair in pointers for cid in self.link_citations.get(pair, ())]
                    self.db.execute(
                        """INSERT INTO relationships (rel_id, child_entity_id, parent_entity_id,
                           family_entity_id, parent_kind, citation_ids_json, origin_batch_id) VALUES (?,?,?,?,?,?,?)""",
                        (
                            ws._new_id(self.db, "L"),
                            self.by_xref[child].entity_id,
                            self.by_xref[parent].entity_id,
                            self.by_xref[family].entity_id,
                            _PEDIGREE.get(pedi, "unknown"),
                            ws._json(citations),
                            self.batch_id,
                        ),
                    )
                    self.counts["relationships"] += 1


def import_gedcom(
    db_path: str | Path, source_path: str | Path, *, platform: str = "auto", reviewer: str = "local"
) -> dict[str, Any]:
    """Import one read-only GEDCOM file as an atomic, reversible evidence batch."""
    raw_source = str(source_path)
    if "\0" in raw_source:
        raise ValueError("Import requires a regular GEDCOM file.")
    ws._check_windows_path(raw_source, "Choose a local GEDCOM file outside network and device paths.")
    path = Path(source_path).expanduser()
    if ws._is_link(path):
        raise ValueError("Symlinks are not permitted for GEDCOM imports.")
    if not path.is_file():
        raise ValueError("Import requires a regular GEDCOM file.")
    resolved_source = path.resolve(strict=True)
    ws._check_windows_path(
        str(resolved_source),
        "Choose a local GEDCOM file outside network and device paths.",
    )
    if ws._workspace_path(db_path).samefile(resolved_source):
        raise ValueError("Workspace and GEDCOM must be separate files.")
    data, text, tree, roots = _read_export(resolved_source)
    platform = _platform(roots[0], platform)
    records = _records(tree, roots, platform)
    digest = hashlib.sha256(data).hexdigest()
    with ws._connect(db_path, write=True) as db:
        batch_id = ws._new_id(db, "B")
        batch = _Batch(db, platform, batch_id, f"EV{ws._next_seq(db):06d}")
        db.execute(
            """INSERT INTO import_batches
               (batch_id, platform, source_filename, source_sha256, gedcom_version, imported_at_utc,
                warning_count, warnings_json, event_id) VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                batch_id,
                platform,
                path.name,
                digest,
                tree.version,
                ws._now(),
                tree.warning_count,
                ws._json(tree.warnings),
                batch.event_id,
            ),
        )
        batch.store_records(records, text, roots)
        batch.store_evidence(records)
        batch.store_relationships(tree)
        counts = {
            k: batch.counts[k]
            for k in (
                "import_records",
                "new_entities",
                "linked_entities",
                "assertions",
                "citations",
                "relationships",
                "pending_duplicates",
            )
        }
        event = ws._append_event(
            db,
            action="import_batch",
            reviewer=reviewer,
            entity_ids=(r.entity_id for r in records if r.entity_id),
            citation_ids=batch.citation_ids,
            delta={
                "op": "import_batch",
                "batch_id": batch_id,
                "platform": platform,
                "source_sha256": digest,
                "counts": counts,
            },
            inverse_delta={"op": "deactivate_batch", "batch_id": batch_id},
        )
        db.execute(
            "UPDATE entities SET updated_rev=? WHERE created_batch_id=?",
            (event["current_revision"], batch_id),
        )
        return {
            "ok": True,
            "batch_id": batch_id,
            "platform": platform,
            "counts": counts,
            **event,
            "parser_warning_count": tree.warning_count,
            "duplicate_candidates_truncated": batch.truncated,
        }
