#!/usr/bin/env python3
"""Offline tests for tools/tree_file.py. Living people stay hidden. No network."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tree_file  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "lincoln.ged"


class TreeFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        self.tree = self.root / "lincoln.ged"
        self.tree.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    def run_tool(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tree_file.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_status_and_python(self):
        self.assertEqual(tree_file.state(), "ready")
        code, out, _ = self.run_tool("status")
        self.assertEqual(code, 0)
        self.assertIn("ready", out)
        with mock.patch.object(tree_file, "NEEDS", (9, 0)):
            self.assertEqual(tree_file.state(), "python")
            self.assertIn("needs Python", self.run_tool("check", str(self.tree))[2])

    def test_living_people_stay_hidden(self):
        program = ("--no-redact", "--no-red", "--no-", "--no", "--n", "--no-redact=1", "--living-cutoff", "--liv", "--with-living", "--strict", "-x")
        files = {"compare": (str(self.tree), str(self.tree)), "find": (str(self.tree), "x")}
        for command in tree_file.COMMANDS:
            for flag in program:
                code, out, err = self.run_tool(command, *files.get(command, (str(self.tree),)), flag)
                self.assertEqual((code, out), (2, ""), f"{command} {flag}")
                self.assertIn("always stay hidden", err)
        self.assertNotIn("redact", str(tree_file.OPTIONS))

    def test_check_hides_the_living_person(self):
        code, out, err = self.run_tool("check", str(self.tree))
        self.assertEqual(code, 0, err)
        self.assertIn("People who may be living are hidden.", out)
        self.assertNotIn("Livingperson", out)
        self.assertNotIn("Secret", out)
        found = json.loads(self.run_tool("check", str(self.tree), "--json")[1])
        blob = json.dumps(found)
        self.assertNotIn("Livingperson", blob)
        self.assertIn("Lincoln", out)

    def test_find_does_not_name_a_living_person(self):
        code, out, err = self.run_tool("find", str(self.tree), "Livingperson")
        self.assertEqual(code, 0, err)
        found = json.loads(out)
        self.assertEqual(found["matches"], [])
        self.assertGreaterEqual(found.get("skipped_living_count", 0), 1)
        self.assertNotIn("Sample", out)
        code, out, err = self.run_tool("find", str(self.tree), "Lincoln")
        self.assertEqual(code, 0, err)
        self.assertIn("Lincoln", out)

    def test_no_network_and_no_token(self):
        with mock.patch.dict(os.environ, {"NARA_API_KEY": "secret", "GITHUB_TOKEN": "secret", "PYTHONPATH": "/nowhere"}):
            env = {k: os.environ[k] for k in tree_file.KEEP if k in os.environ}
            self.assertNotIn("NARA_API_KEY", env)
            self.assertNotIn("GITHUB_TOKEN", env)
            done = tree_file.run(tree_file.program_home(), ["parse", str(self.tree)])
        self.assertEqual(done.returncode, 0, done.stderr)
        parsed = json.loads(done.stdout)
        names = [p["name"] for p in parsed["individuals"].values()]
        self.assertTrue(any(name == "Living" or name.startswith("Living") for name in names) or "Living" in done.stdout)
        self.assertNotIn("Livingperson", done.stdout)

    def test_a_word_too_few_never_opens_another_file(self):
        for command in ("find", "line", "gaps"):
            for more in ((), ("--reference-year", "2000"), ("--reference-year=2000",)):
                code, out, err = self.run_tool(command, str(self.tree), *more)
                self.assertEqual((code, out), (2, ""), command)
                self.assertIn("Also give", err)
        self.assertIn("Give the tree file", self.run_tool("page", "--output", "mine.ged")[2], "the value of an option is not the tree")

    def test_what_a_command_needs(self):
        self.assertIn("Give the tree file", self.run_tool("check", "notes.txt")[2])
        self.assertIn("two tree files", self.run_tool("compare", str(self.tree))[2])
        self.assertIn("--output tree.html", self.run_tool("page", str(self.tree))[2])
        (self.root / "there.html").write_text("mine", encoding="utf-8")
        self.assertIn("is there already", self.run_tool("page", str(self.tree), "--output", "there.html")[2])
        self.assertEqual((self.root / "there.html").read_text(encoding="utf-8"), "mine")
        self.assertEqual(self.run_tool("delta-apply", "a.json")[0], 2, "a command that writes is not for agents")
        self.assertEqual([self.run_tool()[0], self.run_tool("--help")[0]], [2, 0])

    def test_the_skill_names_only_commands_that_exist(self):
        text = (ROOT / "skills" / "family-tree-file" / "SKILL.md").read_text(encoding="utf-8")
        self.assertLessEqual(set(re.findall(r"tree_file\.py ([a-z]+)", text)), {*tree_file.COMMANDS, "status"})
        for command in tree_file.COMMANDS:
            self.assertIn(f"tree_file.py {command} ", text)
        self.assertNotIn("install", text)


if __name__ == "__main__":
    unittest.main()
