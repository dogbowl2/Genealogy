"""Offline DNA centiMorgan (cM) relationship calculator and X-DNA inheritance path validator.

Uses bundled empirical ranges from The Shared cM Project Version 4.0 (March 2020,
Blaine T. Bettinger, Ph.D., J.D., CC BY 4.0) with zero network calls.
"""

from __future__ import annotations

import json
import math
from functools import lru_cache
from importlib import resources
from typing import Any

MAX_PLAUSIBLE_CM = 3750.0
# How much of one answer the caller's own list may set the size of. A path is a line of ancestors, so a
# real one is tens of entries long; these bounds exist for a path that is not real, where repeating it
# would make a reply far larger than the request that asked for it. Neither bound changes a count: every
# number the answer states is of the whole path, and the answer says when a list was cut.
MAX_REPORTED_BLOCKED_HOPS = 100
MAX_PATH_STEPS_WRITTEN_OUT = 60


@lru_cache(maxsize=1)
def _load_shared_cm_dataset() -> dict[str, Any]:
    data_text = resources.files("open_genealogy.data").joinpath("shared_cm_v4.json").read_text(encoding="utf-8")
    dataset = json.loads(data_text)
    if not isinstance(dataset, dict):
        raise ValueError("The shared cM dataset must be a JSON object")
    return dataset


def _gaussian_density(x: float, mean: float, sd: float) -> float:
    sigma = max(float(sd), 10.0)
    z = (x - mean) / sigma
    return math.exp(-0.5 * z * z) / (sigma * math.sqrt(2.0 * math.pi))


def analyze_shared_cm(  # noqa: C901 - Group scores and warnings use the same set of matches.
    shared_cm: float,
    segments: int | None = None,
    endogamy_suspected: bool = False,
) -> dict[str, Any]:
    """Rank candidate biological relationships for an autosomal shared cM value.

    Parameters
    ----------
    shared_cm:
        Total shared autosomal DNA in centiMorgans (must be > 0 and <= 3750).
    segments:
        Optional number of shared segments; when supplied, computes Average Segment
        Size (``AScM = shared_cm / segments``) and emits endogamy/segment diagnostics.
    endogamy_suspected:
        When ``True``, appends explicit endogamy and pedigree-collapse warnings advising
        that true relationships may be 1-3 generations more distant than raw cM suggests.
    """
    if isinstance(shared_cm, bool) or not isinstance(shared_cm, (int, float)):
        raise TypeError("shared_cm must be a finite number")
    cm = float(shared_cm)
    if not math.isfinite(cm) or cm <= 0.0 or cm > MAX_PLAUSIBLE_CM:
        raise ValueError(f"shared_cm must be > 0 and <= {MAX_PLAUSIBLE_CM}, got {shared_cm!r}")

    avg_segment_cm: float | None = None
    if segments is not None:
        if isinstance(segments, bool) or not isinstance(segments, int) or segments < 1:
            raise ValueError("segments must be a positive integer")
        avg_segment_cm = round(cm / segments, 2)

    dataset = _load_shared_cm_dataset()
    raw_matches: list[dict[str, Any]] = []
    weights: list[float] = []

    for rel in dataset["relationships"]:
        if rel["min_cm"] <= cm <= rel["max_cm"]:
            w = _gaussian_density(cm, float(rel["avg_cm"]), float(rel["sd_cm"]))
            raw_matches.append(rel)
            weights.append(max(w, 1e-9))

    total_w = sum(weights) or 1.0
    candidates: list[dict[str, Any]] = []
    group_raw_weights: dict[int, float] = {}
    for rel, w in zip(raw_matches, weights, strict=True):
        prob_pct = round((w / total_w) * 100.0, 2)
        group_raw_weights[rel["group"]] = group_raw_weights.get(rel["group"], 0.0) + w
        candidates.append(
            {
                "code": rel["code"],
                "label": rel["label"],
                "group": rel["group"],
                "mrca_generations": rel["mrca_generations"],
                "is_half": rel["is_half"],
                "min_cm": rel["min_cm"],
                "avg_cm": rel["avg_cm"],
                "max_cm": rel["max_cm"],
                "relative_likelihood_pct": prob_pct,
            }
        )

    candidates.sort(key=lambda item: (-item["relative_likelihood_pct"], abs(item["avg_cm"] - cm), item["code"]))

    # Group into probability buckets using unrounded weights so totals do not drift above 100%
    group_map: dict[int, dict[str, Any]] = {}
    for cand in candidates:
        g = cand["group"]
        if g not in group_map:
            group_map[g] = {
                "group": g,
                "probability_pct": round((group_raw_weights[g] / total_w) * 100.0, 2),
                "relationships": [],
                "mrca_generations_range": [cand["mrca_generations"], cand["mrca_generations"]],
            }
        group_map[g]["relationships"].append(cand["code"])
        group_map[g]["mrca_generations_range"][0] = min(group_map[g]["mrca_generations_range"][0], cand["mrca_generations"])
        group_map[g]["mrca_generations_range"][1] = max(group_map[g]["mrca_generations_range"][1], cand["mrca_generations"])

    probability_buckets = sorted(group_map.values(), key=lambda b: -b["probability_pct"])
    half_candidates = [c for c in candidates if c["is_half"]]

    warnings: list[str] = []
    if cm > 3720.0:
        warnings.append(
            "Shared cM exceeds the Shared cM v4 Parent/Child ceiling (3720 cM); "
            "check for Identical Twin / Self-match or high-outlier Parent/Child."
        )
    elif cm >= 3400.0:
        warnings.append(
            "Shared cM >= 3400 cM is consistent with Parent/Child or Identical Twin / Self-match; "
            "check fully identical regions (FIR) to distinguish Parent/Child (0% FIR) from Identical Twin (~100% FIR)."
        )
    if 2376 <= cm <= 3488:
        warnings.append(
            "Shared cM falls in the Parent/Child vs Full Sibling overlap (2376-3488 cM); "
            "check fully identical regions (FIR) and age gap to distinguish."
        )
    if 1613 <= cm <= 2462:
        warnings.append(
            "Shared cM falls in the full-sibling vs half-sibling/grandparent/aunt-uncle overlap (1613-2462 cM); "
            "check fully identical regions (FIR / HIR) and age gap to distinguish."
        )
    if cm < 20.0:
        warnings.append(
            "Matches below 20 cM carry an elevated risk of identical-by-state (IBS) false positives; "
            "require triangulation and documentary evidence."
        )
    if avg_segment_cm is not None and avg_segment_cm < 10.0 and segments is not None and segments >= 4:
        warnings.append(
            f"Low average segment size ({avg_segment_cm} cM across {segments} segments) may indicate "
            "endogamy or multiple distant shared ancestors inflating total shared cM."
        )
    if endogamy_suspected:
        warnings.append(
            "Endogamy / pedigree collapse flagged: total shared cM may be inflated across multiple pathways; "
            "actual genealogical relationship may be 1-3 generations more distant than non-endogamous tables predict. "
            "Prioritize matches with longest segment >= 15 cM and average segment size >= 12 cM."
        )

    return {
        "shared_cm": cm,
        "segments": segments,
        "avg_segment_cm": avg_segment_cm,
        "endogamy_suspected": endogamy_suspected,
        "dataset": dataset["dataset"],
        "attribution": dataset["attribution"],
        "candidate_count": len(candidates),
        "candidates": candidates,
        "probability_buckets": probability_buckets,
        "half_relationship_candidates": half_candidates,
        "warnings": warnings,
    }


def check_xdna_inheritance(path: list[str]) -> dict[str, Any]:
    """Validate whether an X-chromosome inheritance path is biologically possible.

    Parameters
    ----------
    path:
        Ordered list of biological sexes (``"M"`` or ``"F"``) strictly ordered from
        **tester (index 0) up to ancestor (index -1)**. A male receives his single X
        chromosome strictly from his mother, so two consecutive males (``M -> M``)
        can never transmit X-DNA. ``maternal_recombination_steps`` counts hops where
        the parent (``path[i + 1]``) is female (``"F"``).

    Notes
    -----
    Every count in the answer is of the whole path, but what the answer lists is bounded: see
    ``MAX_REPORTED_BLOCKED_HOPS`` and ``MAX_PATH_STEPS_WRITTEN_OUT``. Read ``blocked_hop_count``, not
    ``len(blocked_hops)``, for how many hops were blocked; ``blocked_hops_truncated`` says whether the
    list was cut.
    """
    if not isinstance(path, list) or len(path) < 2:
        raise ValueError("path must be a list of at least 2 sex markers ('M' or 'F')")

    normalized: list[str] = []
    for idx, item in enumerate(path):
        token = str(item or "").strip().upper()
        if token in ("MALE", "M"):
            normalized.append("M")
        elif token in ("FEMALE", "F"):
            normalized.append("F")
        else:
            # The index says which item; the item itself is the caller's and is left out.
            raise ValueError(f"Invalid sex marker at index {idx} (expected 'M' or 'F')")

    blocked_hops: list[dict[str, Any]] = []
    blocked_hop_count = 0
    recombination_events = 0
    for idx in range(len(normalized) - 1):
        curr_sex = normalized[idx]
        parent_sex = normalized[idx + 1]
        if curr_sex == "M" and parent_sex == "M":
            blocked_hop_count += 1
            if len(blocked_hops) < MAX_REPORTED_BLOCKED_HOPS:  # counted first, so the cap cannot change the count
                blocked_hops.append(
                    {
                        "from_index": idx,
                        "to_index": idx + 1,
                        "transition": "M -> M",
                        "reason": "A father does not pass an X chromosome to a biological son.",
                    }
                )
        if parent_sex == "F":
            recombination_events += 1

    # Read from the count, never from the list: the list is what is shown and the count is what was found.
    possible = blocked_hop_count == 0
    written_path = (
        " -> ".join(normalized)
        if len(normalized) <= MAX_PATH_STEPS_WRITTEN_OUT
        else " -> ".join(normalized[:MAX_PATH_STEPS_WRITTEN_OUT]) + f" -> ... ({len(normalized)} entries in all)"
    )
    if possible:
        explanation = (
            f"Path {written_path} (tester -> ancestor) is biologically valid for X-DNA inheritance "
            f"(no consecutive M -> M father-to-son transfers; {recombination_events} maternal recombination step(s))."
        )
    else:
        explanation = (
            f"Path {written_path} (tester -> ancestor) cannot transmit X-DNA because it contains "
            f"{blocked_hop_count} father-to-son (M -> M) transition(s)."
        )

    return {
        "path": normalized,
        "direction": "tester_to_ancestor",
        "generations": len(normalized) - 1,
        "possible": possible,
        "blocked_hops": blocked_hops,
        "blocked_hop_count": blocked_hop_count,
        "blocked_hops_truncated": blocked_hop_count > len(blocked_hops),
        "maternal_recombination_steps": recombination_events,
        "explanation": explanation,
    }
