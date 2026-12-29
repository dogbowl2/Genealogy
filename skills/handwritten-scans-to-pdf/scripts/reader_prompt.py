"""Build one reader's prompt from a prepare.py work folder.

Usage:
    python reader_prompt.py <work folder> --context TEXT [--mode transcribe|check]
                            [--edition TEXT] [--stem STEM | --page N | --pending]
                            [--write] [--check-first]
                            [--for-subagent | --for-self | --return-json]

The transcription rules live in assets/transcription-rules.md, including the
short old-handwriting notes and the ban on generative retouching of scans.
This script turns those rules and the scan's own paths into the prompt a
reader follows, so the generic reading paths and any later change stay in one
place.

--write saves each prompt under <work>/prompts (transcribe) or <work>/prompts2
(check). --pending prints JSON for scans that still need a transcript.
--check-first applies the same first-scan stop as the Copilot workflow: empty
text, or a hinted scan whose transcript has under a tenth of the hint's words.

Needs only the Python standard library.
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def load_manifest(work: str) -> list[dict]:
    with open(os.path.join(work, "manifest.json"), encoding="utf-8") as handle:
        return json.load(handle)["pages"]


def transcript_path(work: str, stem: str, mode: str) -> str:
    folder = "text2" if mode == "check" else "text"
    return os.path.join(work, folder, stem + ".txt")


def pending_scans(work: str, mode: str, pages: set[int] | None = None) -> list[dict]:
    pending = []
    for entry in load_manifest(work):
        if pages is not None and entry["page"] not in pages:
            continue
        if entry.get("selected", True) is False:
            continue
        if mode == "check":
            printed = os.path.join(work, "printed", entry["stem"] + ".txt")
            first = os.path.join(work, "text", entry["stem"] + ".txt")
            if not (os.path.isfile(printed) and os.path.isfile(first)):
                continue
        if not os.path.isfile(transcript_path(work, entry["stem"], mode)):
            pending.append(entry)
    return pending


def find_scan(work: str, stem: str | None, page: int | None) -> dict:
    for entry in load_manifest(work):
        if stem is not None and entry["stem"] == stem:
            return entry
        if page is not None and entry["page"] == page:
            return entry
    raise SystemExit("No matching scan in the manifest")


def sep_for(work: str) -> str:
    return "/" if "/" in work and "\\" not in work else "\\"


def join(work: str, *parts: str) -> str:
    return sep_for(work).join([work.rstrip("\\/"), *parts])


def tile_list(work: str, entry: dict) -> str:
    return "\n".join(f"- {join(work, 'tiles', entry['stem'], tile)}" for tile in entry["tiles"])


def layout_block(entry: dict, mode: str) -> str:
    if entry.get("layout") == "spread":
        if mode == "check":
            return (
                "The sections are, in order: left page top, left page bottom, right page top, "
                "right page bottom; neighbouring sections overlap. File layout: the left page's "
                "lines, then a line containing only ===RIGHT PAGE===, then the right page's lines. "
                "If the left page is blank, the file starts with the ===RIGHT PAGE=== line."
            )
        return (
            "The sections are, in order: left page top, left page bottom, right page top, right page bottom. "
            "Neighbouring sections overlap by a few lines and by a strip at the gutter.\n"
            "Reading order: the whole left page top to bottom, then the whole right page. Text of the opposite "
            "page that shows at a section's gutter edge belongs to that other page only.\n"
            "File layout: the left page's lines, then a line containing only ===RIGHT PAGE===, then the right "
            "page's lines. If the frame turns out to show a single page or card, write its lines with no separator."
        )
    if mode == "check":
        return (
            "The sections are horizontal bands of one page, top to bottom; neighbouring bands overlap. "
            "File layout: the page's lines only, with no separator line."
        )
    return (
        "The sections are horizontal bands of one page, top to bottom; neighbouring bands overlap by a few lines.\n"
        "Reading order: top to bottom; where the page has columns, the whole left column first.\n"
        "File layout: the page's lines only, with no separator line."
    )


HANDWRITING = """Old handwriting (recognition only; keep spelling and abbreviations as written; do not expand, modernise or annotate):
- Long s: a tall stroke like f, sometimes with a short left tick, is s. Write ordinary s. Two long s letters are ss.
- Doubled ff at the start of a word or name often stands for capital F (ffrancis). Read it as that capital. Keep the letters as written.
- Raised letters usually mark an abbreviation (ye, yt, wm). ye, yt, ym and yn are often thorn forms of the, that, them and then. Keep the abbreviation as written.
- 7ber, 8ber, 9ber and Xber are September, October, November and December. Keep the form on the page.
- Capitals: T has a full crossbar; I and J often share one form. L and S can both be tall curves. F and T both have a top bar; F usually has a second bar lower down.
- Count minims: i has one, n and u have two, m has three. u is usually rounded at the bottom.
- Figures 1/7, 4/9 and 5/6 are often close. Read the strokes."""

IMAGES = """Read the section images as they are. Do not upscale, restore, inpaint or retouch them with generative tools: those can invent strokes and digits. Cropping, rotating, straightening and contrast adjustments are allowed when they leave the writing itself unchanged. Do not replace a section with a generated image."""


def hint_block(work: str, entry: dict) -> str:
    if not entry.get("hint"):
        return ""
    hint = join(work, "hints", entry["stem"] + ".txt")
    return f"""
A machine transcript of this scan exists. Use it as a second opinion, in this order:
1. Read all the image sections and settle your own reading of the whole scan first.
2. Only then read this file: {hint}
3. Where it differs from your reading, look at that place in the image again and keep whichever the handwriting supports. Give most attention to names, places and figures, and to words you were unsure of.
What to know about it: it was made by handwriting-recognition software and has many errors, often turning a name into a different plausible word, so it is never the authority; the image is. It is one long line with no line breaks, both pages of an open book run together, and it may skip marginal notes or whole passages. It may begin with a page number and end with navigation text such as "Missing to Page 18", which is not on the page. A run of dashes stands for a gap or a ruled leader.
It also tends to modernise: it writes "till" where the clerk wrote "tile" and expands or alters abbreviations. Never let it change your spelling or abbreviation of an ordinary word as written; it is useful for which name or figure is meant, not for how a word is spelled.
Do not take from it any word you cannot see in the image, do not follow its line breaks or order, and do not drop text of yours because it lacks it. Where it agrees with your reading of a doubtful name or figure, that is a reason to leave off the [?].
"""


def save_instructions(output: str, writer: str) -> str:
    if writer == "json":
        return (
            "Do not create or write any files. As soon as you have finished reading, give your "
            "final answer as JSON with:\n"
            "- text: the whole transcription as plain text, lines separated by newline characters, "
            "in the file layout described above (it is saved to a file for you)\n"
            "- note: an empty string \"\" if nothing was unusual, or a brief note if something was unusual"
        )
    if writer == "self":
        who = "Write the finished transcription yourself"
    else:
        who = "Write the finished transcription"
    return (
        f"{who} as UTF-8 to this path, with Unix newlines and a trailing newline:\n"
        f"{output}\n"
        "Return only a one-line status and any unusual note. Do not return the transcription itself."
    )


def transcribe_prompt(work: str, entry: dict, context: str, writer: str) -> str:
    output = transcript_path(work, entry["stem"], "transcribe")
    hint = hint_block(work, entry)
    sources = "these images" + (" and the one machine transcript named above" if hint else "")
    unusual = "single page, blank, damage, unreadable area"
    if hint:
        unusual += "; and how many readings the machine transcript made you change"
    write_rule = ("do not create or write any files."
                  if writer == "json"
                  else "do not create or write any files other than the transcript named below.")
    return f"""Transcribe handwritten text from image sections of one scan and save it to a file.

About the material: {context}
A few scans may be title cards, indexes, film leaders or blank.

{HANDWRITING}

{IMAGES}

Open and inspect these image files with your image-viewing capability, in this order:
{tile_list(work, entry)}

{layout_block(entry, "transcribe")}
{hint}
Rules:
- Work only from {sources}. Do not read or list any other file or folder, do not search the web, and {write_rule}
- Transcribe diplomatically: keep original spelling, capitalisation and abbreviations; include numbers, column figures, page numbers and marginal notes (put a marginal note at the start of the line it sits beside). One manuscript line per output line.
- Do not repeat lines that appear in two overlapping sections.
- Give your single best reading of every word. Put [?] directly after a name or figure only when you are genuinely unsure of it. Use [illegible] where writing is present but cannot be read (torn, faded, covered, washed out, or struck through and unreadable). Use [struck through: ...] for text that is struck through but still readable, putting the struck reading inside. Keep [?] for uncertain readings. No other brackets of your own, no underscores for dash leaders, no commentary.
- Do not invent text. Where part of a page is covered, torn or washed out, transcribe what is visible and mark the unread part with [illegible]. If the scan has no writing, the file holds the single line [blank].

{save_instructions(output, writer)}
{"If something was unusual (" + unusual + "), say so in the note." if writer == "json" else "If something was unusual (" + unusual + "), say so in that one-line note."}
"""


def check_prompt(work: str, entry: dict, context: str, edition: str, writer: str) -> str:
    output = transcript_path(work, entry["stem"], "check")
    first = join(work, "text", entry["stem"] + ".txt")
    printed = join(work, "printed", entry["stem"] + ".txt")
    return f"""Produce the most accurate transcription you can of one scan of handwriting. You have three sources.

About the material: {context}

{HANDWRITING}

{IMAGES}

1. The page images, which are the authority. Open and inspect these image files with your image-viewing capability, in this order:
{tile_list(work, entry)}
{layout_block(entry, "check")}

2. A first transcription made from these same images, line by line (read this file):
{first}
It is mostly right, but some surnames, place names and figures are misread, including some it shows no doubt about. [?] marks words its reader was unsure of, [illegible] marks writing that could not be read, and [struck through: ...] marks struck-through text that could still be read.

3. A printed edition's text for this stretch (read this file; it covers more than this scan, so find the part that matches):
{printed}
About the edition: {edition}
Its editor worked from the manuscript and knows the names, so it is usually right about them. But it reached you through OCR of the printed page, which sometimes drops superscript letters, confuses similar letters (rn/m, c/e, u/n) or joins words. It may also modernise abbreviations, add editorial notes in square brackets, lay out headings differently, and break lines differently.

Method: go through the first transcription line by line against the images. Wherever it and the edition differ in a word, name or figure, look at that word in the image and decide.
- If the image supports the edition's reading, or cannot decide between them, use the edition's reading, unless the edition's form looks like an OCR slip.
- If the image clearly shows something else, keep what the image shows.
- Also fix anything else you see is wrong, and add any line or marginal note the first transcription missed.
- Keep the manuscript's own spelling, capitalisation and abbreviations as written. Do not import the edition's bracketed notes, line breaks or layout.
- Do not add text that is not visible in this scan, even if the edition has it: the edition runs on to other pages. Keep [illegible] where writing is still unreadable, and [struck through: ...] where struck-through text can still be read. If a previously illegible passage can now be read, replace the marker with the reading.

Output format, same as the first transcription: one manuscript line per line, marginal notes at the start of the line they sit beside. Put [?] directly after a word only if you are still genuinely unsure after consulting both sources; remove the marker from words the sources have settled. Use [illegible] and [struck through: ...] as in the first transcription. No other brackets of your own and no commentary. A scan with no writing is the single line [blank].

Work only from the files named above; do not read or list anything else, do not search the web, and {"do not create or write any files." if writer == "json" else "do not create or write any files other than the transcript named below."}

{save_instructions(output, writer) if writer != "json" else '''As soon as you have finished, give your final answer as JSON with:
- text: the whole corrected transcription as plain text, lines separated by newline characters, in the output format above (it is saved to a file for you)
- words_changed: how many words you changed from the first transcription
- printed_overruled: in how many disagreements you kept a reading against the edition because the image clearly contradicted it
- uncertain_left: how many [?] markers remain
- note: an empty string "" if nothing was unusual, or a brief note if something was unusual (name any word that recurs and where you chose between two spellings of a name).'''}
{"" if writer == "json" else "In that one-line note, give words_changed, printed_overruled and uncertain_left, and name any word that recurs and where you chose between two spellings of a name."}
"""


def prompt_for(work: str, entry: dict, mode: str, context: str, edition: str, writer: str) -> str:
    if mode == "check":
        if not edition.strip():
            raise SystemExit("--edition is required for --mode check")
        return check_prompt(work, entry, context, edition, writer)
    return transcribe_prompt(work, entry, context, writer)


def prompt_dir(work: str, mode: str) -> str:
    return os.path.join(work, "prompts2" if mode == "check" else "prompts")


def word_count(path: str) -> int:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return len(handle.read().split())
    except OSError:
        return 0


def check_first(work: str, entry: dict) -> str:
    path = transcript_path(work, entry["stem"], "transcribe")
    if not os.path.isfile(path):
        return f"no text came back for page {entry['page']}."
    with open(path, encoding="utf-8", errors="replace") as handle:
        text = handle.read().strip()
    if not text:
        return f"no text came back for page {entry['page']}."
    if not entry.get("hint"):
        return ""
    hinted = word_count(os.path.join(work, "hints", entry["stem"] + ".txt"))
    read = len(text.split())
    # No good page has come near this: 607 finished pages all had over a tenth of their hint's words.
    if hinted < 100 or read * 10 >= hinted:
        return ""
    rejected = path + ".rejected"
    os.replace(path, rejected)
    return (f"only {read} words came back where the machine transcript has {hinted} "
            f"(kept as {entry['stem']}.txt.rejected).")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("work")
    parser.add_argument("--context", default="")
    parser.add_argument("--edition", default="")
    parser.add_argument("--mode", choices=("transcribe", "check"), default="transcribe")
    parser.add_argument("--stem")
    parser.add_argument("--page", type=int)
    parser.add_argument("--pending", action="store_true")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--check-first", action="store_true")
    writer = parser.add_mutually_exclusive_group()
    writer.add_argument("--for-subagent", action="store_true")
    writer.add_argument("--for-self", action="store_true")
    writer.add_argument("--return-json", action="store_true",
                        help="Copilot workflow prompts: return JSON; the workflow saves the file")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    work = os.path.abspath(args.work)
    writer = "json" if args.return_json else "self" if args.for_self else "subagent"
    if args.check_first:
        pending_or_done = [e for e in load_manifest(work) if e.get("selected", True) is not False]
        if args.stem or args.page is not None:
            entry = find_scan(work, args.stem, args.page)
        else:
            done = [e for e in pending_or_done if os.path.isfile(transcript_path(work, e["stem"], "transcribe"))]
            if not done:
                print("no finished transcript to check", file=sys.stderr)
                return 1
            entry = done[0]
        problem = check_first(work, entry)
        if problem:
            print(problem, file=sys.stderr)
            return 1
        print(f"first scan ok: page {entry['page']}")
        return 0

    if not args.context.strip():
        print("--context is required", file=sys.stderr)
        return 2

    if args.pending or args.write:
        scans = pending_scans(work, args.mode)
        if args.stem or args.page is not None:
            scans = [find_scan(work, args.stem, args.page)]
    elif args.stem or args.page is not None:
        scans = [find_scan(work, args.stem, args.page)]
    else:
        print("give --stem, --page, --pending or --write", file=sys.stderr)
        return 2

    if args.write:
        folder = prompt_dir(work, args.mode)
        os.makedirs(folder, exist_ok=True)
        written = []
        for entry in scans:
            path = os.path.join(folder, entry["stem"] + ".txt")
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(prompt_for(work, entry, args.mode, args.context.strip(), args.edition, writer))
            written.append({"page": entry["page"], "stem": entry["stem"], "prompt": path,
                            "output": transcript_path(work, entry["stem"], args.mode),
                            "hint": bool(entry.get("hint"))})
        print(json.dumps(written, separators=(",", ":")))
        return 0

    if args.pending:
        print(json.dumps([{"page": e["page"], "stem": e["stem"], "tiles": e["tiles"],
                           "layout": e["layout"], **({"hint": True} if e.get("hint") else {})}
                          for e in scans], separators=(",", ":")))
        return 0

    sys.stdout.write(prompt_for(work, scans[0], args.mode, args.context.strip(), args.edition, writer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
