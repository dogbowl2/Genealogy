import os
import shutil
import tempfile
import unittest
from pathlib import Path

from jpg2pdf.cli import parse_request
from jpg2pdf.convert import find_images
from jpg2pdf.text import RecognizedLine, RecognizedPage, RecognizedWord, facing_pages_first_left_then_right
from tests import fake_jpeg


class PageOrderTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="jpg2pdf-tests-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)

    def add(self, name, modified):
        path = self.folder / name
        path.write_bytes(fake_jpeg.build(10, 10))
        os.utime(path, (modified, modified))

    def names(self, order):
        return [p.name for p in find_images(self.folder, order)]

    def test_orders_by_name_unless_told_otherwise(self):
        self.add("b.jpg", 1_000_000_000)
        self.add("a.jpg", 1_000_000_500)
        self.assertEqual(["a.jpg", "b.jpg"], [p.name for p in find_images(self.folder)])

    def test_orders_by_modified_time_oldest_first(self):
        self.add("K4ZD.jpg", 1_000_000_300)
        self.add("K4CM.jpg", 1_000_000_100)
        self.add("KWL5.jpg", 1_000_000_200)
        self.assertEqual(["K4CM.jpg", "KWL5.jpg", "K4ZD.jpg"], self.names("modified"))

    def test_falls_back_to_name_order_for_files_with_the_same_time(self):
        self.add("10.jpg", 1_000_000_000)
        self.add("2.jpg", 1_000_000_000)
        self.assertEqual(["2.jpg", "10.jpg"], self.names("modified"))

    def test_orders_by_creation_time_oldest_first(self):
        # Creation time cannot be set from Python, so this checks against what the file system recorded.
        for name in ("z.jpg", "m.jpg", "a.jpg"):
            self.add(name, 1_000_000_000)
        created = lambda p: getattr(p.stat(), "st_birthtime", p.stat().st_ctime)
        times = [created(p) for p in find_images(self.folder, "created")]
        self.assertEqual(sorted(times), times)

    def test_rejects_an_unknown_order(self):
        with self.assertRaises(ValueError):
            find_images(self.folder, "size")

    def test_the_command_line_selects_the_order(self):
        request, _ = parse_request([str(self.folder), "--order", "created"])
        self.assertEqual("created", request.order)

    def test_the_command_line_can_switch_facing_page_reading_off(self):
        self.assertTrue(parse_request([str(self.folder)])[0].facing_pages)
        self.assertFalse(parse_request([str(self.folder), "--no-facing-pages"])[0].facing_pages)


def line(text, x, y, width=300):
    return RecognizedLine([RecognizedWord(text, x, y, width, 20)])


def texts(page):
    return [l.words[0].text for l in page.lines]


class FacingPagesTests(unittest.TestCase):
    @staticmethod
    def spread(count=6, width=1000, height=700):
        """An open book as an engine reads it: straight across, left line then right line, top to bottom."""
        lines = []
        for n in range(count):
            lines.append(line(f"L{n}", 50, 50 + 40 * n))
            lines.append(line(f"R{n}", 600, 55 + 40 * n))
        return RecognizedPage(width, height, lines)

    def test_reads_the_whole_left_page_before_the_right_page(self):
        ordered = facing_pages_first_left_then_right(self.spread())
        self.assertEqual([f"L{n}" for n in range(6)] + [f"R{n}" for n in range(6)], texts(ordered))

    def test_keeps_every_line(self):
        page = self.spread()
        self.assertEqual(sorted(texts(page)), sorted(texts(facing_pages_first_left_then_right(page))))

    def test_leaves_a_portrait_page_alone(self):
        page = self.spread(width=700, height=1000)
        self.assertIs(page, facing_pages_first_left_then_right(page))

    def test_leaves_a_landscape_page_alone_when_lines_run_across_the_middle(self):
        page = RecognizedPage(1000, 700, [line(f"wide{n}", 50, 50 + 40 * n, width=900) for n in range(12)])
        self.assertIs(page, facing_pages_first_left_then_right(page))

    def test_tolerates_an_occasional_line_across_the_gutter(self):
        page = self.spread(count=15)
        crossing = line("stamp", 300, 680, width=400)
        ordered = facing_pages_first_left_then_right(RecognizedPage(1000, 700, list(page.lines) + [crossing]))
        self.assertEqual("L0", texts(ordered)[0])
        self.assertLess(texts(ordered).index("L14"), texts(ordered).index("R0"))
        self.assertIn("stamp", texts(ordered))

    def test_leaves_a_page_alone_when_one_side_is_nearly_empty(self):
        lines = [line(f"L{n}", 50, 50 + 40 * n) for n in range(12)] + [line("R0", 600, 50)]
        page = RecognizedPage(1000, 700, lines)
        self.assertIs(page, facing_pages_first_left_then_right(page))

    def test_leaves_a_page_with_few_lines_alone(self):
        page = self.spread(count=3)
        self.assertIs(page, facing_pages_first_left_then_right(page))


if __name__ == "__main__":
    unittest.main()
