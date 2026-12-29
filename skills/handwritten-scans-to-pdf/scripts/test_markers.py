import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import score
from markers import for_matching


class MarkerTests(unittest.TestCase):
    def test_matching_keeps_struck_wording_and_drops_unread_markers(self):
        text = for_matching("Tarrant[?] [illegible] [struck through: Burford] ===RIGHT PAGE===")
        self.assertIn("Tarrant", text)
        self.assertIn("Burford", text)
        self.assertNotIn("illegible", text.lower())
        self.assertNotIn("[?]", text)
        self.assertNotIn("struck", text.lower())

    def test_score_does_not_penalise_markers(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            reference = folder / "reference.txt"
            candidate = folder / "candidate.txt"
            reference.write_text("Carter Tarrant for Cleaning\n", encoding="utf-8")
            candidate.write_text("Carter Tarrant[?] [illegible] for [struck through: Cleaning]\n",
                                 encoding="utf-8")
            output = io.StringIO()
            import sys
            from unittest.mock import patch
            with patch.object(sys, "argv", ["score.py", str(reference), str(candidate)]), redirect_stdout(output):
                self.assertEqual(0, score.main())
            self.assertIn("reference words found 100.0%", output.getvalue())


if __name__ == "__main__":
    unittest.main()
