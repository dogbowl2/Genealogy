"""Copy a finished PDF and transcript into a destination folder.

Usage: python deliver.py <pdf> <txt> <destination folder> [--name BASE] [--force]

Writes <destination>/<BASE>.pdf and <destination>/<BASE>.txt at the top level of the folder.
BASE defaults to the PDF's own stem when the .txt already shares it; otherwise --name is required.
The PDF page count must equal the number of form-feed-separated pages in the .txt. Nothing is
added to the .txt.

An existing destination .txt is copied into <destination>/_backups/ before it is replaced, because
a delivered transcript may hold later manual corrections. An existing destination .pdf is refused
unless --force, matching jpg2pdf.

Both files are copied into a subfolder first, then moved to the top level one after the other, so a
watcher that only notices top-level files sees the pair as nearly together as two renames allow.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

_PAGE_OBJECT = re.compile(rb"/Type\s*/Page(?![sA-Za-z])")


def pdf_page_count(path: Path) -> int:
    try:
        import pypdfium2 as pdfium
    except ImportError:
        pdfium = None
    if pdfium is not None:
        try:
            with pdfium.PdfDocument(path) as document:
                return len(document)
        except Exception:
            pass  # Fall back to counting page objects in the file.
    count = len(_PAGE_OBJECT.findall(path.read_bytes()))
    if count < 1:
        raise ValueError(f"Could not count pages in {path}")
    return count


def txt_page_count(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    if text == "":
        return 0
    return text.count("\f") + 1


def backup_txt(existing: Path, backups: Path) -> Path:
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    target = backups / f"{existing.stem}-{stamp}{existing.suffix}"
    extra = 1
    while target.exists():
        target = backups / f"{existing.stem}-{stamp}-{extra}{existing.suffix}"
        extra += 1
    shutil.copy2(existing, target)
    return target


def deliver(pdf: Path, txt: Path, destination: Path, name: str | None, force: bool) -> tuple[Path, Path]:
    if not pdf.is_file():
        raise ValueError(f"PDF not found: {pdf}")
    if not txt.is_file():
        raise ValueError(f"Transcript not found: {txt}")
    if pdf.suffix.lower() != ".pdf" or txt.suffix.lower() != ".txt":
        raise ValueError("Deliver a .pdf and a .txt")
    if name is None:
        if pdf.stem != txt.stem:
            raise ValueError("PDF and transcript names differ; pass --name with the shared base name")
        name = pdf.stem
    if not name or any(sep in name for sep in ("/", "\\")) or name in (".", ".."):
        raise ValueError("--name must be a file base name, not a path")
    if destination.exists() and not destination.is_dir():
        raise ValueError(f"Destination is not a folder: {destination}")

    pdf_pages, txt_pages = pdf_page_count(pdf), txt_page_count(txt)
    if pdf_pages != txt_pages:
        raise ValueError(f"PDF has {pdf_pages} pages but the transcript has {txt_pages}")
    destination.mkdir(parents=True, exist_ok=True)

    out_pdf = destination / f"{name}.pdf"
    out_txt = destination / f"{name}.txt"
    if out_pdf.exists() and not force:
        raise ValueError(f"{out_pdf} already exists. Use --force to replace it.")
    if out_txt.exists():
        saved = backup_txt(out_txt, destination / "_backups")
        print(f"Backed up existing transcript to {saved}")
    staging = destination / "_delivering"
    staging.mkdir(parents=True, exist_ok=True)
    staged_pdf = staging / f"{name}.pdf"
    staged_txt = staging / f"{name}.txt"
    try:
        shutil.copy2(pdf, staged_pdf)
        shutil.copy2(txt, staged_txt)
        os.replace(staged_pdf, out_pdf)
        os.replace(staged_txt, out_txt)
    finally:
        for leftover in (staged_pdf, staged_txt):
            leftover.unlink(missing_ok=True)
        try:
            staging.rmdir()
        except OSError:
            pass
    return out_pdf, out_txt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("txt", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--name", help="shared base name for the delivered .pdf and .txt")
    parser.add_argument("--force", action="store_true", help="replace an existing destination PDF")
    args = parser.parse_args(argv)
    try:
        pdf, txt = deliver(args.pdf, args.txt, args.destination, args.name, args.force)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Delivered {pdf}")
    print(f"Delivered {txt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
