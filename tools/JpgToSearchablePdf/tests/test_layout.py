import unittest

from jpg2pdf import winansi
from jpg2pdf.jpeg import JpegMetadata
from jpg2pdf.layout import MAX_PAGE_SIDE_PT, build_content, create_layout, number
from jpg2pdf.text import RecognizedLine, RecognizedPage, RecognizedWord


def image(width, height, orientation=1, dpi_x=None, dpi_y=None):
    return JpegMetadata(width, height, 3, orientation, dpi_x, dpi_y)


def mapped(layout, u, v):
    a, b, c, d, e, f = layout.image_matrix
    return (a * u + c * v + e, b * u + d * v + f)


class PageSizeTests(unittest.TestCase):
    def test_sizes_the_page_from_the_resolution_the_file_declares(self):
        layout = create_layout(image(2550, 3300, dpi_x=300, dpi_y=300))
        self.assertAlmostEqual(612, layout.width_pt)   # 8.5 in
        self.assertAlmostEqual(792, layout.height_pt)  # 11 in

    def test_assumes_300_dpi_when_the_file_declares_no_resolution(self):
        layout = create_layout(image(3000, 1500))
        self.assertAlmostEqual(720, layout.width_pt)
        self.assertAlmostEqual(360, layout.height_pt)

    def test_treats_screen_resolutions_as_placeholders_and_assumes_300_dpi(self):
        for placeholder in (72, 96):
            with self.subTest(dpi=placeholder):
                self.assertAlmostEqual(720, create_layout(image(3000, 1500, dpi_x=placeholder, dpi_y=placeholder)).width_pt)

    def test_lets_an_explicit_dpi_override_what_the_file_declares(self):
        layout = create_layout(image(1200, 600, dpi_x=300, dpi_y=300), dpi_override=600)
        self.assertAlmostEqual(144, layout.width_pt)
        self.assertAlmostEqual(72, layout.height_pt)

    def test_honours_different_horizontal_and_vertical_resolutions(self):
        layout = create_layout(image(2040, 980, dpi_x=204, dpi_y=98))
        self.assertAlmostEqual(720, layout.width_pt)
        self.assertAlmostEqual(720, layout.height_pt)

    def test_shrinks_a_page_that_would_exceed_the_pdf_size_limit_keeping_its_shape(self):
        layout = create_layout(image(60000, 30000), dpi_override=50)
        self.assertAlmostEqual(MAX_PAGE_SIDE_PT, layout.width_pt)
        self.assertAlmostEqual(MAX_PAGE_SIDE_PT / 2, layout.height_pt)


class ImagePlacementTests(unittest.TestCase):
    def test_places_an_upright_image_across_the_whole_page(self):
        self.assertEqual((300, 0, 0, 600, 0, 0), create_layout(image(300, 600), dpi_override=72).image_matrix)

    def test_swaps_page_width_and_height_for_quarter_turned_images(self):
        for orientation in (5, 6, 7, 8):
            with self.subTest(orientation=orientation):
                layout = create_layout(image(300, 600, orientation), dpi_override=72)
                self.assertEqual((600, 300), (layout.width_pt, layout.height_pt))

    def test_maps_the_stored_top_row_to_where_the_exif_orientation_says_it_shows(self):
        # Where each orientation must put the stored image's top-left and top-right corners, as fractions
        # of the page (PDF origin is bottom-left), from the EXIF definition of the eight values.
        expected = {
            1: ((0, 1), (1, 1)),  # top-left stays top-left
            2: ((1, 1), (0, 1)),  # mirrored: top-left shows top-right
            3: ((1, 0), (0, 0)),  # half turn: top-left shows bottom-right
            4: ((0, 0), (1, 0)),  # flipped: top-left shows bottom-left
            5: ((0, 1), (0, 0)),  # transposed: top row runs down the left side
            6: ((1, 1), (1, 0)),  # top row runs down the right side
            7: ((1, 0), (1, 1)),  # transverse: top row runs up the right side
            8: ((0, 0), (0, 1)),  # top row runs up the left side
        }
        for orientation, (top_left, top_right) in expected.items():
            with self.subTest(orientation=orientation):
                layout = create_layout(image(300, 600, orientation), dpi_override=72)
                w, h = layout.width_pt, layout.height_pt
                self.assertEqual((top_left[0] * w, top_left[1] * h), mapped(layout, 0, 1))   # stored top row is y = 1
                self.assertEqual((top_right[0] * w, top_right[1] * h), mapped(layout, 1, 1))

    def test_one_clockwise_quarter_turn_puts_the_stored_top_row_down_the_right_side(self):
        layout = create_layout(image(300, 600), dpi_override=72, quarter_turns=1)
        self.assertEqual((600, 300), (layout.width_pt, layout.height_pt))
        self.assertEqual((600, 300), mapped(layout, 0, 1))  # stored top-left shows top-right
        self.assertEqual((600, 0), mapped(layout, 1, 1))    # stored top-right shows bottom-right

    def test_three_clockwise_quarter_turns_put_the_stored_top_row_up_the_left_side(self):
        layout = create_layout(image(300, 600), dpi_override=72, quarter_turns=3)
        self.assertEqual((0, 0), mapped(layout, 0, 1))
        self.assertEqual((0, 300), mapped(layout, 1, 1))

    def test_a_quarter_turn_matches_the_equivalent_exif_orientation(self):
        self.assertEqual(create_layout(image(300, 600, orientation=6), dpi_override=72),
                         create_layout(image(300, 600), dpi_override=72, quarter_turns=1))
        self.assertEqual(create_layout(image(300, 600, orientation=8), dpi_override=72),
                         create_layout(image(300, 600), dpi_override=72, quarter_turns=3))
        self.assertEqual(create_layout(image(300, 600, orientation=3), dpi_override=72),
                         create_layout(image(300, 600), dpi_override=72, quarter_turns=2))

    def test_a_quarter_turn_undoes_the_opposite_exif_orientation(self):
        self.assertEqual(create_layout(image(300, 600), dpi_override=72),
                         create_layout(image(300, 600, orientation=8), dpi_override=72, quarter_turns=1))

    def test_four_quarter_turns_change_nothing(self):
        self.assertEqual(create_layout(image(300, 600), dpi_override=72),
                         create_layout(image(300, 600), dpi_override=72, quarter_turns=4))


class PageContentTests(unittest.TestCase):
    # A 100 x 200 pixel image at 72 dpi is a 100 x 200 point page, so pixels and points coincide.
    layout = create_layout(image(100, 200), dpi_override=72)

    def content(self, *lines, size=(100, 200)):
        return build_content(self.layout, RecognizedPage(size[0], size[1], [RecognizedLine(list(words)) for words in lines]))

    def test_draws_only_the_image_when_no_text_was_recognised(self):
        self.assertEqual("q 100 0 0 200 0 0 cm /Im0 Do Q\n", self.content())

    def test_writes_text_invisibly(self):
        content = self.content([RecognizedWord("Hi", 10, 20, 30, 10)])
        self.assertIn("BT\n3 Tr\n", content)
        self.assertTrue(content.endswith("ET\n"))

    def test_places_a_word_on_its_box_and_stretches_it_to_the_box_width(self):
        # Font size = line height (10). Baseline = page height 200 - box bottom 30 + 0.2 x 10 = 172.
        # "Hi" in Helvetica is (722 + 222) / 1000 x 10 = 9.44 pt wide; 30 / 9.44 = 317.797 %.
        content = self.content([RecognizedWord("Hi", 10, 20, 30, 10)])
        self.assertIn("/F1 10 Tf\n", content)
        self.assertIn("317.797 Tz 1 0 0 1 10 172 Tm <4869> Tj\n", content)

    def test_scales_word_boxes_when_the_image_was_analysed_at_another_size(self):
        content = self.content([RecognizedWord("Hi", 5, 10, 15, 5)], size=(50, 100))
        self.assertIn("317.797 Tz 1 0 0 1 10 172 Tm <4869> Tj\n", content)

    def test_ends_every_word_but_the_last_on_a_line_with_a_space(self):
        content = self.content([RecognizedWord("a", 0, 0, 5, 10), RecognizedWord("b", 10, 0, 5, 10)],
                               [RecognizedWord("c", 0, 20, 5, 10)])
        self.assertIn("<6120> Tj", content)
        self.assertIn("<62> Tj", content)
        self.assertIn("<63> Tj", content)

    def test_shares_one_font_size_and_baseline_across_a_line(self):
        # Line spans y 10-20: size 10, baseline 200 - 20 + 2 = 182 for both words.
        content = self.content([RecognizedWord("ab", 0, 12, 20, 6), RecognizedWord("Ag", 30, 10, 20, 10)])
        self.assertEqual(1, content.count(" Tf\n"))
        self.assertIn(" 0 182 Tm ", content)
        self.assertIn(" 30 182 Tm ", content)

    def test_skips_a_word_with_nothing_encodable(self):
        self.assertNotIn(" Tj", self.content([RecognizedWord("\u0001", 0, 0, 5, 10)]))

    def test_formats_numbers_with_at_most_three_decimals_and_a_dot(self):
        for value, expected in ((1.0, "1"), (0.5, "0.5"), (1.23449, "1.234"), (1.2345, "1.235"), (-0.0001, "0"),
                                (-2.5, "-2.5"), (1234567.5, "1234567.5"), (1e-7, "0")):
            with self.subTest(value=value):
                self.assertEqual(expected, number(value))


class WinAnsiTests(unittest.TestCase):
    def test_encodes_ascii_as_itself(self):
        self.assertEqual(b"Total: $12.50", winansi.encode("Total: $12.50"))

    def test_encodes_typographic_punctuation_to_its_windows_1252_code(self):
        self.assertEqual(bytes([0x80, 0x93, 0x94, 0x97, 0x95]), winansi.encode("€“”—•"))

    def test_encodes_accented_latin_letters_as_their_code_point(self):
        self.assertEqual(bytes([0xE9, 0xF1]), winansi.encode("éñ"))

    def test_replaces_characters_the_encoding_lacks_with_a_question_mark(self):
        self.assertEqual(b"?", winansi.encode("中"))

    def test_drops_control_characters(self):
        self.assertEqual(b"ab", winansi.encode("a\tb\u0085"))

    def test_measures_text_with_helvetica_widths(self):
        self.assertEqual(722 + 222, winansi.measure_helvetica(b"Hi"))
        self.assertEqual(278, winansi.measure_helvetica(b" "))
        self.assertEqual(584, winansi.measure_helvetica(b"~"))


if __name__ == "__main__":
    unittest.main()
