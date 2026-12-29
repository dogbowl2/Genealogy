"""Assemble the final transcripts and look for names spelled more than one way.

Usage: python finalise.py <work folder> [--replace OLD=NEW ...]

Writes <work>/text-final: the checked transcript from <work>/text2 where there is one, otherwise the
first-pass transcript from <work>/text. Reports word and [?] counts before and after, flags checked
transcripts whose size changed suspiciously, and lists pairs of similar capitalised words that
both occur several times: independent readers often spell one person two ways, which defeats
searching. The pairs are candidates only; two real names can be similar.

--replace OLD=NEW replaces whole words or phrases in text-final after assembling (case-sensitive).
A match is not part of a longer word: letters, digits and apostrophes count as word characters, so
OLD may begin or end with other punctuation. Pass it again on every later run, because text-final
is rebuilt each time.
"""
import collections
import difflib
import json
import os
import re
import sys

MARK = "===RIGHT PAGE==="
# A neighbouring letter, digit or apostrophe means the match is inside a longer word.
_WORDISH = r"[\w'’]"


def replace_whole(text, old, new):
    """Replace whole-word or whole-phrase occurrences of old with new. Returns (text, count)."""
    pattern = re.compile(r"(?<!" + _WORDISH + r")" + re.escape(old) + r"(?!" + _WORDISH + r")")
    return pattern.subn(new, text)


def main(argv):
    replacements, args, it = [], [], iter(argv)
    for a in it:
        if a == "--replace":
            old, _, new = next(it, "").partition("=")
            if not old or not new:
                print("--replace needs OLD=NEW")
                return 2
            replacements.append((old, new))
        else:
            args.append(a)
    if len(args) != 1:
        print(__doc__)
        return 2
    work = args[0]
    with open(os.path.join(work, "manifest.json"), encoding="utf-8") as handle:
        scans = json.load(handle)["pages"]
    out_dir = os.path.join(work, "text-final")
    os.makedirs(out_dir, exist_ok=True)
    before = after = marks_before = marks_after = checked = 0
    odd, missing = [], []
    names = collections.Counter()
    replaced = collections.Counter()
    for scan in scans:
        first_path = os.path.join(work, "text", scan["stem"] + ".txt")
        if not os.path.isfile(first_path):
            missing.append(scan["page"])
            continue
        with open(first_path, encoding="utf-8", errors="replace") as handle:
            first = handle.read()
        final = first
        second_path = os.path.join(work, "text2", scan["stem"] + ".txt")
        if os.path.isfile(second_path):
            with open(second_path, encoding="utf-8", errors="replace") as handle:
                final = handle.read()
            checked += 1
            a, b = len(first.split()), len(final.split())
            if b < 0.85 * a or b > 1.2 * a + 15 or (MARK in first and MARK not in final):
                odd.append(scan["page"])
        for old, new in replacements:
            final, count = replace_whole(final, old, new)
            replaced[old] += count
        with open(os.path.join(out_dir, scan["stem"] + ".txt"), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(final)
        before += len(first.split()); after += len(final.split())
        marks_before += first.count("[?]"); marks_after += final.count("[?]")
        names.update(re.findall(r"\b[A-Z][a-z]{4,}\b", final))
    print(f"{len(scans) - len(missing)} transcripts in text-final, {checked} of them checked")
    print(f"words {before} -> {after}; uncertain [?] {marks_before} -> {marks_after}")
    if missing:
        print(f"no transcript at all for scans {missing}")
    if odd:
        print(f"checked transcript much shorter/longer or lost its page separator, look at scans {odd}")
    for old, count in replaced.items():
        print(f"replaced {old!r}: {count}")
    common = [n for n, c in names.items() if c >= 3]
    pairs = []
    for i, a in enumerate(common):
        for b in common[i + 1:]:
            if a + 's' == b or b + 's' == a:
                continue  # singular and plural, not a spelling variant
            if a[0] == b[0] and abs(len(a) - len(b)) <= 1 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.84:
                pairs.append((min(names[a], names[b]), a, b))
    if pairs:
        print("similar words that may be one name spelled two ways (count each):")
        for _, a, b in sorted(pairs, reverse=True)[:40]:
            print(f"  {a} {names[a]} / {b} {names[b]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
