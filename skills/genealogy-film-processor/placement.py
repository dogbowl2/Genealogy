"""Compare PDF placements on unread scans. Only human review chooses a strategy."""
from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from inventory import clean, usable
from search import join_breaks


MODES = ("lines", "oneline", "wrapped")


def spread(entry, scans):
    if "size" in entry:
        width, height = entry["size"]
    else:
        from PIL import Image
        with Image.open(scans / entry["file"]) as image:
            width, height = image.size
    return width > height


def pdf_copy(text, entry, scans, mode, join=join_breaks):
    lines = [" ".join(line.split()) for line in clean(join(text)).splitlines() if line.strip()]
    if mode == "oneline":
        return " ".join(lines) + "\n"
    if mode == "wrapped":
        words = " ".join(lines).split()
        lines = [" ".join(words[i:i+11]) for i in range(0, len(words), 11)]
    if len(lines) > 1 and spread(entry, scans):
        lines.insert(len(lines)//2, "===RIGHT PAGE===")
    return "\n".join(lines) + "\n"


def groups(state, originals, index):
    scans = Path(state["scans"])
    selected = set(state["selection"]["selected"])
    result = {}
    for entry in state["pages"]:
        p = entry["page"]
        raw = originals.get(p, "")
        if p in selected or not usable(clean(raw), state["profile"]):
            continue
        layout = "spread" if spread(entry, scans) else "single"
        if p in index or re.search(r"(?im)^\s*(?:general\s+)?index\b", raw[:300]):
            layout = "index"
        multiline = len([s for s in raw.splitlines() if s.strip()]) > 1
        result[p] = layout + ("-lines" if multiline else "-running")
    return result


def samples(group_by_page, requested):
    if requested - group_by_page.keys():
        raise ValueError("Placement pages must be unread scans with usable FamilySearch text")
    by_group = defaultdict(list)
    for p, group in group_by_page.items():
        by_group[group].append(p)
    chosen = set(requested)
    for pages in by_group.values():
        if not chosen.intersection(pages):
            chosen.add(pages[len(pages)//2])
    # On uniform films sample both ends as well as the middle.
    if len(chosen) < 3 and group_by_page:
        keys = sorted(group_by_page)
        chosen.update((keys[0], keys[len(keys)//2], keys[-1]))
    if len(chosen) > 12:
        raise ValueError("Choose at most 12 trial scans including at least one per layout")
    return sorted(chosen)


def probes(original, engine):
    words = re.findall("[A-Za-z]+", original)
    counts = Counter(w.lower() for w in words)
    # Don't score engine matches against themselves. Space candidates across the page.
    engine = engine.lower()
    missed = [w for w in words if len(w) >= 5 and counts[w.lower()] == 1
              and w.lower() not in engine]
    if len(missed) <= 5:
        return missed
    return [missed[int(len(missed)*(i+0.5)/5)] for i in range(5)]


def locate(page, term):
    with closing(page.get_textpage()) as text:
        with closing(text.search(term)) as search:
            match = search.get_next()
            if not match or search.get_next():
                return None
        start, length = match
        boxes = [text.get_charbox(i) for i in range(start, start+length)]
        left, bottom, right, top = zip(*boxes)
        return min(left), min(bottom), max(right), max(top)


def center(page, box):
    left, bottom, right, top = box
    width, height = page.get_size()
    return (left+right)/(2*width), 1-(top+bottom)/(2*height)


def off_page(center):
    return not all(0 <= value <= 1 for value in center)


def crop(page, box):
    from PIL import ImageDraw
    width, height = page.get_size()
    left, bottom, right, top = box
    # Words can be placed past the edge; show the nearest part of the page.
    x, y = (min(1, max(0, value)) for value in center(page, box))
    scale = min(2600/width, 3600/height)
    x0, y0 = max(0, x*width-325/scale), max(0, y*height-95/scale)
    x1, y1 = min(width, x*width+325/scale), min(height, y*height+95/scale)
    bitmap = page.render(scale=scale, crop=(x0, height-y1, width-x1, y0))
    image = bitmap.to_pil().convert("RGB")
    bitmap.close()
    ImageDraw.Draw(image).rectangle(((left-x0)*scale, (height-top-y0)*scale,
                                     (right-x0)*scale, (height-bottom-y0)*scale),
                                    outline="red", width=2)
    return image


def trial(folder, state, originals, requested, index, tool):
    import pypdfium2 as pdfium
    from PIL import Image, ImageDraw
    groups_by_page = groups(state, originals, index)
    chosen = samples(groups_by_page, requested)
    if not chosen:
        raise ValueError("No unread pages with usable text")
    if folder.exists():
        raise ValueError("Trial exists; choose a fresh --label")
    scans = Path(state["scans"])
    images = folder / "images"
    images.mkdir(parents=True)
    for p in chosen:
        entry = state["pages"][p-1]
        shutil.copyfile(scans / entry["file"], images / f"{p:08d}.jpg")
        for mode in MODES:
            dest = folder / mode
            dest.mkdir(exist_ok=True)
            (dest / f"{p:08d}.txt").write_text(pdf_copy(originals[p], entry, scans, mode), encoding="utf-8")
    tool = tool.resolve()
    for mode in ("engine", *MODES):
        command = [str(tool / ".venv" / "Scripts" / "python.exe"), "-m", "jpg2pdf", str(images),
                   "--order", "name", "--text", "-o", str(folder / (mode + ".pdf"))]
        if mode != "engine":
            command.extend(["--transcripts", str(folder / mode)])
        subprocess.run(command, cwd=tool, check=True)
    engine = (folder / "engine.txt").read_text(encoding="utf-8").split("\f")
    if len(engine) != len(chosen):
        raise ValueError("Unexpected OCR sample page count")
    evidence = []
    for i, p in enumerate(chosen):
        words = probes(clean(join_breaks(originals[p])), engine[i])
        if not words:
            print(f"Page {p}: no unique OCR-missed probes; inspect sample PDFs manually.")
            continue
        sheet = Image.new("RGB", (660 * len(MODES), 222 * len(words)), "white")
        draw = ImageDraw.Draw(sheet)
        for col, mode in enumerate(MODES):
            with pdfium.PdfDocument(folder / (mode + ".pdf")) as pdf, closing(pdf[i]) as page:
                for j, word in enumerate(words):
                    box = locate(page, word)
                    label = f"{p}  {word}  {mode}"
                    x, y = col*660, j*222
                    where = center(page, box) if box else None
                    if box:
                        sheet.paste(crop(page, box), (x, y+25))
                        if off_page(where):
                            label += " - off the page; nearest part shown"
                    else:
                        label += " - no unique hit"
                    draw.text((x+6, y+4), label, fill="black")
                    evidence.append({"page": p, "group": groups_by_page[p], "term": word, "mode": mode,
                                     "center": where})
        sheet.save(folder / f"review-{p}.png")
    report = {"groups": groups_by_page, "samples": chosen, "probes": evidence,
              "selected": state["selection"]["selected"]}
    (folder / "trial.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    with (folder / "decisions.csv").open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("group", "samples", "mode", "visual_evidence"))
        for group in sorted(set(groups_by_page.values())):
            pages = [str(p) for p in chosen if groups_by_page[p] == group]
            writer.writerow((group, " ".join(pages), "", ""))
    print(f"Review crops for {chosen} in {folder}. Red boxes are predictions, not ground truth.")


def approve(trial, mapping, selected):
    if trial["selected"] != selected:
        raise ValueError("Selection changed; repeat placement trials")
    decisions = {}
    with mapping.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            group = row["group"]
            if group in decisions or row["mode"] not in MODES or not row["visual_evidence"].strip():
                raise ValueError(f"Choose one tested mode and record visual evidence for {group}")
            if not any(trial["groups"][str(p)] == group for p in trial["samples"]):
                raise ValueError(f"No trial for {group}; sample this layout first")
            decisions[group] = {"mode": row["mode"], "evidence": row["visual_evidence"]}
    if set(decisions) != set(trial["groups"].values()):
        raise ValueError("Resolve each layout group")
    return {"decisions": decisions, "groups": trial["groups"], "selected": selected,
            "checks": [r for r in trial["probes"] if r["mode"] == decisions[r["group"]]["mode"] and r["center"]]}


def check_final(document, decision):
    """Reproducibility check only: did the approved trial boxes survive the full build?"""
    for check in decision["checks"]:
        with closing(document[check["page"]-1]) as page:
            box = locate(page, check["term"])
            if not box or any(abs(a-b) > 0.001 for a, b in zip(center(page, box), check["center"])):
                raise ValueError(f"Placement changed from reviewed trial on page {check['page']}")
    print(f"{len(decision['checks'])} trial boxes reproduced; accuracy depends on visual review.")
