"""Evidence ledger check based on the Genealogical Proof Standard (GPS).

The five components, as the Board for Certification of Genealogists (BCG) states them
(https://bcgcertification.org/ethics-standards/):
1. Reasonably exhaustive research
2. Complete and accurate source citations
3. Thorough analysis and correlation
4. Resolution of conflicting evidence
5. Soundly written conclusion based on the strongest evidence

For every claim the check asks for two independent sources that agree, one original record and some
primary information. That follows BCG's questions about reasonably exhaustive research
(https://bcgcertification.org/ten-minute-methodology-reasonably-exhaustive-how-do-we-know-were-there/).
The other limits, such as 3 searches in 2 repositories, are this kit's own minimum, not BCG's.

A ledger that passes is ready for the written conclusion. It is not proof. The check sees only what the
ledger says: it cannot tell whether the research was exhaustive, whether a citation is accurate, or
whether two citations lead back to one origin, and it compares values only within one ``claim_type``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .citations import UNFILLED_PLACEHOLDERS

VALID_SOURCE_TYPES = {"original", "derivative", "authored"}
# "undetermined": the source does not say who gave the information (most census entries).
VALID_INFO_TYPES = {"primary", "secondary", "undetermined", "indeterminable"}
VALID_EVIDENCE_TYPES = {"direct", "indirect", "negative"}
_FOUND = {"positive", "found", "hit"}
_NOT_FOUND = {"negative", "none", "not found", "miss"}


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _is_yes(value: Any) -> bool:
    return _norm(value) in {"true", "yes", "1"}


def _is_text(value: Any, min_chars: int) -> bool:
    """Long enough, and not one character repeated."""
    text = _norm(value)
    return len(text) >= min_chars and len({c for c in text if c.isalnum()}) >= 5


def _is_cited(item: dict[str, Any]) -> bool:
    citation = str(item.get("citation") or "")
    return _is_text(citation, 10) and not any(p in citation for p in UNFILLED_PLACEHOLDERS)


def _is_classified(item: dict[str, Any]) -> bool:
    return (
        _norm(item.get("source_type")) in VALID_SOURCE_TYPES
        and _norm(item.get("information_type")) in VALID_INFO_TYPES
        and _norm(item.get("evidence_type")) in VALID_EVIDENCE_TYPES
    )


def _claim_value(item: dict[str, Any]) -> str:
    value = item.get("value")
    return "" if value is None else str(value).strip()


def _repository(search: dict[str, Any]) -> str:
    return _norm(search.get("repository") or search.get("collection") or search.get("archive"))


def _result(search: dict[str, Any]) -> str:
    return _norm(search.get("result")).replace("_", " ").replace("-", " ")


def _independent_sources(items: list[dict[str, Any]]) -> int:
    """Count sources: entries that share a source id or a citation text are one source.

    An index, transcript or abstract is one source with the record it was made from when
    ``derived_from`` names the source id of that record. Authored works (online trees, family
    histories) count only with primary information: they retell other sources, and often each other.
    """
    # The answer is the number of groups that the shared keys join up, found by keeping, for each key,
    # which group it belongs to. Written as a list of key-sets rescanned for every entry instead, a
    # ledger of n entries costs n * groups, so this is the same count arrived at in one pass.
    leader: dict[tuple[str, str], tuple[str, str]] = {}

    def group_of(key: tuple[str, str]) -> tuple[str, str]:
        root = key
        while leader[root] != root:
            root = leader[root]
        while leader[key] != root:  # point the keys passed straight at the group, so a later look-up is short
            leader[key], key = root, leader[key]
        return root

    for item in items:
        if _norm(item.get("source_type")) == "authored" and _norm(item.get("information_type")) != "primary":
            continue
        named = (("id", "source_id"), ("id", "derived_from"), ("text", "citation"))
        keys = {(kind, name) for kind, k in named if (name := " ".join(_norm(item.get(k)).split()).rstrip("."))}
        joined = None
        for key in keys:  # one entry's own keys name one source, so they all join each other
            leader.setdefault(key, key)
            root = group_of(key)
            if joined is None:
                joined = root
            elif root != joined:
                leader[root] = joined
    return len({group_of(key) for key in leader})


def _support(items: list[dict[str, Any]], originals_extant: bool) -> tuple[int, bool]:
    """What stands behind the best supported value of one claim.

    Returns the number of independent sources (2 is enough) and whether an original record and
    primary information are among them.
    """
    # Grouped in one pass. Taking the distinct values first and then filtering the ledger for each of
    # them reads the whole ledger once per value, which for a ledger of n differing values is n passes.
    backing_by_value: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        if value := _claim_value(it).lower():
            backing_by_value[value].append(it)

    best = (0, False)
    for backing in backing_by_value.values():
        close = not originals_extant or (
            any(_norm(it.get("source_type")) == "original" for it in backing)
            and any(_norm(it.get("information_type")) == "primary" for it in backing)
        )
        best = max(best, (min(_independent_sources(backing), 2), close))
    return best


def _points(*shares: tuple[int, int, int]) -> int:
    """Sum of (maximum, part, whole), rounded down: one gap in a long ledger must not show as full points."""
    return int(sum(maximum * part / whole for maximum, part, whole in shares if whole))


def evaluate_gps(  # noqa: C901 - Report each proof requirement against the same evidence groups.
    subject: str,
    assertions: list[dict[str, Any]],
    searches: list[dict[str, Any]] | None = None,
    *,
    originals_extant: bool = True,
) -> dict[str, Any]:
    """Check a research ledger against this kit's minimum for GPS components 1 to 4.

    ``gps_ready`` means: ready for component 5, the written conclusion, which the check never sees.
    ``score_pct`` is the share of the checks that are met. It does not measure the strength of a proof.
    Every claim in the ledger must meet the minimum, so leave out claims the conclusion does not rest on.
    Set ``originals_extant=False`` when the original records were destroyed.
    """
    subject_clean = (subject or "").strip() or "Unnamed subject"
    if assertions is not None and not isinstance(assertions, list):
        raise TypeError("assertions must be a list of dicts")
    if searches is not None and not isinstance(searches, list):
        raise TypeError("searches must be a list of dicts")
    assertions_list = list(assertions or [])
    searches_list = list(searches or [])
    if not all(isinstance(a, dict) for a in assertions_list):
        raise TypeError("Every entry in assertions must be a dictionary")
    if not all(isinstance(s, dict) for s in searches_list):
        raise TypeError("Every entry in searches must be a dictionary")

    missing_requirements: list[str] = []
    conflicts: list[dict[str, Any]] = []
    total_a = len(assertions_list)
    by_claim: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in assertions_list:
        by_claim[_norm(item.get("claim_type")) or "(no claim_type)"].append(item)
    support = {
        ctype: _support(items, originals_extant) for ctype, items in by_claim.items() if any(_claim_value(it) for it in items)
    }

    # --- Component 1: Reasonably exhaustive research ---
    # A search counts once, and only with a repository and a result.
    log = {
        tuple(sorted((str(k), _norm(v)) for k, v in s.items())): s
        for s in searches_list
        if _repository(s) and _result(s) in _FOUND | _NOT_FOUND
    }.values()
    positive_searches = [s for s in log if _result(s) in _FOUND]
    negative_searches = [s for s in log if _result(s) in _NOT_FOUND]
    distinct_repos = {_repository(s) for s in log}
    e1_passed = len(log) >= 3 and len(distinct_repos) >= 2
    e1_score = _points((10, min(len(log), 3), 3), (10, min(len(distinct_repos), 2), 2))
    if not searches_list:
        missing_requirements.append("Add a research log (`searches`) documenting repositories consulted.")
    else:
        if len(log) < 3:
            missing_requirements.append(
                "Log at least 3 different searches, each with a `repository` and a `result` "
                f"('positive' or 'negative'); {len(log)} of {len(searches_list)} entries count now."
            )
        if len(distinct_repos) < 2:
            missing_requirements.append("Search in at least 2 different repositories.")

    # --- Component 2: Complete and accurate source citations, and how close the sources are ---
    cited_count = sum(map(_is_cited, assertions_list))
    classified_count = sum(map(_is_classified, assertions_list))
    not_close = sorted(ctype for ctype, (_, close) in support.items() if not close)
    e2_passed = bool(support) and cited_count == classified_count == total_a and not not_close
    e2_score = _points(
        (10, cited_count, total_a),
        (5, classified_count, total_a),
        (5, len(support) - len(not_close), len(support)),
    )
    if total_a == 0:
        missing_requirements.append("Provide at least one evidence assertion with citation and classification.")
    if cited_count < total_a:
        missing_requirements.append(
            f"{total_a - cited_count} assertion(s) lack a complete `citation` "
            "(too short, or a place such as [Repository] is not filled in)."
        )
    if classified_count < total_a:
        missing_requirements.append(
            f"{total_a - classified_count} assertion(s) lack a valid classification: `source_type` (original, derivative "
            "or authored), `information_type` (primary, secondary or undetermined) and `evidence_type` "
            "(direct, indirect or negative)."
        )
    for ctype in not_close:
        missing_requirements.append(
            f"Claim '{ctype}': cite an original record and some primary information for the value you rely on "
            "(or set originals_extant=False if original records were destroyed)."
        )

    # --- Component 3: Thorough analysis and correlation ---
    analyzed_count = sum(_is_text(item.get("analysis"), 15) for item in assertions_list)
    uncorroborated = sorted(ctype for ctype, (sources, _) in support.items() if sources < 2)
    e3_passed = bool(support) and not uncorroborated and analyzed_count == total_a
    e3_score = _points((10, len(support) - len(uncorroborated), len(support)), (10, analyzed_count, total_a))
    for ctype in uncorroborated:
        missing_requirements.append(
            f"Claim '{ctype}': no value rests on 2 independent sources. Add a source, write values that agree in "
            "the same form, or leave the claim out. Online trees and other authored works do not count."
        )
    if analyzed_count < total_a:
        missing_requirements.append(f"Add researcher notes (`analysis`) to {total_a - analyzed_count} assertion(s).")

    # --- Component 4: Resolution of conflicting evidence & namesake guard ---
    unresolved_conflicts = 0
    namesake_warnings = 0

    for ctype, items in by_claim.items():
        values = sorted({value.lower() for it in items if (value := _claim_value(it))})

        if len(values) > 1:
            all_resolved = all(_is_yes(it.get("resolved")) and _is_text(it.get("resolution_rationale"), 10) for it in items)
            reason = (
                "Conflict documented with resolution rationale."
                if all_resolved
                else f"Unresolved conflicting values for '{ctype}': {', '.join(values)}"
            )
            conflicts.append({"claim_type": ctype, "values": values, "resolved": all_resolved, "reason": reason})
            if not all_resolved:
                unresolved_conflicts += 1
                missing_requirements.append(reason)

        is_namesake = any(_is_yes(it.get("is_namesake_link")) for it in items) or ctype in (
            "identity_link",
            "same_as",
            "namesake_merge",
        )
        if is_namesake:
            sources = _independent_sources(
                [it for it in items if _claim_value(it) and _norm(it.get("evidence_type")) != "negative"]
            )
            if sources < 2:
                namesake_warnings += 1
                msg = (
                    f"Namesake link '{ctype}' has only {sources} independent corroborating "
                    f"source(s); require >=2 independent corroborating facts to prevent namesake conflation."
                )
                conflicts.append({"claim_type": ctype, "values": values, "resolved": False, "reason": msg})
                missing_requirements.append(msg)

    e4_passed = bool(support) and cited_count > 0 and unresolved_conflicts == 0 and namesake_warnings == 0
    if not support or cited_count == 0:
        e4_score = 0
        if total_a and not support:
            missing_requirements.append("Give each assertion a claim value: `claim_type`, such as birth_date, and `value`.")
    else:
        e4_score = max(0, 20 - 10 * (unresolved_conflicts + namesake_warnings))

    # --- Component 5: the conclusion is written by a person and is not part of the ledger ---
    ready = e1_passed and e2_passed and e3_passed and e4_passed
    if not ready:
        missing_requirements.append("Settle the points above before writing the conclusion.")

    elements = [
        {
            "element": 1,
            "name": "Reasonably exhaustive research",
            "passed": e1_passed,
            "score": e1_score,
            "max_score": 20,
            "details": {
                "total_searches": len(searches_list),
                "counted_searches": len(log),
                "positive_searches": len(positive_searches),
                "negative_searches": len(negative_searches),
                "distinct_repositories": len(distinct_repos),
            },
        },
        {
            "element": 2,
            "name": "Complete and accurate source citations",
            "passed": e2_passed,
            "score": e2_score,
            "max_score": 20,
            "details": {
                "total_assertions": total_a,
                "cited_assertions": cited_count,
                "fully_classified": classified_count,
                "claims_without_original_or_primary": not_close,
                "originals_extant": originals_extant,
            },
        },
        {
            "element": 3,
            "name": "Thorough analysis and correlation",
            "passed": e3_passed,
            "score": e3_score,
            "max_score": 20,
            "details": {
                "distinct_sources": _independent_sources(assertions_list),
                "claims_without_two_sources": uncorroborated,
                "analyzed_assertions": analyzed_count,
            },
        },
        {
            "element": 4,
            "name": "Resolution of conflicting evidence",
            "passed": e4_passed,
            "score": e4_score,
            "max_score": 20,
            "details": {
                "total_conflicts_and_flags": len(conflicts),
                "unresolved_conflicts": unresolved_conflicts,
                "namesake_flags": namesake_warnings,
            },
        },
        {
            "element": 5,
            "name": "Soundly written conclusion based on the strongest evidence",
            "passed": None,
            "score": 0,
            "max_score": 0,
            "details": {
                "assessed": False,
                "ready_to_write": ready,
            },
        },
    ]

    score_pct = _points((100, e1_score + e2_score + e3_score + e4_score, 80))
    outline_lines = [
        f"# Proof Argument Outline: {subject_clean}",
        f"- Status: {'READY for the written conclusion' if ready else 'NEEDS WORK'} "
        f"({score_pct}% of the checks met; not a measure of proof)",
        "## 1. Research Question & Scope",
        f"- Subject: {subject_clean}",
        f"- Repositories searched: {len(distinct_repos)} "
        f"({len(positive_searches)} positive, {len(negative_searches)} negative)",
    ]
    if log and not negative_searches:
        outline_lines.append("- No search without a result is logged. If there was one, log it too.")
    outline_lines.append("## 2. Evidence Summary & Correlation")
    for ctype, items in sorted(by_claim.items()):
        vals = sorted({value for it in items if (value := _claim_value(it))})
        outline_lines.append(f"- **{ctype}**: {', '.join(vals) or '(no value)'} ({len(items)} assertion(s))")
    outline_lines.append("## 3. Conflict Analysis")
    if conflicts:
        for c in conflicts:
            status = "RESOLVED" if c["resolved"] else "UNRESOLVED"
            outline_lines.append(f"- [{status}] {c['claim_type']}: {c['reason']}")
    else:
        outline_lines.append("- No conflicting claims detected across submitted assertions.")
    outline_lines.append("## 4. Conclusion & Next Actions")
    if missing_requirements:
        for req in missing_requirements:
            outline_lines.append(f"- Action: {req}")
    else:
        outline_lines += [
            "- Components 1 to 4 meet this kit's minimum. Component 5 is open: write the conclusion.",
            "- For a genealogist to judge: is the research exhaustive, are the citations accurate, "
            "are the sources independent of each other?",
        ]

    return {
        "subject": subject_clean,
        "gps_ready": ready,
        "score_pct": score_pct,
        "elements": elements,
        "conflicts": conflicts,
        "missing_requirements": missing_requirements,
        "proof_argument_outline": "\n".join(outline_lines),
    }
