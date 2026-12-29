import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import film
import placement
import preflight
from inventory import ROOT, SCRIPTS, inventory
from search import Search, join_breaks, join_hyphens, scan_texts


PROFILE = film.read_json(ROOT / "profiles" / "example.json")


class SearchTests(unittest.TestCase):
    def test_policies_keep_review_rows_and_manual_seeds(self):
        texts = [(1, "a", "Covenhart"), (4, "b", "Covenley"), (7, "c", "covenaut"),
                 (10, "d", "Thomas Cavinor"), (13, "e", "covenent")]
        for policy, count in (("economical", 2), ("balanced", 5), ("thorough", 11)):
            rows, report = scan_texts(Search(PROFILE, policy), texts)
            report["scans"] = 14
            chosen = film.selection(report, set(), set())
            self.assertEqual(len(chosen["selected"]), count)
            self.assertNotIn(10, chosen["selected"])
            self.assertIn("covenaut", {r[2] for r in rows})
            self.assertIn(7, film.selection(report, {7}, set())["selected"])
            if policy == "balanced":
                self.assertEqual(report["review_only_terms"], [7, 13])
                self.assertEqual(report["medium"], [4])
        del report["policy"]
        self.assertEqual(film.selection(report, set(), set()), chosen)

    def test_strengths_and_exclusions(self):
        rows, summary = scan_texts(Search(PROFILE), [
            (1, "a", "?ovenhart COVEN-\nhart Coven hart Covenhill"),
            (2, "b", "Covenley Cowanhart"),
            (3, "c", "Thomas Cavinor Chevner Gavenor"),
            (4, "d", "Mary Ellen covenant covenants covenanted covenanting covenantor covenantee covens Coventry"),
            (5, "e", "cov covn coven covan"),
        ])
        self.assertEqual(summary["strong"], [1])
        self.assertEqual(summary["medium"], [2])
        self.assertEqual(summary["sound_only"], [3])
        self.assertEqual(summary["tier2_only"], [4])
        self.assertEqual(summary["tier2_only_by_term"], {"mary ellen": [4]})
        self.assertEqual(summary["review_only_terms"], [5])
        self.assertEqual([r[2] for r in rows if r[4] == "strong"],
                         ["?ovenhart", "COVENhart", "Covenhart", "Covenhill"])
        self.assertEqual([r[2] for r in rows if r[4] == "medium"], ["Covenley", "Cowanhart"])
        self.assertEqual([r[2] for r in rows if r[4] == "sound-alike"], ["Cavinor", "Chevner", "Gavenor"])
        self.assertFalse(any(r[3] == 2 for r in rows))
        self.assertEqual(sum(summary["common_exclusions"].values()), 8)

    def test_words_split_at_line_ends(self):
        for split in ("Coven-\nhart", "Coven=\nhart", "Coven=\n=hart", "Coven= \r\n  =hart", "Coven-\n-hart"):
            self.assertEqual(join_breaks(split), "Covenhart")
            self.assertEqual(scan_texts(Search(PROFILE), [(1, "a", split)])[1]["strong"], [1])
        for kept in ("12 =\nfive", "x =\nfive", "12=\nfive", "total=\n5", "Coven=\nHart", "Coven=hart",
                     "Coven=\n\nhart", "sold-\n- also"):
            self.assertEqual(join_breaks(kept), kept)

    def test_markers_do_not_hide_a_struck_name_or_invent_one(self):
        rows, summary = scan_texts(Search(PROFILE), [
            (1, "a", "Covenhart [illegible] and [struck through: Covenhart] again"),
            (2, "b", "[illegible] only"),
        ])
        self.assertEqual(summary["strong"], [1])
        self.assertEqual(["Covenhart", "Covenhart"], [r[2] for r in rows if r[0] == 1 and r[4] == "strong"])
        self.assertFalse(any(r[0] == 2 for r in rows))

    def test_confirmation_window_and_profile(self):
        search = Search(dict(PROFILE, surname="Example", exact=[], fragments=[], patterns=[]))
        rows, _, _ = search.search(1, "test", "Covenhart Example " + "word " * 59 + "St. Swithin Parish Thomas")
        self.assertEqual([(r[2], r[4]) for r in rows if r[4] != "sound-alike"],
                         [("Example", "strong"), ("St Swithin Parish", "confirm")])


class FilmTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.scans = Path(temp.name) / "FamilySearch-Test"
        self.scans.mkdir()
        self.work = Path(temp.name) / "review"

    def scan(self, number, text=None):
        image = self.scans / f"film__{number}-ABCD-1234-XYZ-{number}.jpg"
        image.touch()
        if text is not None:
            (self.scans / f"other__0999-ABCD-1234-XYZ-{number}.txt").write_text(text, encoding="utf8")
        return image

    def invoke(self, *args, error=None):
        err = io.StringIO()
        output = io.StringIO()
        with patch.object(sys, "argv", ["film.py", *map(str, args)]), redirect_stdout(output), redirect_stderr(err):
            if error is None:
                film.main()
            else:
                with self.assertRaises(SystemExit):
                    film.main()
                self.assertIn(error, err.getvalue())
        return output.getvalue()

    def reader_job(self, **settings):
        for i in range(1, 6):
            self.scan(i, "Covenhart")
        settings = dict(PROFILE["reader"], model="test-model", concurrency=4, **settings)
        profile = self.work.with_suffix(".json")
        profile.write_text(json.dumps(dict(PROFILE, reader=settings)))
        self.invoke("review", self.scans, "--work", self.work, "--profile", profile)
        profile.write_text("{}")
        state = film.read_json(self.work / "film.json")
        entries = [dict(e, stem=Path(e["file"]).stem) for e in state["pages"]]
        folder = self.work / "readers"
        (folder / "text").mkdir(parents=True)
        (folder / "manifest.json").write_text(json.dumps(dict(scans=str(self.scans), order="name", pages=entries)))
        return settings, entries, folder / "text"

    def test_full_handoff_needs_approval_but_no_pilot(self):
        for number, settings in enumerate(({}, {"pilot_size": 3})):
            self.work = self.work.with_name(f"review{number}")
            _, entries, text = self.reader_job(**settings)
            args = ["handoff", self.work, "full", "--context", "Index", "--available-model", "test-model"]
            self.invoke(*args, error="Wait for approval")
            self.assertFalse((self.work / "full-args.json").exists())
            full = json.loads(self.invoke(*args, "--approved"))
            self.assertEqual((full["model"], full["concurrency"]), ("test-model", 4))
            self.assertNotIn("pages", full)
            self.assertIn("Transcribe every spelling of Covenhart and related surnames exactly as written.",
                          full["context"])
            (text / (entries[0]["stem"] + ".txt")).write_text("first")
            self.assertEqual(json.loads(self.invoke(*args, "--approved")), full)

    def test_full_handoff_after_a_pilot_with_other_settings(self):
        settings, _, _ = self.reader_job()
        other = self.work.with_name("other.json")
        other.write_text(json.dumps({"reader": dict(settings, model="other-model")}))
        frozen = self.work.with_name("frozen.json")
        frozen.write_text(json.dumps({"reader": settings}))
        args = ["--context", "Index", "--available-model", "test-model", "--available-model", "other-model",
                "--approved"]
        pilot = json.loads(self.invoke("handoff", self.work, "pilot", *args, "--reader-profile", other))
        self.assertEqual(len(pilot["pages"]), 3)
        self.invoke("handoff", self.work, "full", *args, error="pilot used other settings")
        self.invoke("handoff", self.work, "full", *args, "--reader-profile", other, error="incomplete")
        full = json.loads(self.invoke("handoff", self.work, "full", *args, "--reader-profile", frozen))
        self.assertEqual(full["model"], "test-model")

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_workflow_stops_when_the_first_scan_goes_wrong(self):
        root = self.work.with_name("workflow")
        root.mkdir()
        module = root / "workflow.mjs"
        shutil.copy(SCRIPTS.parent / "assets" / "transcribe-workflow.js", module)
        (root / "run.mjs").write_text("""
import { run } from './workflow.mjs';
const [work, first] = process.argv.slice(2);
let calls = 0;
const ctx = {
  args: { work, context: 'test' }, log() {}, phase() {},
  step: (key, make) => make(),
  parallel: (thunks) => Promise.all(thunks.map((thunk) => thunk())),
  agent: async () => (calls++ ? { text: 'word '.repeat(90), note: '' } : JSON.parse(first)),
};
let error = '';
const result = await run(ctx).catch((e) => { error = e.message; });
console.log(JSON.stringify({ calls, error, done: result && result.done }));
""", encoding="utf8")

        def attempt(name, first, hint):
            work = root / name
            (work / "hints").mkdir(parents=True)
            pages = [{"page": i, "stem": f"s{i}", "tiles": ["1.jpg"], "layout": "single", "hint": bool(hint)}
                     for i in (1, 2, 3)]
            (work / "manifest.json").write_text(json.dumps({"pages": pages}))
            (work / "hints" / "s1.txt").write_text("word " * hint)
            result = json.loads(subprocess.run(
                ["node", str(root / "run.mjs"), str(work), json.dumps(first)],
                check=True, capture_output=True, text=True).stdout)
            return result, sorted(p.name for p in (work / "text").iterdir())

        for name, first, hint, reason in (("failed", None, 0, "no text"), ("junk", {"text": "x", "note": ""}, 900, "only 1 words")):
            result, files = attempt(name, first, hint)
            self.assertEqual(result["calls"], 1)
            self.assertIn(reason, result["error"])
            self.assertNotIn("s1.txt", files)
        for name, text, hint in (("blank", "[blank]", 0), ("card", "Deed Book 3", 20), ("good", "word " * 100, 900)):
            result, files = attempt(name, {"text": text, "note": ""}, hint)
            self.assertEqual((result["calls"], result["error"], result["done"]), (3, "", 3))
            self.assertEqual(files, ["s1.txt", "s2.txt", "s3.txt"])

    def test_optional_pilot_uses_frozen_approved_settings(self):
        settings, entries, text = self.reader_job(pilot_size=2)
        args = ["--context", "Index", "--available-model", "test-model"]
        self.invoke("handoff", self.work, "pilot", *args, error="Wait for approval")
        self.invoke("handoff", self.work, "pilot", *args[:-1], "other", "--approved", error="not confirmed")
        args.append("--approved")
        pilot = json.loads(self.invoke("handoff", self.work, "pilot", *args))
        self.assertEqual(pilot["pages"], [1, 5])
        self.assertEqual((pilot["model"], pilot["reasoningEffort"], pilot["concurrency"]),
                         ("test-model", "high", 4))
        (text / (entries[0]["stem"] + ".txt")).write_text("first")
        self.assertEqual(json.loads(self.invoke("handoff", self.work, "pilot", *args)), pilot)
        self.invoke("handoff", self.work, "full", *args, error="incomplete")
        (text / (entries[-1]["stem"] + ".txt")).write_text("last")
        full = json.loads(self.invoke("handoff", self.work, "full", *args))
        self.assertEqual(full, {k: v for k, v in pilot.items() if k != "pages"})
        for override in ({"pilot_size": 0}, {"concurrency": True}, {"model": ""},
                         {"reasoning_effort": "invalid"}, {"fallback_requires_approval": False}):
            with self.assertRaises(ValueError):
                film.reader_settings({"reader": dict(settings, **override)})

    def test_placement_decisions_control_assembly(self):
        self.scan(1, "Some unique words appear here\nand other words follow")
        self.invoke("review", self.scans, "--work", self.work, "--profile", "example")
        trial = self.work / "placement-v1"
        trial.mkdir()
        (trial / "trial.json").write_text(json.dumps({
            "groups": {"1": "index-lines"}, "samples": [1], "selected": [], "probes": []}))
        self.invoke("assemble", self.work, error="Review trial crops")
        mapping = trial / "test.csv"
        mapping.write_text("group,mode,visual_evidence\nindex-lines,oneline,\n")
        self.invoke("choose", self.work, "--approved-map", mapping, error="visual evidence")
        mapping.write_text("group,mode,visual_evidence\nindex-lines,oneline,better row alignment\n")
        self.invoke("choose", self.work, "--approved-map", mapping)
        self.invoke("assemble", self.work, "--mode", "lines", error="cannot override")
        self.invoke("assemble", self.work)
        copy = next((self.work / "combined-v1" / "pdf-text").glob("*.txt"))
        self.assertEqual(copy.read_text(), "Some unique words appear here and other words follow\n")
        self.assertEqual(placement.probes("Twice twice unique common", "Common"), ["unique"])
        self.assertEqual(placement.samples({1: "index", 3: "spread", 6: "single"}, set()), [1, 3, 6])

    def test_trial_finishes_when_words_are_placed_past_the_page_edge(self):
        try:
            import pypdfium2  # noqa: F401
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest("Placement trials require Pillow and pypdfium2")
        # Centers in points from the lower left of a 500 x 700 page; Court is wholly past the edge.
        placed = {"Inside": (200, 400), "Court": (690, 400), "Above": (200, 900), "Below": (200, -200)}
        drawing = "".join(f"BT /F 12 Tf {x} {y} Td ({word}) Tj ET\n" for word, (x, y) in placed.items())
        pdf = ("%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
               "2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
               "3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 500 700]/Contents 4 0 R"
               "/Resources<</Font<</F 5 0 R>>>>>>endobj\n"
               f"4 0 obj<</Length {len(drawing)}>>stream\n{drawing}endstream endobj\n"
               "5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
               "trailer<</Root 1 0 R>>\n%%EOF\n").encode()

        def fake_jpg2pdf(command, **_):
            out = Path(command[command.index("-o") + 1])
            out.write_bytes(pdf)
            out.with_suffix(".txt").write_text("nothing")

        self.scan(1)
        state = {"scans": str(self.scans), "selection": {"selected": []}, "profile": {"min_words": 1, "min_letters": 2},
                 "pages": [{"page": 1, "file": next(self.scans.glob("*.jpg")).name, "size": [500, 700]}]}
        labels, draw_text = [], ImageDraw.ImageDraw.text

        def record(draw, xy, text, *args, **kwargs):
            labels.append(text)
            return draw_text(draw, xy, text, *args, **kwargs)
        folder = self.work / "placement-v1"
        with patch.object(placement.subprocess, "run", fake_jpg2pdf), redirect_stdout(io.StringIO()), \
                patch.object(ImageDraw.ImageDraw, "text", record):
            placement.trial(folder, state, {1: " ".join(placed)}, set(), set(), self.work)
        self.assertEqual({label.split()[1] for label in labels if "off the page" in label}, {"Court", "Above", "Below"})
        self.assertFalse([label for label in labels if "no unique hit" in label])
        centers = {r["term"]: r["center"] for r in film.read_json(folder / "trial.json")["probes"]}
        self.assertGreater(centers["Court"][0], 1.3)
        self.assertLess(centers["Above"][1], 0)
        self.assertGreater(centers["Below"][1], 1)
        with Image.open(folder / "review-1.png") as sheet:
            self.assertEqual(sheet.size, (660 * 3, 222 * 4))

    def test_adjacent_is_only_a_proposal(self):
        records = {"a": {"kind": "image", "id": "id", "created": 1},
                   "b": {"kind": "unnamed", "created": 1.5}}
        self.assertEqual(preflight.proposal_pairs(records)["id"], [("a", "b", 0.5)])
        records["c"] = {"kind": "unnamed", "created": 1.6}
        self.assertFalse(preflight.proposal_pairs(records))
        records["c"] = {"kind": "image", "created": 0.9}
        self.assertFalse(preflight.proposal_pairs(records))

    def test_bulk_approval_requires_unchanged_proposal_and_respects_ids(self):
        first, second = self.scan(1), self.scan(2, "named")
        unnamed = self.scans / "download (1).txt"
        unnamed.write_text("anonymous")
        named = next(self.scans.glob("other*.txt"))
        records = {}
        for path, kind in [(first, "image"), (second, "image"), (unnamed, "unnamed"), (named, "text")]:
            records[path.name] = dict(kind=kind, id=preflight.identity(path.stem)[1],
                                      sha256=preflight.digest(path), flags=[])
        rows = [dict.fromkeys(preflight.FIELDS, "") for _ in range(2)]
        for i, path in enumerate((first, second), 1):
            rows[i-1].update(counter=i, original_jpg=path.name, image_id=records[path.name]["id"])
        rows[0].update(proposed_txt=unnamed.name, adjacent_jpg=first.name, delay_seconds=0.5)
        rows[1].update(source_txt=named.name, txt_candidates=named.name)
        report = dict(scans=str(self.scans), film="Test", files=records, rows=rows)
        film.save(self.work / "preflight.json", film.formatted(report))
        mapping = self.work / "mapping.csv"
        film.save(mapping, film.table(preflight.FIELDS, [r.values() for r in rows]))
        out = self.work.parent / "ordered"
        cmd = ["normalize", self.work, "--approved-map", mapping, "--output", out]
        self.invoke(*cmd, error="Resolve source_txt")
        self.assertFalse(out.exists())
        original = mapping.read_text()
        mapping.write_text(original.replace(unnamed.name, "download (9).txt"))
        self.invoke(*cmd, "--accept-adjacent", error="proposal changed")
        mapping.write_text(original)
        self.invoke(*cmd, "--accept-adjacent")
        self.assertEqual([p.read_text() for p in sorted(out.glob("*.txt"))], ["anonymous", "named"])

    def test_preflight_conflicts_and_explicit_resolution(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Preflight requires the existing jpg2pdf Pillow environment")
        first = self.scans / "Test__0001-ABCD-1234-XYZ-A.jpg"
        second = self.scans / "Other__0003-ABCD-1234-XYZ-B.jpg"
        copy = self.scans / "Test__0001-ABCD-1234-XYZ-A (1).jpg"
        Image.new("RGB", (80, 100), "white").save(first)
        second.write_bytes(first.read_bytes())
        Image.new("RGB", (80, 100), "black").save(copy)
        first.with_suffix(".txt").write_text("one")
        copy.with_suffix(".txt").write_text("two")
        incomplete = self.scans / "temp.crdownload"
        incomplete.write_text("partial")
        self.invoke("preflight", self.scans, "--work", self.work)
        report = film.read_json(self.work / "preflight.json")
        self.assertIn("gap: 2-2", report["issues"])
        self.assertIn("same bytes across IDs", report["rows"][0]["flags"])
        self.assertIn("ambiguous text", report["rows"][0]["flags"])
        self.assertIn("wrong film", report["rows"][1]["flags"])
        out = self.work.parent / "ordered"
        self.invoke("normalize", self.work, "--approved-map", self.work / "mapping.csv",
                    "--output", out, error="Incomplete downloads")
        incomplete.unlink()
        self.work = self.work.parent / "again"
        self.invoke("preflight", self.scans, "--work", self.work)
        mapping = self.work / "mapping.csv"
        self.invoke("normalize", self.work, "--approved-map", mapping, "--output", out, error="Resolve original")
        with mapping.open() as handle:
            rows = list(csv.DictReader(handle))
        rows[0].update(original_jpg=first.name, source_txt=copy.with_suffix(".txt").name)
        rows[1]["original_jpg"] = "SKIP"
        with mapping.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=preflight.FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        self.invoke("normalize", self.work, "--approved-map", mapping, "--output", out)
        self.assertEqual(next(out.glob("*.txt")).read_text(), "two")
        self.assertEqual(len(list(out.glob("*.jpg"))), 1)
        self.assertIn(second.name, (out / "unused.csv").read_text())
        self.assertEqual(first.with_suffix(".txt").read_text(), "one")
        self.invoke("normalize", self.work, "--approved-map", mapping, "--output", out, error="already exists")

    def test_full_id_ambiguity_combined_text_and_order(self):
        ten = self.scan(10, "Covenhart")
        two = self.scan(2, "No match")
        two.with_suffix(".txt").write_text("Covenhart")
        (self.scans / "FamilySearch-Test.txt").write_text("Covenhart")
        (self.scans / "film__2-ABCD-1234-XYZ-2 (1).jpg").touch()
        entries, originals, report = inventory(self.scans, "name", PROFILE)
        self.assertEqual(entries[-1]["file"], ten.name)
        self.assertEqual(originals, {3: "Covenhart"})
        self.assertEqual(report["ignored"], ["FamilySearch-Test.txt"])
        self.assertEqual(report["missing"], [1, 2])
        for message in ("Duplicate image ID", "Duplicate counter", "Counter gap", "ambiguous"):
            self.assertTrue(any(message in w for w in report["warnings"]))
        os.utime(ten, (1_000_000, 1_000_000))
        self.assertEqual(inventory(self.scans, "modified", PROFILE)[0][0]["file"], ten.name)

    def test_manual_selection_persists_and_detects_drift(self):
        for i in range(1, 8):
            self.scan(i, "Thomas Cavinor")
        self.invoke("review", self.scans, "--work", self.work, "--profile", "example")
        selected = self.work / "selected.txt"
        self.assertEqual(selected.read_text(), "")
        self.invoke("select", self.work, "--add", "1,6-7")
        self.invoke("select", self.work, "--add", "4", "--exclude", "2")
        self.assertEqual(selected.read_text().split(), ["1", "3", "4", "5", "6", "7"])
        self.invoke("select", self.work, "--add", "8", error="Not a page")
        self.invoke("review", self.scans, "--work", self.work, "--profile", "example", error="not empty")
        self.scan(8)
        self.invoke("prepare", self.work, error="Film, order or paired text changed")

    def test_review_never_assumes_a_surname(self):
        self.scan(1, "Covenhart")
        self.invoke("review", self.scans, "--work", self.work, error="--profile")
        self.assertFalse(self.work.exists())
        self.assertIn("Surname searched for: Covenhart",
                      self.invoke("review", self.scans, "--work", self.work, "--profile", "example"))

    def test_no_reader_run_and_changed_text(self):
        self.scan(1, "ordinary text with no matching surname")
        self.invoke("review", self.scans, "--work", self.work, "--profile", "example")
        self.invoke("prepare", self.work, error="No scans selected")
        self.invoke("assemble", self.work)
        out = self.work / "combined-v1"
        self.assertIn("familysearch", (out / "sources.csv").read_text())
        next(self.scans.glob("*.txt")).write_text("Covenhart")
        self.invoke("assemble", self.work, error="paired text changed")

    def test_comparison_and_safe_assembly(self):
        for i in range(1, 6):
            self.scan(i, {2: "Covenhart", 4: "A line with two words\nanother line \u2503 here"}.get(i))
        self.invoke("review", self.scans, "--work", self.work, "--profile", "example")
        self.assertEqual((self.work / "selected.txt").read_text().split(), ["1", "2", "3"])
        state = film.read_json(self.work / "film.json")
        entries = [{"page": e["page"], "file": e["file"], "stem": Path(e["file"]).stem,
                    "size": [200, 100], **({"selected": False} if e["page"] > 3 else {})}
                   for e in state["pages"]]
        folder = self.work / "readers"
        text = folder / "text"
        text.mkdir(parents=True)
        manifest = folder / "manifest.json"
        manifest.write_text(json.dumps(dict(scans=str(self.scans), order="name", pages=entries)))
        self.invoke("select", self.work, "--exclude", "2", error="may only grow")
        (folder / "hints").mkdir()
        hint = folder / "hints" / (entries[1]["stem"] + ".txt")
        hint.write_text("manual corrections")
        self.invoke("prepare", self.work, error="Reader hint changed")
        self.assertEqual(hint.read_text(), "manual corrections")
        self.invoke("assemble", self.work, error="Missing/empty")
        source = "Coven=\n=hart[?]\n" + "word " * 40
        for i, body in enumerate(("[blank]", "word " * 40, source)):
            (text / (entries[i]["stem"] + ".txt")).write_text(body)
        self.invoke("compare", self.work)
        comparison = film.read_json(self.work / "comparison-v1" / "comparison.json")
        self.assertEqual(comparison["familysearch_only"], [2])
        self.assertEqual(comparison["reader_only"], [3])
        self.assertEqual(comparison["boundaries"], {"3": [4]})
        self.invoke("assemble", self.work, error="short/blank")
        self.invoke("assemble", self.work, "--accept-short", "1")
        out = self.work / "combined-v1"
        with (out / "sources.csv").open() as f:
            self.assertEqual([r["source"] for r in csv.DictReader(f)],
                             ["reader", "reader", "reader", "familysearch", "none"])
        name = entries[2]["stem"] + ".txt"
        self.assertEqual((text / name).read_text(), source)
        self.assertTrue((out / "pdf-text" / name).read_text().startswith("Covenhart[?]"))
        copy = out / "pdf-text" / (entries[3]["stem"] + ".txt")
        self.assertEqual(copy.read_text(), "A line with two words\n===RIGHT PAGE===\nanother line here\n")
        self.invoke("assemble", self.work, "--accept-short", "1")
        copy.write_text("manual edits")
        self.invoke("assemble", self.work, "--accept-short", "1", error="Different output")
        self.assertEqual(copy.read_text(), "manual edits")
        older = self.work / "combined-older" / "pdf-text"
        with patch.object(film, "join_breaks", join_hyphens):
            self.invoke("assemble", self.work, "--accept-short", "1", "--label", "older")
        before = (older / name).read_text()
        self.assertIn("predates", self.invoke("assemble", self.work, "--accept-short", "1", "--label", "older"))
        self.assertEqual((older / name).read_text(), before)
        entries[1]["selected"] = False
        manifest.write_text(json.dumps(dict(scans=str(self.scans), order="name", pages=entries)))
        self.invoke("compare", self.work, error="Reader selection differs")


class CropTests(unittest.TestCase):
    TOP, FOOT = 120, 1680

    def setUp(self):
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest("Cropping requires the existing jpg2pdf Pillow environment")
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import prepare
        self.prepare = prepare
        # An open book on flat black film, well lit from 200 to 1480 and nearly as dark as the film
        # at its top and foot. The lit part is wider than tall; the whole page is not.
        self.image = Image.new("L", (1600, 1800), 14)
        draw = ImageDraw.Draw(self.image)
        for top, bottom, light in ((self.TOP, 200, 40), (200, 1480, 180), (1480, self.FOOT, 34)):
            for x in range(80, 1520, 32):
                draw.rectangle((x, top, x + 15, bottom - 1), fill=light)
                draw.rectangle((x + 16, top, x + 31, bottom - 1), fill=light - 12)
        draw.rectangle((784, self.TOP, 799, self.FOOT - 1), fill=16)

    def run_prepare(self, scans, work):
        output = io.StringIO()
        with patch.object(sys, "argv", ["prepare.py", str(scans), str(work)]), redirect_stdout(output):
            self.assertEqual(self.prepare.main(), 0)
        return output.getvalue(), [e["boxes"] for e in film.read_json(work / "manifest.json")["pages"]]

    def test_dark_top_and_foot_are_kept_without_the_film(self):
        (_, top, _, bottom), gutter, _ = self.prepare.analyse(self.image)
        self.assertTrue(self.TOP - 40 <= top <= self.TOP, top)
        self.assertTrue(self.FOOT <= bottom <= self.FOOT + 40, bottom)
        self.assertTrue(776 <= gutter <= 800, gutter)
        layout, boxes = self.prepare.sections(self.image, "auto")
        self.assertEqual(layout, "spread")
        self.assertEqual(boxes["2-left-bottom"][3], bottom)

    def test_rerun_replaces_short_sections_but_not_what_readers_saw(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as temp:
            scans, work = Path(temp) / "scans", Path(temp) / "work"
            scans.mkdir()
            for name in ("1-read", "2-unread", "3-by-hand"):
                self.image.save(scans / (name + ".jpg"), quality=95)
            with patch.object(self.prepare, "page_rows", lambda px, w, h, first, last: (first, last)):
                _, old = self.run_prepare(scans, work)
            text = work / "text" / "1-read.txt"
            text.write_text("paid transcript")
            manifest = film.read_json(work / "manifest.json")
            by_hand = {k: [0, 0 if b[1] < 700 else b[1], 1600, b[3] if b[3] < 1100 else 1800]
                       for k, b in old[2].items()}
            manifest["pages"][2]["boxes"] = by_hand
            (work / "manifest.json").write_text(json.dumps(manifest))
            for label, box in by_hand.items():
                self.image.crop(box).save(work / "tiles" / "3-by-hand" / (label + ".jpg"))

            def tiles():
                return {p.relative_to(work).as_posix(): p.read_bytes() for p in work.glob("tiles/*/*.jpg")}

            before = tiles()
            output, new = self.run_prepare(scans, work)
            self.assertIn("1 scans had sections of another size, now cut again: 2\n", output)
            self.assertRegex(output, "1 transcribed scans keep sections .*: 1\n")
            self.assertEqual((new[0], new[2]), (old[0], by_hand))
            self.assertGreaterEqual(new[1]["2-left-bottom"][3], self.FOOT)
            after = tiles()
            self.assertEqual({k.split("/")[1] for k in before if before[k] != after[k]}, {"2-unread"})
            for stem, boxes in zip(("1-read", "2-unread", "3-by-hand"), new):
                for label, (left, top, right, bottom) in boxes.items():
                    with Image.open(work / "tiles" / stem / (label + ".jpg")) as tile:
                        self.assertEqual(tile.size, (right - left, bottom - top))
            self.assertEqual(text.read_text(), "paid transcript")
            output, again = self.run_prepare(scans, work)
            self.assertEqual((again, tiles()), (new, after))
            self.assertNotIn("cut again: ", output)


if __name__ == "__main__":
    unittest.main()
