"""A minimal PDF writer: each page is one JPEG with an invisible text layer.

The JPEG bytes are stored exactly as they are in the source file (PDF's DCTDecode filter is JPEG),
so no picture quality is lost. Pages are written as they arrive; nothing but the current page is
held in memory. The same input always produces the same bytes.
"""
from datetime import datetime, timezone
from typing import BinaryIO

from .jpeg import JpegMetadata
from .layout import FONT_NAME, IMAGE_NAME, PageLayout, number

_CATALOG_ID, _PAGES_ID, _FONT_ID, _INFO_ID = 1, 2, 3, 4


class SearchablePdfWriter:
    def __init__(self, stream: BinaryIO):
        self._stream = stream
        self._offsets = [0, 0, 0, 0, 0]  # indexed by object number; 0 is the free-list head
        self._page_ids = []
        self._position = 0
        self._begun = self._finished = False

    @property
    def page_count(self) -> int:
        return len(self._page_ids)

    def begin(self) -> None:
        if self._begun:
            raise RuntimeError("The PDF has already been started.")
        self._begun = True
        # The second line is four bytes above 127, the conventional signal that the file is binary.
        self._write(b"%PDF-1.4\n%\xE2\xE3\xCF\xD3\n")

    def add_page(self, image: JpegMetadata, jpeg_bytes: bytes, layout: PageLayout, content: str) -> None:
        if not self._begun or self._finished:
            raise RuntimeError("Pages can only be added between begin() and finish().")

        image_id, content_id, page_id = self._new_id(), self._new_id(), self._new_id()

        color_space = {
            1: "/DeviceGray",
            3: "/DeviceRGB",
            # Four-component JPEGs are written by Adobe software with inverted ink values; /Decode turns them back.
            4: "/DeviceCMYK /Decode [1 0 1 0 1 0 1 0]",
        }[image.components]

        self._begin_object(image_id)
        self._write_text(
            f"<< /Type /XObject /Subtype /Image /Width {image.width} /Height {image.height} "
            f"/ColorSpace {color_space} /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpeg_bytes)} >>\nstream\n")
        self._write(jpeg_bytes)
        self._write(b"\nendstream\nendobj\n")

        content_bytes = content.encode("latin-1")
        self._begin_object(content_id)
        self._write_text(f"<< /Length {len(content_bytes)} >>\nstream\n")
        self._write(content_bytes)
        self._write(b"\nendstream\nendobj\n")

        self._begin_object(page_id)
        self._write_text(
            f"<< /Type /Page /Parent {_PAGES_ID} 0 R "
            f"/MediaBox [0 0 {number(layout.width_pt)} {number(layout.height_pt)}] "
            f"/Resources << /XObject << /{IMAGE_NAME} {image_id} 0 R >> "
            f"/Font << /{FONT_NAME} {_FONT_ID} 0 R >> >> "
            f"/Contents {content_id} 0 R >>\nendobj\n")

        self._page_ids.append(page_id)

    def finish(self, created: datetime) -> None:
        """Writes the document structure. ``created`` must be timezone-aware; it is recorded in UTC."""
        if not self._begun or self._finished:
            raise RuntimeError("The PDF is not open.")
        if not self._page_ids:
            raise RuntimeError("A PDF needs at least one page.")
        if created.tzinfo is None:
            raise ValueError("The creation time must carry a time zone.")
        self._finished = True

        self._begin_object(_CATALOG_ID)
        self._write_text(f"<< /Type /Catalog /Pages {_PAGES_ID} 0 R >>\nendobj\n")

        kids = " ".join(f"{page_id} 0 R" for page_id in self._page_ids)
        self._begin_object(_PAGES_ID)
        self._write_text(f"<< /Type /Pages /Count {len(self._page_ids)} /Kids [{kids}] >>\nendobj\n")

        self._begin_object(_FONT_ID)
        self._write_text("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>\nendobj\n")

        stamp = created.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")
        self._begin_object(_INFO_ID)
        self._write_text(f"<< /Producer (jpg2pdf) /CreationDate (D:{stamp}Z) >>\nendobj\n")

        # Cross-reference table: every entry is exactly 20 bytes, as the format requires.
        xref_offset = self._position
        count = len(self._offsets)
        lines = [f"xref\n0 {count}\n", "0000000000 65535 f \n"]
        lines += [f"{offset:010d} 00000 n \n" for offset in self._offsets[1:]]
        lines.append(f"trailer\n<< /Size {count} /Root {_CATALOG_ID} 0 R /Info {_INFO_ID} 0 R >>\n")
        lines.append(f"startxref\n{xref_offset}\n%%EOF\n")
        self._write_text("".join(lines))
        self._stream.flush()

    def _new_id(self) -> int:
        self._offsets.append(0)
        return len(self._offsets) - 1

    def _begin_object(self, object_id: int) -> None:
        self._offsets[object_id] = self._position
        self._write_text(f"{object_id} 0 obj\n")

    def _write_text(self, text: str) -> None:
        self._write(text.encode("latin-1"))

    def _write(self, data: bytes) -> None:
        self._stream.write(data)
        self._position += len(data)
