"""Check a transcript's uncertain readings ([?]) against a printed transcription of the same text.

Usage: python crosscheck.py <work folder with manifest.json and text/> <printed book .txt> <output .csv>

For each word marked [?], finds the same spot in the printed text by its neighbouring words and
records what the printed text has there. The printed text is itself OCR of print, so a differing
reading is a suggestion to look at, not a correction to apply blindly.
"""
import csv
import json
import os
import re
import sys
from collections import Counter, defaultdict
from difflib import SequenceMatcher

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from markers import without_unreadability

WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’]*")
CONTEXT = 5       # words taken on each side of the uncertain word
MIN_SHARE = 0.6   # share of context words that must match to accept a location


def tokens(text):
    """[(word, is_uncertain)] in order."""
    out = []
    text = re.sub(r"[ \t.,;:]+\[\?\]", "[?]", without_unreadability(text))
    for match in WORD.finditer(text):
        out.append((match.group(0), text[match.end():match.end() + 3] == "[?]"))
    return out


def main(work, printed_path, out_path):
    with open(os.path.join(work, "manifest.json"), encoding="utf-8") as handle:
        manifest = json.load(handle)
    pages = manifest["pages"] if isinstance(manifest, dict) else manifest
    with open(printed_path, encoding="utf-8", errors="replace") as handle:
        printed_pages = [[w for w, _ in tokens(p)] for p in handle.read().split("\f")]
    printed, page_of = [], []
    for number, words in enumerate(printed_pages, 1):
        printed.extend(w.lower() for w in words)
        page_of.extend([number] * len(words))
    originals = [w for words in printed_pages for w in words]
    positions = defaultdict(list)
    for i, word in enumerate(printed):
        positions[word].append(i)

    rows, tally = [], Counter()
    last_hit = None
    for entry in pages:
        path = os.path.join(work, "text", entry["stem"] + ".txt")
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="replace") as handle:
            toks = tokens(handle.read())
        lowered = [w.lower() for w, _ in toks]
        for i, (word, uncertain) in enumerate(toks):
            if not uncertain:
                continue
            left = [(k - i, lowered[k]) for k in range(max(0, i - CONTEXT), i) if not toks[k][1]]
            right = [(k - i, lowered[k]) for k in range(i + 1, min(len(toks), i + 1 + CONTEXT)) if not toks[k][1]]
            context = left + right
            votes = Counter()
            for offset, neighbour in context:
                for p in positions.get(neighbour, ()):
                    for slack in (-1, 0, 1):  # the printed text may split or join a word nearby
                        votes[p - offset + slack] += 1 if slack == 0 else 0.5
            best, status, reading = None, "not located", ""
            if votes and context:
                top = max(votes.values())
                candidates = [p for p, v in votes.items() if v == top and 0 <= p < len(printed)]
                # Prefer the candidate nearest the previous hit: the two texts run in the same order.
                if candidates and top / len(context) >= MIN_SHARE:
                    best = min(candidates, key=lambda p: abs(p - last_hit) if last_hit is not None else 0)
            if best is not None:
                last_hit = best
                # Case headings are laid out differently in print ("against X Deft In Debt"), so the
                # counterpart may sit a few words either side: take the most similar word nearby.
                window = range(max(0, best - 4), min(len(printed), best + 5))
                def likeness(p):  # a much shorter word ("In" for "Gravin") is never the counterpart
                    if len(printed[p]) < 0.6 * len(word):
                        return 0.0
                    return SequenceMatcher(None, printed[p], word.lower()).ratio()
                closest = max(window, key=lambda p: (likeness(p), -abs(p - best)))
                similarity = likeness(closest)
                reading = originals[closest]
                if printed[closest] == word.lower():
                    status = "agrees"
                elif similarity >= 0.45:
                    status = "differs"
                else:
                    status, reading = "no counterpart", originals[best]
            tally[status] += 1
            snippet = " ".join(w + ("[?]" if u else "") for w, u in toks[max(0, i - 4):i + 5])
            rows.append([entry["page"], entry["stem"], word, reading, status,
                         page_of[best] if best is not None else "", snippet,
                         " ".join(originals[max(0, best - 4):best + 5]) if best is not None else ""])

    with open(out_path, "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["scan", "image", "transcript reading", "printed reading", "result",
                         "printed PDF page", "transcript context", "printed context"])
        writer.writerows(rows)
    print(f"{len(rows)} uncertain readings: " + ", ".join(f"{n} {s}" for s, n in tally.most_common()))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
