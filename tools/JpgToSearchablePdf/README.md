# jpg2pdf

Combines the JPEG images in a folder into one searchable PDF.

- Pages follow file-name order, with numbers compared by value (`2.jpg` before `10.jpg`).
- Each JPEG is embedded unchanged, so there is no loss of picture quality.
- The recognised text is laid invisibly over each page, so the PDF can be searched and text copied from it.
- Sideways scans are turned upright.
- Everything runs on this machine. Nothing is uploaded; only the setup step needs the internet.

## Setup (once)

Windows only: the two `.cmd` launchers have no macOS or Linux version. In this folder, run

```
.\setup.cmd [path to python.exe]
```

It needs 64-bit Python; tested with 3.12. Without a path it uses the `python` on your `PATH`.
This creates `.venv` and installs the OCR engine, [RapidOCR](https://github.com/RapidAI/RapidOCR), into it.
On Windows on ARM, pass an x64 Python: one of RapidOCR's dependencies has no ARM64 build.

## Use

```
.\jpg2pdf.cmd <folder> [options]
```

It works from any folder when given by its full path. Quote paths that contain spaces.

| Option | Meaning |
|---|---|
| `-o`, `--output FILE` | PDF to write. Default: `<folder>\<folder name>.pdf` |
| `--dpi NUMBER` | Resolution to assume for every image (50-2400). Default: each file's own; 300 when it states none or states a screen placeholder (96 or less) |
| `--order name\|created\|modified` | Page order. `name` (default) suits numbered files. `created` or `modified` (oldest first) suits downloads whose names carry no sequence. Copying a folder resets creation times |
| `--no-facing-pages` | Read a two-page spread straight across. By default a landscape image with a clear gutter is read left page first, then right page |
| `--transcripts FOLDER` | Use transcripts made elsewhere as the text. A page whose image has a `<image name>.txt` in the folder takes its text from it; see Handwriting below |
| `--text` | Also write the recognised text to a `.txt` file beside the PDF, with a form feed between pages |
| `--no-rotate` | Leave sideways scans as they are |
| `--force` | Replace existing output files |
| `-v`, `--verbose` | Log per-page detail |

Exit codes: 0 PDF written, 1 conversion failed, 2 bad command line, 130 cancelled.
A failed or cancelled run leaves no output file behind.

Log lines carry page numbers and counts only, never file names or recognised text.

## Handwriting

The engine reads print well and handwriting badly. On one page of an 18th-century court order book,
scored against a human-supplied transcript, it found 30% of the words; a vision language model
reading the same page found 90%, and most of the rest were mistakes in the transcript.

For such material, have the pages transcribed by something that can read them and pass the result
with `--transcripts`. The [handwritten-scans-to-pdf](../../skills/handwritten-scans-to-pdf/SKILL.md)
skill in this repository does that with GitHub Copilot. Each transcript is UTF-8 text named after its image (`0001.jpg` -> `0001.txt`):

- one manuscript line per line, in reading order;
- for an open book, a line holding only `===RIGHT PAGE===` between the left and right pages;
- `[?]` directly after a word marks an uncertain reading; `[blank]` alone marks a page with no text.

The engine still runs, but only to find where the lines are. Each transcript line is matched to the
engine line it most resembles and its words are spread along that line; a line the engine missed is
placed between its matched neighbours. So a search hit lands on or next to the right line, not
necessarily on the exact word. The PDF's text layer leaves the `[?]` markers out; the `.txt` file
from `--text` keeps them.

### Running-text transcripts (FamilySearch full text)

A transcript may instead be the whole image as one long line with no line breaks, as FamilySearch's
full-text transcripts arrive when downloaded beside their images (`0001-XXXX.jpg` + `0001-XXXX.txt`).
Point `--transcripts` at the image folder itself:

```
.\jpg2pdf.cmd C:\Downloads\FamilySearch-XXXX --transcripts C:\Downloads\FamilySearch-XXXX --text
```

A transcript is treated this way when it has no `===RIGHT PAGE===` line and either a line of more
than 40 words, or lines averaging 15 words or more with the engine finding at least four times as
many lines. Its words are then matched to the engine's words in reading order (left page first on
an open book) and each takes the box of the engine word it matches; a word with no match is placed
between its matched neighbours, and text above or below everything the engine found gets lines of
its own. Before matching, a bare page number at the very start and a closing `Missing to Page N`
are left out, and a run of dashes becomes a single `-`. The `.txt` file from `--text` gets the
lines as placed, since the transcript has none of its own.

`bench/cloud_tiles.py` cuts scans into four overlapping sections sized for a vision model to read.
It is the early version; the skill's `prepare.py` replaced it.

## Tests

```
.venv\Scripts\python.exe -m unittest discover -s tests -t .
```

## Why RapidOCR

`bench\` holds the comparison that chose the engine: ten generated pages with known text
(`make-test-pages.ps1`), scored by `rapidocr_bench.py` and by `OcrBench` (C#, for the two engines
built into Windows).

| Engine | Words found | Time per page |
|---|---|---|
| RapidOCR 3.10 | 97.8% | about 1.3 s |
| Windows OCR (`Windows.Media.Ocr`) | 70.8% | about 0.1 s |
| Windows AI text recognition (Copilot+) | not testable: Windows reported it as not supported on the test machine | |

`OcrBench --probe` reports whether Windows offers its AI text recognition to a program. It needs a
package identity: see `bench\OcrBench\identity\AppxManifest.xml` (the `logo.png` it names is not
included; supply any). `OcrBench` is set to build for Windows on ARM only.

## Limits

- Handwriting reads poorly. RapidOCR is trained on print; on 18th-century court-hand it gets common
  words but garbles most names, so treat the text layer of handwritten material as a rough aid only.

- A page scanned upside down is not turned over (untested how well it reads).
- The text layer covers Western European characters (Windows-1252); other characters become `?` in the layer.
