"""Interview and research questions from one read-only workspace snapshot."""

from __future__ import annotations

import html
import json
import re
import sqlite3
from collections import defaultdict, deque
from datetime import date

from ._workspace_research import coverage, gps_ledger
from .ahnentafel import _table_cell
from .epistemic import summarize_negative_coverage
from .privacy import redact_person


def _people(db: sqlite3.Connection, cutoff: int, redact: bool) -> dict[str, str]:
    labels = {}
    rows = db.execute(
        """SELECT e.entity_id,e.canonical_json,min(r.redaction) AS hidden,
                  max(CASE WHEN r.death_year IS NULL THEN r.birth_year END) AS latest_birth
           FROM entities e LEFT JOIN import_records r ON r.entity_id=e.entity_id AND r.active=1
           WHERE e.kind='INDI' AND e.active=1 GROUP BY e.entity_id ORDER BY e.entity_id"""
    )
    for row in rows:
        key = row["entity_id"]
        if not re.fullmatch(r"E[0-9]{6,}", key):
            raise ValueError("Invalid canonical person ID.")
        person = json.loads(row["canonical_json"])
        if redact:
            name = row["hidden"] or redact_person(person, max_lifespan=cutoff)["name"]
            if cutoff > 110 and row["latest_birth"] is not None and row["latest_birth"] > date.today().year - cutoff:
                name = "Living"
        else:
            name = person["name"]
        labels[key] = f"{' '.join(name.split()) or 'Unnamed'} ({key})"
    return labels


def _generations(
    parents: dict[str, set[str]],
    people: dict[str, str],
    root: str | None,
) -> dict[str, int]:
    """Like the Ahnentafel frontier, keep only the closest occurrence of a repeated ancestor.

    Traverse canonical parent links directly. A GEDCOM XREF could name different people in two
    batches, and a newly approved link need not have a GEDCOM family or a father/mother role.
    """
    if root is not None and root not in people:
        raise ValueError("Root must be an active person ID.")
    ancestors = {p for group in parents.values() for p in group}
    starts = [root] if root is not None else sorted(people.keys() - ancestors)
    depths = dict.fromkeys(starts, 1)
    queue = deque(starts)
    while queue:
        child = queue.popleft()
        for parent in sorted(parents[child]):
            if parent not in depths:
                depths[parent] = depths[child] + 1
                queue.append(parent)
    if root is None:
        for key in people:  # A component containing only an import cycle has no leaf.
            depths.setdefault(key, 1)
    return depths


_CLAIMS = {
    "birth_date": "date of birth",
    "birth_place": "place of birth",
    "death_date": "date of death",
    "death_place": "place of death",
    "marriage_date": "marriage date",
    "divorce_date": "divorce date",
    "occupation": "occupation",
    "residence": "residence",
    "parentage": "parentage",
    "name": "name",
}


def _questions(db: sqlite3.Connection, root: str | None, cutoff: int, redact: bool) -> dict[str, list[str]]:  # noqa: C901 - Collect prioritized research questions from one snapshot.
    people = _people(db, cutoff, redact)
    parents: dict[str, set[str]] = defaultdict(set)
    # Follow the Ahnentafel preference for birth links, with adoptive and foster
    # families as fallbacks. Do not fill a missing birth slot with a different kind.
    ordered_kinds = {"biological": 0, "unknown": 0, "adoptive": 1, "foster": 2, "step": 3, "guardianship": 4}
    ranks: dict[str, int] = {}
    for child, parent, kind in db.execute(
        """SELECT child_entity_id,parent_entity_id,parent_kind FROM relationships
           WHERE active=1 AND status!='disputed'"""
    ):
        if child in people and parent in people:
            rank = ordered_kinds[kind]
            if child not in ranks or rank < ranks[child]:
                parents[child].clear()
                ranks[child] = rank
            if rank == ranks[child]:
                parents[child].add(parent)
    depths = _generations(parents, people, root)
    walls, conflicts, missing, gaps, duplicates = [], [], [], [], []
    for key in sorted(depths, key=lambda k: (depths[k], k)):
        label = people[key]
        if len(parents[key]) < 2:
            who = "both parents" if not parents[key] else "the missing parent"
            walls.append(
                f"Generation {depths[key]} · {label} — Who can identify {who}? "
                "Does anyone have a birth entry, letter or family register naming them?"
            )
        ids, entries = coverage(db, key)
        gps = gps_ledger(db, key, entries)
        for conflict in gps["conflicts"]:
            if not conflict["resolved"]:
                topic = _CLAIMS.get(conflict["claim_type"], "this claim")
                conflicts.append(f"{label} — Which independent record could settle the conflicting evidence for {topic}?")
        details = gps["elements"][1]["details"]
        if (
            not details["total_assertions"]
            or details["claims_without_original_or_primary"]
            or (details["cited_assertions"] < details["total_assertions"])
        ):
            topics = [_CLAIMS.get(claim, "a recorded fact") for claim in details["claims_without_original_or_primary"]]
            topic = ", ".join(dict.fromkeys(topics)) or "the family record"
            missing.append(
                f"{label} — Where can we find an original record with primary information for {topic} and a complete citation?"
            )
        for gap in summarize_negative_coverage(entries)["open_gaps"]:
            index = gap["index"]
            context = ids[index]
            if not re.fullmatch(r"Q[0-9]{6,}", context):
                raise ValueError("Invalid search ID.")
            if not redact:
                entry = entries[index]
                context += f" · {entry['archive_id']} · {entry['collection']} · {entry['query']} · {entry['date_range']}"
            gaps.append(
                f"{label} — Search {context} is {gap['status'].replace('_', ' ')}. "
                "Who can check the remaining years, variant spellings or another archive?"
            )
    for key, a, b in db.execute(
        """SELECT res_id,entity_a,entity_b FROM duplicate_resolutions
           WHERE active=1 AND ruling='pending_review' ORDER BY res_id"""
    ):
        if (a in depths or b in depths) and a in people and b in people:
            if not re.fullmatch(r"D[0-9]{6,}", key):
                raise ValueError("Invalid duplicate ID.")
            duplicates.append(
                f"{key} · {people[a]} and {people[b]} — Are these different people? "
                "Which two independent facts beyond their names distinguish or connect them?"
            )
    return {
        "Brick walls for relatives": walls,
        "GPS conflicts for researchers": conflicts,
        "Missing primary citations": missing,
        "Negative-search gaps": gaps,
        "Pending duplicate candidates": duplicates,
    }


def render_questions(
    db: sqlite3.Connection,
    root: str | None,
    fmt: str,
    cutoff: int,
    redact: bool,
) -> str:
    if fmt not in ("markdown", "html"):
        raise ValueError("Choose markdown or html.")
    if type(cutoff) is not int or cutoff < 110:
        raise ValueError("living_cutoff must be at least 110.")
    groups = _questions(db, root, cutoff, redact)
    title = "Prioritized research questions"
    notice = "Living people are redacted." if redact else "Private copy. Living people are shown."
    if fmt == "markdown":
        lines = [f"# {title}", "", notice]
        for number, (heading, questions) in enumerate(groups.items(), 1):
            lines.extend(["", f"## {number}. {heading}", ""])
            lines.extend(f"- {_table_cell(html.escape(q, quote=False))}" for q in questions or ["None open."])
    else:
        lines = [
            '<!doctype html><html lang="en"><head><meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">""",
            f"<title>{title}</title>",
            "<style>body{max-width:46rem;margin:3rem auto;padding:0 1rem;color:#202e30;font:1rem/1.6 system-ui}"
            "h2{color:#16574d;margin-top:2rem}li{margin:.75rem 0;overflow-wrap:anywhere}</style></head>",
            f"<body><main><h1>{title}</h1><p>{notice}</p>",
        ]
        for number, (heading, questions) in enumerate(groups.items(), 1):
            lines.append(f"<h2>{number}. {html.escape(heading)}</h2>")
            if questions:
                lines.append("<ol>")
                lines.extend(f"<li>{html.escape(q)}</li>" for q in questions)
                lines.append("</ol>")
            else:
                lines.append("<p>None open.</p>")
        lines.append("</main></body></html>")
    return "\n".join(lines) + "\n"
