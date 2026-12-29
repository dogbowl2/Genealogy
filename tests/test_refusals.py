#!/usr/bin/env python3
"""Offline tests for tools/refusals.py. A refusal has a name, and it is never "not found"."""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import refusals  # noqa: E402

RESULTS = b"<html><title>Search results</title><body>" + b"<p>Abraham Lincoln, 51, lawyer, Springfield</p>" * 200
CHALLENGE = b"<html><head><title>Just a moment...</title></head><body><div id='cf-challenge-running'></div></body></html>"


class MarkTests(unittest.TestCase):
    def test_each_kind_has_its_marks(self):
        for kind, status, page in (
            ("captcha", 403, CHALLENGE), ("captcha", 200, CHALLENGE), ("captcha", 503, b"<title>Just a moment...</title>"),
            ("captcha", 200, b"<title>Making sure you're not a bot!</title>"), ("captcha", None, b"<p>Please complete the CAPTCHA to go on.</p>"),
            ("captcha", 200, b"<html><iframe src='/_Incapsula_Resource?x=1'>Request unsuccessful. Incapsula incident ID: 1-2</iframe></html>"),
            ("captcha", 200, b"<script src='https://challenges.cloudflare.com/turnstile/v0/api.js'></script><p>One moment</p>"),
            ("login", 401, b""), ("login", 200, b"<form><input type='password' name='p'></form>"), ("login", 200, b"<p>Please sign in to continue.</p>"),
            ("too-many", 429, b""), ("too-many", 429, CHALLENGE), ("too-many", 200, b"<h1>Too Many Requests</h1>"),
            ("blocked", 403, b""), ("blocked", 451, b""), ("blocked", 200, b"<title>Access Denied</title>You don't have permission to access this server."),
            ("blocked", 200, "<title>Toegang geweigerd</title>"), ("blocked", 200, b"<p>Zugriff verweigert</p>"),
            ("error", 500, b""), ("error", 503, b""), ("error", 504, b"<p>upstream</p>"), ("error", 200, b"<title>502 Bad Gateway</title>"),
            ("paywall", 402, b""), ("paywall", 200, b"<p>Subscribe to view this record.</p>"),
        ):
            with self.subTest(kind=kind, status=status, page=page[:40]):
                self.assertEqual(refusals.name(status, page), kind)

    def test_a_real_answer_is_no_refusal(self):
        long_page = RESULTS + b"<a href='/login'>Sign in to continue</a><script src='https://www.google.com/recaptcha/api.js'></script><input type='password'></body></html>"
        for status, page in ((200, long_page), (200, b'{"results": []}'), (200, b"<title>0 results</title><p>No records found for Dinkel.</p>"), (200, b""), (None, b""),
                             (404, b"<title>Not found</title>"), (404, CHALLENGE), (301, b""),
                             (200, RESULTS + b"<p>ACCESS DENIED TO THE PRESS, says the Journal of 1860. Too many requests for pardon.</p>")):
            with self.subTest(status=status, page=page[-60:]):
                self.assertEqual(refusals.name(status, page), "")

    def test_only_the_first_part_of_a_page_is_read(self):
        self.assertEqual(refusals.name(200, b" " * refusals.LOOK + CHALLENGE), "")

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page.html"
            page.write_bytes(CHALLENGE)
            for argv, code, word in ((["--status", "403", "--body-file", str(page)], 1, "captcha: this answer looks like a check for humans"),
                                     (["--status", "200"], 0, "No mark of a refusal"), ([], 2, ""), (["--body-file", str(page) + ".missing"], 2, "")):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(refusals.main(argv), code, argv)
                self.assertIn(word, out.getvalue())
                self.assertTrue(code != 2 or err.getvalue(), "a refusal of the tool says what to do")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                refusals.main(["--status", "403", "--body-file", str(page)])
            self.assertNotIn("coord.py", out.getvalue())
            self.assertNotIn("desk.py", out.getvalue())
            self.assertIn("Give the search to a person", out.getvalue())


if __name__ == "__main__":
    unittest.main()
