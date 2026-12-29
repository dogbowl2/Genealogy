"""Report on the transcripts in a work folder made by prepare.py.

Usage:
    python status.py <work folder>            summary for a person
    python status.py <work folder> --pending  JSON list of scans still without a transcript,
                                              ready to pass as the transcription workflow's scans

Needs only the Python standard library.
"""
from __future__ import annotations

import json
import os
import sys


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    work = sys.argv[1]
    with open(os.path.join(work, "manifest.json"), encoding="utf-8") as handle:
        listed = json.load(handle)["pages"]
    # prepare.py --pages lists the other scans with "selected": false and no sections; they are not read
    pages = [e for e in listed if e.get("selected", True)]

    def transcript(entry):
        return os.path.join(work, "text", entry["stem"] + ".txt")

    pending = [e for e in pages if not os.path.isfile(transcript(e))]
    if "--pending" in sys.argv[2:]:
        print(json.dumps([{"page": e["page"], "stem": e["stem"], "tiles": e["tiles"], "layout": e["layout"],
                           **({"hint": True} if e.get("hint") else {})}
                          for e in pending], separators=(",", ":")))
        return 0

    words = uncertain = 0
    blank, short = [], []
    for entry in pages:
        if entry in pending:
            continue
        with open(transcript(entry), encoding="utf-8", errors="replace") as handle:
            text = handle.read()
        count = len(text.replace("===RIGHT PAGE===", " ").split())
        words += count
        uncertain += text.count("[?]")
        if text.strip().lower() in ("", "[blank]"):
            blank.append(entry["page"])
        elif count < 40:
            short.append(entry["page"])
    done = len(pages) - len(pending)
    print(f"transcripts: {done} of {len(pages)} scans"
          + (f" selected ({len(listed)} in the folder)" if len(pages) < len(listed) else ""))
    print(f"words: {words}; readings marked uncertain [?]: {uncertain}")
    if pending:
        print("no transcript yet for pages: " + ", ".join(str(e["page"]) for e in pending))
    if blank:
        print("blank pages: " + ", ".join(map(str, blank)))
    if short:
        print("pages with under 40 words (title cards, indexes, damage; worth a glance): " + ", ".join(map(str, short)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
