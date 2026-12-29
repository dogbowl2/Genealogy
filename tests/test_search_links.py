#!/usr/bin/env python3
"""Offline tests for the genealogy-search-links skill. Nothing here opens a website."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "genealogy-search-links" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import archives  # noqa: E402
import desk_sites  # noqa: E402
import search_links  # noqa: E402


def run_tool(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = search_links.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class SearchLinksTests(unittest.TestCase):
    def test_the_register_covers_about_200_archives(self):
        rows = json.loads((SCRIPTS / "archives.json").read_text(encoding="utf-8"))["archives"]
        self.assertGreaterEqual(len(rows), 200)
        self.assertGreaterEqual(len(archives.people_only()), 14)

    def test_who_familysearch_is_for_a_person(self):
        code, out, _ = run_tool("who", "www.familysearch.org")
        self.assertEqual(code, 2)
        self.assertIn("FOR A PERSON", out)
        self.assertNotIn("coord.py", out)
        self.assertNotIn("desk.py", out)

    def test_who_an_open_archive(self):
        entry = archives.who("catalog.archives.gov")
        self.assertIn(entry["who"], ("program", "person", "letter", "unknown"))

    def test_a_search_link_is_built_without_opening_the_site(self):
        code, out, err = run_tool("link", "--site", "familysearch", "--given", "Anna", "--surname", "Keller",
                                  "--from", "1880", "--place", "Dubuque, Iowa", "--event", "birth")
        self.assertEqual(code, 0, err)
        self.assertIn("familysearch", out.lower())
        self.assertIn("Keller", out)

    def test_sites_for_a_place(self):
        code, out, err = run_tool("sites", "--place", "Dubuque, Iowa", "--from", "1880", "--json")
        self.assertEqual(code, 0, err)
        rows = json.loads(out)
        self.assertGreaterEqual(len(desk_sites.SITES), 60)
        self.assertGreaterEqual(len(rows), 1)
        self.assertTrue(all("key" in row and "name" in row for row in rows))

    def test_closed_lists_people_only_archives(self):
        code, out, _ = run_tool("closed")
        self.assertEqual(code, 0)
        self.assertIn("familysearch.org", out)
        self.assertIn("findagrave.com", out)


if __name__ == "__main__":
    unittest.main()
