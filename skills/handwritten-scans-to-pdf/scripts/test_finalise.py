import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import finalise


class ReplaceWholeTests(unittest.TestCase):
    def test_does_not_change_part_of_another_word(self):
        text, count = finalise.replace_whole("Pinyear and Pinyearson", "Pinyear", "Puryear")
        self.assertEqual(("Puryear and Pinyearson", 1), (text, count))

    def test_replaces_a_phrase(self):
        text, count = finalise.replace_whole("John Smith and Johnson Smith", "John Smith", "Jon Smith")
        self.assertEqual(("Jon Smith and Johnson Smith", 1), (text, count))

    def test_matches_a_value_that_ends_with_punctuation(self):
        text, count = finalise.replace_whole("Thos. Pinyear and Thos Pinyear", "Thos.", "Thomas")
        self.assertEqual(("Thomas Pinyear and Thos Pinyear", 1), (text, count))

    def test_matches_a_value_that_begins_with_punctuation(self):
        text, count = finalise.replace_whole("paid &c and more", "&c", "etc")
        self.assertEqual(("paid etc and more", 1), (text, count))

    def test_leaves_markers_and_uncertain_readings_alone(self):
        text, count = finalise.replace_whole("Pinyear[?] [illegible] [struck through: Pinyear]",
                                            "Pinyear", "Puryear")
        self.assertEqual(("Puryear[?] [illegible] [struck through: Puryear]", 2), (text, count))


class FinaliseReplaceTests(unittest.TestCase):
    def test_replace_on_assembled_transcripts_is_whole_word(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            (work / "text").mkdir()
            (work / "manifest.json").write_text(json.dumps({
                "pages": [{"page": 1, "stem": "scan1"}]
            }), encoding="utf-8")
            (work / "text" / "scan1.txt").write_text("Pinyear Pinyearson\n", encoding="utf-8")
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(0, finalise.main([str(work), "--replace", "Pinyear=Puryear"]))
            self.assertEqual("Puryear Pinyearson\n", (work / "text-final" / "scan1.txt").read_text(encoding="utf-8"))
            self.assertIn("replaced 'Pinyear': 1", output.getvalue())


if __name__ == "__main__":
    unittest.main()
