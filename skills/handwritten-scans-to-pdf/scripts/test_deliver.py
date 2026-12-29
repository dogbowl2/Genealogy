import tempfile
import unittest
from pathlib import Path

import deliver


def write_pdf(path: Path, pages: int) -> None:
    objects = ["%PDF-1.4\n"]
    kids = []
    next_id = 3
    page_ids = []
    for _ in range(pages):
        page_ids.append(next_id)
        kids.append(f"{next_id} 0 R")
        next_id += 1
    objects.append("1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    objects.append(f"2 0 obj\n<< /Type /Pages /Kids [{' '.join(kids)}] /Count {pages} >>\nendobj\n")
    for page_id in page_ids:
        objects.append(f"{page_id} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 10 10] >>\nendobj\n")
    path.write_bytes("".join(objects).encode("latin-1"))


class DeliverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.pdf = self.root / "built.pdf"
        self.txt = self.root / "built.txt"
        self.dest = self.root / "Source"
        write_pdf(self.pdf, 2)
        self.txt.write_text("page one\n\f\npage two\n", encoding="utf-8")

    def test_delivers_matching_pair_to_the_top_level(self):
        pdf, txt = deliver.deliver(self.pdf, self.txt, self.dest, "Order Book 1794", False)
        self.assertEqual(self.dest / "Order Book 1794.pdf", pdf)
        self.assertEqual(self.dest / "Order Book 1794.txt", txt)
        self.assertEqual(self.txt.read_text(encoding="utf-8"), txt.read_text(encoding="utf-8"))
        self.assertEqual({"Order Book 1794.pdf", "Order Book 1794.txt"}, {p.name for p in self.dest.iterdir()})
        self.assertFalse((self.dest / "_delivering").exists())

    def test_refuses_when_page_counts_differ(self):
        self.txt.write_text("only one page\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "PDF has 2 pages but the transcript has 1"):
            deliver.deliver(self.pdf, self.txt, self.dest, "Book", False)
        self.assertFalse(self.dest.exists())

    def test_backs_up_an_existing_transcript_before_replacing_it(self):
        self.dest.mkdir()
        existing = self.dest / "Book.txt"
        existing.write_text("manual corrections\n", encoding="utf-8")
        deliver.deliver(self.pdf, self.txt, self.dest, "Book", False)
        backups = list((self.dest / "_backups").glob("Book-*.txt"))
        self.assertEqual(1, len(backups))
        self.assertEqual("manual corrections\n", backups[0].read_text(encoding="utf-8"))
        self.assertEqual(self.txt.read_text(encoding="utf-8"), existing.read_text(encoding="utf-8"))

    def test_counts_pages_in_a_real_pdf_when_pypdfium2_is_available(self):
        try:
            import pypdfium2  # noqa: F401
            from PIL import Image
        except ImportError:
            self.skipTest("A real PDF page count needs Pillow and pypdfium2")
        pages = [Image.new("RGB", (40, 40), color) for color in ("white", "gray")]
        pages[0].save(self.pdf, save_all=True, append_images=pages[1:])
        self.assertEqual(2, deliver.pdf_page_count(self.pdf))
        deliver.deliver(self.pdf, self.txt, self.dest, "Book", False)
        self.assertTrue((self.dest / "Book.pdf").is_file())
        self.assertTrue((self.dest / "Book.txt").is_file())

    def test_refuses_to_replace_an_existing_pdf_without_force(self):
        self.dest.mkdir()
        (self.dest / "Book.pdf").write_bytes(b"keep me")
        with self.assertRaisesRegex(ValueError, "already exists"):
            deliver.deliver(self.pdf, self.txt, self.dest, "Book", False)
        self.assertEqual(b"keep me", (self.dest / "Book.pdf").read_bytes())


if __name__ == "__main__":
    unittest.main()
