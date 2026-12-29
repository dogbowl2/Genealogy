"""Epistemic Schema v2, research memory ledgers, atomic delta OCC patching, and headroom guards.

Clean-room pure-Python standard library implementation of:
- Epistemic Schema v2 (``status`` x ``basis`` + ``parent_kind``) with anti-inflation rules
- Blind second-agent verification contract (strict author != verifier separation)
- Namesake disambiguation ledger (prevents premature namesake merges)
- Negative-search coverage log & duplicate-query deduplication
- Atomic delta patch application with SHA-256 Optimistic Concurrency Control (OCC)
  and exclusive file-based integration lock helpers
- Subscription headroom balancer (default 90% cap, zero credit spillover)
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import sys
import time
import unicodedata
from collections.abc import Callable, Collection, Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any

from .gedcom import _year_range, parse_gedcom
from .privacy import _NO_INFORMATION_RE, _fold_text

EPISTEMIC_STATUSES: tuple[str, ...] = (
    "verified",
    "documented",
    "strongly_supported",
    "likely",
    "candidate",
    "disputed",
)

EPISTEMIC_BASES: tuple[str, ...] = (
    "primary_record",
    "multi_source_corroborated",
    "dna_plus_documentary",
    "dna_only",
    "derivative_index",
    "oral_history",
    "inferred",
    "unverified",
)

PARENT_KINDS: tuple[str, ...] = (
    "biological",
    "adoptive",
    "step",
    "foster",
    "guardianship",
    "unknown",
)

RESEARCH_STAGES: tuple[str, ...] = (
    "extend",
    "enrich",
    "exhaust",
    "audit",
    "distill",
)

_HIGH_STATUSES = frozenset({"verified", "documented", "strongly_supported"})
_WEAK_BASES = frozenset({"oral_history", "inferred", "unverified"})
_STATUS_RANK = {name: idx for idx, name in enumerate(EPISTEMIC_STATUSES)}

# The fields of each JSON object. Remarks go into "notes".
_CLAIM_FIELDS = ("claim_id", "status", "basis", "parent_kind", "citations", "author_id", "notes")
_PACKET_FIELDS = ("verifier_id", "blind", "verdict", "recommended_status", "checked_citations", "discrepancies", "notes")
_NAMESAKE_FIELDS = (
    "candidate_a",
    "candidate_b",
    "matching_facts",
    "conflicting_facts",
    "conflict_explanation",
    "ruling",
    "notes",
)
_CANDIDATE_FIELDS = ("name", "birth_year", "birth_date", "birth", "death_year", "death_date", "death", "notes")
_SEARCH_FIELDS = ("archive_id", "collection", "query", "date_range", "status", "hits", "notes")
_PROVIDER_FIELDS = ("name", "used_pct", "cap_pct", "cooldown_until_epoch", "priority")
_OPERATION_FIELDS = {
    "add_person": ("op", "id", "name", "birth_year", "death_year", "sources", "research_status"),
    "add_source": ("op", "id", "title", "citation", "url"),
    "link_parent": ("op", "child_id", "parent_id", "parent_kind", "status", "basis", "citations"),
    "add_claim": ("op", *_CLAIM_FIELDS),
}
# A candidate may also be a person as ``parse_gedcom`` or ``search_people`` returns one.
_PERSON_FIELDS = frozenset(parse_gedcom("0 @I1@ INDI").individuals["@I1@"]) | {
    "public",
    "redacted",
    "birth_place",
    "death_place",
    "matched_on",
    "score",
}


def _unknown_fields(record: dict[str, Any], known: Collection[str], accepted: Collection[str] = ()) -> str:
    """Name the fields of ``record`` that have no meaning here, or return "".

    Skipped without a word, a wrong name changes the result: with "disagreements" for "discrepancies" a claim that the
    verifier doubts was accepted.
    """
    unknown = sorted(str(key) for key in record if key not in known and key not in accepted)
    return f"unknown fields {unknown}; expected only {list(known)}" if unknown else ""


def _refuse_unknown_fields(where: str, record: dict[str, Any], known: Collection[str], accepted: Collection[str] = ()) -> None:
    if problem := _unknown_fields(record, known, accepted):
        raise ValueError(f"{where} has {problem}")


def _has_information(value: Any) -> bool:
    """False for ``None``, booleans, empty containers and texts such as "n/a" or "-"."""
    if isinstance(value, dict):
        return any(map(_has_information, value.values()))
    if isinstance(value, (list, tuple)):
        return any(map(_has_information, value))
    if value is None or isinstance(value, bool):
        return False
    return not _NO_INFORMATION_RE.fullmatch(str(value).strip().upper())


def _word_sets(value: Any) -> list[frozenset[str]]:
    """The words of every text in ``value``, without case, accents and punctuation."""
    if isinstance(value, (dict, list, tuple)):
        return [words for item in (value.values() if isinstance(value, dict) else value) for words in _word_sets(item)]
    words = frozenset(re.findall(r"\w+", _fold_text(str(value))))
    return [words] if words and _has_information(value) else []


def _repeats_a_cited_wording(cited: Any, checked: Any) -> bool:
    """Whether any checked citation repeats the wording of one the claim rests on, either way round.

    The checked citations are read once. Read from inside a comprehension over the claim's own
    citations instead, they are rebuilt for every one of those, so a claim resting on many citations
    costs a rereading of the whole checked list for each of them.
    """
    checked_sets = _word_sets(checked)
    return any(one <= other or other <= one for one in _word_sets(cited) for other in checked_sets)


def grade_epistemic_claim(claim: dict[str, Any]) -> dict[str, Any]:
    """Validate and grade a single claim against Epistemic Schema v2 rules."""
    if not isinstance(claim, dict):
        raise ValueError("claim must be a JSON object")
    _refuse_unknown_fields(
        "claim", claim, _CLAIM_FIELDS, ("op", "effective_status")
    )  # a claim in a ledger has these two as well

    claim_id = str(claim.get("claim_id", "")).strip() or "unnamed_claim"
    status = str(claim.get("status", "")).strip().lower()
    basis = str(claim.get("basis", "")).strip().lower()
    parent_kind = str(claim.get("parent_kind", "biological")).strip().lower() or "biological"
    citations = claim.get("citations") or []
    if not isinstance(citations, list):
        raise ValueError("citations must be a list")

    issues: list[dict[str, str]] = []

    if status not in EPISTEMIC_STATUSES:
        issues.append(
            {
                "code": "invalid_status",
                "severity": "error",
                "message": f"Unsupported epistemic status {status!r}; expected one of {list(EPISTEMIC_STATUSES)}.",
            }
        )
    if basis not in EPISTEMIC_BASES:
        issues.append(
            {
                "code": "invalid_basis",
                "severity": "error",
                "message": f"Unsupported epistemic basis {basis!r}; expected one of {list(EPISTEMIC_BASES)}.",
            }
        )
    if parent_kind not in PARENT_KINDS:
        issues.append(
            {
                "code": "invalid_parent_kind",
                "severity": "error",
                "message": f"Unsupported parent_kind {parent_kind!r}; expected one of {list(PARENT_KINDS)}.",
            }
        )

    effective_status = status if status in EPISTEMIC_STATUSES else "candidate"
    clean_citations = [c for c in citations if _has_information(c)]

    if status in _HIGH_STATUSES and not clean_citations:
        issues.append(
            {
                "code": "missing_citations_for_high_status",
                "severity": "error",
                "message": f"Status {status!r} requires at least one explicit source citation.",
            }
        )
        effective_status = "candidate"

    if status == "verified" and basis in _WEAK_BASES | {"derivative_index"}:
        issues.append(
            {
                "code": "status_basis_inflation",
                "severity": "error",
                "message": f"Status 'verified' cannot rest solely on basis {basis!r}; primary or multi-source corroboration is required.",
            }
        )
        effective_status = "likely" if basis == "derivative_index" and clean_citations else "candidate"

    if status in ("documented", "strongly_supported") and basis in _WEAK_BASES:
        issues.append(
            {
                "code": "weak_basis_for_documented_claim",
                "severity": "error",
                "message": f"Status {status!r} cannot rest on {basis!r} alone; downgrade to 'candidate' or attach documentary proof.",
            }
        )
        effective_status = "candidate"

    if basis == "dna_only" and parent_kind in ("adoptive", "step", "foster", "guardianship"):
        issues.append(
            {
                "code": "dna_cannot_prove_legal_parent_kind",
                "severity": "error",
                "message": f"Basis 'dna_only' establishes biological relatedness, not {parent_kind!r} legal/social parentage.",
            }
        )
        effective_status = "candidate"

    if basis == "dna_only" and status == "verified":
        issues.append(
            {
                "code": "dna_only_requires_documentary_corroboration",
                "severity": "warning",
                "message": "DNA alone is a separate biological evidence class; combine with documentary records before marking 'verified'.",
            }
        )
        if effective_status == "verified":
            effective_status = "strongly_supported"

    has_errors = any(i["severity"] == "error" for i in issues)
    return {
        "claim_id": claim_id,
        "valid": not has_errors,
        "declared_status": status,
        "effective_status": effective_status,
        "basis": basis,
        "parent_kind": parent_kind,
        "citation_count": len(clean_citations),
        "issues": issues,
    }


def _normalize_actor_id(value: Any) -> str:
    """Strict actor-id normalizer: requires str, NFKC, strips Cc/Cf chars, collapses whitespace."""
    if not isinstance(value, str):
        return ""
    nfkc = unicodedata.normalize("NFKC", value)
    cleaned = "".join(ch for ch in nfkc if unicodedata.category(ch) not in ("Cc", "Cf"))
    return " ".join(cleaned.strip().split())


def _parse_optional_str_list(value: Any) -> tuple[list[str], bool]:
    """Return ``(non_blank_strings, is_valid_type)``. Only ``None`` or ``list`` is accepted."""
    if value is None:
        return [], True
    if not isinstance(value, list):
        return [], False
    out: list[str] = []
    for item in value:
        if isinstance(item, str):
            s = item.strip()
            if s:
                out.append(s)
        elif item is not None and not isinstance(item, (dict, list, bool)):
            s = str(item).strip()
            if s:
                out.append(s)
        else:
            return [], False
    return out, True


def evaluate_blind_verification(  # noqa: C901 - Collect all verification failures in one audit.
    claim: dict[str, Any],
    verifier_packet: dict[str, Any],
) -> dict[str, Any]:
    """Enforce blind second-agent verification (strict author != verifier separation)."""
    claim_audit = grade_epistemic_claim(claim)
    if not isinstance(verifier_packet, dict):
        raise ValueError("verifier_packet must be a JSON object")
    _refuse_unknown_fields("verifier_packet", verifier_packet, _PACKET_FIELDS)

    author_id = _normalize_actor_id(claim.get("author_id"))
    verifier_id = _normalize_actor_id(verifier_packet.get("verifier_id"))
    is_blind = verifier_packet.get("blind") is True
    raw_verdict = verifier_packet.get("verdict")
    verdict = raw_verdict.strip().lower() if isinstance(raw_verdict, str) else ""
    raw_rec = verifier_packet.get("recommended_status")
    recommended = raw_rec.strip().lower() if isinstance(raw_rec, str) else ""

    discrepancies, disc_ok = _parse_optional_str_list(verifier_packet.get("discrepancies"))
    checked_citations, cits_ok = _parse_optional_str_list(verifier_packet.get("checked_citations"))

    issues: list[dict[str, str]] = list(claim_audit["issues"])

    if not author_id or not verifier_id:
        issues.append(
            {
                "code": "missing_actor_identity",
                "severity": "error",
                "message": "Both claim.author_id and verifier_packet.verifier_id must be non-empty strings.",
            }
        )
    elif author_id.casefold() == verifier_id.casefold():
        issues.append(
            {
                "code": "self_verification_forbidden",
                "severity": "error",
                "message": "Author cannot serve as independent blind verifier (author_id == verifier_id).",
            }
        )

    if not is_blind:
        issues.append(
            {
                "code": "verification_not_blind",
                "severity": "error",
                "message": "Verifier packet must declare blind=True (independent evaluation without author reasoning bias).",
            }
        )

    if verdict not in ("confirm", "downgrade", "dispute"):
        issues.append(
            {
                "code": "invalid_verdict",
                "severity": "error",
                "message": f"Unsupported verifier verdict {verdict!r}; expected 'confirm', 'downgrade', or 'dispute'.",
            }
        )

    if not cits_ok:
        issues.append(
            {
                "code": "invalid_checked_citations",
                "severity": "error",
                "message": "checked_citations must be a list of non-blank citation strings.",
            }
        )
    elif claim_audit["citation_count"] > 0 and not checked_citations:
        issues.append(
            {
                "code": "citations_unchecked",
                "severity": "error",
                "message": "Verifier must record at least one independently checked citation.",
            }
        )
    elif claim_audit["citation_count"] > 0 and not _repeats_a_cited_wording(claim["citations"], checked_citations):
        issues.append(
            {
                "code": "checked_citations_not_in_claim",
                "severity": "error",
                "message": "None of the checked citations is one the claim rests on; repeat the claim's own wording.",
            }
        )

    if not disc_ok:
        issues.append(
            {
                "code": "invalid_discrepancies",
                "severity": "error",
                "message": "discrepancies must be a list of strings.",
            }
        )

    effective_status = claim_audit["effective_status"]
    if verdict == "dispute":
        effective_status = "disputed"
    elif verdict == "downgrade":
        if recommended in EPISTEMIC_STATUSES and _STATUS_RANK[recommended] > _STATUS_RANK[effective_status]:
            effective_status = recommended
        elif _STATUS_RANK[effective_status] < _STATUS_RANK["candidate"]:
            effective_status = "candidate"
    elif verdict == "confirm" and discrepancies:
        issues.append(
            {
                "code": "confirm_with_unresolved_discrepancies",
                "severity": "error",
                "message": "Verifier cannot emit 'confirm' while reporting unresolved discrepancies.",
            }
        )
        effective_status = "disputed"
    elif verdict == "confirm" and _STATUS_RANK.get(recommended, 0) > _STATUS_RANK[effective_status]:
        issues.append(
            {
                "code": "confirm_with_lower_status",
                "severity": "error",
                "message": f"Verifier cannot emit 'confirm' while recommending {recommended!r}; use 'downgrade'.",
            }
        )
        effective_status = recommended

    has_errors = any(i["severity"] == "error" for i in issues)
    return {
        "claim_id": claim_audit["claim_id"],
        "accepted": (not has_errors) and verdict == "confirm",
        "verdict": verdict,
        "author_id": author_id,
        "verifier_id": verifier_id,
        "blind": is_blind,
        "effective_status": effective_status,
        "discrepancy_count": len(discrepancies),
        "issues": issues,
    }


def _facts(value: Any) -> list[Any]:
    items = value if isinstance(value, (list, tuple)) else [value]
    return [item for item in items if _has_information(item)]


def _written_date(candidate: dict[str, Any], event: str) -> Any:
    """Birth or death of a candidate: ``birth_year``, ``birth_date`` or the ``birth`` of a parsed GEDCOM person."""
    values = [candidate.get(key) for key in (f"{event}_year", f"{event}_date", event)]
    values = [value.get("date") if isinstance(value, dict) else value for value in values]
    return next((value for value in values if value not in (None, "")), None)


def evaluate_disambiguation(ledger_entry: dict[str, Any]) -> dict[str, Any]:
    """Audit a namesake disambiguation entry to block premature conflation."""
    if not isinstance(ledger_entry, dict):
        raise ValueError("ledger_entry must be a JSON object")

    cand_a = ledger_entry.get("candidate_a")
    cand_b = ledger_entry.get("candidate_b")
    if not isinstance(cand_a, dict) or not isinstance(cand_b, dict):
        raise ValueError("ledger_entry must contain object fields 'candidate_a' and 'candidate_b'")
    _refuse_unknown_fields("ledger_entry", ledger_entry, _NAMESAKE_FIELDS)
    _refuse_unknown_fields("candidate_a", cand_a, _CANDIDATE_FIELDS, _PERSON_FIELDS)
    _refuse_unknown_fields("candidate_b", cand_b, _CANDIDATE_FIELDS, _PERSON_FIELDS)

    ruling = str(ledger_entry.get("ruling", "unresolved")).strip().lower()
    if ruling not in ("distinct", "same_person", "unresolved"):
        raise ValueError("ruling must be 'distinct', 'same_person', or 'unresolved'")

    matching_facts = {" ".join(re.findall(r"\w+", _fold_text(str(f)))) for f in _facts(ledger_entry.get("matching_facts"))}
    conflicting_facts = _facts(ledger_entry.get("conflicting_facts"))
    conflict_explanation = str(ledger_entry.get("conflict_explanation") or "").strip()

    issues: list[dict[str, str]] = []
    dates = {
        (who, event): _written_date(cand, event) for who, cand in (("a", cand_a), ("b", cand_b)) for event in ("birth", "death")
    }
    years: dict[tuple[str, str], tuple[float, float]] = {}
    for (who, event), value in dates.items():
        known = _year_range(value)
        years[who, event] = known or (-math.inf, math.inf)
        if value is not None and known is None:
            issues.append(
                {
                    "code": "unreadable_date",
                    "severity": "warning",
                    "message": f"candidate_{who} {event} {value!r} could not be read as a date and was not compared.",
                }
            )
    for event, tolerance in (("birth", 5), ("death", 2)):
        (low_a, high_a), (low_b, high_b) = years["a", event], years["b", event]
        gap = max(low_a - high_b, low_b - high_a)
        if gap > tolerance:
            conflicting_facts.append(f"{event}_year_gap:{gap:.0f}y ({dates['a', event]} vs {dates['b', event]})")
    for one, other in (("a", "b"), ("b", "a")):
        if years[one, "death"][1] < years[other, "birth"][0]:
            conflicting_facts.append(
                f"death_before_birth: {one} died {dates[one, 'death']}, {other} was born {dates[other, 'birth']}"
            )

    if ruling == "same_person":
        if len(matching_facts) < 2:
            issues.append(
                {
                    "code": "insufficient_matching_facts",
                    "severity": "error",
                    "message": "Merging namesakes as 'same_person' requires at least 2 independent corroborating facts beyond name.",
                }
            )
        if conflicting_facts and not conflict_explanation:
            issues.append(
                {
                    "code": "unexplained_conflict_on_merge",
                    "severity": "error",
                    "message": "Cannot rule 'same_person' with unexplained date/fact conflicts.",
                }
            )
    elif ruling == "distinct" and not conflicting_facts:
        issues.append(
            {
                "code": "no_distinguishing_evidence",
                "severity": "warning",
                "message": "Ruling 'distinct' should record at least one distinguishing fact (dates, spouse, residence, FAN club, or DNA).",
            }
        )

    valid = not any(i["severity"] == "error" for i in issues)
    return {
        "valid": valid,
        "declared_ruling": ruling,
        "recommended_ruling": ruling if valid else "unresolved",
        "matching_fact_count": len(matching_facts),
        "conflicting_facts": conflicting_facts,
        "issues": issues,
    }


def summarize_negative_coverage(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize negative-search coverage logs and flag duplicates or unsearched gaps."""
    if not isinstance(entries, list):
        raise ValueError("entries must be a list of search-coverage objects")

    valid_statuses = {"exhausted", "partial", "blocked_paywall", "blocked_access", "not_searched"}
    by_status: dict[str, int] = dict.fromkeys(sorted(valid_statuses), 0)
    seen_keys: set[tuple[str, str, str, str]] = set()
    exhausted_keys: set[tuple[str, str, str, str]] = set()
    duplicates: list[dict[str, Any]] = []
    gaps: list[tuple[tuple[str, str, str, str], dict[str, Any]]] = []
    negative_searches = 0

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ValueError(f"entries[{idx}] must be a JSON object")
        _refuse_unknown_fields(f"entries[{idx}]", entry, _SEARCH_FIELDS)
        archive_id = str(entry.get("archive_id", "")).strip().lower()
        collection = str(entry.get("collection", "")).strip().lower()
        query = " ".join(str(entry.get("query", "")).strip().lower().split())
        date_range = str(entry.get("date_range", "")).strip().lower()
        status = str(entry.get("status", "not_searched")).strip().lower()
        if status not in valid_statuses:
            raise ValueError(f"entries[{idx}].status must be one of {sorted(valid_statuses)}")
        hits = entry.get("hits", 0)
        if not isinstance(hits, int) or isinstance(hits, bool) or hits < 0:
            raise ValueError(f"entries[{idx}].hits must be a non-negative integer")

        by_status[status] += 1
        if status in ("exhausted", "partial") and hits == 0:
            negative_searches += 1
        dedup_key = (archive_id, collection, query, date_range)
        if status == "exhausted":
            exhausted_keys.add(dedup_key)
        else:
            gap = {
                "index": idx,
                "archive_id": archive_id,
                "collection": collection,
                "status": status,
                "reason": str(entry.get("notes", "")).strip(),
            }
            gaps.append((dedup_key, gap))
        if dedup_key in seen_keys:
            duplicates.append({"index": idx, "archive_id": archive_id, "collection": collection, "query": query})
        else:
            seen_keys.add(dedup_key)

    total = len(entries)
    # Per search, not per log line: repeating a search does not widen the coverage.
    exhausted_pct = round(len(exhausted_keys) / len(seen_keys) * 100.0, 1) if seen_keys else 0.0
    return {
        "total_entries": total,
        "by_status": by_status,
        "negative_search_count": negative_searches,
        "exhausted_pct": exhausted_pct,
        "duplicate_searches": duplicates,
        "open_gaps": [gap for key, gap in gaps if key not in exhausted_keys],
    }


def compute_revision(snapshot: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 revision hash for Optimistic Concurrency Control."""
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class _IdAllocator:
    """Next free ids such as ``P0001``: one more than the highest number in use."""

    def __init__(self, records: dict[str, Any], prefix: str) -> None:
        self._prefix = prefix
        self._highest = 0
        for key in records:
            self.note(key)

    def note(self, key: Any) -> None:
        """Remember that ``key`` is taken."""
        prefix, number = str(key)[: len(self._prefix)], str(key)[len(self._prefix) :]
        if prefix == self._prefix and number.isdecimal() and len(number) < 19:
            self._highest = max(self._highest, int(number))

    def next_id(self) -> str:
        return f"{self._prefix}{self._highest + 1:04d}"


def _would_create_parent_cycle(
    people: dict[str, dict[str, Any]],
    child_id: str,
    parent_id: str,
) -> bool:
    if child_id == parent_id:
        return True
    stack = [parent_id]
    visited: set[str] = set()
    while stack:
        cur = stack.pop()
        if cur == child_id:
            return True
        if cur in visited:
            continue
        visited.add(cur)
        person = people.get(cur) or {}
        for link in person.get("parents") or []:
            pid = link.get("parent_id") if isinstance(link, dict) else str(link)
            if pid:
                stack.append(pid)
    return False


def apply_atomic_delta(  # noqa: C901 - Check all operations against a single staged snapshot.
    snapshot: dict[str, Any],
    delta: dict[str, Any],
    *,
    expected_revision: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate and apply a structured delta atomically with SHA-256 OCC check.

    Never mutates ``snapshot`` in place. Any validation error rolls back cleanly
    by returning ``applied=False`` and the untouched revision.
    """
    if not isinstance(snapshot, dict) or not isinstance(delta, dict):
        raise ValueError("snapshot and delta must be JSON objects")
    _refuse_unknown_fields("delta", delta, ("operations",))

    base_rev = compute_revision(snapshot)
    if expected_revision is not None and expected_revision != base_rev:
        return {
            "ok": False,
            "applied": False,
            "error": "occ_conflict",
            "expected_revision": expected_revision,
            "actual_revision": base_rev,
            "issues": [
                {
                    "code": "occ_conflict",
                    "severity": "error",
                    "message": f"Base revision mismatch: expected {expected_revision}, actual {base_rev}.",
                }
            ],
        }

    ops = delta.get("operations")
    if not isinstance(ops, list) or not ops:
        raise ValueError("delta.operations must be a non-empty list")

    working = deepcopy(snapshot)
    for section in ("people", "sources", "claims"):
        records = working.setdefault(section, {})
        if not isinstance(records, dict) or not all(isinstance(record, dict) for record in records.values()):
            raise ValueError(f"snapshot.{section} must be a JSON object that maps ids to objects")
    if not all(isinstance(person.get("parents") or [], list) for person in working["people"].values()):
        raise ValueError("parents of a person in snapshot.people must be a list")
    people: dict[str, dict[str, Any]] = working["people"]
    sources: dict[str, dict[str, Any]] = working["sources"]
    claims: dict[str, dict[str, Any]] = working["claims"]

    person_ids, source_ids, claim_ids = _IdAllocator(people, "P"), _IdAllocator(sources, "S"), _IdAllocator(claims, "C")
    allocated_ids: list[str] = []
    issues: list[dict[str, str]] = []

    for idx, op in enumerate(ops):
        if not isinstance(op, dict):
            issues.append({"code": "invalid_op", "severity": "error", "message": f"operations[{idx}] must be an object."})
            continue
        kind = str(op.get("op", "")).strip()
        if problem := _unknown_fields(op, _OPERATION_FIELDS.get(kind, op)):
            issues.append({"code": "unknown_field", "severity": "error", "message": f"operations[{idx}] {kind} has {problem}."})
            continue
        if kind == "add_person":
            raw_pid = op.get("id")
            pid = raw_pid.strip() if isinstance(raw_pid, str) and raw_pid.strip() else person_ids.next_id()
            if pid in people:
                issues.append(
                    {"code": "duplicate_person_id", "severity": "error", "message": f"Person {pid!r} already exists."}
                )
                continue
            raw_name = op.get("name")
            name = raw_name.strip() if isinstance(raw_name, str) else ""
            if not name:
                issues.append(
                    {
                        "code": "missing_person_name",
                        "severity": "error",
                        "message": f"operations[{idx}] add_person requires non-empty string name.",
                    }
                )
                continue
            raw_sources = op.get("sources")
            if raw_sources is not None and not isinstance(raw_sources, list):
                issues.append(
                    {
                        "code": "invalid_sources_field",
                        "severity": "error",
                        "message": f"operations[{idx}] add_person sources must be a list.",
                    }
                )
                continue
            research_status = op.get("research_status") or "extend"
            if research_status not in RESEARCH_STAGES:
                issues.append(
                    {
                        "code": "invalid_research_stage",
                        "severity": "error",
                        "message": f"operations[{idx}] research_status {research_status!r} is not one of {list(RESEARCH_STAGES)}.",
                    }
                )
                continue
            people[pid] = {
                "id": pid,
                "name": name,
                "birth_year": op.get("birth_year"),
                "death_year": op.get("death_year"),
                "parents": [],
                "sources": list(raw_sources or []),
                "research_status": research_status,
            }
            person_ids.note(pid)
            allocated_ids.append(pid)
        elif kind == "add_source":
            raw_sid = op.get("id")
            sid = raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else source_ids.next_id()
            if sid in sources:
                issues.append(
                    {"code": "duplicate_source_id", "severity": "error", "message": f"Source {sid!r} already exists."}
                )
                continue
            raw_title = op.get("title")
            title = raw_title.strip() if isinstance(raw_title, str) else ""
            if not title:
                issues.append(
                    {
                        "code": "missing_source_title",
                        "severity": "error",
                        "message": f"operations[{idx}] add_source requires non-empty string title.",
                    }
                )
                continue
            sources[sid] = {"id": sid, "title": title, "citation": op.get("citation", ""), "url": op.get("url", "")}
            source_ids.note(sid)
            allocated_ids.append(sid)
        elif kind == "link_parent":
            raw_child, raw_parent = op.get("child_id"), op.get("parent_id")
            child_id = raw_child.strip() if isinstance(raw_child, str) else ""
            parent_id = raw_parent.strip() if isinstance(raw_parent, str) else ""
            parent_kind = str(op.get("parent_kind", "biological")).strip().lower()
            status = str(op.get("status", "candidate")).strip().lower()
            basis = str(op.get("basis", "inferred")).strip().lower()
            raw_cits = op.get("citations")
            if raw_cits is not None and not isinstance(raw_cits, list):
                issues.append(
                    {
                        "code": "invalid_citations_field",
                        "severity": "error",
                        "message": f"operations[{idx}] link_parent citations must be a list.",
                    }
                )
                continue
            cits = list(raw_cits or [])
            if child_id not in people or parent_id not in people:
                issues.append(
                    {
                        "code": "broken_link_reference",
                        "severity": "error",
                        "message": f"link_parent references missing person ({child_id!r} -> {parent_id!r}).",
                    }
                )
                continue
            parents = people[child_id].get("parents") or []
            if any(
                isinstance(p, dict) and (p.get("parent_id"), p.get("parent_kind")) == (parent_id, parent_kind) for p in parents
            ):
                issues.append(
                    {
                        "code": "duplicate_parent_link",
                        "severity": "error",
                        "message": f"{parent_id!r} is already the {parent_kind} parent of {child_id!r}.",
                    }
                )
                continue
            if _would_create_parent_cycle(people, child_id, parent_id):
                issues.append(
                    {
                        "code": "parent_cycle_detected",
                        "severity": "error",
                        "message": f"Linking {parent_id!r} as parent of {child_id!r} would create an ancestry cycle.",
                    }
                )
                continue
            audit = grade_epistemic_claim(
                {
                    "claim_id": f"link:{child_id}->{parent_id}",
                    "status": status,
                    "basis": basis,
                    "parent_kind": parent_kind,
                    "citations": cits,
                }
            )
            issues.extend(audit["issues"])
            if not audit["valid"]:
                continue
            link = {"parent_id": parent_id, "parent_kind": parent_kind, "status": status, "basis": basis, "citations": cits}
            people[child_id]["parents"] = [*parents, link | {"effective_status": audit["effective_status"]}]
        elif kind == "add_claim":
            cid = str(op.get("claim_id", "")).strip() or claim_ids.next_id()
            if cid in claims:
                issues.append({"code": "duplicate_claim_id", "severity": "error", "message": f"Claim {cid!r} already exists."})
                continue
            if op.get("citations") is not None and not isinstance(op["citations"], list):
                issues.append(
                    {
                        "code": "invalid_citations_field",
                        "severity": "error",
                        "message": f"operations[{idx}] add_claim citations must be a list.",
                    }
                )
                continue
            audit = grade_epistemic_claim({**op, "claim_id": cid})
            issues.extend(audit["issues"])
            if not audit["valid"]:
                continue
            claims[cid] = {**op, "claim_id": cid, "effective_status": audit["effective_status"]}
            claim_ids.note(cid)
            allocated_ids.append(cid)
        else:
            issues.append({"code": "unsupported_op", "severity": "error", "message": f"Unsupported delta op {kind!r}."})

    if any(i["severity"] == "error" for i in issues):
        return {
            "ok": False,
            "applied": False,
            "base_revision": base_rev,
            "new_revision": base_rev,
            "allocated_ids": [],
            "issues": issues,
        }

    new_rev = compute_revision(working)
    return {
        "ok": True,
        "applied": not dry_run,
        "dry_run": dry_run,
        "base_revision": base_rev,
        "new_revision": new_rev,
        "allocated_ids": allocated_ids,
        "snapshot": None if dry_run else working,
        "issues": issues,
    }


def apply_delta_file(
    snapshot_path: str | Path, delta: dict[str, Any], *, expected_revision: str | None = None
) -> dict[str, Any]:
    """Apply a delta to a snapshot file with :func:`apply_atomic_delta`.

    Reading, checking and writing happen under one OS lock, so concurrent writers wait for each other and
    no edit is lost. The file is replaced in one step and only when the whole delta is valid.
    """
    path = Path(snapshot_path).resolve(strict=True)  # write to the file behind a symlink, not over the link
    with _companion_os_lock(path.with_name(f"{path.name}.mutex")):
        with path.open("r+", encoding="utf-8-sig") as fh:  # "r+": a read-only file is an error, not a file to replace
            snapshot = json.load(fh)
        result = apply_atomic_delta(snapshot, delta, expected_revision=expected_revision)
        if result["applied"]:
            _atomic_write_json(path, result["snapshot"], indent=2, ensure_ascii=False)
            result["written_to"] = str(path)
    return result


def _require_finite_number(val: Any, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    try:
        f = float(val)
    except OverflowError as exc:
        raise ValueError(f"{name} must be finite") from exc
    if not math.isfinite(f):
        raise ValueError(f"{name} must be finite")
    return f


@contextlib.contextmanager
def _companion_os_lock(mutex_path: Path) -> Iterator[None]:
    """Cross-platform exclusive OS mutex on a companion file (msvcrt on Windows, flock on POSIX).

    The file is created for this user alone: on a computer with other users on it, the name of a
    lock says which ledger somebody is working on. A mode is applied only where the system has one
    and only when the file is new, so a file an earlier version left behind keeps the mode it has.
    """
    mutex_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(mutex_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if sys.platform == "win32":
            import msvcrt

            # Byte 0 can be locked in an empty file. Writing it first fails while another process holds the lock.
            msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _when_free(change: Callable[..., object], *paths: Path) -> None:
    """Replace or remove a file. Windows refuses that while another program reads the file, so try for 1.5 seconds."""
    for pause in (0.02, 0.08, 0.2, 0.4, 0.8):
        try:
            change(*paths)
            return
        except PermissionError:
            time.sleep(pause)
    change(*paths)


def _atomic_write_json(path: Path, payload: dict[str, Any], **json_options: Any) -> None:
    """Write ``payload`` over ``path`` in one step, through a temporary file nobody else can read.

    A research ledger says which family somebody is researching and a lock file holds the token that
    releases the lock, so the temporary file is created for this user alone and widened to the mode
    of ``path`` only once it holds the finished text. A file that does not exist yet is left at that
    narrow mode; one that does keeps the mode its owner gave it.
    """
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    created = False
    try:
        fd = os.open(str(tmp), flags, 0o600)
        created = True  # O_EXCL: only a file this call made is this call's to remove again
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, **json_options)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists():
            shutil.copymode(path, tmp)
        _when_free(os.replace, tmp, path)
    finally:
        if created and tmp.exists():
            with contextlib.suppress(OSError):
                tmp.unlink()


def acquire_integration_lock(
    lock_path: str | Path,
    holder: str,
    *,
    ttl_seconds: float = 600.0,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Acquire an exclusive file-based OCC integration lock with OS mutex and stale/corrupt recovery."""
    if not isinstance(holder, str) or not holder.strip():
        raise ValueError("holder must be a non-empty string")
    ttl = _require_finite_number(ttl_seconds, "ttl_seconds")
    if ttl <= 0.0:
        raise ValueError("ttl_seconds must be > 0")
    now = time.time() if now_epoch is None else _require_finite_number(now_epoch, "now_epoch")
    expiry = now + ttl
    if not math.isfinite(expiry) or expiry <= now:
        raise ValueError("ttl_seconds must yield a finite future expiry")

    path = Path(lock_path)
    mutex_path = path.with_name(f"{path.name}.mutex")
    token = secrets.token_hex(16)
    payload = {"holder": holder.strip(), "token": token, "acquired_at": now, "expires_at": expiry}

    with _companion_os_lock(mutex_path):
        if not path.exists():
            _atomic_write_json(path, payload)
            return {"acquired": True, "token": token, "holder": payload["holder"], "expires_at": payload["expires_at"]}

        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            raw_exp = existing.get("expires_at") if isinstance(existing, dict) else None
            expires_at = _require_finite_number(raw_exp, "expires_at")
        except (OSError, ValueError):
            # Recover corrupt/0-byte lockfile once older than ttl
            try:
                mtime = path.stat().st_mtime
            except OSError:
                mtime = 0.0
            if now > mtime + ttl:
                _atomic_write_json(path, payload)
                return {
                    "acquired": True,
                    "token": token,
                    "holder": payload["holder"],
                    "expires_at": payload["expires_at"],
                    "recovered_stale": True,
                    "recovered_corrupt": True,
                }
            return {"acquired": False, "holder": None, "expires_at": mtime + ttl, "corrupt_lock": True}

        if now > expires_at:
            _atomic_write_json(path, payload)
            return {
                "acquired": True,
                "token": token,
                "holder": payload["holder"],
                "expires_at": payload["expires_at"],
                "recovered_stale": True,
            }

        return {
            "acquired": False,
            "holder": existing.get("holder"),
            "expires_at": expires_at,
        }


def release_integration_lock(lock_path: str | Path, token: str) -> dict[str, Any]:
    """Release an integration lock only when ``token`` matches the active holder token."""
    if not isinstance(token, str) or not token:
        return {"released": False, "reason": "token_mismatch"}
    path = Path(lock_path)
    mutex_path = path.with_name(f"{path.name}.mutex")
    with _companion_os_lock(mutex_path):
        if not path.exists():
            return {"released": False, "reason": "lock_not_found"}
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"released": False, "reason": "corrupt_lock"}
        held = existing.get("token") if isinstance(existing, dict) else None
        if not isinstance(held, str):
            return {"released": False, "reason": "token_mismatch"}
        # Bytes, not str: compare_digest refuses a string that is not ASCII, and surrogatepass because a
        # JSON file may hold half of a surrogate pair, which no encoder takes otherwise. Either side of
        # this comparison comes from outside -- the caller, or whatever wrote the file -- so a token that
        # could never be a real token is answered, not raised about.
        if not hmac.compare_digest(held.encode("utf-8", "surrogatepass"), token.encode("utf-8", "surrogatepass")):
            return {"released": False, "reason": "token_mismatch"}
        _when_free(Path.unlink, path)
        return {"released": True, "holder": existing.get("holder")}


def evaluate_subscription_headroom(
    providers: list[dict[str, Any]],
    *,
    default_cap_pct: float = 90.0,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Recommend the lowest-utilization provider below its headroom cap (default 90%)."""
    if not isinstance(providers, list):
        raise ValueError("providers must be a list")
    default_cap = _require_finite_number(default_cap_pct, "default_cap_pct")
    if default_cap <= 0.0 or default_cap > 100.0:
        raise ValueError("default_cap_pct must be in (0, 100]")
    now = time.time() if now_epoch is None else _require_finite_number(now_epoch, "now_epoch")

    eligible: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []

    for idx, p in enumerate(providers):
        if not isinstance(p, dict):
            raise ValueError("each provider entry must be a JSON object")
        _refuse_unknown_fields(f"providers[{idx}]", p, _PROVIDER_FIELDS)
        raw_name = p.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else "unnamed"
        used_pct = _require_finite_number(p.get("used_pct"), f"providers[{idx}].used_pct")
        if used_pct < 0.0 or used_pct > 100.0:
            raise ValueError(f"providers[{idx}].used_pct must be in [0, 100]")
        cap_pct = _require_finite_number(p.get("cap_pct", default_cap), f"providers[{idx}].cap_pct")
        if cap_pct <= 0.0 or cap_pct > 100.0:
            raise ValueError(f"providers[{idx}].cap_pct must be in (0, 100]")
        raw_cd = p.get("cooldown_until_epoch")
        cooldown_until = 0.0 if raw_cd is None else _require_finite_number(raw_cd, f"providers[{idx}].cooldown_until_epoch")
        if cooldown_until < 0.0:
            raise ValueError(f"providers[{idx}].cooldown_until_epoch must be >= 0")
        raw_prio = p.get("priority", 100)
        if isinstance(raw_prio, bool) or not isinstance(raw_prio, int):
            raise ValueError(f"providers[{idx}].priority must be an integer")
        priority = raw_prio

        reasons: list[str] = []
        if used_pct >= cap_pct:
            reasons.append(f"at_or_over_cap ({used_pct:.1f}% >= {cap_pct:.1f}%)")
        if cooldown_until > now:
            reasons.append(f"in_cooldown ({int(cooldown_until - now)}s remaining)")

        item = {
            "name": name,
            "used_pct": used_pct,
            "cap_pct": cap_pct,
            "headroom_pct": round(max(0.0, cap_pct - used_pct), 2),
            "priority": priority,
            "blocked_reasons": reasons,
        }
        if reasons:
            blocked.append(item)
        else:
            eligible.append(item)

    eligible.sort(key=lambda x: (x["used_pct"], x["priority"], x["name"]))
    recommended = eligible[0]["name"] if eligible else None
    return {
        "recommended_provider": recommended,
        "action": "use_provider" if recommended else "pause_all_over_cap",
        "eligible": eligible,
        "blocked": blocked,
    }
