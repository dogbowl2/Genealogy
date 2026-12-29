import unittest

from jpg2pdf.jpeg import JpegError, read_jpeg
from jpg2pdf.naming import natural_key
from tests import fake_jpeg


def ordered(*names):
    return sorted(names, key=natural_key)


class NaturalOrderTests(unittest.TestCase):
    def test_orders_numbers_by_value_not_by_digit(self):
        self.assertEqual(["1.jpg", "2.jpg", "10.jpg", "100.jpg"], ordered("10.jpg", "100.jpg", "2.jpg", "1.jpg"))

    def test_orders_numbers_inside_a_name_by_value(self):
        self.assertEqual(["scan_2.jpg", "scan_9.jpg", "scan_10.jpg"], ordered("scan_10.jpg", "scan_9.jpg", "scan_2.jpg"))

    def test_keeps_zero_padded_names_in_sequence(self):
        self.assertEqual(["page008.jpg", "page009.jpg", "page010.jpg"], ordered("page010.jpg", "page008.jpg", "page009.jpg"))

    def test_ignores_letter_case(self):
        self.assertEqual(["IMG_1.JPG", "img_2.jpg", "IMG_3.JPG"], ordered("IMG_3.JPG", "img_2.jpg", "IMG_1.JPG"))

    def test_gives_one_fixed_order_to_names_that_differ_only_in_leading_zeros(self):
        self.assertEqual(ordered("1.jpg", "01.jpg", "001.jpg"), ordered("001.jpg", "1.jpg", "01.jpg"))
        self.assertNotEqual(natural_key("1.jpg"), natural_key("01.jpg"))

    def test_puts_a_shorter_name_before_the_name_it_prefixes(self):
        self.assertEqual(["page1.jpg", "page1a.jpg"], ordered("page1a.jpg", "page1.jpg"))

    def test_orders_names_that_mix_digits_and_letters_at_the_same_position(self):
        self.assertEqual(["1.jpg", "a.jpg"], ordered("a.jpg", "1.jpg"))


class JpegReaderTests(unittest.TestCase):
    def test_reads_size_and_component_count_from_the_frame_header(self):
        meta = read_jpeg(fake_jpeg.build(2480, 3508, components=1))
        self.assertEqual((2480, 3508, 1), (meta.width, meta.height, meta.components))

    def test_defaults_to_upright_and_no_resolution_when_the_file_states_neither(self):
        meta = read_jpeg(fake_jpeg.build(100, 50))
        self.assertEqual((1, None, None), (meta.orientation, meta.dpi_x, meta.dpi_y))

    def test_reads_resolution_stated_in_dots_per_inch(self):
        meta = read_jpeg(fake_jpeg.build(100, 50, jfif_density=(1, 300, 150)))
        self.assertEqual((300, 150), (meta.dpi_x, meta.dpi_y))

    def test_converts_resolution_stated_in_dots_per_centimetre(self):
        meta = read_jpeg(fake_jpeg.build(100, 50, jfif_density=(2, 100, 100)))
        self.assertAlmostEqual(254.0, meta.dpi_x)

    def test_treats_an_aspect_ratio_only_density_as_no_resolution(self):
        self.assertIsNone(read_jpeg(fake_jpeg.build(100, 50, jfif_density=(0, 1, 1))).dpi_x)

    def test_reads_exif_orientation_in_either_byte_order(self):
        for little_endian in (True, False):
            with self.subTest(little_endian=little_endian):
                meta = read_jpeg(fake_jpeg.build(100, 50, exif_orientation=6, little_endian_exif=little_endian))
                self.assertEqual(6, meta.orientation)
                self.assertTrue(meta.swaps_axes)

    def test_ignores_an_exif_orientation_outside_the_valid_range(self):
        self.assertEqual(1, read_jpeg(fake_jpeg.build(100, 50, exif_orientation=9)).orientation)

    def test_rejects_a_file_that_is_not_a_jpeg(self):
        with self.assertRaisesRegex(JpegError, "not a JPEG"):
            read_jpeg(b"%PDF-1.4 not an image")

    def test_rejects_a_file_cut_off_inside_its_header(self):
        with self.assertRaises(JpegError):
            read_jpeg(fake_jpeg.build(100, 50, jfif_density=(1, 300, 300))[:12])

    def test_rejects_twelve_bit_samples(self):
        with self.assertRaisesRegex(JpegError, "precision"):
            read_jpeg(fake_jpeg.build(100, 50, precision=12))

    def test_rejects_an_empty_file(self):
        with self.assertRaises(JpegError):
            read_jpeg(b"")


if __name__ == "__main__":
    unittest.main()
