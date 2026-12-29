"""The result of text recognition, independent of the engine that produced it."""
from dataclasses import dataclass
from typing import Protocol, Sequence


@dataclass(frozen=True)
class RecognizedWord:
    """A word and its upright bounding box, in pixels of the image as analysed, origin at the top left."""
    text: str
    x: float
    y: float
    width: float
    height: float
    confidence: float = 1.0


@dataclass(frozen=True)
class RecognizedLine:
    words: Sequence[RecognizedWord]

    @property
    def character_count(self) -> int:
        return sum(len(word.text) for word in self.words)

    @property
    def runs_vertically(self) -> bool:
        """True when the line's box is clearly taller than wide, as text on a sideways page is."""
        if not self.words:
            return False
        left = min(word.x for word in self.words)
        right = max(word.x + word.width for word in self.words)
        top = min(word.y for word in self.words)
        bottom = max(word.y + word.height for word in self.words)
        return (bottom - top) > 1.5 * (right - left)


@dataclass(frozen=True)
class RecognizedPage:
    pixel_width: int   # size of the image the word boxes refer to
    pixel_height: int
    lines: Sequence[RecognizedLine]

    @property
    def word_count(self) -> int:
        return sum(len(line.words) for line in self.lines)

    @property
    def confidence(self) -> float:
        """Mean word confidence, 0 when the page has no words."""
        scores = [word.confidence for line in self.lines for word in line.words]
        return sum(scores) / len(scores) if scores else 0.0

    @property
    def looks_sideways(self) -> bool:
        """True when most lines run vertically. Short lines are ignored: "1" is taller than wide on any page."""
        judged = [line for line in self.lines if line.character_count >= 4]
        vertical = sum(1 for line in judged if line.runs_vertically)
        return vertical > len(judged) - vertical


def _line_extent(line: RecognizedLine) -> "tuple[float, float]":
    return min(word.x for word in line.words), max(word.x + word.width for word in line.words)


def facing_pages_first_left_then_right(page: RecognizedPage) -> RecognizedPage:
    """Puts the lines of an open book in reading order: the whole left page, then the whole right page.

    An engine reads a two-page spread straight across, interleaving the two pages. This applies only
    to a landscape image with a clear gutter: an upright strip near the middle that almost no line
    crosses, with a fair number of lines on each side. Anything else is returned unchanged, and the
    order of lines within each page is kept as the engine gave it.
    """
    lines = [line for line in page.lines if line.words]
    if page.pixel_width < 1.1 * page.pixel_height or len(lines) < 10:
        return page

    extents = [_line_extent(line) for line in lines]
    best_x, best_crossings = None, None
    for step in range(40, 61):  # candidate gutters from 40% to 60% of the width
        x = page.pixel_width * step / 100.0
        crossings = sum(1 for left, right in extents if left < x < right)
        if best_crossings is None or crossings < best_crossings or (
                crossings == best_crossings and abs(step - 50) < abs(best_x / page.pixel_width * 100 - 50)):
            best_x, best_crossings = x, crossings

    if best_crossings > 0.05 * len(lines):
        return page

    left_page = [line for line, (left, right) in zip(lines, extents) if (left + right) / 2 < best_x]
    right_page = [line for line, (left, right) in zip(lines, extents) if (left + right) / 2 >= best_x]
    if min(len(left_page), len(right_page)) < 5:
        return page
    return RecognizedPage(page.pixel_width, page.pixel_height, left_page + right_page)


class TextRecognizer(Protocol):
    def recognize(self, jpeg_bytes: bytes, quarter_turns: int = 0, flip_lines: bool = True) -> RecognizedPage:
        """Reads the text on a JPEG image.

        The image is analysed with its EXIF orientation applied, then turned clockwise by
        ``quarter_turns`` quarter turns. With ``flip_lines`` the engine may read a line it judges
        upside down; without it, upside-down text scores poorly, which is how a caller can tell
        which way up a page is.
        """
        ...
