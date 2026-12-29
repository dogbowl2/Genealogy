import json
import tempfile
import unittest
from pathlib import Path

import reader_prompt


def write_work(root: Path, hint: bool = False) -> Path:
    work = root / "work"
    (work / "tiles" / "scan1").mkdir(parents=True)
    (work / "text").mkdir()
    (work / "hints").mkdir()
    pages = [{
        "page": 1,
        "stem": "scan1",
        "tiles": ["left-top.jpg", "left-bottom.jpg", "right-top.jpg", "right-bottom.jpg"],
        "layout": "spread",
        "hint": hint,
        "selected": True,
    }]
    (work / "manifest.json").write_text(json.dumps({"pages": pages}), encoding="utf-8")
    if hint:
        (work / "hints" / "scan1.txt").write_text("word " * 120, encoding="utf-8")
    return work


class ReaderPromptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_transcribe_prompt_has_shared_rules_and_no_copilot_tools(self):
        work = write_work(self.root, hint=True)
        prompt = reader_prompt.transcribe_prompt(str(work), reader_prompt.load_manifest(str(work))[0],
                                                 "Virginia court orders", "subagent")
        for phrase in ("===RIGHT PAGE===", "[illegible]", "[struck through:", "[?]", "[blank]",
                       "diplomatic", "image is", "scan1.txt", "Long s", "ordinary s",
                       "ffrancis", "7ber", "Xber", "minims", "generative"):
            self.assertIn(phrase, prompt)
        self.assertIn("do not expand, modernise or annotate", prompt)
        for banned in ("view tool", "dynamic_workflows_manage", "run_dynamic_workflow", "`create`"):
            self.assertNotIn(banned, prompt)
        self.assertIn(str(work / "text" / "scan1.txt"), prompt)
        self.assertIn("hints", prompt)

    def test_check_prompt_keeps_image_as_authority(self):
        work = write_work(self.root)
        (work / "text" / "scan1.txt").write_text("first pass\n", encoding="utf-8")
        (work / "printed").mkdir()
        (work / "printed" / "scan1.txt").write_text("edition\n", encoding="utf-8")
        prompt = reader_prompt.check_prompt(str(work), reader_prompt.load_manifest(str(work))[0],
                                            "Virginia court orders", "printed will book", "self")
        self.assertIn("page images, which are the authority", prompt)
        self.assertIn("printed will book", prompt)
        self.assertIn(str(work / "text2" / "scan1.txt"), prompt)
        self.assertNotIn("view tool", prompt)
        for phrase in ("Long s", "7ber", "ye, yt", "generative"):
            self.assertIn(phrase, prompt)

    def test_write_pending_prompts_and_skip_finished(self):
        work = write_work(self.root)
        self.assertEqual(reader_prompt.main([str(work), "--context", "orders", "--write"]), 0)
        prompt_file = work / "prompts" / "scan1.txt"
        self.assertTrue(prompt_file.is_file())
        written = prompt_file.read_text(encoding="utf-8")
        self.assertIn("Long s", written)
        self.assertIn("generative", written)
        (work / "text" / "scan1.txt").write_text("done\n", encoding="utf-8")
        self.assertEqual(reader_prompt.pending_scans(str(work), "transcribe"), [])

    def test_check_first_rejects_short_hinted_reading(self):
        work = write_work(self.root, hint=True)
        (work / "text" / "scan1.txt").write_text("too short\n", encoding="utf-8")
        self.assertEqual(reader_prompt.main([str(work), "--check-first"]), 1)
        self.assertFalse((work / "text" / "scan1.txt").exists())
        self.assertTrue((work / "text" / "scan1.txt.rejected").exists())

    def test_return_json_prompt_asks_for_json_not_a_file_write(self):
        work = write_work(self.root)
        prompt = reader_prompt.transcribe_prompt(str(work), reader_prompt.load_manifest(str(work))[0],
                                                 "orders", "json")
        self.assertIn("give your final answer as JSON", prompt)
        self.assertIn("do not create or write any files.", prompt)
        self.assertNotIn("view tool", prompt)

    def test_copilot_fallback_prompts_keep_the_same_markers(self):
        root = Path(__file__).resolve().parents[1] / "assets"
        for name in ("transcribe-workflow.js", "check-workflow.js"):
            text = (root / name).read_text(encoding="utf-8")
            for marker in ("[?]", "[illegible]", "[struck through:", "[blank]", "===RIGHT PAGE==="):
                self.assertIn(marker, text)
            for phrase in ("Long s", "ordinary s", "ffrancis", "7ber", "Xber", "minims",
                           "generative", "ye, yt"):
                self.assertIn(phrase, text)

    def test_shared_rules_cover_handwriting_and_image_safeguards(self):
        rules = (Path(__file__).resolve().parents[1] / "assets" / "transcription-rules.md").read_text(
            encoding="utf-8")
        for phrase in ("Long s", "ordinary s", "Doubled ff", "7ber", "Xber", "ye, yt",
                       "I, J and T", "L and S", "F and T", "Minims", "generative",
                       "Cropping, rotating, straightening and contrast"):
            self.assertIn(phrase, rules)
        self.assertIn("Do not expand, modernise or annotate", rules)

    def test_check_first_accepts_blank_and_full_reading(self):
        work = write_work(self.root, hint=True)
        (work / "text" / "scan1.txt").write_text("[blank]\n", encoding="utf-8")
        # [blank] is one word, so a long hint still trips the tenth-of-hint rule.
        (work / "hints" / "scan1.txt").write_text("card\n", encoding="utf-8")
        self.assertEqual(reader_prompt.main([str(work), "--check-first"]), 0)
        (work / "hints" / "scan1.txt").write_text("word " * 120, encoding="utf-8")
        (work / "text" / "scan1.txt").write_text("word " * 20, encoding="utf-8")
        self.assertEqual(reader_prompt.main([str(work), "--check-first"]), 0)


if __name__ == "__main__":
    unittest.main()
