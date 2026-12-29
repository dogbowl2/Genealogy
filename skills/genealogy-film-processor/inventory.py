"""Pair original, unflattened FamilySearch text with whole-folder page positions."""
from __future__ import annotations

import hashlib
import re
import sys
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SCRIPTS = ROOT.parent / "handwritten-scans-to-pdf" / "scripts"
sys.path.insert(0, str(SCRIPTS))
if not (SCRIPTS / "scan_order.py").is_file():
    raise SystemExit(f"The handwritten-scans-to-pdf skill is missing. Put it beside this one: {SCRIPTS.parent}")
from scan_order import ordered


def identity(stem):
    stem = re.sub(r" \(\d+\)$", "", stem).upper()
    match = re.fullmatch(r"(?:.*__)?(\d+)-([A-Z0-9]+(?:-[A-Z0-9]+)*)", stem)
    if match:
        return int(match[1]), match[2]
    if re.fullmatch(r"[A-Z0-9]{4}(?:-[A-Z0-9]{3,4}){2}(?:-[A-Z0-9]+)*", stem):
        return None, stem
    return None, None


def clean(text):
    return re.sub(r"[\u2500-\u259f\u2328\ufeff]", " ", text)


def usable(text, profile):
    return sum(len(word) >= profile["min_letters"] for word in re.findall(
        r"[a-z]+", text, re.I)) >= profile["min_words"]


def inventory(scans, order, profile):
    names = ordered(scans, order)
    if not names:
        raise ValueError("No JPG/JPEG scans found")
    stems = {Path(name).stem.casefold() for name in names}
    if len(stems) != len(names):
        raise ValueError("Duplicate image stems would share reader files; resolve them first")
    texts = defaultdict(list)
    ignored = []
    txt_count = 0
    for path in sorted(scans.iterdir()):
        if path.suffix.lower() != ".txt" or not path.is_file():
            continue
        txt_count += 1
        _, key = identity(path.stem)
        if path.stem.casefold() == scans.name.casefold() or not key:
            ignored.append(path.name)
        else:
            texts[key].append(path)

    ids, counters = defaultdict(list), defaultdict(list)
    entries, warnings, originals = [], [], {}
    missing, weak = [], []
    previous = None
    for page, name in enumerate(names, 1):
        stat = (scans / name).stat()
        counter, key = identity(Path(name).stem)
        entry = {"page": page, "file": name, "counter": counter, "id": key,
                 "bytes": stat.st_size, "modified_ns": stat.st_mtime_ns}
        entries.append(entry)
        if key:
            ids[key].append(page)
        else:
            warnings.append(f"Page {page}: no recognizable image ID")
        if counter is not None:
            counters[counter].append(page)
            if previous is not None and counter < previous:
                warnings.append(f"Counter runs backwards at page {page}; check --order")
            previous = counter
        candidates = texts.get(key, [])
        if candidates:
            contents = {path.name: path.read_bytes() for path in candidates}
            if len(set(contents.values())) > 1:
                warnings.append(f"Page {page}: ambiguous transcripts for {key}; not paired")
                entry["ambiguous"] = list(contents)
            else:
                if len(contents) > 1:
                    warnings.append(f"Page {page}: identical duplicate transcripts for {key}")
                filename, data = next(iter(contents.items()))
                entry.update(text=filename, sha256=hashlib.sha256(data).hexdigest())
                try:
                    originals[page] = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    warnings.append(f"Page {page}: invalid UTF-8; not used")
        if not originals.get(page, "").strip():
            missing.append(page)
        elif not usable(clean(originals[page]), profile):
            weak.append(page)

    for label, groups in (("counter", counters), ("image ID", ids)):
        for value, pages in groups.items():
            if len(pages) > 1:
                warnings.append(f"Duplicate {label} {value} on pages {pages}")
    last = 0
    for counter in sorted(counters):
        if counter > last + 1:
            warnings.append(f"Counter gap: {last+1}-{counter-1}")
        last = counter
    for key in texts.keys() - ids.keys():
        ignored.extend(p.name for p in texts[key])
    return entries, originals, {
        "scans": len(names), "txt": txt_count,
        "ignored": sorted(ignored), "missing": missing, "weak": weak, "warnings": warnings,
    }
