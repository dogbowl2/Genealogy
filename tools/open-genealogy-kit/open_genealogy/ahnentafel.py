"""Backward-only Ahnentafel ancestor tracker with pedigree-collapse detection and evidence status.

Pure Python standard library. Defaults to living-person redaction (``redact_living=True``).
Never auto-promotes any ancestor to ``verified``: slots without sources are ``proposed``,
slots with at least one cited source are ``source_backed``, and ``verified`` always requires
human GPS proof review.
"""

from __future__ import annotations

import re
from typing import Any

from .gedcom import GedcomTree, _build_parent_map, _shown_xref, resolve_xref
from .privacy import redact_tree

MAX_AHNENTAFEL_GENERATIONS = 12


def _distinct_sources(person: dict[str, Any]) -> set[str]:
    """Collect distinct source XREFs across individual and event records."""
    sources: set[str] = set()
    for s in person.get("sources") or []:
        if s:
            sources.add(str(s))
    for ev in person.get("events") or []:
        if isinstance(ev, dict):
            for s in ev.get("sources") or []:
                if s:
                    sources.add(str(s))
    for key in ("birth", "death", "christening", "burial"):
        ev = person.get(key)
        if isinstance(ev, dict):
            for s in ev.get("sources") or []:
                if s:
                    sources.add(str(s))
    return sources


def build_ahnentafel_tracker(  # noqa: C901 - Track cycles and repeated ancestors during the same slot walk.
    tree: GedcomTree,
    root_xref: str,
    *,
    max_generations: int = 6,
    redact_living: bool = True,
    reference_year: int | None = None,
    max_lifespan: int = 110,
) -> dict[str, Any]:
    """Build a backward-only Ahnentafel tracker (gen 1 = root, 2k = father, 2k+1 = mother).

    Detects pedigree collapse (duplicate ``xref`` across multiple Ahnentafel numbers) and
    surfaces brick-wall ancestors (known individuals missing one or both parents).
    """
    root_xref = resolve_xref(tree, root_xref)  # a caller may hold the name the file had, which may be free text
    if isinstance(max_generations, bool) or not isinstance(max_generations, int) or max_generations < 1:
        raise ValueError("max_generations must be a positive integer")
    capped_gen = min(max_generations, MAX_AHNENTAFEL_GENERATIONS)

    redact_living = redact_living is not False
    data = redact_tree(tree, reference_year=reference_year, max_lifespan=max_lifespan) if redact_living else tree.to_dict()
    individuals: dict[str, dict[str, Any]] = data.get("individuals", {})

    if root_xref not in individuals:
        raise ValueError(f"Root XREF {_shown_xref(root_xref)} not found in GEDCOM tree")

    parent_map = _build_parent_map(tree.individuals, tree.families)  # a redacted child no longer tells who adopted it

    # Map ahnentafel_number -> xref (only for discovered known slots; prevents 2^N blowup on sparse trees)
    slot_to_xref: dict[int, str] = {1: root_xref}
    slot_paths: dict[int, frozenset[str]] = {1: frozenset({root_xref})}
    first_seen_ahn: dict[str, int] = {root_xref: 1}
    pedigree_collapse: list[dict[str, Any]] = []
    slots: list[dict[str, Any]] = []
    brick_walls: list[dict[str, Any]] = []
    cycle_detected = False

    gen_known: dict[int, int] = dict.fromkeys(range(1, capped_gen + 1), 0)
    gen_sourced: dict[int, int] = dict.fromkeys(range(1, capped_gen + 1), 0)
    gen_unique: dict[int, set[str]] = {g: set() for g in range(1, capped_gen + 1)}

    for gen in range(1, capped_gen + 1):
        start_num = 1 << (gen - 1)
        end_num = (1 << gen) - 1
        active_in_gen = sorted(n for n in slot_to_xref if start_num <= n <= end_num)
        for ahn in active_in_gen:
            xref = slot_to_xref[ahn]
            path_set = slot_paths[ahn]
            person = individuals[xref]
            dup_of = first_seen_ahn.get(xref)
            is_dup = dup_of is not None and dup_of != ahn
            if is_dup:
                pedigree_collapse.append(
                    {
                        "xref": xref,
                        "name": person.get("name", ""),
                        "ahnentafel": ahn,
                        "first_ahnentafel": dup_of,
                        "generation": gen,
                    }
                )

            distinct_sours = _distinct_sources(person)
            state = "redacted" if person.get("redacted") else ("source_backed" if distinct_sours else "proposed")
            gen_known[gen] += 1
            gen_unique[gen].add(xref)
            if state == "source_backed":
                gen_sourced[gen] += 1

            father_xref, mother_xref = parent_map.get(xref, (None, None))
            father_slot: int | None = None
            mother_slot: int | None = None
            # Only expand parents if within max_generations and not a cycle back to any ancestor on this path
            if father_xref and father_xref in individuals:
                if father_xref in path_set:
                    cycle_detected = True
                elif gen < capped_gen:
                    father_slot = ahn * 2
                    slot_to_xref[father_slot] = father_xref
                    slot_paths[father_slot] = path_set | {father_xref}
                    first_seen_ahn.setdefault(father_xref, father_slot)
            if mother_xref and mother_xref in individuals:
                if mother_xref in path_set:
                    cycle_detected = True
                elif gen < capped_gen:
                    mother_slot = ahn * 2 + 1
                    slot_to_xref[mother_slot] = mother_xref
                    slot_paths[mother_slot] = path_set | {mother_xref}
                    first_seen_ahn.setdefault(mother_xref, mother_slot)

            missing_parents: list[str] = []
            if not father_xref or father_xref not in individuals:
                missing_parents.append("father")
            if not mother_xref or mother_xref not in individuals:
                missing_parents.append("mother")

            if missing_parents and not is_dup:
                brick_walls.append(
                    {
                        "ahnentafel": ahn,
                        "generation": gen,
                        "xref": xref,
                        "name": person.get("name", ""),
                        "birth_year": person.get("birth_year"),
                        "death_year": person.get("death_year"),
                        "evidence_state": state,
                        "missing_parents": missing_parents,
                        "missing_parent_slots": [ahn * 2 if p == "father" else ahn * 2 + 1 for p in missing_parents],
                    }
                )

            slots.append(
                {
                    "ahnentafel": ahn,
                    "generation": gen,
                    "xref": xref,
                    "name": person.get("name", ""),
                    "sex": person.get("sex", ""),
                    "birth_year": person.get("birth_year"),
                    "death_year": person.get("death_year"),
                    "birth_place": (person.get("birth") or {}).get("place", "")
                    if isinstance(person.get("birth"), dict)
                    else "",
                    "evidence_state": state,
                    "source_count": len(distinct_sours),
                    "redacted": bool(person.get("redacted", False)),
                    "duplicate_of_ahnentafel": dup_of if is_dup else None,
                    "father_slot": father_slot,
                    "mother_slot": mother_slot,
                }
            )

    generation_summary = []
    for gen in range(1, capped_gen + 1):
        expected = 1 << (gen - 1)
        known = gen_known[gen]
        generation_summary.append(
            {
                "generation": gen,
                "expected_slots": expected,
                "known_slots": known,
                "unique_individuals": len(gen_unique[gen]),
                "source_backed_slots": gen_sourced[gen],
                "completeness_pct": round((known / expected) * 100.0, 1),
            }
        )

    # Sort brick walls closest generation first (highest research leverage), then Ahnentafel order
    brick_walls.sort(key=lambda bw: (bw["generation"], bw["ahnentafel"]))

    return {
        "root_xref": root_xref,
        "max_generations": capped_gen,
        "redact_living": redact_living,
        "cycle_detected": cycle_detected,
        "known_slot_count": len(slots),
        "unique_ancestor_count": len(first_seen_ahn),
        "pedigree_collapse_count": len(pedigree_collapse),
        "pedigree_collapse": pedigree_collapse,
        "generation_summary": generation_summary,
        "brick_walls": brick_walls,
        "slots": slots,
    }


def _table_cell(value: str) -> str:
    """Text for a table cell: one line, with the characters escaped that would start a link, tag, image or emphasis."""
    return re.sub(r"([\\`*_\[\]<>|])", r"\\\1", " ".join(value.split()))


def _code_cell(value: str) -> str:
    """A backtick would end the code span; nothing but the pipe is escaped inside one."""
    return "`" + " ".join(value.split()).replace("`", "'").replace("|", "\\|") + "`"


def render_ahnentafel_markdown(tracker: dict[str, Any]) -> str:
    """Render an Ahnentafel tracker dict as a concise Markdown research checklist."""
    lines: list[str] = [
        f"# Ahnentafel Backward Tracker ({_table_cell(tracker['root_xref'])}, {tracker['max_generations']} generations)",
        "",
        f"- **Known slots:** {tracker['known_slot_count']} ({tracker['unique_ancestor_count']} unique ancestors)",
        f"- **Pedigree collapse overlaps:** {tracker['pedigree_collapse_count']}",
        f"- **Living redaction:** {'ON' if tracker['redact_living'] else 'OFF'}",
        "",
        "## Generation Completeness",
        "",
        "| Gen | Expected | Known | Unique | Source-Backed | Completeness |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in tracker["generation_summary"]:
        lines.append(
            f"| {row['generation']} | {row['expected_slots']} | {row['known_slots']} | "
            f"{row['unique_individuals']} | {row['source_backed_slots']} | {row['completeness_pct']}% |"
        )

    lines.extend(["", "## Brick-Wall Frontier (Closest Generations First)", ""])
    if not tracker["brick_walls"]:
        lines.append("_No missing parents within the requested generation window._")
    else:
        lines.append("| Gen | Ahnentafel | XREF | Name | Lifespan | State | Missing |")
        lines.append("| ---: | ---: | --- | --- | --- | --- | --- |")
        for bw in tracker["brick_walls"]:
            span = f"{bw['birth_year'] or '?'}–{bw['death_year'] or '?'}"
            missing = ", ".join(bw["missing_parents"])
            lines.append(
                f"| {bw['generation']} | {bw['ahnentafel']} | {_code_cell(bw['xref'])} | {_table_cell(bw['name'])} | "
                f"{span} | `{bw['evidence_state']}` | {missing} |"
            )

    lines.extend(["", "## Ancestor Slots", ""])
    lines.append("| Ahnentafel | Gen | XREF | Name | Lifespan | State | Notes |")
    lines.append("| ---: | ---: | --- | --- | --- | --- | --- |")
    for slot in tracker["slots"]:
        span = f"{slot['birth_year'] or '?'}–{slot['death_year'] or '?'}"
        note = f"pedigree collapse -> #{slot['duplicate_of_ahnentafel']}" if slot["duplicate_of_ahnentafel"] else ""
        lines.append(
            f"| {slot['ahnentafel']} | {slot['generation']} | {_code_cell(slot['xref'])} | {_table_cell(slot['name'])} | "
            f"{span} | `{slot['evidence_state']}` | {note} |"
        )
    return "\n".join(lines) + "\n"
