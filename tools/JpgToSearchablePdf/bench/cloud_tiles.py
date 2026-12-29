"""Cut each scan into four overlapping sections a vision model can read at full detail.

Usage: python cloud_tiles.py <scan folder> <output folder>

Writes <output>/tiles/<stem>/{1-left-top,2-left-bottom,3-right-top,4-right-bottom}.jpg and
<output>/manifest.json (scans in creation order, the order the PDF uses).
"""
from __future__ import annotations

import json
import os
import sys

from PIL import Image

OVERLAP = 0.05  # each side of a split, as a fraction of the page area


def page_area(gray: Image.Image) -> tuple[int, int, int, int]:
    """Bounding box of the photographed pages: mid-tones, not black film or white surround."""
    small = gray.resize((gray.width // 8, gray.height // 8))
    w, h = small.size
    px = small.load()
    cols = [sum(1 for y in range(h) if 70 <= px[x, y] <= 245) / h for x in range(w)]
    rows = [sum(1 for x in range(w) if 70 <= px[x, y] <= 245) / w for y in range(h)]
    xs = [i for i, f in enumerate(cols) if f > 0.3]
    ys = [i for i, f in enumerate(rows) if f > 0.3]
    if not xs or not ys or (xs[-1] - xs[0]) < w * 0.3 or (ys[-1] - ys[0]) < h * 0.3:
        return 0, 0, gray.width, gray.height
    pad_x, pad_y = int(gray.width * 0.01), int(gray.height * 0.01)
    box = (max(0, xs[0] * 8 - pad_x), max(0, ys[0] * 8 - pad_y),
           min(gray.width, (xs[-1] + 1) * 8 + pad_x), min(gray.height, (ys[-1] + 1) * 8 + pad_y))
    # Gutter: the darkest column band in the middle third, if there is one.
    x0, x1 = box[0] // 8, box[2] // 8
    lo, hi = x0 + int((x1 - x0) * 0.35), x0 + int((x1 - x0) * 0.65)
    gutter = min(range(lo, hi), key=lambda i: cols[i]) if hi > lo else None
    if gutter is not None and cols[gutter] < 0.5:
        page_area.gutter = gutter * 8
    else:
        page_area.gutter = (box[0] + box[2]) // 2
    return box


def tiles(gray: Image.Image) -> dict[str, tuple[int, int, int, int]]:
    x0, y0, x1, y1 = page_area(gray)
    gx = page_area.gutter
    ox, oy = int((x1 - x0) * OVERLAP), int((y1 - y0) * OVERLAP)
    my = (y0 + y1) // 2
    return {
        "1-left-top": (x0, y0, gx + ox, my + oy),
        "2-left-bottom": (x0, my - oy, gx + ox, y1),
        "3-right-top": (gx - ox, y0, x1, my + oy),
        "4-right-bottom": (gx - ox, my - oy, x1, y1),
    }


def main(scan_folder: str, out_folder: str) -> None:
    names = [n for n in os.listdir(scan_folder) if n.lower().endswith((".jpg", ".jpeg"))]
    names.sort(key=lambda n: (os.stat(os.path.join(scan_folder, n)).st_birthtime, n))
    manifest = []
    for index, name in enumerate(names, 1):
        stem = os.path.splitext(name)[0]
        target = os.path.join(out_folder, "tiles", stem)
        os.makedirs(target, exist_ok=True)
        gray = Image.open(os.path.join(scan_folder, name)).convert("L")
        boxes = tiles(gray)
        for label, box in boxes.items():
            path = os.path.join(target, label + ".jpg")
            if not os.path.exists(path):
                gray.crop(box).save(path, quality=92)
        manifest.append({"page": index, "file": name, "stem": stem, "size": gray.size, "tiles": boxes})
        if index % 20 == 0:
            print(f"{index}/{len(names)}", flush=True)
    with open(os.path.join(out_folder, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=1)
    print(f"done: {len(manifest)} scans")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
