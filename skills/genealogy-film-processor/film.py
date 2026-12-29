"""Review a local FamilySearch film. No command starts readers or calls an AI service."""
from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

import placement
import preflight
from inventory import ROOT, SCRIPTS, clean, inventory, usable
from search import (HIT_COLUMNS, POLICIES, SELECTING, Search, _without_markers, join_breaks,
                    join_hyphens, scan_texts)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def formatted(value):
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def table(columns, rows):
    output = io.StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(columns)
    writer.writerows(rows)
    return output.getvalue()


def save(path, text):
    """Allow identical reruns, never replace a different result."""
    if path.exists():
        if path.read_text(encoding="utf-8") != text:
            raise ValueError(f"Different output already exists: {path}. Use a fresh destination.")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def snapshot(path, text):
    target = path
    version = 1
    while target.exists() and target.read_text(encoding="utf-8") != text:
        version += 1
        target = path.with_name(f"{path.stem}-{version}{path.suffix}")
    save(target, text)
    return target


def parse_pages(spec, count):
    result = set()
    if spec:
        for part in spec.split(","):
            match = re.fullmatch(r"(\d+)(?:-(\d+))?", part.strip())
            if not match or not 1 <= int(match[1]) <= int(match[2] or match[1]) <= count:
                raise ValueError(f"Not a page/range in 1-{count}: {part}")
            result.update(range(int(match[1]), int(match[2] or match[1])+1))
    return result


def selection(report, added, excluded):
    hits = set(report["strong"])
    if report.get("policy") != "economical":
        hits.update(report["medium"])
    seeds = (hits | added) - excluded
    chosen = {n for p in seeds for n in (p-1, p, p+1)
              if 1 <= n <= report["scans"] and n not in excluded}
    return {"added": sorted(added), "excluded": sorted(excluded), "selected": sorted(chosen),
            "hits": len(seeds & hits), "manual": len(seeds - hits), "neighbors": len(chosen - seeds)}


def numbers(chosen):
    return "".join(f"{p}\n" for p in chosen["selected"])


def print_selection(chosen):
    print(f"{len(chosen['selected'])} selected: {chosen['hits']} hits, "
          f"{chosen['manual']} manual, {chosen['neighbors']} neighbors. Stop for review.")


def check_work(work, scans):
    if work == scans or scans in work.parents or work in scans.parents:
        raise ValueError("Keep work and scan folders separate")
    if any((folder / ".git").exists() for folder in (work, *work.parents)):
        raise ValueError("Keep private work outside a Git checkout")


def review(args):
    scans = args.scans.resolve()
    work = (args.work or scans.with_name(scans.name + "-transcription")).resolve()
    check_work(work, scans)
    if work.exists() and any(work.iterdir()):
        raise ValueError(f"Work folder is not empty: {work}. Resume with select/prepare/compare "
                         "or use --work with a fresh folder.")
    profile_path = Path(args.profile)
    if not profile_path.suffix:
        profile_path = ROOT / "profiles" / (args.profile + ".json")
    profile = read_json(profile_path)
    reader_settings(profile)
    search = Search(profile, args.policy)
    entries, originals, report = inventory(scans, args.order, profile)
    hits, summary = scan_texts(search, ((e["page"], e["file"], originals.get(e["page"], ""))
                                       for e in entries))
    report.update(summary)
    chosen = selection(report, set(), set())
    save(work / "hits.csv", table(HIT_COLUMNS, hits))
    save(work / "review.json", formatted(report))
    save(work / "selected.txt", numbers(chosen))
    save(work / "film.json", formatted({"scans": str(scans), "order": args.order, "pages": entries,
                                        "profile": profile, "policy": args.policy, "selection": chosen}))
    print(f"Surname searched for: {profile['surname']} ({profile_path})")
    print(f"{work}: {len(entries)} scans ({args.order}), {report['txt']} TXT, "
          f"{len(report['ignored'])} ignored. See review.json and hits.csv.")
    for key in ("strong", "medium", "sound_only", "tier2_only", "review_only_terms", "missing", "weak"):
        items = report[key]
        print(f"{key} ({len(items)}):", ", ".join(map(str, items[:20])) + (" ..." if len(items) > 20 else ""))
    print("Repeated candidates:", dict(list(summary["repeated_candidates"].items())[:10]))
    print(f"Policy: {args.policy}. Strong seeds: {len(summary['strong'])}; "
          f"medium seeds: {chosen['hits'] - len(summary['strong'])}. See review.json reasons.")
    for warning in report["warnings"][:10]:
        print("Warning:", warning)
    print_selection(chosen)


def select(work, state, args):
    count = len(state["pages"])
    add, exclude = parse_pages(args.add, count), parse_pages(args.exclude, count)
    if not (add or exclude) or add & exclude:
        raise ValueError("Specify --add and/or --exclude with non-overlapping page numbers")
    before = state["selection"]
    report = read_json(work / "review.json")
    if selection(report, set(before["added"]), set(before["excluded"])) != before:
        raise ValueError("Automatic selection changed outside select; start a fresh review")
    after = selection(report, (set(before["added"]) | add) - exclude,
                      (set(before["excluded"]) | exclude) - add)
    if (work / "readers").exists() and set(before["selected"]) - set(after["selected"]):
        raise ValueError("Prepared selections may only grow. Use a fresh review for removals.")
    if before != after:
        save(work / "history" / f"{state.get('revision', 0)}.json", formatted(before))
        state["revision"] = state.get("revision", 0) + 1
        state["selection"] = after
        for name, text in (("selected.txt", numbers(after)), ("film.json", formatted(state))):
            temp = work / (name + ".new")
            save(temp, text)
            temp.replace(work / name)
    print_selection(after)


def checked_manifest(folder, state, expanding=False):
    manifest = read_json(folder / "manifest.json")
    pages = manifest["pages"]
    if (manifest["order"] != state["order"] or Path(manifest["scans"]).resolve() != Path(state["scans"])
            or [(e["page"], e["file"], e["stem"]) for e in pages] !=
            [(e["page"], e["file"], Path(e["file"]).stem) for e in state["pages"]]):
        raise ValueError("Reader manifest does not match this film and page order")
    prepared = {e["page"] for e in pages if e.get("selected", True) is not False}
    approved = set(state["selection"]["selected"])
    if prepared - approved or (not expanding and prepared != approved):
        raise ValueError("Reader selection differs from selected.txt; check approval and re-prepare")
    expected = {e["stem"] + ".txt" for e in pages if e["page"] in prepared}
    if any(p.name not in expected for p in (folder / "text").glob("*.txt")):
        raise ValueError("Unmapped reader transcripts; check the reader folder and selection")
    return pages


def prepare(work, state, originals):
    if not state["selection"]["selected"]:
        raise ValueError("No scans selected. Add pages or skip the reader workflow.")
    folder = work / "readers"
    if folder.exists():
        prior = checked_manifest(folder, state, expanding=True)
        for entry in prior:
            hint = folder / "hints" / (entry["stem"] + ".txt")
            expected = " ".join(originals.get(entry["page"], "").split())
            if hint.exists() and hint.read_text(encoding="utf-8").strip() != expected:
                raise ValueError(f"Reader hint changed on page {entry['page']}; refusing to replace it")
        snapshot(work / "history" / "manifest.json",
                 (folder / "manifest.json").read_text(encoding="utf-8"))
    # Empty exact-name placeholders prevent prepare.py's looser fallback from
    # attaching another scan's text to an ambiguous or missing image ID.
    with tempfile.TemporaryDirectory(dir=work) as hints:
        for e in state["pages"]:
            save(Path(hints) / (Path(e["file"]).stem + ".txt"), originals.get(e["page"], ""))
        subprocess.run([sys.executable, str(SCRIPTS / "prepare.py"), state["scans"], str(folder),
                        "--order", state["order"], "--pages", str(work / "selected.txt"),
                        "--hints", hints], check=True)
    pages = checked_manifest(folder, state)
    if any(bool(e["hint"]) != bool(originals.get(e["page"], "").strip()) for e in pages):
        raise ValueError("Prepared hints differ from the approved pairing; inspect before reading")
    subprocess.run([sys.executable, str(SCRIPTS / "status.py"), str(folder)], check=True)
    print("Reader work:", folder)


def reader_data(folder, state):
    if not state["selection"]["selected"] and not folder.exists():
        return state["pages"], {}, [], []
    pages = checked_manifest(folder, state)
    readers, missing, short = {}, [], []
    for e in pages:
        if e.get("selected", True) is False:
            continue
        path = folder / "text" / (e["stem"] + ".txt")
        raw = path.read_text(encoding="utf-8-sig") if path.is_file() else ""
        body = raw.replace("===RIGHT PAGE===", "").strip()
        if not body:
            missing.append(e["page"])
        else:
            readers[e["page"]] = raw
            if len(body.split()) < 40:
                short.append(e["page"])
    return pages, readers, missing, short


def reader_settings(profile):
    settings = profile.get("reader")
    if not isinstance(settings, dict):
        raise ValueError("Missing reader settings. For a legacy job pass --reader-profile JSON to handoff.")
    settings = {"pilot_size": 3, **settings}
    if not isinstance(settings.get("model"), str) or not re.fullmatch(r"[\w.-]+", settings["model"]):
        raise ValueError("Invalid reader model ID")
    if settings.get("reasoning_effort") not in ("low", "medium", "high", "xhigh", "max"):
        raise ValueError("Invalid reader reasoning_effort")
    for key in ("pilot_size", "concurrency"):
        if type(settings.get(key)) is not int or settings[key] < 1:
            raise ValueError(f"Expected a positive reader {key}")
    if settings.get("fallback_requires_approval") is not True:
        raise ValueError("Reader fallback_requires_approval must be true")
    return settings


def handoff(work, state, args):
    folder = work / "readers"
    settings = reader_settings(read_json(args.reader_profile) if args.reader_profile else state["profile"])
    model = settings["model"]
    if not args.approved:
        raise ValueError("Wait for approval of the page list, model and estimated credits before --approved")
    if not args.context.strip():
        raise ValueError("Describe the material in --context")
    if model not in args.available_model:
        raise ValueError(f"Model {model} not confirmed available. Stop; no automatic fallback.")
    pages = checked_manifest(folder, state)
    pending = [e["page"] for e in pages if e.get("selected", True) is not False
               and not (folder / "text" / (e["stem"] + ".txt")).is_file()]
    if not pending:
        raise ValueError("No pending selected pages")
    payload = {"work": str(folder), "context": args.context.strip() + " Transcribe every spelling of "
               + state["profile"]["surname"] + " and related surnames exactly as written.",
               "model": model, "reasoningEffort": settings["reasoning_effort"],
               "concurrency": settings["concurrency"]}
    pilot = work / f"pilot-{model}-{settings['reasoning_effort']}-args.json"
    if args.stage == "pilot":
        if pilot.exists():
            prior = read_json(pilot)
            if not set(prior["pages"]).issubset(state["selection"]["selected"]):
                raise ValueError("Saved pilot does not match this selection")
            if not set(prior["pages"]).intersection(pending):
                raise ValueError("Pilot complete; review it, then use the full stage")
            if args.pages and parse_pages(args.pages, len(pages)) != set(prior["pages"]):
                raise ValueError("Resume the original pilot pages only")
            payload["pages"] = prior["pages"]
            save(pilot, formatted(payload))
            print(formatted(payload), end="")
            return
        count = min(settings["pilot_size"], len(pending))
        if args.pages:
            chosen = sorted(parse_pages(args.pages, len(pages)))
            if len(chosen) != count or not set(chosen).issubset(pending):
                raise ValueError(f"Choose exactly {count} pending pilot pages")
        else:
            chosen = [pending[round(i*(len(pending)-1)/max(1, count-1))] for i in range(count)]
        payload["pages"] = chosen
        save(pilot, formatted(payload))
    else:
        if args.pages:
            raise ValueError("Full workflow must discover pending pages from the manifest")
        # A pilot is optional, but one that was started must be finished, and its settings kept
        # unless other settings are passed explicitly.
        piloted = set()
        if pilot.exists():
            piloted = set(read_json(pilot)["pages"])
        elif args.legacy_pilot:
            piloted = parse_pages(args.legacy_pilot, len(pages))
        elif not args.reader_profile and any(work.glob("pilot-*-args.json")):
            raise ValueError(f"The pilot used other settings than {model} {settings['reasoning_effort']}. "
                             "Pass the approved settings with --reader-profile")
        if not piloted.issubset(state["selection"]["selected"]):
            raise ValueError("Invalid pilot selection")
        for p in sorted(piloted):
            path = folder / "text" / (pages[p-1]["stem"] + ".txt")
            if not path.is_file() or not path.read_text(encoding="utf-8-sig").strip():
                raise ValueError(f"Pilot page {p} is incomplete; finish the pilot first")
        snapshot(work / "full-args.json", formatted(payload))
    print(formatted(payload), end="")


def compare(out, state, originals, readers, missing, short):
    search = Search(state["profile"], state.get("policy", "thorough"))
    entries = [(e["page"], e["file"]) for e in state["pages"] if e["page"] in readers]
    rows, summary = scan_texts(search, ((p, name, readers[p]) for p, name in entries))
    fs, _ = scan_texts(search, ((p, name, originals.get(p, "")) for p, name in entries))

    def spellings(hits):
        found = {}
        for p, _, term, _, strength, _ in hits:
            if strength in SELECTING:
                found.setdefault(p, Counter())[term] += 1
        return found

    before, after = spellings(fs), spellings(rows)
    selected = set(state["selection"]["selected"])
    edges = {p: [n for n in (p-1, p+1) if 1 <= n <= len(state["pages"]) and n not in selected]
             for p in after if p-1 not in selected or p+1 not in selected}
    summary.update(missing=missing, short_or_blank=short, familysearch=before, readers=after,
                   reader_only=sorted(after.keys() - before.keys()),
                   familysearch_only=sorted(before.keys() - after.keys()), boundaries=edges,
                   changed=sorted(p for p in before.keys() & after.keys() if before[p] != after[p]))
    save(out / "reader-hits.csv", table(HIT_COLUMNS, rows))
    save(out / "comparison.json", formatted(summary))
    print(f"{len(readers)} readers; {len(missing)} missing, {len(short)} short/blank. "
          f"Reader-only hits: {summary['reader_only']}; FS-only: {summary['familysearch_only']}; "
          f"boundary hits -> unread neighbors: {edges}. See {out}")


def assemble(out, state, originals, pages, readers, missing, short, args, decision):
    if missing:
        raise ValueError(f"Missing/empty approved readers: {missing}. No fallback to machine text.")
    unchecked = set(short) - parse_pages(args.accept_short, len(pages))
    if unchecked:
        raise ValueError(f"Inspect short/blank readers before --accept-short: {sorted(unchecked)}")
    sources, copies, earlier = [], {}, {}
    for entry in pages:
        p, name = entry["page"], entry["file"]
        target = Path(name).stem + ".txt"
        if p in readers:
            source = "reader"
            copies[target], earlier[target] = join_breaks(readers[p]), join_hyphens(readers[p])
        elif usable(clean(originals.get(p, "")), state["profile"]):
            source = "familysearch"
            mode = (decision["decisions"][decision["groups"][str(p)]]["mode"]
                    if decision else args.mode or "lines")
            copies[target], earlier[target] = (
                placement.pdf_copy(originals[p], entry, Path(state["scans"]), mode, join)
                for join in (join_breaks, join_hyphens))
        else:
            source = "none"
        sources.append((p, name, source))
    transcripts = out / "pdf-text"
    csv_text = table(("page", "file", "source"), sources)
    if out.exists():
        if (not (out / "sources.csv").is_file() or
                {p.name for p in transcripts.iterdir()} != copies.keys()):
            raise ValueError("Incomplete or changed assembly; choose a new --label")
        if copies != earlier and all((transcripts / name).read_text(encoding="utf-8") == text
                                     for name, text in earlier.items()):
            copies = earlier
            print(f"{out} predates joining words split by '='; assemble under a new --label to include them.")
    elif args.command != "assemble":
        raise ValueError("Run assemble and check placement first")
    transcripts.mkdir(parents=True, exist_ok=True)
    for name, text in copies.items():
        save(transcripts / name, text)
    save(out / "sources.csv", csv_text)
    print(out, dict(Counter(source for _, _, source in sources)),
          "reader [?]:", sum(text.count("[?]") for text in readers.values()))
    return sources, copies


def build(tool, state, out):
    tool = tool.resolve()
    python = tool / ".venv" / "Scripts" / "python.exe"
    pdf = out / "film.pdf"
    if any((out / name).exists() for name in ("film.pdf", "film.txt", "film.pdf.partial", "film.txt.partial")):
        raise ValueError("Build output exists. Choose a fresh assembly --label.")
    subprocess.run([str(python), "-m", "jpg2pdf", state["scans"], "--order", state["order"],
                    "--transcripts", str(out / "pdf-text"), "--text", "-o", str(pdf)],
                   cwd=tool, check=True)


def verify(out, sources, copies, terms, decision):
    import pypdfium2 as pdfium
    if not all(term.strip() for term in terms):
        raise ValueError("Provide nonempty search terms")
    pdf = out / "film.pdf"
    text = pdf.with_suffix(".txt").read_text(encoding="utf-8")
    results, missed = [], []
    with pdfium.PdfDocument(pdf) as document:
        if len(document) != len(sources) or text.count("\f") + 1 != len(sources):
            raise ValueError("PDF or companion text page count differs from the inventory")
        if decision:
            placement.check_final(document, decision)
        for p, name, source in sources:
            original = _without_markers(copies.get(Path(name).stem + ".txt", ""))
            with closing(document[p-1]) as page:
                textpage = page.get_textpage()
                for term in terms:
                    expected = term.casefold() in original.casefold()
                    match = textpage.search(term).get_next()
                    if match:
                        box = textpage.get_charbox(match[0])
                        results.append((p, source, term, expected, *box))
                    elif expected:
                        missed.append((p, source, term, True, "", "", "", ""))
    report = table(("page", "source", "term", "expected", "left", "bottom", "right", "top"),
                   results + missed)
    path = snapshot(out / "verification.csv", report)
    print(f"{len(sources)} pages, {len(text.split())} text words; {len(results)} page-term matches, "
          f"{len(missed)} expected but missing. Compare first-character boxes in {path} against scans.")
    absent = sorted(set(terms) - {r[2] for r in results})
    if missed or absent:
        raise ValueError(f"Search incomplete; terms with no matches: {absent}. Inspect {path}.")


def run(args):
    if args.command == "preflight":
        scans = args.scans.resolve()
        work = args.work.resolve()
        check_work(work, scans)
        if work.exists() and any(work.iterdir()):
            raise ValueError("Use an empty audit folder")
        group = args.film or re.sub("^FamilySearch-", "", scans.name, flags=re.I)
        report = preflight.audit(scans, group)
        rows = report["rows"]
        save(work / "preflight.json", formatted(report))
        save(work / "mapping.csv", table(preflight.FIELDS, ([r[k] for k in preflight.FIELDS] for r in rows)))
        print(f"{len(rows)} IDs; {len(report['issues'])} file/gap notices; "
              f"{sum(not r['original_jpg'] for r in rows)} unresolved images; "
              f"{sum(bool(r['proposed_txt']) for r in rows)} proposed, not accepted. "
              f"Review preflight.json and mapping.csv in {work}")
        return
    if args.command == "normalize":
        report = read_json(args.work / "preflight.json")
        out = args.output.resolve()
        check_work(out, Path(report["scans"]))
        return preflight.normalize(report, args.approved_map, out, args.accept_adjacent)
    if args.command == "review":
        return review(args)
    work = args.work.resolve()
    state = read_json(work / "film.json")
    scans = Path(state["scans"])
    check_work(work, scans)
    if (work / "selected.txt").read_text(encoding="utf-8") != numbers(state["selection"]):
        raise ValueError("selected.txt changed outside select; reconcile before continuing")
    entries, originals, _ = inventory(scans, state["order"], state["profile"])
    if entries != state["pages"]:
        raise ValueError("Film, order or paired text changed. Review in a fresh work folder.")
    if args.command == "select":
        return select(work, state, args)
    if args.command == "prepare":
        return prepare(work, state, originals)
    if args.command == "handoff":
        return handoff(work, state, args)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.label):
        raise ValueError("Use letters, digits, underscores and hyphens for --label")
    trial = work / ("placement-" + args.label)
    approved = trial / "approved.json"
    if args.command == "trial":
        return placement.trial(trial, state, originals, parse_pages(args.pages, len(entries)),
                               parse_pages(args.index, len(entries)), args.tool)
    if args.command == "choose":
        decision = placement.approve(read_json(trial / "trial.json"), args.approved_map,
                                     state["selection"]["selected"])
        save(approved, formatted(decision))
        print(f"Saved placement decisions for {len(decision['decisions'])} groups in {approved}")
        return
    folder = (args.readers or work / "readers").resolve()
    pages, readers, missing, short = reader_data(folder, state)
    if args.command == "compare":
        return compare(work / ("comparison-" + args.label), state, originals, readers, missing, short)
    out = work / ("combined-" + args.label)
    decision = None
    if trial.exists():
        if not approved.exists() or args.mode:
            raise ValueError("Review trial crops and run choose; --mode cannot override a trial")
        decision = read_json(approved)
        if decision["selected"] != state["selection"]["selected"]:
            raise ValueError("Selection changed; repeat trials under a new label")
    sources, copies = assemble(out, state, originals, pages, readers, missing, short, args, decision)
    if args.command == "build":
        build(args.tool, state, out)
    elif args.command == "verify":
        verify(out, sources, copies, args.term, decision)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    audit = commands.add_parser("preflight", help="audit raw downloads; propose a mapping without copying")
    audit.add_argument("scans", type=Path)
    audit.add_argument("--work", type=Path, required=True)
    audit.add_argument("--film", help="expected group, default from FamilySearch-<group>")
    normalize = commands.add_parser("normalize", help="copy a reviewed map into a new ordered folder")
    normalize.add_argument("work", type=Path)
    normalize.add_argument("--approved-map", required=True, type=Path)
    normalize.add_argument("--output", required=True, type=Path)
    normalize.add_argument("--accept-adjacent", action="store_true")
    start = commands.add_parser("review", help="inventory and search locally in a new work folder")
    start.add_argument("scans", type=Path)
    start.add_argument("--work", type=Path)
    start.add_argument("--order", choices=("name", "created", "modified"), default="name")
    start.add_argument("--profile", required=True, help="path to your surname profile JSON (or: example)")
    start.add_argument("--policy", choices=POLICIES, default="balanced", type=str.lower)
    for name, help_text in [
        ("select", "adjust selection before approval"), ("prepare", "cut selected tiles (requires Pillow)"),
        ("handoff", "emit approved workflow arguments, never start readers"),
        ("compare", "compare available readers and flag boundaries"),
        ("trial", "compare local OCR and transcript placements on unread samples"),
        ("choose", "save visually reviewed layout decisions for this film"),
        ("assemble", "make combined PDF inputs"), ("build", "run local jpg2pdf on checked inputs"),
        ("verify", "check page counts and search PDF with pypdfium2")]:
        cmd = commands.add_parser(name, help=help_text)
        cmd.add_argument("work", type=Path)
        if name == "select":
            cmd.add_argument("--add", help="seed pages/ranges, e.g. 2,4-6")
            cmd.add_argument("--exclude", help="remove pages even if neighbors")
        if name == "handoff":
            cmd.add_argument("stage", choices=("pilot", "full"), help="full needs no pilot; pilot is optional")
            cmd.add_argument("--context", required=True)
            cmd.add_argument("--available-model", action="append", required=True)
            cmd.add_argument("--approved", action="store_true")
            cmd.add_argument("--pages", help="explicit pending pages for an optional pilot")
            cmd.add_argument("--reader-profile", type=Path, help="explicitly approved settings override")
            cmd.add_argument("--legacy-pilot", help="previously reviewed pages in a legacy job")
        if name in ("compare", "assemble", "build", "verify"):
            cmd.add_argument("--readers", type=Path, help="existing prepare.py work folder (read only)")
        if name in ("compare", "trial", "choose", "assemble", "build", "verify"):
            cmd.add_argument("--label", default="v1", help="new snapshot name for changed results")
        if name == "trial":
            cmd.add_argument("--pages", help="sample pages; default stratifies unread layouts")
            cmd.add_argument("--index", help="known index pages/ranges")
        if name == "choose":
            cmd.add_argument("--approved-map", type=Path, required=True)
        if name in ("assemble", "build", "verify"):
            cmd.add_argument("--mode", choices=placement.MODES)
            cmd.add_argument("--accept-short", help="checked short/blank reader page numbers")
        if name in ("trial", "build"):
            cmd.add_argument("--tool", type=Path, required=True, help="JpgToSearchablePdf folder")
        if name == "verify":
            cmd.add_argument("--term", action="append", required=True, help="repeat for more spellings")
    try:
        run(parser.parse_args())
    except (OSError, ValueError, KeyError, ImportError, re.error, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
