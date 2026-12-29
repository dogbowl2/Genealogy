"""Validation and projections shared by the SQLite workspace and its offline reports."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from typing import Any

from .citations import format_citation
from .epistemic import (
    _has_information,
    _refuse_unknown_fields,
    evaluate_disambiguation,
    grade_epistemic_claim,
    summarize_negative_coverage,
)
from .gps import (
    VALID_EVIDENCE_TYPES,
    VALID_INFO_TYPES,
    VALID_SOURCE_TYPES,
    _is_text,
    _is_yes,
    _norm,
    evaluate_gps,
)
from .privacy import _fold_text


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def required(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise ValueError(f"{label} must be a non-empty string.")
    return value.strip()


def entity(db: sqlite3.Connection, entity_id: str, kind: str = "INDI") -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute(
        "SELECT * FROM entities WHERE entity_id=? AND kind=? AND active=1",
        (required(entity_id, "entity_id"), kind),
    ).fetchone()
    if row is None:
        raise ValueError("Expected an active workspace entity of the requested kind.")
    return row


def references(db: sqlite3.Connection, refs: list[str], *, citations_only: bool = False) -> list[str]:
    """Resolve opaque local IDs. Never accept client paths, URLs or arbitrary notes as references."""
    if not isinstance(refs, list) or not refs:
        raise ValueError("evidence_refs must be a non-empty list of workspace IDs.")
    checks = {
        "C": "SELECT 1 FROM citations WHERE citation_id=? AND active=1",
        "R": "SELECT 1 FROM import_records WHERE record_id=? AND active=1",
        "EV": "SELECT 1 FROM audit_events WHERE event_id=?",
    }
    result: list[str] = []
    for ref in refs:
        match = re.fullmatch(r"(EV|C|R)[0-9]{6,}", required(ref, "reference"))
        if not match or (citations_only and match[1] != "C") or not db.execute(checks[match[1]], (ref,)).fetchone():
            raise ValueError("Expected a known citation, record or audit event ID.")
        if ref not in result:
            result.append(ref)
    return result


def decision(db: sqlite3.Connection, reasoning: str, evidence_refs: list[str]) -> dict[str, Any]:
    return {"reasoning": required(reasoning, "reasoning"), "evidence_refs": references(db, evidence_refs)}


def citation_values(
    source_citation: str | dict[str, Any] | None,
    source_type: str,
    *,
    preserve_unknown: bool = False,
) -> dict[str, Any]:
    """Keep the submitted citation intact, including fields unused by the formatter."""
    if not isinstance(source_type, str) or (
        source_type not in VALID_SOURCE_TYPES and not (preserve_unknown and source_type == "unknown")
    ):
        raise ValueError("Use a GPS source_type of original, derivative or authored.")
    if isinstance(source_citation, dict):
        _refuse_unknown_fields("source_citation", source_citation, ("source_type", "fields"))
        fields = source_citation.get("fields")
        if not isinstance(fields, dict) or not fields or not _has_information(fields):
            raise ValueError("A structured source_citation requires citation fields.")
        note = format_citation(required(source_citation.get("source_type"), "citation source_type"), fields)
    else:
        note = {"footnote": required(source_citation, "source_citation")}
    return {
        "source_type": source_type,
        "fields_json": _json({"source_citation": source_citation}),
        "formatted_footnote": note["footnote"],
        "formatted_short_note": note.get("short_note"),
        "formatted_bibliography": note.get("bibliography"),
        "missing_fields_json": _json(note.get("missing_fields", [])),
    }


def grade(claim_id: str, status: str, basis: str, citations: list[str], parent_kind: str = "unknown") -> dict[str, Any]:
    audit = grade_epistemic_claim(
        {
            "claim_id": claim_id,
            "status": status,
            "basis": basis,
            "parent_kind": parent_kind,
            "citations": citations,
        }
    )
    if not audit["valid"]:
        raise ValueError(" ".join(issue["message"] for issue in audit["issues"]))
    return audit


def store_assertion(
    db: sqlite3.Connection,
    entity_id: str,
    assertion_id: str,
    citation_id: str,
    event_id: str,
    *,
    claim_type: str,
    value: str,
    source_citation: str | dict[str, Any],
    source_type: str,
    information_type: str,
    evidence_type: str,
    source_id: str | None,
    derived_from: str | None,
    analysis: str,
    status: str,
    basis: str,
    resolved: bool,
    resolution_rationale: str | None,
) -> dict[str, Any]:
    if (
        required(information_type, "information_type") not in VALID_INFO_TYPES
        or required(evidence_type, "evidence_type") not in VALID_EVIDENCE_TYPES
    ):
        raise ValueError("Invalid GPS information_type or evidence_type.")
    if type(resolved) is not bool:
        raise ValueError("resolved must be a boolean.")
    if resolved or resolution_rationale is not None:
        required(resolution_rationale, "resolution_rationale")
    if source_id is not None:
        required(source_id, "source_id")
    if derived_from is not None:
        required(derived_from, "derived_from")
    audit = grade(assertion_id, status, basis, [citation_id])
    citation = citation_values(source_citation, source_type)
    db.execute(
        """INSERT INTO citations (citation_id, source_type, fields_json, formatted_footnote,
           formatted_short_note, formatted_bibliography, missing_fields_json, created_event_id)
           VALUES (:citation_id,:source_type,:fields_json,:formatted_footnote,:formatted_short_note,
                   :formatted_bibliography,:missing_fields_json,:created_event_id)""",
        {**citation, "citation_id": citation_id, "created_event_id": event_id},
    )
    db.execute(
        """INSERT INTO assertions (assertion_id, entity_id, origin_entity_id, claim_type, value_json,
           status, basis, source_id, citation_id, information_type, evidence_type, derived_from, analysis,
           resolved, resolution_rationale, origin_event_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            assertion_id,
            entity_id,
            entity_id,
            required(claim_type, "claim_type").lower(),
            _json({"value": required(value, "value")}),
            audit["effective_status"],
            audit["basis"],
            source_id,
            citation_id,
            information_type,
            evidence_type,
            derived_from,
            required(analysis, "analysis"),
            resolved,
            resolution_rationale,
            event_id,
        ),
    )
    db.execute("INSERT INTO assertion_citations VALUES (?,?)", (assertion_id, citation_id))
    return audit


def coverage(db: sqlite3.Connection, entity_id: str) -> tuple[list[str], list[dict[str, Any]]]:
    # The original v1 table lacks 'active'. A read-only report must work before the first write.
    rows = db.execute("SELECT * FROM search_coverage WHERE subject_entity_id=? ORDER BY search_id", (entity_id,))
    ids, entries = [], []
    for row in rows:
        if "active" in row.keys() and not row["active"]:  # noqa: SIM118 - sqlite3.Row membership checks values, not column names.
            continue
        ids.append(row["search_id"])
        entries.append({k: row[k] for k in ("archive_id", "collection", "query", "date_range", "status", "hits", "notes")})
    return ids, entries


def gps_ledger(db: sqlite3.Connection, entity_id: str, searches: list[dict[str, Any]]) -> dict[str, Any]:
    """Project current assertions into GPS. Compare like vital dates across exports and new research."""
    rows = db.execute(
        """SELECT a.*, c.source_type, c.formatted_footnote FROM assertions a
           LEFT JOIN assertion_citations ac ON ac.assertion_id=a.assertion_id
           LEFT JOIN citations c ON c.citation_id=coalesce(ac.citation_id,a.citation_id) AND c.active=1
           WHERE a.active=1 AND a.entity_id=? AND (a.origin_record_id IS NULL
                 OR a.claim_type IN ('birth','death','marriage','divorce'))
           ORDER BY a.rowid,c.citation_id""",
        (entity_id,),
    )
    assertions: list[dict[str, Any]] = []
    seen_by_claim: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        claim = row["claim_type"]
        facts = json.loads(row["value_json"])
        if row["origin_record_id"]:
            # A raw xref, e.g. a spouse pointer, is local to its transmission. It is
            # not a comparable claim value. Never treat a record pointer as a primary citation.
            if not facts.get("date"):
                continue
            value = facts["date"]
            claim += "_date"
        else:
            value = facts["value"]
        entry = {
            "claim_type": claim,
            "value": value,
            "citation": row["formatted_footnote"],
            **{
                k: row[k]
                for k in (
                    "source_type",
                    "source_id",
                    "information_type",
                    "evidence_type",
                    "analysis",
                    "derived_from",
                    "resolved",
                    "resolution_rationale",
                )
            },
        }
        claim_key = _norm(claim) or "(no claim_type)"
        prior = seen_by_claim.setdefault(claim_key, [])
        if row["origin_record_id"] is None and _is_yes(entry["resolved"]) and _is_text(entry["resolution_rationale"], 10):
            for previous in prior:
                if not (_is_yes(previous["resolved"]) and _is_text(previous["resolution_rationale"], 10)):
                    previous["resolved"] = True
                    previous["resolution_rationale"] = entry["resolution_rationale"]
        prior.append(entry)
        assertions.append(entry)
    log = [
        {
            "repository": entry["archive_id"],
            "collection": entry["collection"],
            "query": entry["query"],
            "date_range": entry["date_range"],
            "result": "positive" if entry["hits"] else "negative",
        }
        for entry in searches
        if entry["status"] in {"partial", "exhausted"}
    ]
    return evaluate_gps(entity_id, assertions, log)


def log_search(db: sqlite3.Connection, entity_id: str, search_id: str, entry: dict[str, Any]) -> None:
    summarize_negative_coverage([entry])
    for key in ("archive_id", "collection", "query"):
        entry[key] = required(entry[key], key)
    if not all(isinstance(entry[k], str) for k in ("date_range", "notes")) or entry["hits"] >= 2**63:
        raise ValueError("Use text for date_range and notes, and a non-negative SQLite integer for hits.")
    entry["status"] = entry["status"].strip().lower()
    db.execute(
        """INSERT INTO search_coverage (search_id, subject_entity_id, archive_id, collection, query,
           date_range, status, hits, notes, logged_at_utc)
           VALUES (:id,:entity,:archive_id,:collection,:query,:date_range,:status,:hits,:notes,:logged)""",
        {**entry, "id": search_id, "entity": entity_id, "logged": _now()},
    )


# Only known non-name facts count. Spelling variants of the same fact are one observation.
_FACT_KINDS = {
    "birth": "birth_date",
    "birth_year": "birth_date",
    "dob": "birth_date",
    "birth_date": "birth_date",
    "death": "death_date",
    "death_year": "death_date",
    "dod": "death_date",
    "death_date": "death_date",
    "birth_place": "birth_place",
    "birthplace": "birth_place",
    "death_place": "death_place",
    "marriage": "marriage_date",
    "marriage_date": "marriage_date",
    "marriage_place": "marriage_place",
    "baptism": "baptism",
    "burial": "burial",
    "occupation": "occupation",
    "residence": "residence",
    "address": "residence",
    "location": "residence",
    "spouse": "spouse",
    "parent": "parents",
    "parents": "parents",
    "mother": "mother",
    "father": "father",
    "child": "children",
    "children": "children",
    "sibling": "sibling",
    "military_service": "military_service",
    "dna": "dna",
    "external_id": "external_id",
    "immigration": "immigration",
}


def _fact(fact: Any) -> tuple[str, str, str] | None:
    kind: Any
    value: Any
    source: Any
    if isinstance(fact, str):
        match = re.fullmatch(r"([a-zA-Z_]+)(?:\s*[:=]\s*|\s+)(.+)", fact.strip())
        if not match:
            return None
        kind, value, source = match[1], match[2], ""
    elif isinstance(fact, dict):
        _refuse_unknown_fields("fact", fact, ("type", "fact_type", "value", "source_id", "source"))
        kind = fact.get("type", fact.get("fact_type"))
        value = fact.get("value")
        source = fact.get("source_id", fact.get("source", ""))
    else:
        raise ValueError("Supply corroborating_facts as typed facts with values.")
    if not isinstance(kind, str) or not isinstance(source, str) or type(value) not in (int, str):
        return None
    key = _FACT_KINDS.get(re.sub(r"[-\s]+", "_", kind.strip().lower()))
    normalized = " ".join(re.findall(r"\w+", _fold_text(str(value))))
    if not key or not _has_information(value) or normalized in {"", "unknown", "missing", "same", "not known"}:
        return None
    if key.endswith("_date") and not re.search(r"\d{3,4}", normalized):
        return None
    return key, normalized, _fold_text(source).rstrip(".")


def disambiguate(
    db: sqlite3.Connection,
    row: sqlite3.Row,
    ruling: str,
    facts: list[Any],
    conflict_explanation: str,
) -> dict[str, Any]:
    if not isinstance(facts, list) or not isinstance(conflict_explanation, str):
        raise ValueError("Provide a list of corroborating_facts and a text explanation.")
    candidates = []
    for key in ("entity_a", "entity_b"):
        person = json.loads(entity(db, row[key])["canonical_json"])
        candidates.append({k: person.get(k) for k in ("name", "birth_year", "death_year", "birth", "death")})
    names = {" ".join(re.findall(r"\w+", _fold_text(c["name"]))) for c in candidates}
    matching = [item for fact in facts if (item := _fact(fact)) and item[1] not in names]
    if ruling == "same_person" and not any(
        a != b and x != y and (not s and not t or s and t and s != t) for a, x, s in matching for b, y, t in matching
    ):
        raise ValueError("same_person requires at least 2 independent corroborating facts beyond name.")
    audit = evaluate_disambiguation(
        {
            "candidate_a": candidates[0],
            "candidate_b": candidates[1],
            "ruling": ruling,
            "matching_facts": [f"{key} {value}" for key, value, _ in matching],
            "conflicting_facts": json.loads(row["conflicting_facts_json"] or "[]"),
            "conflict_explanation": conflict_explanation,
        }
    )
    if not audit["valid"] or audit["recommended_ruling"] != ruling:
        raise ValueError("Resolve unexplained conflicts before ruling same_person.")
    return audit
