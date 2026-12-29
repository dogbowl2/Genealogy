"""Page geometry: the size of each PDF page and where the picture and its words go on it."""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional, Tuple

from . import winansi
from .jpeg import JpegMetadata
from .text import RecognizedPage

DEFAULT_DPI = 300.0
"""Resolution assumed when the file states none, or states a screen placeholder."""

PLACEHOLDER_DPI_CEILING = 96.0
"""Declared resolutions at or below this are treated as placeholders: cameras and phones stamp
72 or 96 dpi on every picture, which would make a page several feet wide."""

MAX_PAGE_SIDE_PT = 14400.0
"""Largest page side most PDF readers accept (200 inches)."""

IMAGE_NAME = "Im0"
FONT_NAME = "F1"

_DESCENDER_SHARE = 0.2
"""Share of the font size that sits below the baseline (Helvetica's descender is 0.207)."""


@dataclass(frozen=True)
class PageLayout:
    """Page size in points (1/72 inch) and the matrix that places the stored JPEG upright on it."""
    width_pt: float
    height_pt: float
    image_matrix: Tuple[float, float, float, float, float, float]


def create_layout(image: JpegMetadata, dpi_override: Optional[float] = None, quarter_turns: int = 0) -> PageLayout:
    """Lays out one page.

    ``quarter_turns`` turns the page clockwise that many quarter turns on top of the EXIF
    orientation, for a scan that came in sideways with no orientation tag.
    """
    if dpi_override is not None:
        dpi_x = dpi_y = dpi_override
    elif (image.dpi_x is not None and image.dpi_y is not None
          and image.dpi_x > PLACEHOLDER_DPI_CEILING and image.dpi_y > PLACEHOLDER_DPI_CEILING):
        dpi_x, dpi_y = image.dpi_x, image.dpi_y
    else:
        dpi_x = dpi_y = DEFAULT_DPI

    # Size of the stored image in points, then turned upright.
    stored_w = image.width * 72.0 / dpi_x
    stored_h = image.height * 72.0 / dpi_y
    w, h = (stored_h, stored_w) if image.swaps_axes else (stored_w, stored_h)

    longest = max(w, h)
    if longest > MAX_PAGE_SIDE_PT:
        shrink = MAX_PAGE_SIDE_PT / longest
        w, h = w * shrink, h * shrink

    # Each matrix maps the image's unit square (stored top row at y = 1) onto the page so that the
    # picture reads upright, per the eight EXIF orientations.
    a, b, c, d, e, f = {
        2: (-w, 0, 0, h, w, 0),   # mirrored left-right
        3: (-w, 0, 0, -h, w, h),  # upside down
        4: (w, 0, 0, -h, 0, h),   # mirrored top-bottom
        5: (0, -h, -w, 0, w, h),  # transposed
        6: (0, -h, w, 0, 0, h),   # needs a quarter turn clockwise
        7: (0, h, w, 0, 0, 0),    # transverse
        8: (0, h, -w, 0, w, 0),   # needs a quarter turn anticlockwise
    }.get(image.orientation, (w, 0, 0, h, 0, 0))

    # One clockwise quarter turn sends the point (x, y) of a w x h page to (y, w - x) on an h x w page.
    for _ in range(quarter_turns % 4):
        a, b, c, d, e, f = b, -a, d, -c, f, w - e
        w, h = h, w

    return PageLayout(w, h, tuple(float(v) + 0.0 for v in (a, b, c, d, e, f)))


def build_content(layout: PageLayout, text: RecognizedPage) -> str:
    """The content stream of one page: the picture, then the recognised words as invisible text over it."""
    parts = ["q ", "".join(number(value) + " " for value in layout.image_matrix), f"cm /{IMAGE_NAME} Do Q\n"]

    if text.word_count == 0 or text.pixel_width <= 0 or text.pixel_height <= 0:
        return "".join(parts)

    scale_x = layout.width_pt / text.pixel_width
    scale_y = layout.height_pt / text.pixel_height

    parts.append("BT\n3 Tr\n")  # text render mode 3: neither filled nor stroked, so selectable but unseen
    for line in text.lines:
        if not line.words:
            continue

        top = min(word.y for word in line.words)
        bottom = max(word.y + word.height for word in line.words)
        font_size = max(1.0, (bottom - top) * scale_y)
        baseline = layout.height_pt - bottom * scale_y + _DESCENDER_SHARE * font_size

        parts.append(f"/{FONT_NAME} {number(font_size)} Tf\n")

        last = len(line.words) - 1
        for n, word in enumerate(line.words):
            encoded = winansi.encode(word.text)
            natural_width = winansi.measure_helvetica(encoded) / 1000.0 * font_size
            if not encoded or natural_width <= 0:
                continue

            # Stretch the word horizontally so its selection box matches the box the OCR engine reported.
            stretch = min(1000.0, max(1.0, word.width * scale_x / natural_width * 100.0))
            # A trailing space on every word but the last, so copied text keeps its word breaks.
            hex_text = encoded.hex().upper() + ("20" if n < last else "")
            parts.append(f"{number(stretch)} Tz 1 0 0 1 {number(word.x * scale_x)} {number(baseline)} Tm <{hex_text}> Tj\n")
    parts.append("ET\n")

    return "".join(parts)


_THOUSANDTH = Decimal("0.001")


def number(value: float) -> str:
    """Formats a coordinate for the PDF: at most three decimals, rounded half away from zero, '.' as the separator.

    A thousandth of a point is far below anything a reader can show.
    """
    rounded = Decimal(repr(float(value))).quantize(_THOUSANDTH, rounding=ROUND_HALF_UP)
    text = format(rounded, "f").rstrip("0").rstrip(".")
    return "0" if text in ("", "-0", "-") else text
