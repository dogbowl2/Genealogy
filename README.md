# Genealogy tools

Turn a folder of scanned records into one PDF you can search by name.

There are two pieces. Which you need depends on what is on the scans:

| Your scans | What to use | Cost | Where it runs |
|---|---|---|---|
| **Printed or typed** (books, newspapers, typed indexes) | [JpgToSearchablePdf](tools/JpgToSearchablePdf) alone | Free | Your computer only |
| **Handwritten** (court orders, deeds, wills, parish registers, letters) | The [handwritten-scans-to-pdf](skills/handwritten-scans-to-pdf) skill **and** JpgToSearchablePdf | Paid GitHub Copilot AI credits | Page images are sent to an AI model provider |

- **JpgToSearchablePdf** is a small Windows program. It puts the JPG images of a folder into one PDF
  and lays the text it reads invisibly over each page. The images are not altered.
- **handwritten-scans-to-pdf** is a set of instructions and scripts for GitHub Copilot. Copilot has
  an AI model read each scan, checks what came back, and uses JpgToSearchablePdf to build the PDF.
  You also get the transcription as a text file.

Why two? Ordinary text recognition reads print well and handwriting badly. On one page of an
18th-century court order book, JpgToSearchablePdf alone found 30% of the words; an AI model reading
the same page found 90%.

## What you need

- Windows, and JPG images (`.jpg` or `.jpeg`).
- [Python](https://www.python.org/downloads/windows/), 64-bit. Tested with version 3.12.
  If your PC has an ARM processor (many "Copilot+" laptops), choose the "Windows installer (64-bit)",
  not the ARM64 one.
- For handwriting only: GitHub Copilot with AI credits, in a version that offers *dynamic workflows*
  (the Copilot app or Copilot CLI). Without them the skill falls back to a slower method that has
  not been tested here.

## Install

### 1. JpgToSearchablePdf (everyone)

1. On this page choose **Code > Download ZIP**, and extract it somewhere permanent, such as
   `C:\Genealogy`. (Or use `git clone`.)
2. Open PowerShell in the `tools\JpgToSearchablePdf` folder and run:

   ```powershell
   .\setup.cmd
   ```

   This downloads the text-recognition software (about 310 MB on disk) into that folder. You do it once.
   If Windows says Python was not found, or on an ARM PC, give the full path of the 64-bit Python:
   `.\setup.cmd "C:\Path\To\python.exe"`

### 2. The Copilot skill (for handwriting)

1. Tell the skill where the tool is, using your own path:

   ```powershell
   setx JPG2PDF_HOME "C:\Genealogy\tools\JpgToSearchablePdf"
   ```

2. Install the skill, in one of two ways.

   **By copying.** In PowerShell, in the folder that holds this README:

   ```powershell
   New-Item -ItemType Directory -Force "$env:USERPROFILE\.copilot\skills" | Out-Null
   Copy-Item -Recurse -Force skills\handwritten-scans-to-pdf "$env:USERPROFILE\.copilot\skills\"
   ```

   **Or with the [GitHub CLI](https://cli.github.com)**, whose `gh skill` command is a preview and may
   change:

   ```powershell
   gh skill install dogbowl2/Genealogy handwritten-scans-to-pdf --agent github-copilot --scope user
   ```

3. Close and reopen Copilot.

## First examples

**Printed pages.** In the `tools\JpgToSearchablePdf` folder:

```powershell
.\jpg2pdf.cmd "C:\Scans\County History" --text
```

This writes `County History.pdf` and `County History.txt` into the scan folder. Open the PDF and
search with Ctrl+F. More options are in the [tool's README](tools/JpgToSearchablePdf/README.md).

**Handwritten pages.** Ask Copilot:

> Use the handwritten-scans-to-pdf skill on C:\Scans\Order Book 1794. It is a Virginia county court
> order book.

Copilot looks at the scans, tells you how many there are and roughly what reading them will cost,
and waits for your yes before spending anything on reading.

## What handwriting costs

Whole runs in December 2026 used **12 to 22 AI credits per scan**, so 100 scans is about 1,200 to
2,200 credits. Each scan was a two-page spread, read by Claude Sonnet at high effort.

- **Claude Opus, the skill's default model, costs considerably more.** It has not been measured. Ask for
  Sonnet if you want the cost above; it got a few more names and places wrong in our comparison.
- A run of only a few scans costs about 25 credits per scan.
- An optional second pass, checking against a published transcription you supply, costs about as
  much again.

Your own scans may fall outside this range. Prices and models change.

## Privacy

- **JpgToSearchablePdf** works entirely on your computer. Only setup uses the internet.
- **The skill** sends images of your pages to the company that runs the AI model you choose (for
  example Anthropic, for Claude), through GitHub Copilot. Do not use it on records you are not
  willing or allowed to share that way.

## Limits

- **Names are the hard part.** The AI misreads some names, places and figures, sometimes without
  marking any doubt. `[?]` in the text file marks readings it was unsure of. Always check the image
  before you rely on a reading, and do not take a failed search as proof that a name is absent.
- **A search hit on handwriting lands on or near the right line,** not necessarily on the exact word.
- Pages scanned upside down are not turned over.
- The searchable text covers Western European letters only.

## What was tested

Windows 11 on an ARM laptop, with 64-bit (x64) Python 3.12: a fresh setup, the tool's own automatic
tests, ten generated printed pages, and the skill's scripts and PDF step on made-up images. Paid
reading was not run again for this release; the reading results and costs above come from earlier
work on real handwritten records.

Not tested: an ordinary Intel or AMD PC, other Python versions, macOS and Linux (the launchers are
Windows-only).

## Your scans, your responsibility

The sites that host scanned records (FamilySearch, Ancestry, archives and others) have their own
terms on downloading, automated processing and sharing. You are responsible for following them, and
for any copyright in the images or in a printed edition you use. This project is not connected with
any of those sites, and includes no records or images from them.

## Licence

[MIT](LICENSE). Setup downloads other people's software, which is not part of this repository and has
its own licences: RapidOCR and its recognition models (Apache 2.0), ONNX Runtime (MIT), Pillow
(MIT-CMU), and the packages those depend on.
