"""Cut each scan in a folder into overlapping sections a vision model can read at full detail.

Usage:
    python prepare.py <scan folder> <work folder> [--order name|created|modified]
                      [--layout auto|spread|single] [--hints <folder>|none] [--pages <list or file>]

Writes <work>/tiles/<image name>/<section>.jpg, <work>/manifest.json and an empty <work>/text/
folder for the transcripts. Prints a summary, including byte-identical duplicate scans.

Hints: a machine transcript that came with a scan (FamilySearch's full text, downloaded as
<image name>.txt beside the image) is copied to <work>/hints/<image name>.txt and noted in the
manifest, for the readers to consult after reading the image. They are looked for in the scan
folder unless --hints names another folder; --hints none ignores them. A hint is matched by the
image's name, or failing that by the name without its image number and anything before it
("0499-ABCD.jpg" takes "0221-ABCD.txt"; "film__0009-3QS7-89GF-Y5RZ.jpg" takes
"film__0007-3QS7-89GF-Y5RZ.txt") when exactly one file, or several identical copies, fit.

Subset: --pages cuts sections only for the listed scans, for when only some will be read. Give
page numbers and ranges ("12,40-42,97"), or a file holding them and/or image file names, one or
more per line. Page numbers are positions in the whole folder in the chosen --order. Every scan
still goes into the manifest with its whole-folder page number (and its hint is still copied);
the others are marked "selected": false, without sections, and are not pending for the readers.
Re-run with a new --pages list to change the selection; sections already cut are kept.

Layouts:
    spread  an open book, two facing pages: four sections (each page's top and bottom half)
    single  one page or card: horizontal bands, full width
    auto    spread when the page area is wider than tall, else single

Run it with a Python that has Pillow (the jpg2pdf tool's .venv has it). Re-running keeps sections
that already show the whole page, so it is safe after adding scans. Sections cut smaller than the
page (older versions lost lines at dark page feet) are cut again, unless the scan already has a
transcript: then the sections its reader saw are kept and the page is listed. Transcripts are never
changed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

from PIL import Image
from scan_order import ordered

OVERLAP = 0.05          # each side of a split, as a fraction of the page area
MAX_BAND_ASPECT = 0.85  # a single page's bands are at most this tall relative to their width
TEXTURE = 0.10          # share of a row that must vary for it to be paper or writing, not film
TEXTURE_GAP = 5         # reduced rows without texture that may lie inside a page


def find_hints(folder: str, stems: list[str]) -> dict[str, str]:
    """{image stem: path of the hint transcript for it} for the stems that have one."""
    def identity(stem: str) -> str:
        # a trailing FamilySearch image ID ("3QS7-L9P6-5HK1") wins, so prefixes that hold a film
        # number ("FamilySearch-M9DX-269_M9DX-269__0015-") cannot be mistaken for the image number
        fs_id = re.search(r"(?<![0-9A-Za-z])[0-9A-Za-z]{4}(?:-[0-9A-Za-z]{3,4}){2}$", stem)
        if fs_id and re.search(r"[A-Za-z]", fs_id.group()):
            return fs_id.group().upper()
        # otherwise drop the image number and any prefix before it ("M9XH-335__0001-")
        ident = re.sub(r"^(?:.*?[-_ ])?\d+[-_ ]+", "", stem)
        while re.match(r"\d+[-_ ]+.", ident):
            ident = re.sub(r"^\d+[-_ ]+", "", ident)
        return ident.upper()

    texts = {os.path.splitext(n)[0]: os.path.join(folder, n) for n in os.listdir(folder)
             if n.lower().endswith(".txt") and os.path.isfile(os.path.join(folder, n))}
    by_identity: dict[str, list[str]] = {}
    for stem, path in texts.items():
        by_identity.setdefault(identity(stem), []).append(path)
    found = {}
    for stem in stems:
        if stem in texts:
            found[stem] = texts[stem]
        elif identity(stem) and identity(stem) != stem.upper():
            candidates = sorted(by_identity.get(identity(stem), []))
            contents = set()
            for path in candidates:
                with open(path, "rb") as handle:
                    contents.add(handle.read())
            if len(contents) == 1:  # one file, or several copies of the same one
                found[stem] = candidates[0]
    return found


def copy_hint(source: str, target: str) -> bool:
    """Copies a hint as UTF-8 text; False (and nothing written) when it is empty or not UTF-8."""
    try:
        with open(source, encoding="utf-8-sig") as handle:
            text = " ".join(handle.read().split())
    except (UnicodeDecodeError, OSError):
        return False
    if not text:
        return False
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text + "\n")
    return True


def page_rows(px, w: int, h: int, first: int, last: int):
    """Extends the rows first..last over the dark top and foot of the page. Shadowed paper can be as
    dark as film, but paper and ink vary from point to point where film is flat."""
    def textured(y):
        return sum(1 for x in range(2, w) if abs(px[x, y] - px[x - 2, y]) >= 3) >= TEXTURE * w

    def reach(edge, step):
        y = edge
        while 0 <= y + step < h and abs(y + step - edge) <= TEXTURE_GAP + 1:
            y += step
            if textured(y):
                edge = y
        return edge

    return reach(first, -1), reach(last, 1)


def analyse(gray: Image.Image):
    """(page area box, gutter x or None, whether it is wider than tall). Works on mid-tones, so black
    film edges and a pure white surround are both left out, then takes in the page's dark top and
    foot; falls back to the whole image when that finds nothing sensible."""
    small = gray.resize((max(1, gray.width // 8), max(1, gray.height // 8)))
    w, h = small.size
    px = small.load()
    cols = [sum(1 for y in range(h) if 70 <= px[x, y] <= 245) / h for x in range(w)]
    rows = [sum(1 for x in range(w) if 70 <= px[x, y] <= 245) / w for y in range(h)]
    xs = [i for i, f in enumerate(cols) if f > 0.3]
    ys = [i for i, f in enumerate(rows) if f > 0.3]
    if not xs or not ys or (xs[-1] - xs[0]) < w * 0.3 or (ys[-1] - ys[0]) < h * 0.3:
        return (0, 0, gray.width, gray.height), None, gray.width > 1.05 * gray.height
    pad_x, pad_y = int(gray.width * 0.01), int(gray.height * 0.01)

    def area(top, bottom):
        return (max(0, xs[0] * 8 - pad_x), max(0, top * 8 - pad_y),
                min(gray.width, (xs[-1] + 1) * 8 + pad_x), min(gray.height, (bottom + 1) * 8 + pad_y))

    # The shape and the gutter come from the well-lit rows, so a dark foot cannot change either.
    x0, y0, x1, y1 = area(ys[0], ys[-1])
    wide = x1 - x0 > 1.05 * (y1 - y0)
    box = area(*page_rows(px, w, h, ys[0], ys[-1]))
    # Gutter: the darkest column in the middle fifth, when it is clearly darker than the pages.
    means = [sum(px[x, y] for y in range(ys[0], ys[-1] + 1)) / (ys[-1] - ys[0] + 1) for x in range(w)]
    lo = xs[0] + int((xs[-1] - xs[0]) * 0.40)
    hi = xs[0] + int((xs[-1] - xs[0]) * 0.60)
    gutter = None
    if hi > lo:
        darkest = min(range(lo, hi), key=lambda i: means[i])
        typical = sorted(means[xs[0]:xs[-1] + 1])[(xs[-1] - xs[0]) // 2]
        if means[darkest] < 0.6 * typical:
            gutter = darkest * 8
    return box, gutter, wide


def sections(gray: Image.Image, layout: str):
    """(layout used, {section name: crop box})."""
    (x0, y0, x1, y1), gutter, wide = analyse(gray)
    width, height = x1 - x0, y1 - y0
    if layout == "auto":
        # A landscape image is almost always an open book, even when its gutter is too faint to
        # find (then the middle is used). A landscape single page needs --layout single.
        layout = "spread" if wide else "single"
    oy = int(height * OVERLAP)
    if layout == "spread":
        gx = gutter if gutter is not None else (x0 + x1) // 2
        ox = int(width * OVERLAP)
        my = (y0 + y1) // 2
        return layout, {
            "1-left-top": (x0, y0, gx + ox, my + oy),
            "2-left-bottom": (x0, my - oy, gx + ox, y1),
            "3-right-top": (gx - ox, y0, x1, my + oy),
            "4-right-bottom": (gx - ox, my - oy, x1, y1),
        }
    bands = max(1, -(-height // max(1, int(width * MAX_BAND_ASPECT))))  # ceiling division
    step = height / bands
    boxes = {}
    for k in range(bands):
        top = y0 if k == 0 else int(y0 + k * step) - oy
        bottom = y1 if k == bands - 1 else int(y0 + (k + 1) * step) + oy
        boxes[f"{k + 1}-band"] = (x0, top, x1, bottom)
    return layout, boxes


def previous_sections(work: str) -> dict[tuple[str, tuple], dict]:
    """{(image name, image size): manifest entry} for the scans an earlier run cut."""
    path = os.path.join(work, "manifest.json")
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8-sig") as handle:
        pages = json.load(handle)["pages"]
    return {(e["file"], tuple(e["size"])): e for e in pages if e.get("boxes")}


def shows(folder: str, label: str, box) -> bool:
    """Whether the section image on disk has this crop box's size."""
    try:
        with Image.open(os.path.join(folder, label + ".jpg")) as image:
            return image.size == (box[2] - box[0], box[3] - box[1])
    except OSError:
        return False


def extent(boxes: dict):
    left, top, right, bottom = zip(*boxes.values())
    return min(left), min(top), max(right), max(bottom)


def reconcile(folder: str, before: dict | None, layout: str, boxes: dict, transcribed: bool, forced: bool):
    """(layout, boxes, labels to cut, smaller than the page) for one scan, given the sections already
    in its folder. The boxes returned always describe the images once those labels are cut."""
    old = {label: tuple(box) for label, box in before["boxes"].items()} if before else {}
    if old:
        ax0, ay0, ax1, ay1 = extent(old)
        bx0, by0, bx1, by1 = extent(boxes)
        covers = ax0 <= bx0 and ay0 <= by0 and ax1 >= bx1 and ay1 >= by1
        intact = all(shows(folder, label, box) for label, box in old.items())
        same = before["layout"] == layout
        if same and covers:
            return layout, old, [label for label, box in old.items() if not shows(folder, label, box)], False
        if transcribed and intact and (same or not forced):
            return before["layout"], old, [], not covers
    stale = [label for label, box in boxes.items()
             if old.get(label, box) != box or not shows(folder, label, box)]
    return layout, boxes, stale, False


def parse_selection(spec: str, names: list[str]) -> set[int]:
    """Page numbers (1-based, in folder order) chosen by --pages: a list or a file of numbers, ranges and image names."""
    text = spec
    if os.path.isfile(spec):
        with open(spec, encoding="utf-8-sig") as handle:
            text = handle.read()
    by_name = {}
    for index, name in enumerate(names, 1):
        by_name[name.upper()] = index
        by_name[os.path.splitext(name)[0].upper()] = index
    chosen, unknown = set(), []
    for token in re.split(r"[,;\s]+", text.strip()):
        if not token:
            continue
        span = re.fullmatch(r"(\d+)(?:-(\d+))?", token)
        if span:
            first, last = int(span.group(1)), int(span.group(2) or span.group(1))
            if not 1 <= first <= last <= len(names):
                unknown.append(token)
            chosen.update(range(first, last + 1))
        elif token.upper() in by_name:
            chosen.add(by_name[token.upper()])
        else:
            unknown.append(token)
    if unknown:
        raise ValueError(f"--pages: not a page in 1-{len(names)} or an image in the folder: " + ", ".join(unknown[:10]))
    if not chosen:
        raise ValueError("--pages selected no scans")
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scans")
    parser.add_argument("work")
    parser.add_argument("--order", choices=("name", "created", "modified"), default="name")
    parser.add_argument("--layout", choices=("auto", "spread", "single"), default="auto")
    parser.add_argument("--hints", default=None, metavar="FOLDER",
                        help="folder of machine transcripts named after the images (default: the scan folder); 'none' to ignore them")
    parser.add_argument("--pages", default=None, metavar="LIST",
                        help="cut sections only for these scans: page numbers/ranges ('12,40-42') or a file of them and/or image names")
    args = parser.parse_args()

    if not os.path.isdir(args.scans):
        print(f"Folder not found: {args.scans}", file=sys.stderr)
        return 1
    names = ordered(args.scans, args.order)
    if not names:
        print(f"No .jpg or .jpeg files in {args.scans}", file=sys.stderr)
        return 1
    selected = None
    if args.pages:
        try:
            selected = parse_selection(args.pages, names)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 1

    os.makedirs(os.path.join(args.work, "text"), exist_ok=True)
    hints = {}
    if (args.hints or "").lower() != "none":
        hint_folder = args.hints or args.scans
        if not os.path.isdir(hint_folder):
            print(f"Folder not found: {hint_folder}", file=sys.stderr)
            return 1
        hints = find_hints(hint_folder, [os.path.splitext(name)[0] for name in names])
    if hints:
        os.makedirs(os.path.join(args.work, "hints"), exist_ok=True)
    hinted = 0
    manifest, hashes, layouts = [], {}, {}
    previous, recut, smaller = previous_sections(args.work), [], []
    for index, name in enumerate(names, 1):
        path = os.path.join(args.scans, name)
        with open(path, "rb") as handle:
            hashes.setdefault(hashlib.sha256(handle.read()).hexdigest(), []).append(name)
        stem = os.path.splitext(name)[0]
        has_hint = stem in hints and copy_hint(hints[stem], os.path.join(args.work, "hints", stem + ".txt"))
        hinted += 1 if has_hint else 0
        if selected is not None and index not in selected:
            with Image.open(path) as image:
                size = list(image.size)
            manifest.append({"page": index, "file": name, "stem": stem, "size": size,
                             "layout": None, "tiles": [], "boxes": {}, "hint": has_hint, "selected": False})
            continue
        target = os.path.join(args.work, "tiles", stem)
        os.makedirs(target, exist_ok=True)
        gray = Image.open(path).convert("L")
        transcript = os.path.join(args.work, "text", stem + ".txt")
        transcribed = os.path.isfile(transcript) and os.path.getsize(transcript) > 0
        layout, boxes, stale, cut_short = reconcile(
            target, previous.get((name, gray.size)), *sections(gray, args.layout),
            transcribed, args.layout != "auto")
        layouts[layout] = layouts.get(layout, 0) + 1
        if any(os.path.exists(os.path.join(target, label + ".jpg")) for label in stale):
            recut.append(index)
        if cut_short:
            smaller.append(index)
        for label in stale:
            gray.crop(boxes[label]).save(os.path.join(target, label + ".jpg"), quality=92)
        manifest.append({"page": index, "file": name, "stem": stem, "size": list(gray.size),
                         "layout": layout, "tiles": [label + ".jpg" for label in boxes], "boxes": boxes,
                         "hint": has_hint})
        if index % 25 == 0:
            print(f"  {index}/{len(names)}", flush=True)

    with open(os.path.join(args.work, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump({"scans": os.path.abspath(args.scans), "order": args.order, "pages": manifest}, handle, indent=1)

    print(f"{len(manifest)} scans prepared in {os.path.abspath(args.work)} (order: {args.order})")
    if selected is not None:
        print(f"sections cut for {len(selected)} selected scans; the other {len(manifest) - len(selected)} are listed only")
    print("layouts: " + ", ".join(f"{count} {layout}" for layout, count in sorted(layouts.items())))
    if recut:
        print(f"{len(recut)} scans had sections of another size, now cut again: " + ", ".join(map(str, recut)))
    if smaller:
        print(f"{len(smaller)} transcribed scans keep sections that stop short of the page edge; their transcripts "
              "may miss the first or last lines (to read one again, delete its transcript and re-run): "
              + ", ".join(map(str, smaller)))
    print(f"machine transcripts found to use as hints: {hinted} of {len(manifest)} scans")
    duplicates = [group for group in hashes.values() if len(group) > 1]
    if duplicates:
        print(f"{len(duplicates)} sets of byte-identical scans (each would become a repeated page):")
        for group in duplicates[:20]:
            print("  " + " = ".join(group))
    else:
        print("no byte-identical duplicate scans")
    return 0


if __name__ == "__main__":
    sys.exit(main())
