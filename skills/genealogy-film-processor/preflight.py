"""Audit raw downloads and materialize only a reviewed, one-to-one mapping."""
from __future__ import annotations

import csv
import hashlib
import re
import shutil
from collections import defaultdict
from pathlib import Path

from inventory import identity


FIELDS = ("counter", "image_id", "original_jpg", "source_txt", "proposed_txt",
          "adjacent_jpg", "delay_seconds", "flags", "jpg_candidates", "txt_candidates")
PARTIAL = (".crdownload", ".part", ".partial", ".tmp")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def group(path):
    if "__" not in path.stem:
        return ""
    prefix = path.stem.rsplit("__", 1)[0]
    return prefix.rsplit("_", 1)[-1].upper()


def files(scans):
    return sorted(p for p in scans.iterdir() if p.is_file()
                  and p.suffix.lower() in (".jpg", ".jpeg", ".txt", *PARTIAL))


def proposal_pairs(records):
    # Only an isolated, immediately following download is a candidate, never a match.
    timeline = sorted(records, key=lambda n: records[n]["created"])
    candidates = defaultdict(list)
    for i, (a, b) in enumerate(zip(timeline, timeline[1:])):
        left, right = records[a], records[b]
        if left["kind"] != "image" or right["kind"] != "unnamed" or not left["id"]:
            continue
        delta = right["created"] - left["created"]
        if not 0 < delta <= 1.5:
            continue
        if i:
            previous = records[timeline[i-1]]
            if previous["created"] == left["created"] or (
                    previous["kind"] == "image" and right["created"] - previous["created"] <= 1.5):
                continue
        if i+2 < len(timeline):
            following = records[timeline[i+2]]
            if following["created"] == right["created"] or (
                    following["kind"] == "unnamed" and following["created"] - left["created"] <= 1.5):
                continue
        candidates[left["id"]].append((a, b, round(delta, 4)))
    return candidates


def audit(scans, film):
    from PIL import Image, UnidentifiedImageError
    if not re.fullmatch(r"[A-Za-z0-9_-]+", film):
        raise ValueError("Specify the expected FamilySearch group with --film")
    records, issues = {}, []
    images, texts, counters, hashes, sizes = (defaultdict(list) for _ in range(5))
    for path in files(scans):
        name = path.name
        stat = path.stat()
        number, key = identity(path.stem)
        if path.suffix.lower() in PARTIAL or stat.st_size == 0:
            kind = "incomplete"
        elif path.suffix.lower() == ".txt":
            if path.stem.casefold() == scans.name.casefold():
                kind = "unpaired"
            elif key:
                kind = "text"
            else:
                kind = "unnamed" if re.fullmatch(r"download(?: \(\d+\)| - .+)?", path.stem, re.I) else "unpaired"
        else:
            kind = "image"
            with path.open("rb") as handle:
                if stat.st_size < 4 or handle.read(2) != b"\xff\xd8":
                    kind = "incomplete"
                else:
                    handle.seek(-2, 2)
                    if handle.read() != b"\xff\xd9":
                        kind = "incomplete"
        record = {"kind": kind, "id": key, "counter": number, "group": group(path),
                  "created": getattr(stat, "st_birthtime", stat.st_ctime),
                  "sha256": digest(path), "flags": []}
        records[name] = record
        prefix = path.stem.rsplit("__", 1)[0].upper()
        if kind in ("image", "text") and (record["group"] not in ("", film.upper()) or
                (prefix.startswith("FAMILYSEARCH-") and prefix != f"FAMILYSEARCH-{film}_{film}".upper())):
            record["flags"].append("wrong film")
        if kind == "image" and key:
            try:
                with Image.open(path) as image:
                    sizes[image.size].append(name)
            except UnidentifiedImageError:
                record["kind"] = "incomplete"
                issues.append(f"unreadable image: {name}")
                continue
            images[key].append(name)
            if number is not None:
                counters[number].append(key)
            hashes[record["sha256"]].append(name)
        elif kind == "text":
            texts[key].append(name)
        else:
            issues.append(f"{kind if kind != 'image' else 'unidentified image'}: {name}")
    if not images:
        raise ValueError("No complete named film images found")
    prefixes = {name.rsplit("__", 1)[0] if "__" in name else "" for name, r in records.items()
                if r["kind"] == "image"}
    if len(prefixes) > 1:
        issues.append("Mixed image prefixes; name order may be wrong: " + ", ".join(sorted(prefixes)))
    for names in hashes.values():
        if len(names) > 1:
            flag = "identical content" if len({records[n]["id"] for n in names}) == 1 else "same bytes across IDs"
            for name in names:
                records[name]["flags"].append(flag)
    # Re-encodes can have different bytes. Use thumbnails only to flag possible
    # mislabels; neither dimensions nor visual similarity decides which copy wins.
    for names in sizes.values():
        if len(names) < 2:
            continue
        thumbs = {}
        for name in names:
            with Image.open(scans / name) as image:
                image.draft("L", (64, 64))
                thumbs[name] = image.convert("L").resize((32, 32)).tobytes()
        for i, name in enumerate(names):
            for other in names[:i]:
                if (records[name]["id"] == records[other]["id"] or
                        records[name]["sha256"] == records[other]["sha256"]):
                    continue
                if sum(abs(a-b) for a, b in zip(thumbs[name], thumbs[other])) <= 3 * 1024:
                    for a, b in ((name, other), (other, name)):
                        records[a]["flags"].append(f"possible mislabeled copy of {b}")
    for key in sorted(texts.keys() - images.keys()):
        issues.append(f"unpaired ID {key}: {texts[key]}")
    last = 0
    for counter in sorted(counters):
        if counter > last + 1:
            issues.append(f"gap: {last+1}-{counter-1}")
        last = counter
    adjacent = proposal_pairs(records)
    rows = []
    for key, names in images.items():
        labels = {records[n]["counter"] for n in names}
        number = next(iter(labels)) if len(labels) == 1 else None
        txt = texts[key]
        flags = [flag for n in names + txt for flag in records[n]["flags"]]
        if not number or len(set(counters[number])) != 1:
            flags.append("conflicting or missing counter")
        if any(records[n]["counter"] != number for n in txt):
            flags.append("text counter differs")
        if len({records[n]["sha256"] for n in names}) > 1:
            flags.append("conflicting images")
        elif len(names) > 1:
            flags.append("duplicate image")
        if len({records[n]["sha256"] for n in txt}) > 1:
            flags.append("ambiguous text")
        elif len(txt) > 1:
            flags.append("duplicate text")
        a = b = seconds = ""
        if not txt:
            if len(adjacent[key]) == 1 and "wrong film" not in flags:
                a, b, seconds = adjacent[key][0]
                flags.append("timing proposal")
            else:
                flags.append("ambiguous timing" if adjacent[key] else "missing text")
        auto_image = not any(f.startswith(("conflicting", "wrong film", "same bytes", "possible mislabeled"))
                             for f in flags)
        auto_text = txt and "ambiguous text" not in flags and "wrong film" not in flags
        rows.append(dict(zip(FIELDS, (number or "", key, names[0] if auto_image else "",
                                     txt[0] if auto_text else "", b, a, seconds,
                                     "; ".join(dict.fromkeys(flags)), "; ".join(names), "; ".join(txt)))))
    rows.sort(key=lambda r: (r["counter"] or 0, r["image_id"]))
    return {"scans": str(scans), "film": film, "files": records, "issues": issues, "rows": rows}


def normalize(report, mapping, out, accept_adjacent):
    scans, records = Path(report["scans"]), report["files"]
    if out.exists():
        raise ValueError("Ordered destination already exists; use a new folder")
    if any(r["kind"] == "incomplete" for r in records.values()):
        raise ValueError("Incomplete downloads; finish downloads and repeat preflight")
    current = files(scans)
    if {p.name for p in current} != records.keys() or any(
            digest(p) != records[p.name]["sha256"] for p in current):
        raise ValueError("Raw downloads changed; repeat preflight")
    with mapping.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    if any(not all(isinstance(row.get(field), str) for field in FIELDS) for row in rows):
        raise ValueError("Use the complete preflight mapping.csv format")
    expected = {row["image_id"]: row for row in report["rows"]}
    if len(rows) != len(expected) or {row["image_id"] for row in rows} != expected.keys():
        raise ValueError("Keep every original image ID exactly once; mark exclusions SKIP")
    resolved, used, counters = [], set(), set()
    for row in rows:
        key, jpg, txt = row["image_id"], row["original_jpg"], row["source_txt"]
        prior = expected[key]
        if jpg == "SKIP":
            continue
        if not jpg or jpg not in records or records[jpg]["kind"] != "image" or records[jpg]["id"] != key:
            raise ValueError(f"Resolve original_jpg for {key} or mark SKIP")
        if not row["counter"] or not row["counter"].isdigit() or int(row["counter"]) < 1 or int(row["counter"]) in counters:
            raise ValueError(f"Choose a unique positive counter for {key}")
        counter = int(row["counter"])
        counters.add(counter)
        if not txt and accept_adjacent and prior["proposed_txt"]:
            if row["proposed_txt"] != prior["proposed_txt"]:
                raise ValueError(f"Timing proposal changed for {key}; set source_txt explicitly")
            txt = prior["proposed_txt"]
        if txt == "NONE":
            txt = ""
        elif (not txt or txt not in records or txt in used or
              not (records[txt]["kind"] == "unnamed" or
                   (records[txt]["kind"] == "text" and records[txt]["id"] == key))):
            raise ValueError(f"Resolve source_txt for {key}, or enter NONE")
        if txt and records[txt]["kind"] == "unnamed" and prior["txt_candidates"]:
            raise ValueError(f"Resolve named text first for {key}; timing cannot override an exact ID")
        if txt:
            used.add(txt)
        used.add(jpg)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", report["film"]) or identity(Path(jpg).stem)[1] != key:
            raise ValueError("Invalid preflight group or ID")
        stem = f"{report['film']}__{counter:04d}-{key}"
        reason = "none" if not txt else "image ID" if records[txt]["id"] else "approved unnamed"
        timing = (prior["adjacent_jpg"], prior["delay_seconds"]) if txt and txt == prior["proposed_txt"] else ("", "")
        resolved.append((counter, stem, jpg, txt, reason, timing, prior["flags"]))
    if not resolved:
        raise ValueError("No images approved")
    out.mkdir(parents=True)
    with (out / "source-map.csv").open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("scan", "working_stem", "original_jpg", "source_txt", "match", "counter",
                         "adjacent_jpg", "delay_seconds", "flags"))
        for page, (counter, stem, jpg, txt, reason, timing, flags) in enumerate(sorted(resolved), 1):
            for name, suffix in ((jpg, ".jpg"), (txt, ".txt")):
                if name:
                    target = out / (stem + suffix)
                    with (scans / name).open("rb") as src, target.open("xb") as dst:
                        shutil.copyfileobj(src, dst)
                    if digest(target) != records[name]["sha256"]:
                        raise ValueError(f"Copy changed for {name}; do not use this incomplete folder")
            writer.writerow((page, stem, jpg, txt, reason, counter, *timing, flags))
    with (out / "unused.csv").open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(("file", "kind", "sha256", "flags"))
        for n, r in records.items():
            if n not in used:
                writer.writerow((n, r["kind"], r["sha256"], "; ".join(r["flags"])))
    print(f"{len(resolved)} images, {len(used)-len(resolved)} transcripts; "
          f"{len(records)-len(used)} unused files listed in {out / 'unused.csv'}")
