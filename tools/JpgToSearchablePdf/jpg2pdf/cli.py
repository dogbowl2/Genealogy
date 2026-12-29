"""Command line for jpg2pdf. Exit codes: 0 = PDF written, 1 = conversion failed, 2 = bad command line, 130 = cancelled."""
import argparse
import logging
import sys
from pathlib import Path
from typing import List, Optional

from .convert import ORDERS, ConversionError, ConversionRequest, convert

MIN_DPI, MAX_DPI = 50.0, 2400.0


def _dpi(value: str) -> float:
    try:
        dpi = float(value)
    except ValueError:
        dpi = float("nan")
    if not MIN_DPI <= dpi <= MAX_DPI:  # also false for NaN
        raise argparse.ArgumentTypeError(f"needs a number from {MIN_DPI:g} to {MAX_DPI:g}")
    return dpi


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jpg2pdf", description="Combines the JPEG images in a folder into one searchable PDF.")
    parser.add_argument("folder", type=Path,
                        help="folder of .jpg/.jpeg files; pages follow file-name order, with numbers compared by value (2 before 10)")
    parser.add_argument("-o", "--output", type=Path, metavar="FILE",
                        help="PDF to write (default: <folder>\\<folder name>.pdf)")
    parser.add_argument("--dpi", type=_dpi, metavar="NUMBER",
                        help="resolution to assume for every image (default: each file's own, or 300 when it states none)")
    parser.add_argument("--order", choices=ORDERS, default="name",
                        help="page order: by file name (default), or by the time each file was created or modified, oldest first")
    parser.add_argument("--no-facing-pages", action="store_true",
                        help="read a two-page spread straight across instead of left page first, then right page")
    parser.add_argument("--transcripts", type=Path, metavar="FOLDER",
                        help="folder of transcripts named <image name>.txt; a page with one uses it as its text, placed on the lines the OCR engine finds")
    parser.add_argument("--text", action="store_true", help="also write the recognised text to a .txt file beside the PDF")
    parser.add_argument("--no-rotate", action="store_true", help="leave sideways scans as they are instead of turning them upright")
    parser.add_argument("--force", action="store_true", help="replace existing output files")
    parser.add_argument("-v", "--verbose", action="store_true", help="log per-page detail")
    return parser


def parse_request(argv: List[str]) -> "tuple[ConversionRequest, bool]":
    """Turns the command line into a request. Exits with code 2 on a malformed command line."""
    args = build_parser().parse_args(argv)
    folder = args.folder.resolve()
    output = (args.output or folder / ((folder.name or "output") + ".pdf")).resolve()
    request = ConversionRequest(
        folder, output, args.dpi, args.text, args.force, not args.no_rotate, args.order, not args.no_facing_pages,
        args.transcripts.resolve() if args.transcripts else None)
    return request, args.verbose


def main(argv: Optional[List[str]] = None) -> int:
    request, verbose = parse_request(sys.argv[1:] if argv is None else argv)

    # Progress goes to stderr, leaving stdout for the result line.
    logging.basicConfig(
        stream=sys.stderr, level=logging.DEBUG if verbose else logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("jpg2pdf").info("Loading the OCR engine")

    try:
        from .rapid import RapidOcrRecognizer
        recognizer = RapidOcrRecognizer()
    except ImportError:
        print("RapidOCR is not installed. Run setup.cmd in the tool's folder first.", file=sys.stderr)
        return 1

    try:
        summary = convert(request, recognizer)
    except ConversionError as error:
        print(error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled. No output was written.", file=sys.stderr)
        return 130

    rotated = f", {summary.rotated_pages} turned upright" if summary.rotated_pages else ""
    transcribed = f", {summary.transcribed_pages} from transcripts" if summary.transcribed_pages else ""
    print(f"Wrote {summary.output_pdf}: {summary.page_count} pages, {summary.word_count} words{rotated}{transcribed}.")
    if summary.text_file is not None:
        print(f"Wrote {summary.text_file}")
    if summary.word_count == 0:
        print("No text was recognised on any page; the PDF holds the images only.", file=sys.stderr)
    return 0
