"""Score transcriptions against a reference transcription of the same page.

Usage: python score.py <reference.txt> <candidate.txt> [<candidate.txt> ...]

Prints, for each candidate, the share of the reference's words it contains (order ignored) and the
character error rate (edit distance over reference length, order-sensitive). Case, punctuation and
markers such as [?], [illegible], [struck through: ...] and ===RIGHT PAGE=== are ignored.
Struck-through wording still counts. A reference made by a person or another program has its own
mistakes, so look at the disagreements, not only the numbers.
"""
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from markers import for_matching


def words(text):
    return re.findall(r"[a-z0-9]+", for_matching(text).lower())


def edit_distance(a, b):
    previous = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        current = [i]
        for j, y in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j - 1] + (x != y)))
        previous = current
    return previous[-1]


def main():
    if len(sys.argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    with open(sys.argv[1], encoding="utf-8", errors="replace") as handle:
        reference = words(handle.read())
    if not reference:
        print("The reference has no words.", file=sys.stderr)
        return 1
    for path in sys.argv[2:]:
        with open(path, encoding="utf-8", errors="replace") as handle:
            candidate = words(handle.read())
        have, want = Counter(candidate), Counter(reference)
        found = sum(min(count, have[word]) for word, count in want.items())
        errors = edit_distance(" ".join(candidate), " ".join(reference)) / len(" ".join(reference))
        print(f"{path}: {len(candidate)} words; reference words found {100 * found / len(reference):.1f}%; "
              f"character error {100 * errors:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
