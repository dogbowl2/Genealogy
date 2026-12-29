"""Combines the JPEGs of a folder, in natural file-name order, into one searchable PDF."""
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, List, Optional

from .jpeg import JpegError, read_jpeg
from .layout import build_content, create_layout
from .naming import natural_key
from .pdfwriter import SearchablePdfWriter
from .text import RecognizedPage, TextRecognizer, facing_pages_first_left_then_right
from .transcript import apply_transcript, is_running_text, parse_transcript

_JPEG_EXTENSIONS = (".jpg", ".jpeg")

# Log messages carry page numbers and counts only: never file names or recognised text, either of
# which may identify a person.
_log = logging.getLogger("jpg2pdf")


class ConversionError(Exception):
    """An expected failure, with a message fit to show the user."""


@dataclass(frozen=True)
class ConversionRequest:
    input_folder: Path
    output_pdf: Path
    dpi_override: Optional[float] = None  # resolution to assume for every image; None uses each file's own
    write_text_file: bool = False         # also write the recognised text to a .txt file beside the PDF
    overwrite: bool = False               # replace existing output files instead of refusing
    auto_rotate: bool = True              # turn sideways scans upright
    order: str = "name"                   # page order: "name", "created" or "modified"
    facing_pages: bool = True             # read a two-page spread left page first, then right page
    transcript_folder: Optional[Path] = None  # folder of <image name>.txt transcripts to use as the text


@dataclass(frozen=True)
class ConversionSummary:
    output_pdf: Path
    text_file: Optional[Path]
    page_count: int
    word_count: int
    rotated_pages: int
    transcribed_pages: int = 0  # pages whose text came from a transcript file


ORDERS = ("name", "created", "modified")


def find_images(folder: Path, order: str = "name") -> List[Path]:
    """The JPEG files directly inside a folder, in the order they become pages.

    "name" compares numbers in names by value. "created" and "modified" use the file times, oldest
    first, for downloads whose names carry no sequence; files with the same time fall back to name
    order. Note that copying a folder resets its files' creation times.
    """
    if order not in ORDERS:
        raise ValueError(f"unknown page order: {order}")
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in _JPEG_EXTENSIONS]
    if order == "name":
        return sorted(files, key=lambda p: natural_key(p.name))

    def file_time(path: Path) -> float:
        stat = path.stat()
        if order == "modified":
            return stat.st_mtime
        return getattr(stat, "st_birthtime", stat.st_ctime)  # st_ctime is the creation time on Windows

    return sorted(files, key=lambda p: (file_time(p), natural_key(p.name)))


def convert(
    request: ConversionRequest,
    recognizer: TextRecognizer,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> ConversionSummary:
    """Raises ConversionError for expected failures; on any failure no output file is left behind."""
    if not request.input_folder.is_dir():
        raise ConversionError(f"Folder not found: {request.input_folder}")

    images = find_images(request.input_folder, request.order)
    if not images:
        raise ConversionError(f"No .jpg or .jpeg files in {request.input_folder}")
    if request.transcript_folder is not None and not request.transcript_folder.is_dir():
        raise ConversionError(f"Transcript folder not found: {request.transcript_folder}")

    pdf_path = request.output_pdf
    text_path = pdf_path.with_suffix(".txt") if request.write_text_file else None
    if not request.overwrite:
        for target in (pdf_path, text_path):
            if target is not None and target.exists():
                raise ConversionError(f"{target} already exists. Use --force to replace it.")

    # Work in ".partial" files and rename at the end, so a failed or cancelled run never leaves
    # something that looks like a finished document.
    partial_pdf = pdf_path.with_name(pdf_path.name + ".partial")
    partial_text = text_path.with_name(text_path.name + ".partial") if text_path else None
    committed = False
    try:
        word_count = rotated = transcribed = 0
        with open(partial_pdf, "wb") as pdf_stream:
            text_stream = open(partial_text, "w", encoding="utf-8", newline="\n") if partial_text else None
            try:
                pdf = SearchablePdfWriter(pdf_stream)
                pdf.begin()

                for index, image_path in enumerate(images):
                    _log.info("Processing page %d of %d", index + 1, len(images))
                    jpeg_bytes = image_path.read_bytes()

                    try:
                        metadata = read_jpeg(jpeg_bytes)
                    except JpegError as error:
                        raise ConversionError(f"{image_path.name}: {error}") from None

                    try:
                        page, quarter_turns = _recognize(recognizer, jpeg_bytes, request.auto_rotate)
                    except Exception as error:
                        # The exception type is logged; its message goes to the user but stays out of the log.
                        _log.error("Page %d: text recognition failed with %s", index + 1, type(error).__name__)
                        raise ConversionError(f"{image_path.name}: text recognition failed ({error})") from None

                    if request.facing_pages:
                        page = facing_pages_first_left_then_right(page)

                    text_lines = None  # the transcript's own lines, markers included, for the text file
                    transcript = _read_transcript(request.transcript_folder, image_path)
                    if transcript is not None:
                        running = is_running_text(transcript, sum(1 for line in page.lines if line.words))
                        page = apply_transcript(page, transcript)
                        if not running:  # running text has no lines of its own: the text file gets the page's
                            text_lines = [line for side in transcript.sides for line in list(side) + [""]][:-1]
                        transcribed += 1
                        _log.debug("Page %d: text taken from its transcript", index + 1)

                    layout = create_layout(metadata, request.dpi_override, quarter_turns)
                    pdf.add_page(metadata, jpeg_bytes, layout, build_content(layout, page))

                    word_count += page.word_count
                    rotated += 1 if quarter_turns else 0
                    _log.debug("Page %d: %d words recognised, turned %d quarter turns", index + 1, page.word_count, quarter_turns)

                    if text_stream is not None:
                        if index > 0:
                            text_stream.write("\f\n")  # form feed between pages
                        if text_lines is None:
                            text_lines = [" ".join(word.text for word in line.words) for line in page.lines]
                        for line in text_lines:
                            text_stream.write(line + "\n")

                pdf.finish(now())
            finally:
                if text_stream is not None:
                    text_stream.close()

        os.replace(partial_pdf, pdf_path)
        if partial_text is not None:
            os.replace(partial_text, text_path)
        committed = True
        return ConversionSummary(pdf_path, text_path, len(images), word_count, rotated, transcribed)
    except OSError as error:
        raise ConversionError(str(error)) from None
    finally:
        if not committed:
            for leftover in (partial_pdf, partial_text):
                if leftover is not None:
                    try:
                        leftover.unlink(missing_ok=True)
                    except OSError:
                        pass  # best effort: a leftover .partial file is harmless and is overwritten by the next run


def _read_transcript(folder: Optional[Path], image_path: Path):
    """The transcript for an image, from <folder>/<image name without extension>.txt, or None."""
    if folder is None:
        return None
    path = folder / (image_path.stem + ".txt")
    if not path.is_file():
        return None
    try:
        return parse_transcript(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise ConversionError(f"{path.name}: the transcript is not UTF-8 text") from None


def _recognize(recognizer: TextRecognizer, jpeg_bytes: bytes, auto_rotate: bool) -> "tuple[RecognizedPage, int]":
    """Reads a page, turning it upright first when its text runs sideways.

    Returns the page and the clockwise quarter turns applied. A sideways page is read again both
    ways round with line-flipping off, so that the wrong way (upside-down text) scores poorly and
    the better-scoring reading wins. A page is left as scanned unless a turn clearly fixes it.
    """
    page = recognizer.recognize(jpeg_bytes)
    if not (auto_rotate and page.looks_sideways):
        return page, 0

    candidates = [(recognizer.recognize(jpeg_bytes, turns, flip_lines=False), turns) for turns in (1, 3)]
    best, turns = max(candidates, key=lambda candidate: candidate[0].confidence)
    if best.word_count == 0 or best.looks_sideways:
        return page, 0
    return best, turns
