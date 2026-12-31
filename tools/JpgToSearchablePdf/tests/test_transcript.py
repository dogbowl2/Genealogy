import shutil
import tempfile
import unittest
from pathlib import Path

from jpg2pdf.cli import parse_request
from jpg2pdf.convert import ConversionError, ConversionRequest, convert
from jpg2pdf.text import RecognizedLine, RecognizedPage, RecognizedWord
from jpg2pdf.transcript import (Transcript, apply_transcript, is_running_text, parse_transcript, running_words,
                                searchable)
from tests import fake_jpeg


def engine_line(text, x, y, width=400, height=40):
    """One engine line as a single box, the way a poorly read handwritten line arrives."""
    return RecognizedLine([RecognizedWord(text, x, y, width, height)])


def texts(page):
    return [" ".join(word.text for word in line.words) for line in page.lines]


def top(line):
    return min(word.y for word in line.words)


class ParseTranscriptTests(unittest.TestCase):
    def test_a_file_without_a_separator_is_a_single_side(self):
        self.assertEqual([["first line", "second line"]], parse_transcript("first line\nsecond line\n").sides)

    def test_the_separator_splits_left_page_from_right_page(self):
        transcript = parse_transcript("left one\n===RIGHT PAGE===\nright one\nright two\n")
        self.assertEqual([["left one"], ["right one", "right two"]], transcript.sides)

    def test_blank_lines_and_runs_of_spaces_are_dropped(self):
        self.assertEqual([["a  b".replace("  ", " "), "c"]], parse_transcript("\n a   b \n\n\nc\n").sides)

    def test_a_blank_marker_means_no_text(self):
        self.assertEqual([], parse_transcript("[blank]\n").lines)

    def test_a_byte_order_mark_is_ignored(self):
        self.assertEqual(["text"], parse_transcript("﻿text\n").lines)

    def test_uncertainty_markers_stay_out_of_the_searchable_text(self):
        self.assertEqual("Carter Tarrant for Cleaning", searchable("Carter Tarrant[?] for Cleaning"))

    def test_illegible_markers_stay_out_of_the_searchable_text(self):
        self.assertEqual("Carter for Cleaning", searchable("Carter [illegible] for Cleaning"))

    def test_struck_through_wording_stays_in_the_searchable_text(self):
        self.assertEqual("Carter Tarrant for Cleaning",
                         searchable("Carter [struck through: Tarrant] for Cleaning"))


class ApplyTranscriptTests(unittest.TestCase):
    def test_each_line_takes_the_box_of_the_engine_line_it_resembles(self):
        page = RecognizedPage(1000, 1000, [
            engine_line("Benjamin Tris Exor be of hor", 100, 100),
            engine_line("This Day eaine the Partias", 100, 200),
        ])
        result = apply_transcript(page, Transcript([["Benjamin Wills Exor &c of Thos", "This Day came the Parties"]]))
        self.assertEqual(["Benjamin Wills Exor &c of Thos", "This Day came the Parties"], texts(result))
        self.assertEqual([100, 200], [top(line) for line in result.lines])

    def test_words_are_spread_across_the_line_in_order_and_stay_inside_it(self):
        page = RecognizedPage(1000, 1000, [engine_line("Thia Dag came", 100, 100, width=390)])
        line = apply_transcript(page, Transcript([["This Day came"]])).lines[0]
        self.assertEqual(["This", "Day", "came"], [word.text for word in line.words])
        self.assertAlmostEqual(100, line.words[0].x)
        self.assertAlmostEqual(490, line.words[-1].x + line.words[-1].width)
        self.assertTrue(all(a.x + a.width <= b.x for a, b in zip(line.words, line.words[1:])))

    def test_a_line_the_engine_missed_is_placed_between_its_neighbours(self):
        page = RecognizedPage(1000, 1000, [
            engine_line("Ordered that the Sherif collect", 100, 100),
            engine_line("this Year for the County Levy", 100, 300),
        ])
        result = apply_transcript(page, Transcript([[
            "Ordered That the Sherif collect", "six Pounds of Tobacco from every", "this Year for the County Levy"]]))
        self.assertEqual(3, len(result.lines))
        self.assertTrue(100 < top(result.lines[1]) < 300)

    def test_an_engine_line_with_no_counterpart_is_left_out(self):
        page = RecognizedPage(1000, 1000, [
            engine_line("Warwick County Levy", 100, 100),
            engine_line("zzzz qqqq", 100, 200),
            engine_line("Thursday in the next Month", 100, 300),
        ])
        result = apply_transcript(page, Transcript([["Warwick County Levy", "Thursday in the next Month"]]))
        self.assertEqual(["Warwick County Levy", "Thursday in the next Month"], texts(result))
        self.assertEqual([100, 300], [top(line) for line in result.lines])

    def test_every_line_is_kept_when_the_engine_found_nothing(self):
        result = apply_transcript(RecognizedPage(1000, 1000, []), Transcript([["one", "two"], ["three"]]))
        self.assertEqual(["one", "two", "three"], texts(result))
        left_edge = lambda line: min(word.x for word in line.words)
        self.assertLess(left_edge(result.lines[0]), 500)
        self.assertGreater(left_edge(result.lines[2]), 500)  # the right page's line falls on the right half

    def test_all_boxes_stay_on_the_page(self):
        page = RecognizedPage(1000, 1000, [engine_line("the last line of the page", 100, 950)])
        result = apply_transcript(page, Transcript([["the last line of the page", "missed one", "missed two"]]))
        for line in result.lines:
            for word in line.words:
                self.assertGreaterEqual(word.y, 0)
                self.assertLessEqual(word.y + word.height, 1000)

    def test_a_blank_transcript_gives_a_page_without_text(self):
        page = RecognizedPage(1000, 1000, [engine_line("342", 100, 100)])
        self.assertEqual(0, apply_transcript(page, parse_transcript("[blank]")).word_count)

    def test_the_result_is_the_same_every_time(self):
        page = RecognizedPage(1000, 1000, [engine_line("Thia Dag came", 100, 100), engine_line("anb went", 100, 200)])
        transcript = Transcript([["This Day came", "and went", "unmatched"]])
        self.assertEqual(apply_transcript(page, transcript), apply_transcript(page, transcript))


class GarbledRecognizer:
    """Reads every page as one badly recognised line."""

    def recognize(self, jpeg_bytes, quarter_turns=0, flip_lines=True):
        return RecognizedPage(100, 100, [engine_line("Thia Dag eame", 10, 10, width=60, height=10)])


class ConvertWithTranscriptsTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="jpg2pdf-tests-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.transcripts = self.folder / "transcripts"
        self.transcripts.mkdir()
        for name in ("1.jpg", "2.jpg"):
            (self.folder / name).write_bytes(fake_jpeg.build(100, 100))

    def run_convert(self, **options):
        request = ConversionRequest(self.folder, self.folder / "out.pdf", write_text_file=True, **options)
        return convert(request, GarbledRecognizer())

    def test_a_page_with_a_transcript_uses_it_and_other_pages_keep_the_engine_text(self):
        (self.transcripts / "1.txt").write_text("This Day came\n", encoding="utf-8")
        summary = self.run_convert(transcript_folder=self.transcripts)
        self.assertEqual(1, summary.transcribed_pages)
        self.assertEqual("This Day came\n\f\nThia Dag eame\n", (self.folder / "out.txt").read_text(encoding="utf-8"))

    def test_the_text_file_keeps_uncertainty_markers_and_separates_the_two_pages(self):
        (self.transcripts / "1.txt").write_text("Tarrant[?]\n===RIGHT PAGE===\nBurford\n", encoding="utf-8")
        self.run_convert(transcript_folder=self.transcripts)
        self.assertTrue((self.folder / "out.txt").read_text(encoding="utf-8").startswith("Tarrant[?]\n\nBurford\n\f"))

    def test_the_pdf_text_layer_leaves_uncertainty_markers_out(self):
        (self.transcripts / "1.txt").write_text("Tarrant[?]\n", encoding="utf-8")
        self.run_convert(transcript_folder=self.transcripts)
        pdf = (self.folder / "out.pdf").read_bytes()
        self.assertIn(b"Tarrant".hex().encode(), pdf.lower())
        self.assertNotIn(b"[?]".hex().encode(), pdf.lower())

    def test_the_text_file_keeps_illegible_and_struck_through_markers(self):
        (self.transcripts / "1.txt").write_text(
            "Tarrant[?]\n[illegible]\n[struck through: Burford]\n", encoding="utf-8")
        self.run_convert(transcript_folder=self.transcripts)
        text = (self.folder / "out.txt").read_text(encoding="utf-8")
        self.assertIn("Tarrant[?]", text)
        self.assertIn("[illegible]", text)
        self.assertIn("[struck through: Burford]", text)
        pdf = (self.folder / "out.pdf").read_bytes()
        self.assertIn(b"Burford".hex().encode(), pdf.lower())
        self.assertNotIn(b"[illegible]".hex().encode(), pdf.lower())

    def test_fails_when_the_transcript_folder_does_not_exist(self):
        with self.assertRaises(ConversionError):
            self.run_convert(transcript_folder=self.folder / "missing")

    def test_names_a_transcript_that_is_not_utf8_and_leaves_no_output(self):
        (self.transcripts / "2.txt").write_bytes(b"\xff\xfe\x00bad")
        with self.assertRaises(ConversionError) as raised:
            self.run_convert(transcript_folder=self.transcripts)
        self.assertIn("2.txt", str(raised.exception))
        self.assertFalse((self.folder / "out.pdf").exists())

    def test_the_command_line_takes_a_transcript_folder(self):
        request, _ = parse_request([str(self.folder), "--transcripts", str(self.transcripts)])
        self.assertEqual(self.transcripts.resolve(), request.transcript_folder)
        self.assertIsNone(parse_request([str(self.folder)])[0].transcript_folder)

def word_line(text, x, y, word_width=80, gap=20, height=40):
    """One engine line with a box per word, the way the engine reports a line it could split."""
    return RecognizedLine([RecognizedWord(word, x + k * (word_width + gap), y, word_width, height)
                           for k, word in enumerate(text.split())])


def placed(page):
    """Every word of the page with the left edge and top it was given."""
    return {word.text: (word.x, word.y) for line in page.lines for word in line.words}


LEFT_PAGE = ["Ordered that the Sheriff collect six Pounds", "of Tobacco from every Tithable Person",
             "in this County for the Levy"]
RIGHT_PAGE = ["Charles King Plaintif against Dunn Armistead", "Defendant This day came the parties by",
              "their attornies and thereupon came also a Jury"]
GARBLED_LEFT = ["Ordored thal the Sherif colect six Pounbs", "of Tobaco from evory Tithablc Porson",
                "in this Countg for the Levg"]
GARBLED_RIGHT = ["Charlcs Kiug Plaintif againsl Dunn Armistcad", "Defendanl This dag came the partics bg",
                 "thcir attornics and thereupon camc also a Jurg"]


def spread_as_the_engine_reads_it():
    """An open book, 2400 wide: the engine lists lines by height, so left and right pages alternate."""
    lines = []
    for row, (left, right) in enumerate(zip(GARBLED_LEFT, GARBLED_RIGHT)):
        lines.append(word_line(left, 100, 100 + 100 * row))
        lines.append(word_line(right, 1300, 110 + 100 * row))
    return RecognizedPage(2400, 1600, lines)


def as_one_line(*pages):
    return Transcript([[" ".join(line for page in pages for line in page)]])


class RunningTextDetectionTests(unittest.TestCase):
    def test_a_single_line_longer_than_any_manuscript_line_is_running_text(self):
        self.assertTrue(is_running_text(as_one_line(LEFT_PAGE, RIGHT_PAGE, LEFT_PAGE), engine_line_count=0))

    def test_a_few_long_lines_against_many_engine_lines_are_running_text(self):
        transcript = Transcript([[" ".join(LEFT_PAGE), " ".join(RIGHT_PAGE)]])
        self.assertTrue(is_running_text(transcript, engine_line_count=40))
        self.assertFalse(is_running_text(transcript, engine_line_count=4))

    def test_manuscript_lines_stay_line_by_line_however_many_lines_the_engine_found(self):
        self.assertFalse(is_running_text(Transcript([LEFT_PAGE]), engine_line_count=60))
        self.assertFalse(is_running_text(Transcript([["342"]]), engine_line_count=60))

    def test_a_transcript_with_a_page_separator_is_never_running_text(self):
        self.assertFalse(is_running_text(Transcript([[" ".join(LEFT_PAGE * 3)], RIGHT_PAGE]), engine_line_count=60))

    def test_a_blank_transcript_is_not_running_text(self):
        self.assertFalse(is_running_text(parse_transcript("[blank]"), engine_line_count=60))


class RunningWordsTests(unittest.TestCase):
    def test_a_leading_page_number_is_left_out_but_the_next_number_stays(self):
        self.assertEqual(["1748", "Ex", "be", "sworn"], running_words(parse_transcript("12 1748 Ex be sworn")))

    def test_the_closing_navigation_text_is_left_out(self):
        words = running_words(parse_transcript("Continued at the next Court . Missing to Page 18\n"))
        self.assertEqual(["Continued", "at", "the", "next", "Court", "."], words)

    def test_the_same_words_inside_the_text_stay(self):
        words = running_words(parse_transcript("the Deed Missing to Page 18 was produced"))
        self.assertEqual("the Deed Missing to Page 18 was produced".split(), words)

    def test_a_run_of_dashes_becomes_one_dash_and_a_single_dash_stays(self):
        self.assertEqual(["Cash", "-", "1248", "Levy", "-", "-"],
                         running_words(parse_transcript("Cash ----- 1248 Levy -- -")))

    def test_a_transcript_that_is_only_a_number_keeps_it(self):
        self.assertEqual(["342"], running_words(parse_transcript("342")))


class ApplyRunningTextTests(unittest.TestCase):
    def test_a_single_line_over_an_open_book_puts_each_page_on_its_own_side(self):
        result = apply_transcript(spread_as_the_engine_reads_it(), as_one_line(LEFT_PAGE, RIGHT_PAGE))
        where = placed(result)
        self.assertEqual((100, 100), where["Ordered"])
        self.assertEqual((100 + 3 * 100, 100), where["Sheriff"])
        self.assertEqual((100 + 5 * 100, 200), where["Person"])
        self.assertEqual((1300 + 2 * 100, 110), where["Plaintif"])
        self.assertEqual((1300 + 7 * 100, 310), where["Jury"])

    def test_the_text_reads_left_page_then_right_page_line_by_line(self):
        result = apply_transcript(spread_as_the_engine_reads_it(), as_one_line(LEFT_PAGE, RIGHT_PAGE))
        self.assertEqual(LEFT_PAGE + RIGHT_PAGE, texts(result))

    def test_a_word_the_engine_missed_goes_between_its_neighbours(self):
        engine = RecognizedLine([RecognizedWord("Robcrt", 100, 100, 100, 40), RecognizedWord("Senr", 500, 100, 100, 40)])
        padding = [word_line(" ".join(LEFT_PAGE), 100, 300 + 100 * row, word_width=40, gap=10) for row in range(3)]
        text = "Robert Covenhart Senr " + " ".join(" ".join(LEFT_PAGE) for _ in range(3))
        result = apply_transcript(RecognizedPage(2000, 2400, [engine] + padding), Transcript([[text]]))
        line = result.lines[0]
        self.assertEqual(["Robert", "Covenhart", "Senr"], [word.text for word in line.words])
        self.assertGreaterEqual(line.words[1].x, 200)
        self.assertLessEqual(line.words[1].x + line.words[1].width, 500)
        self.assertEqual(100, line.words[1].y)

    def test_words_squeezed_out_by_their_neighbours_spread_the_line_instead(self):
        engine = RecognizedLine([RecognizedWord("Robcrt", 100, 100, 100, 40), RecognizedWord("Senr", 201, 100, 100, 40)])
        padding = [word_line(" ".join(LEFT_PAGE), 100, 300 + 100 * row, word_width=40, gap=10) for row in range(3)]
        text = "Robert Covenhart the Elder Senr " + " ".join(" ".join(LEFT_PAGE) for _ in range(3))
        result = apply_transcript(RecognizedPage(2000, 2400, [engine] + padding), Transcript([[text]]))
        first = result.lines[0].words
        self.assertEqual(["Robert", "Covenhart", "the", "Elder", "Senr"], [word.text for word in first])
        self.assertTrue(all(word.width > 5 for word in first))
        self.assertTrue(all(a.x + a.width <= b.x + 1e-6 for a, b in zip(first, first[1:])))
        self.assertAlmostEqual(301, first[-1].x + first[-1].width)

    def test_words_below_the_last_line_the_engine_found_get_lines_of_their_own(self):
        page = RecognizedPage(1000, 1400, [word_line(text, 100, 100 + 100 * row) for row, text in enumerate(GARBLED_LEFT)])
        result = apply_transcript(page, as_one_line(LEFT_PAGE, RIGHT_PAGE, RIGHT_PAGE))
        self.assertEqual(LEFT_PAGE, texts(result)[:3])
        self.assertGreater(len(result.lines), 6)
        tops = [top(line) for line in result.lines]
        self.assertEqual(sorted(tops), tops)
        self.assertLessEqual(max(word.y + word.height for line in result.lines for word in line.words), 1400)

    def test_words_above_the_first_line_the_engine_found_get_lines_of_their_own(self):
        page = RecognizedPage(1000, 1400, [word_line(text, 100, 900 + 100 * row) for row, text in enumerate(GARBLED_LEFT)])
        result = apply_transcript(page, as_one_line(RIGHT_PAGE, RIGHT_PAGE, LEFT_PAGE))
        self.assertEqual(LEFT_PAGE, texts(result)[-3:])
        tops = [top(line) for line in result.lines]
        self.assertEqual(sorted(tops), tops)
        self.assertGreater(len(result.lines), 6)
        self.assertGreaterEqual(min(tops), 0)

    def test_dashes_and_page_furniture_do_not_disturb_the_placing(self):
        text = "12 " + " ".join(LEFT_PAGE[:2]) + " ----- " + LEFT_PAGE[2] + " " + " ".join(RIGHT_PAGE) + " Missing to Page 18"
        result = apply_transcript(spread_as_the_engine_reads_it(), Transcript([[text]]))
        where = placed(result)
        self.assertEqual((100, 100), where["Ordered"])
        self.assertEqual((1300 + 7 * 100, 310), where["Jury"])
        self.assertNotIn("Missing", where)
        self.assertNotIn("12", where)
        self.assertIn("-", where)

    def test_every_word_is_kept_exactly_once_and_in_order(self):
        transcript = as_one_line(LEFT_PAGE, ["some words the engine never saw at all"], RIGHT_PAGE)
        result = apply_transcript(spread_as_the_engine_reads_it(), transcript)
        self.assertEqual(running_words(transcript), [word.text for line in result.lines for word in line.words])

    def test_every_word_is_kept_on_the_page_when_the_engine_found_nothing(self):
        transcript = as_one_line(LEFT_PAGE, RIGHT_PAGE, LEFT_PAGE)
        result = apply_transcript(RecognizedPage(2400, 1600, []), transcript)
        words = [word for line in result.lines for word in line.words]
        self.assertEqual(running_words(transcript), [word.text for word in words])
        self.assertGreater(len(result.lines), 1)
        for word in words:
            self.assertTrue(0 <= word.x and word.x + word.width <= 2400 and 0 <= word.y and word.y + word.height <= 1600)

    def test_words_fill_the_engines_lines_when_none_of_them_can_be_matched(self):
        page = RecognizedPage(1000, 1400, [engine_line("zzzz qqqq", 100, 100), engine_line("xxxx", 100, 200)])
        result = apply_transcript(page, as_one_line(LEFT_PAGE, RIGHT_PAGE, LEFT_PAGE))
        self.assertEqual([100, 200], [top(line) for line in result.lines])
        self.assertEqual(sum(len(line.split()) for line in LEFT_PAGE * 2 + RIGHT_PAGE), result.word_count)

    def test_the_result_is_the_same_every_time(self):
        page, transcript = spread_as_the_engine_reads_it(), as_one_line(LEFT_PAGE, RIGHT_PAGE)
        self.assertEqual(apply_transcript(page, transcript), apply_transcript(page, transcript))

    def test_manuscript_lines_are_still_matched_line_by_line(self):
        page = RecognizedPage(1000, 1000, [word_line(text, 100, 100 + 100 * row) for row, text in enumerate(GARBLED_LEFT)])
        result = apply_transcript(page, Transcript([LEFT_PAGE]))
        self.assertEqual(LEFT_PAGE, texts(result))
        first = result.lines[0].words
        self.assertAlmostEqual(100, first[0].x)                         # spread over the whole line box,
        self.assertAlmostEqual(780, first[-1].x + first[-1].width)      # not put on the engine's word boxes


class SpreadRecognizer:
    def recognize(self, jpeg_bytes, quarter_turns=0, flip_lines=True):
        return spread_as_the_engine_reads_it()


class ConvertWithRunningTextTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="jpg2pdf-tests-"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        (self.folder / "0001-ABCD.jpg").write_bytes(fake_jpeg.build(2400, 1600))
        text = "12 " + " ".join(LEFT_PAGE + RIGHT_PAGE) + " Missing to Page 18"
        (self.folder / "0001-ABCD.txt").write_text(text, encoding="utf-8")  # beside its image, no line break

    def test_transcripts_beside_the_images_are_used_and_counted(self):
        request = ConversionRequest(self.folder, self.folder / "out.pdf", write_text_file=True,
                                    transcript_folder=self.folder)
        summary = convert(request, SpreadRecognizer())
        self.assertEqual(1, summary.transcribed_pages)
        self.assertEqual(sum(len(line.split()) for line in LEFT_PAGE + RIGHT_PAGE), summary.word_count)

    def test_the_text_file_gets_the_lines_as_placed_rather_than_one_long_line(self):
        request = ConversionRequest(self.folder, self.folder / "out.pdf", write_text_file=True,
                                    transcript_folder=self.folder)
        convert(request, SpreadRecognizer())
        self.assertEqual("\n".join(LEFT_PAGE + RIGHT_PAGE) + "\n", (self.folder / "out.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
