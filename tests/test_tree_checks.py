#!/usr/bin/env python3
"""Offline tests for the extra GEDCOM checks. Every person here is invented."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tree_checks  # noqa: E402
import tree_file  # noqa: E402

HEAD = "0 HEAD\n1 GEDC\n2 VERS 5.5.1\n1 DATE 1 JAN 1900\n1 PLAC London\n"


def write(text: str) -> Path:
    folder = tempfile.TemporaryDirectory()
    path = Path(folder.name) / "tree.ged"
    path.write_text(HEAD + text + "0 TRLR\n", encoding="utf-8")
    write.keepers.append(folder)  # type: ignore[attr-defined]
    return path


write.keepers = []  # type: ignore[attr-defined]


def codes(path: Path, year: int = 2026) -> list[str]:
    return [item["code"] for item in tree_checks.check_file(path, year)]


class StructureTests(unittest.TestCase):
    def test_numeric_tag_misplaced_subtags_and_bad_conc(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 3 CONC text\n1 DATE 2 FEB 1800\n1 PLAC York\n1 PAGE 12\n1 QUAY 3\n"
            "1 NOTE hello\n1 CONC world\n2 CONT more\n"
        )
        found = codes(path)
        self.assertIn("numeric_tag", found)
        self.assertGreaterEqual(found.count("misplaced_subtag"), 4)
        self.assertIn("bad_cont_conc", found)

    def test_head_date_and_place_are_allowed(self):
        path = write("0 @I1@ INDI\n1 NAME Ada /North/\n1 BIRT\n2 DATE 1800\n2 PLAC York\n1 NOTE hello\n2 CONC  world\n2 CONT next\n")
        found = codes(path)
        self.assertNotIn("misplaced_subtag", found)
        self.assertNotIn("bad_cont_conc", found)
        self.assertNotIn("numeric_tag", found)


class LinkTests(unittest.TestCase):
    def test_repeated_events_and_pointers_are_warnings(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 SEX F\n1 SEX F\n1 BIRT\n2 DATE 1800\n1 BIRT\n2 DATE 1801\n"
            "1 DEAT\n2 DATE 1870\n1 DEAT\n2 DATE 1871\n1 BURI\n2 DATE 1870\n1 CHR\n2 DATE 1800\n1 CHR\n2 DATE 1801\n"
            "1 FAMC @F1@\n1 FAMC @F1@\n1 FAMS @F2@\n1 FAMS @F2@\n"
            "0 @F1@ FAM\n1 CHIL @I1@\n1 CHIL @I1@\n1 MARR\n2 DATE 1790\n1 MARR\n2 DATE 1791\n"
            "0 @F2@ FAM\n1 WIFE @I1@\n"
        )
        found = tree_checks.check_file(path, 2026)
        events = [item for item in found if item["code"] == "repeated_event"]
        self.assertTrue(events)
        self.assertTrue(all(item["severity"] == "warning" for item in events))
        self.assertTrue(any(item["code"] == "repeated_link" for item in found))

    def test_links_must_match_on_both_sides(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n"
            "0 @I2@ INDI\n1 NAME Ben /North/\n1 FAMC @F1@\n1 BIRT\n2 DATE 1820\n1 DEAT\n2 DATE 1880\n"
            "0 @F1@ FAM\n1 HUSB @I1@\n1 CHIL @I2@\n"
            "0 @F2@ FAM\n1 CHIL @I2@\n"
        )
        found = codes(path)
        self.assertIn("link_not_reciprocal", found)
        self.assertIn("child_in_several_families", found)


class ChronologyTests(unittest.TestCase):
    def test_burial_order_and_events_after_death(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n1 BURI\n2 DATE 1860\n"
            "0 @I2@ INDI\n1 NAME Ben /North/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n1 BURI\n2 DATE 1875\n"
            "0 @I3@ INDI\n1 NAME Cara /North/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n1 RESI\n2 DATE 1880\n1 PROB\n2 DATE 1872\n"
            "0 @I4@ INDI\n1 NAME Dora /North/\n1 DEAT\n2 DATE BEF 1870\n1 BURI\n2 DATE AFT 1870\n"
        )
        found = codes(path)
        self.assertIn("burial_before_death", found)
        self.assertIn("burial_long_after_death", found)
        self.assertIn("event_after_death", found)
        self.assertEqual(sum(1 for code in found if code == "event_after_death"), 1, "probate after death is ignored")
        burial_issues = [item for item in tree_checks.check_file(path, 2026) if item["xref"] == "@I4@" and "burial" in item["code"]]
        self.assertEqual(burial_issues, [], "BEF and AFT flag only when no reading is possible")

    def test_softer_warnings_do_not_repeat_kit_errors(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 SEX F\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1910\n"
            "0 @I2@ INDI\n1 NAME Ben /North/\n1 SEX M\n1 BIRT\n2 DATE 1730\n1 DEAT\n2 DATE 1810\n"
            "0 @I3@ INDI\n1 NAME Cara /North/\n1 BIRT\n2 DATE 1812\n1 DEAT\n2 DATE 1880\n"
            "0 @I4@ INDI\n1 NAME Dora /North/\n1 BIRT\n2 DATE 1806\n1 DEAT\n2 DATE 1880\n"
            "0 @F1@ FAM\n1 HUSB @I2@\n1 WIFE @I1@\n1 CHIL @I3@\n1 CHIL @I4@\n1 MARR\n2 DATE 1813\n"
            "0 @I5@ INDI\n1 NAME Eve /West/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1930\n"
        )
        found = tree_checks.check_file(path, 2026)
        codes_found = [item["code"] for item in found]
        self.assertIn("long_lifespan", codes_found)  # Ada 1800-1910 is 110 years, over 105 and not over 120
        self.assertNotIn("implausible_lifespan", codes_found)
        self.assertTrue(any(item["code"] == "young_parent" and item["xref"] == "@I3@" for item in found), "mother was 12")
        self.assertTrue(any(item["code"] == "old_parent" and "Father" in item["message"] for item in found))
        self.assertTrue(any(item["code"] == "young_marriage" for item in found))
        # Kit errors stay out of this module: a 130-year life is the kit's error, not this warning.
        long = [item for item in found if item["xref"] == "@I5@" and item["code"] == "long_lifespan"]
        self.assertEqual(long, [])

    def test_adoptive_links_are_not_judged_by_age(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 SEX F\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n"
            "0 @I2@ INDI\n1 NAME Cara /North/\n1 BIRT\n2 DATE 1810\n1 DEAT\n2 DATE 1880\n"
            "1 FAMC @F1@\n2 PEDI adopted\n"
            "0 @F1@ FAM\n1 WIFE @I1@\n1 CHIL @I2@\n"
        )
        found = [item for item in tree_checks.check_file(path, 2026) if item["code"] in ("young_parent", "old_parent")]
        self.assertEqual(found, [])


class GroupAndDuplicateTests(unittest.TestCase):
    def test_disconnected_people(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n1 FAMS @F1@\n"
            "0 @I2@ INDI\n1 NAME Ben /North/\n1 BIRT\n2 DATE 1801\n1 DEAT\n2 DATE 1871\n1 FAMS @F1@\n"
            "0 @F1@ FAM\n1 HUSB @I2@\n1 WIFE @I1@\n"
            "0 @I3@ INDI\n1 NAME Solo /West/\n1 BIRT\n2 DATE 1810\n1 DEAT\n2 DATE 1880\n"
            "0 @I4@ INDI\n1 NAME Ora /East/\n1 BIRT\n2 DATE 1810\n1 DEAT\n2 DATE 1880\n1 FAMS @F2@\n"
            "0 @I5@ INDI\n1 NAME Ned /East/\n1 BIRT\n2 DATE 1811\n1 DEAT\n2 DATE 1881\n1 FAMS @F2@\n"
            "0 @F2@ FAM\n1 HUSB @I5@\n1 WIFE @I4@\n"
        )
        found = tree_checks.check_file(path, 2026)
        self.assertTrue(any(item["code"] == "connected_components" and "3 connected" in item["message"] for item in found))
        self.assertTrue(any(item["code"] == "isolated_person" and item["xref"] == "@I3@" for item in found))
        self.assertTrue(any(item["code"] == "detached_cluster" for item in found))

    def test_broader_duplicates_include_people_with_no_birth_year(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 DEAT\n2 DATE 1870\n1 FAMS @F1@\n"
            "0 @I2@ INDI\n1 NAME Ada /North/\n1 DEAT\n2 DATE 1871\n1 FAMS @F1@\n"
            "0 @I3@ INDI\n1 NAME Ben /North/\n1 FAMS @F1@\n1 DEAT\n2 DATE 1860\n"
            "0 @F1@ FAM\n1 HUSB @I3@\n1 WIFE @I1@\n"
            "0 @F2@ FAM\n1 HUSB @I3@\n1 WIFE @I2@\n"
        )
        # Give both Adas the same spouse by putting both as wife is invalid; use shared parents instead.
        path = write(
            "0 @I1@ INDI\n1 NAME Ada /North/\n1 DEAT\n2 DATE 1870\n1 FAMC @F1@\n"
            "0 @I2@ INDI\n1 NAME Ada /North/\n1 DEAT\n2 DATE 1872\n1 FAMC @F1@\n"
            "0 @I3@ INDI\n1 NAME Ben /North/\n1 DEAT\n2 DATE 1840\n1 FAMS @F1@\n"
            "0 @I4@ INDI\n1 NAME Cora /North/\n1 DEAT\n2 DATE 1841\n1 FAMS @F1@\n"
            "0 @F1@ FAM\n1 HUSB @I3@\n1 WIFE @I4@\n1 CHIL @I1@\n1 CHIL @I2@\n"
        )
        found = tree_checks.check_file(path, 2026)
        self.assertTrue(any(item["code"] == "possible_duplicate" for item in found))

    def test_hidden_people_are_not_named_and_not_used_as_duplicates(self):
        path = write(
            "0 @I1@ INDI\n1 NAME Hidden /Person/\n1 BIRT\n2 DATE 1990\n1 DATE 1991\n1 SEX F\n1 SEX M\n"
            "0 @I2@ INDI\n1 NAME Hidden /Person/\n1 BIRT\n2 DATE 1991\n"
            "0 @I3@ INDI\n1 NAME Ada /North/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n"
        )
        found = tree_checks.check_file(path, 2026)
        blob = json.dumps(found)
        self.assertNotIn("Hidden", blob)
        self.assertNotIn("1990", blob)
        self.assertNotIn("1991", blob)
        self.assertFalse(any(item["code"] == "possible_duplicate" for item in found))
        self.assertTrue(any(item["code"] == "misplaced_subtag" and item["xref"] == "@I1@" for item in found))
        self.assertTrue(all("Line " not in item["message"] for item in found if item["xref"] == "@I1@"))


class CheckCommandTests(unittest.TestCase):
    def test_check_includes_the_extra_issues(self):
        path = write("0 @I1@ INDI\n1 NAME Ada /North/\n1 BIRT\n2 DATE 1800\n1 DEAT\n2 DATE 1870\n1 BURI\n2 DATE 1860\n")
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tree_file.main(["check", str(path), "--json"])
        self.assertEqual(code, 0)
        found = json.loads(out.getvalue())
        self.assertTrue(any(item["code"] == "burial_before_death" for item in found["issues"]))


if __name__ == "__main__":
    unittest.main()
