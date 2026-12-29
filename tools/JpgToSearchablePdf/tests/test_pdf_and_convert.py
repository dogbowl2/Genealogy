import io
import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jpg2pdf.cli import parse_request
from jpg2pdf.convert import ConversionError, ConversionRequest, convert
from jpg2pdf.jpeg import JpegMetadata, read_jpeg
from jpg2pdf.layout import build_content, create_layout
from jpg2pdf.pdfwriter import SearchablePdfWriter
from jpg2pdf.text import RecognizedLine, RecognizedPage, RecognizedWord
from tests import fake_jpeg

CREATED = datetime(2026, 12, 9, 18, 30, 5, tzinfo=timezone(timedelta(hours=-6)))


def image(width=100, height=200, components=3):
    return JpegMetadata(width, height, components)


def write_pdf(*pages):
    stream = io.BytesIO()
    writer = SearchablePdfWriter(stream)
    writer.begin()
    for meta, data in pages:
        layout = create_layout(meta, dpi_override=72)
        writer.add_page(meta, data, layout, build_content(layout, RecognizedPage(meta.width, meta.height, [])))
    writer.finish(CREATED)
    return stream.getvalue()


class PdfWriterTests(unittest.TestCase):
    def test_starts_with_a_pdf_header_and_ends_with_the_end_marker(self):
        pdf = write_pdf((image(), b"\x01\x02\x03"))
        self.assertTrue(pdf.startswith(b"%PDF-1.4\n"))
        self.assertTrue(pdf.endswith(b"%%EOF\n"))

    def test_points_every_cross_reference_entry_at_its_object(self):
        pdf = write_pdf((image(), b"\x01\x02\x03"), (image(), b"\x04\x05")).decode("latin-1")
        xref = int(re.search(r"startxref\n(\d+)\n%%EOF\n$", pdf).group(1))
        self.assertEqual("xref\n", pdf[xref:xref + 5])

        entries = re.findall(r"(\d{10}) 00000 n \n", pdf[xref:])
        self.assertEqual(4 + 3 * 2, len(entries))  # catalog, page tree, font, info + three objects per page
        for object_id, offset in enumerate(entries, 1):
            self.assertTrue(pdf[int(offset):].startswith(f"{object_id} 0 obj\n"))
        self.assertEqual(len(entries) + 1, int(re.search(r"/Size (\d+)", pdf).group(1)))

    def test_lists_pages_in_the_order_they_were_added(self):
        pdf = write_pdf((image(width=111), b"1"), (image(width=222), b"2"), (image(width=333), b"3")).decode("latin-1")
        self.assertIn("/Count 3", pdf)
        kids = re.findall(r"(\d+) 0 R", re.search(r"/Kids \[([^\]]*)\]", pdf).group(1))
        widths = [re.search(rf"\n{kid} 0 obj\n<< /Type /Page .*?/MediaBox \[0 0 (\d+) ", pdf).group(1) for kid in kids]
        self.assertEqual(["111", "222", "333"], widths)

    def test_stores_the_jpeg_bytes_unchanged_with_their_exact_length(self):
        jpeg = bytes([0xFF, 0xD8, 0x00, 0x0A, 0x0D, 0xFF, 0xD9])
        pdf = write_pdf((image(), jpeg))
        head = b"/Filter /DCTDecode /Length 7 >>\nstream\n"
        start = pdf.index(head) + len(head)
        self.assertEqual(jpeg, pdf[start:start + len(jpeg)])
        self.assertEqual(b"\nendstream", pdf[start + len(jpeg):start + len(jpeg) + 10])

    def test_declares_the_colour_space_that_matches_the_component_count(self):
        expected = {1: b"/ColorSpace /DeviceGray /BitsPerComponent",
                    3: b"/ColorSpace /DeviceRGB /BitsPerComponent",
                    4: b"/ColorSpace /DeviceCMYK /Decode [1 0 1 0 1 0 1 0] /BitsPerComponent"}
        for components, text in expected.items():
            with self.subTest(components=components):
                self.assertIn(text, write_pdf((image(components=components), b"1")))

    def test_records_the_creation_time_in_utc(self):
        # 18:30:05 at UTC-6 is 00:30:05 the next day in UTC.
        self.assertIn(b"/CreationDate (D:20261210003005Z)", write_pdf((image(), b"1")))

    def test_refuses_a_creation_time_without_a_time_zone(self):
        writer = SearchablePdfWriter(io.BytesIO())
        writer.begin()
        writer.add_page(image(), b"1", create_layout(image()), "")
        with self.assertRaises(ValueError):
            writer.finish(datetime(2026, 12, 9, 18, 30, 5))

    def test_produces_identical_bytes_for_identical_input(self):
        self.assertEqual(write_pdf((image(), b"\x01\x02\x03")), write_pdf((image(), b"\x01\x02\x03")))

    def test_refuses_to_finish_a_document_with_no_pages(self):
        writer = SearchablePdfWriter(io.BytesIO())
        writer.begin()
        with self.assertRaises(RuntimeError):
            writer.finish(CREATED)


class FakeRecognizer:
    """Reports one word per image: "w" + the image's pixel width, which the tests use as a page label.

    ``sideways`` maps an image width to the quarter turn that makes that image upright; until turned
    that way its line is reported as running vertically, and the wrong turn reads with low confidence.
    """

    def __init__(self, fail_on_width=None, sideways=None):
        self.fail_on_width = fail_on_width
        self.sideways = sideways or {}
        self.calls = []

    def recognize(self, jpeg_bytes, quarter_turns=0, flip_lines=True):
        meta = read_jpeg(jpeg_bytes)
        self.calls.append((meta.width, quarter_turns, flip_lines))
        if meta.width == self.fail_on_width:
            raise RuntimeError("engine refused the image")

        upright_at = self.sideways.get(meta.width, 0)
        if quarter_turns == 0 and upright_at:
            word = RecognizedWord(f"w{meta.width}", 1, 1, 5, 40)                 # tall and thin: runs vertically
        elif quarter_turns == upright_at:
            word = RecognizedWord(f"w{meta.width}", 1, 1, 40, 5, confidence=0.99)
        else:
            word = RecognizedWord("upside-down", 1, 1, 40, 5, confidence=0.20)   # the wrong way round
        return RecognizedPage(meta.width, meta.height, [RecognizedLine([word])])


def hexed(text):
    return f"<{text.encode('ascii').hex().upper()}>".encode("ascii")


class ConvertTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="jpg2pdf-tests-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.pdf = self.folder / "out.pdf"

    def add_image(self, name, width):
        (self.folder / name).write_bytes(fake_jpeg.build(width, 100))

    def run_convert(self, recognizer=None, **options):
        request = ConversionRequest(self.folder, self.pdf, **options)
        return convert(request, recognizer or FakeRecognizer(), now=lambda: CREATED)

    def files(self):
        return sorted(p.name for p in self.folder.iterdir())

    def test_combines_images_in_numeric_file_name_order(self):
        self.add_image("10.jpg", 110)
        self.add_image("2.jpg", 102)
        self.add_image("1.jpg", 101)

        summary = self.run_convert()

        self.assertEqual(3, summary.page_count)
        pdf = self.pdf.read_bytes()
        positions = [pdf.index(hexed(label)) for label in ("w101", "w102", "w110")]
        self.assertEqual(sorted(positions), positions)

    def test_includes_jpg_and_jpeg_in_any_letter_case_and_ignores_other_files(self):
        self.add_image("1.JPG", 101)
        self.add_image("2.jpeg", 102)
        (self.folder / "3.png").write_text("not included")
        (self.folder / "notes.txt").write_text("not included")
        self.assertEqual(2, self.run_convert().page_count)

    def test_counts_the_words_recognised_across_all_pages(self):
        self.add_image("1.jpg", 101)
        self.add_image("2.jpg", 102)
        self.assertEqual(2, self.run_convert().word_count)

    def test_writes_a_text_file_with_a_form_feed_between_pages_when_asked(self):
        self.add_image("1.jpg", 101)
        self.add_image("2.jpg", 102)

        summary = self.run_convert(write_text_file=True)

        self.assertEqual(self.folder / "out.txt", summary.text_file)
        self.assertEqual(b"w101\n\f\nw102\n", summary.text_file.read_bytes())

    def test_writes_no_text_file_unless_asked(self):
        self.add_image("1.jpg", 101)
        self.assertIsNone(self.run_convert().text_file)
        self.assertEqual(["1.jpg", "out.pdf"], self.files())

    def test_fails_when_the_folder_has_no_jpeg_files(self):
        with self.assertRaises(ConversionError):
            self.run_convert()
        self.assertEqual([], self.files())

    def test_fails_when_the_folder_does_not_exist(self):
        with self.assertRaises(ConversionError):
            convert(ConversionRequest(self.folder / "missing", self.pdf), FakeRecognizer())

    def test_refuses_to_replace_an_existing_pdf_without_force(self):
        self.add_image("1.jpg", 101)
        self.pdf.write_text("keep me")
        with self.assertRaisesRegex(ConversionError, "already exists"):
            self.run_convert()
        self.assertEqual("keep me", self.pdf.read_text())

    def test_replaces_an_existing_pdf_with_force(self):
        self.add_image("1.jpg", 101)
        self.pdf.write_text("old")
        self.run_convert(overwrite=True)
        self.assertTrue(self.pdf.read_bytes().startswith(b"%PDF-"))

    def test_names_the_file_and_leaves_no_output_when_an_image_is_not_a_jpeg(self):
        self.add_image("1.jpg", 101)
        (self.folder / "2.jpg").write_text("this is not a jpeg")
        with self.assertRaisesRegex(ConversionError, r"2\.jpg"):
            self.run_convert()
        self.assertEqual(["1.jpg", "2.jpg"], self.files())

    def test_names_the_file_and_leaves_no_output_when_recognition_fails(self):
        self.add_image("1.jpg", 101)
        self.add_image("2.jpg", 102)
        with self.assertRaisesRegex(ConversionError, r"2\.jpg"):
            self.run_convert(FakeRecognizer(fail_on_width=102), write_text_file=True)
        self.assertEqual(["1.jpg", "2.jpg"], self.files())

    def test_leaves_no_output_when_interrupted(self):
        self.add_image("1.jpg", 101)

        class Interrupting:
            def recognize(self, jpeg_bytes, quarter_turns=0, flip_lines=True):
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.run_convert(Interrupting())
        self.assertEqual(["1.jpg"], self.files())

    def test_turns_a_sideways_page_the_way_that_reads_best(self):
        for upright_at in (1, 3):
            with self.subTest(upright_at=upright_at):
                self.add_image("1.jpg", 300)
                recognizer = FakeRecognizer(sideways={300: upright_at})

                summary = self.run_convert(recognizer, overwrite=True)

                self.assertEqual(1, summary.rotated_pages)
                pdf = self.pdf.read_bytes()
                self.assertIn(hexed("w300"), pdf)
                # The 300 x 100 pixel image at the default 300 dpi is 72 x 24 pt; turned, the page is 24 x 72.
                self.assertIn(b"/MediaBox [0 0 24 72]", pdf)

    def test_reads_a_sideways_page_both_ways_round_with_line_flipping_off(self):
        self.add_image("1.jpg", 300)
        recognizer = FakeRecognizer(sideways={300: 3})
        self.run_convert(recognizer)
        self.assertEqual([(300, 0, True), (300, 1, False), (300, 3, False)], recognizer.calls)

    def test_reads_an_upright_page_once(self):
        self.add_image("1.jpg", 300)
        recognizer = FakeRecognizer()
        summary = self.run_convert(recognizer)
        self.assertEqual([(300, 0, True)], recognizer.calls)
        self.assertEqual(0, summary.rotated_pages)

    def test_leaves_a_sideways_page_as_scanned_when_auto_rotate_is_off(self):
        self.add_image("1.jpg", 300)
        summary = self.run_convert(FakeRecognizer(sideways={300: 1}), auto_rotate=False)
        self.assertEqual(0, summary.rotated_pages)
        self.assertIn(b"/MediaBox [0 0 72 24]", self.pdf.read_bytes())


class SidewaysDetectionTests(unittest.TestCase):
    @staticmethod
    def page(*boxes):
        return RecognizedPage(1000, 1000, [RecognizedLine([RecognizedWord(text, 0, 0, w, h)]) for text, w, h in boxes])

    def test_a_page_of_wide_lines_is_upright(self):
        self.assertFalse(self.page(("Invoice", 200, 30), ("Total due", 260, 30)).looks_sideways)

    def test_a_page_of_tall_lines_is_sideways(self):
        self.assertTrue(self.page(("Invoice", 30, 200), ("Total due", 30, 260)).looks_sideways)

    def test_short_tall_fragments_do_not_make_a_page_sideways(self):
        self.assertFalse(self.page(("Invoice", 200, 30), ("1", 10, 30), ("I", 8, 30), ("7", 10, 30)).looks_sideways)

    def test_an_empty_page_is_not_sideways(self):
        self.assertFalse(self.page().looks_sideways)


class CommandLineTests(unittest.TestCase):
    folder = Path(tempfile.gettempdir()) / "scans"

    def test_names_the_pdf_after_the_folder_and_puts_it_inside_by_default(self):
        request, _ = parse_request([str(self.folder)])
        self.assertEqual(self.folder.resolve() / "scans.pdf", request.output_pdf)

    def test_leaves_every_option_at_its_default(self):
        request, verbose = parse_request([str(self.folder)])
        self.assertEqual((None, False, False, True, False),
                         (request.dpi_override, request.write_text_file, request.overwrite, request.auto_rotate, verbose))

    def test_reads_all_options(self):
        output = Path(tempfile.gettempdir()) / "book.pdf"
        request, verbose = parse_request(
            [str(self.folder), "-o", str(output), "--dpi", "200", "--text", "--force", "--no-rotate", "-v"])
        self.assertEqual((output.resolve(), 200.0, True, True, False, True),
                         (request.output_pdf, request.dpi_override, request.write_text_file, request.overwrite,
                          request.auto_rotate, verbose))

    def test_rejects_a_malformed_command_line_with_exit_code_2(self):
        bad = ([], ["a", "b"], ["a", "--bogus"], ["a", "--dpi"], ["a", "--dpi", "abc"], ["a", "--dpi", "10"],
               ["a", "--dpi", "9000"], ["a", "--dpi", "nan"], ["a", "-o"])
        for argv in bad:
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as raised, contextlib_silence():
                    parse_request(argv)
                self.assertEqual(2, raised.exception.code)


def contextlib_silence():
    import contextlib
    return contextlib.redirect_stderr(io.StringIO())


if __name__ == "__main__":
    unittest.main()
