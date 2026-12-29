"""Find, for each scan, the part of a printed edition that transcribes the same text.

Usage: python match_edition.py <work folder> <edition .txt> [--pending]

The edition text has a form feed between pages (jpg2pdf --text writes that). Each scan's first-pass
transcript in <work>/text is matched to the edition pages sharing the most three-word phrases, and
those pages (with a neighbour either side when they also match) are saved to
<work>/printed/<image name>.txt for the checking readers. Scans with too little text or no
convincing match get no file: title cards, film targets, and often the manuscript's own index.

--pending prints, as JSON, the scans that have edition text but no checked transcript yet in
<work>/text2, in the form the check workflow takes.
"""
import collections
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from markers import for_matching

MIN_PHRASES = 60      # fewer three-word phrases than this is too little text to place
MIN_SHARE = 0.15      # share of a scan's phrases the best edition page must hold
NEIGHBOUR_SHARE = 0.06


def phrases(text):
    words = re.findall(r"[a-z0-9]+", for_matching(text).lower())
    return set(zip(words, words[1:], words[2:]))


def main(argv):
    pending = "--pending" in argv
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 2:
        print(__doc__)
        return 2
    work, edition_path = args
    with open(os.path.join(work, "manifest.json"), encoding="utf-8") as handle:
        scans = [s for s in json.load(handle)["pages"] if s.get("selected", True)]
    with open(edition_path, encoding="utf-8", errors="replace") as handle:
        edition = handle.read().split("\f")
    edition_phrases = [phrases(page) for page in edition]
    where = collections.defaultdict(set)
    for number, found in enumerate(edition_phrases):
        for phrase in found:
            where[phrase].add(number)

    out_dir = os.path.join(work, "printed")
    os.makedirs(out_dir, exist_ok=True)
    matched, unmatched, weak, best_pages = [], [], [], []
    for scan in scans:
        path = os.path.join(work, "text", scan["stem"] + ".txt")
        if not os.path.isfile(path):
            unmatched.append(scan["page"])
            continue
        with open(path, encoding="utf-8", errors="replace") as handle:
            mine = phrases(handle.read())
        votes = collections.Counter()
        for phrase in mine:
            for number in where.get(phrase, ()):
                votes[number] += 1
        if len(mine) < MIN_PHRASES or not votes:
            unmatched.append(scan["page"])
            continue
        best, hits = votes.most_common(1)[0]
        if hits / len(mine) < MIN_SHARE:
            unmatched.append(scan["page"])
            continue
        floor = max(8, NEIGHBOUR_SHARE * len(mine))
        span = [n for n in range(best - 2, best + 3) if 0 <= n < len(edition) and votes[n] >= floor]
        first, last = min(span), max(span)
        covered = len(mine & set().union(*edition_phrases[first:last + 1])) / len(mine)
        with open(os.path.join(out_dir, scan["stem"] + ".txt"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(f"----- printed edition, page {n + 1} of its PDF -----\n{edition[n].strip()}"
                                   for n in range(first, last + 1)) + "\n")
        matched.append(scan)
        best_pages.append(best + 1)
        if covered < 0.5:
            weak.append(scan["page"])

    if pending:
        todo = [{"page": s["page"], "stem": s["stem"], "tiles": s["tiles"], "layout": s["layout"]}
                for s in matched if not os.path.isfile(os.path.join(work, "text2", s["stem"] + ".txt"))]
        print(json.dumps(todo, separators=(",", ":")))
        return 0
    in_order = sum(1 for a, b in zip(best_pages, best_pages[1:]) if b >= a)
    print(f"{len(matched)} of {len(scans)} scans matched to the edition")
    if matched:
        print(f"edition PDF pages {min(best_pages)}-{max(best_pages)}; "
              f"{in_order} of {max(len(best_pages) - 1, 0)} steps run forward")
    print(f"no match (kept as first pass): scans {unmatched or 'none'}")
    print(f"weak match, under half the phrases found (often index pages): scans {weak or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
