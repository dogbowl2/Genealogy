# Genealogy tools

Turn a folder of scanned records into one PDF you can search by name, and search online primary sources without bypassing archive rules.

There are two kinds of work. Which you need depends on what you have:

## Handwriting and local scans

There are three pieces. Which you need depends on what you have:

| What you have | What to use | Cost | Where it runs |
|---|---|---|---|
| **Printed or typed** (books, newspapers, typed indexes) | [JpgToSearchablePdf](tools/JpgToSearchablePdf) alone | Free | Your computer only |
| **Handwritten** (court orders, deeds, wills, parish registers, letters) | The [handwritten-scans-to-pdf](skills/handwritten-scans-to-pdf) skill **and** JpgToSearchablePdf | Paid model usage on the coding agent you run | Page images are sent to an AI model provider |
| **A large FamilySearch film with its transcripts**, and you want one family | The [genealogy-film-processor](skills/genealogy-film-processor) skill, **plus both of the above** | Searching is free; reading the chosen pages uses paid model usage | The search runs on your computer; the pages you approve are sent to an AI model provider |

- **JpgToSearchablePdf** is a small Windows program. It puts the JPG images of a folder into one PDF
  and lays the text it reads invisibly over each page. The images are not altered.
- **handwritten-scans-to-pdf** is a set of instructions and scripts for a coding agent that can
  follow a `SKILL.md` file, open images, and run shell commands. The agent has an AI model read
  each scan, checks what came back, and uses JpgToSearchablePdf to build the PDF. You also get the
  transcription as a text file. GitHub Copilot remains one supported agent; its dynamic workflows
  are an optional reading path.
- **genealogy-film-processor** is a second set of instructions and scripts for the same kind of
  agent. It searches the rough transcripts FamilySearch makes by computer for one surname and its
  misspellings, and lists the pages worth reading. You choose the pages; the AI reads only those.
  Every page goes into one searchable PDF: the AI's text where it read, FamilySearch's text
  elsewhere.

## Online primary-source research

These pieces help an agent look for records that are already online. They work with any capable coding agent. They are not tied to GitHub Copilot. On Windows use `python`; on Unix use `python3`.

| What you need | What to use |
|---|---|
| Ready-made search links, and whether a program may search an archive | The [genealogy-search-links](skills/genealogy-search-links) skill |
| Library of Congress maps, books, directories and newspapers, without bypassing blocks | The [library-of-congress-ethical-access](skills/library-of-congress-ethical-access) skill |
| NARA, GovInfo, NYPL and Europeana | `python tools/archive_apis.py` |
| A claim tied to the exact words of a transcript | `python tools/claims.py` |
| Whether two records name the same person | `python tools/same_person.py` |
| A family tree file, with living people hidden | The [family-tree-file](skills/family-tree-file) skill and `python tools/tree_file.py` |

**Archive search links.** The skill carries search links for more than 60 archives and a register of about 200. Ask `who` before any automated search. If the register says a person must search, give the person the link. Never search FamilySearch, Ancestry, Find a Grave and the other closed sites yourself.

**Official archive access.** Prefer the Library of Congress channels that need no permit. Direct `www.loc.gov` requests wait for an allowlisted `LOC_USER_AGENT`. NARA, GovInfo, NYPL and Europeana keys come from the user's environment. The clients pace requests, trip a circuit breaker on HTTP 403 or 429, and never bypass a CAPTCHA, login or paywall. A refusal is never written down as "not found". Name it with `python tools/refusals.py`.

**Evidence checks.** `claims.py` keeps each claim with the exact words of its source and checks that those words are in the transcript. It understands this repository's transcripts: a form feed between pages, `[?]` after an uncertain word, `[blank]`, and also `[illegible]` and `[struck through: ...]`. `same_person.py` scores two records. A matching name is not an identity. An unsure reading gives no points.

**Family trees.** Never open a `.ged` file yourself. `tree_file.py` checks, searches and compares it, and living people stay hidden. `check` also runs extra GEDCOM checks the vendored validator does not cover: tag structure, repeated events and links, link reciprocity, burial order, disconnected people, events after death, softer chronology warnings, and broader duplicate candidates. `living.py` holds the living-person rule and can scan files you want to share.

API keys must come from the user's environment or a git-ignored `.env`. This repository includes no secrets.

These pieces are adapted from [ethical-genealogy-agent-kit](https://github.com/starl3xx/ethical-genealogy-agent-kit) (MIT, Copyright (c) 2026 starl3xx), commit `c666fed72ecbee58af05011a7f2ddad860cf9dae`. See [CITATIONS.md](CITATIONS.md). The coordinator, human desk, setup app and UI charts of that kit are not included.

`genealogy-film-processor` is unchanged. It still reads only local files the user already has, and it downloads nothing.

## Accuracy

On the handwritten county books we measured, the new AI reading showed one surname, correctly
spelled, **57% more often** than the computer transcripts that came with the scans, and never less
often on any scan. That measures finding a name; it is not an overall accuracy score. Those
readings were made with GitHub Copilot; other agents have not been measured here.

| Same 232 handwritten scans | Transcripts that came with the scans | New AI reading |
|---|---|---|
| Times the surname appears, spelled exactly | 274 | **429** |
| Scans where an exact search finds it | 162 | **187** |

So on 25 scans, an exact search of the transcripts that came with them finds nothing. We checked one
new find on each of those 25 against the image, and all 25 were really there.

### How it was measured

**Against FamilySearch's computer transcripts.** The scans come from four Virginia county books of
1788-1829, read by Claude Sonnet at high effort. Names split at a line end were joined before counting.

| Book | Scans | Transcripts that came with the scans | New AI reading |
|---|---|---|---|
| Will book | 65 | 42 | 86 |
| Will book | 40 | 60 | 92 |
| Will book | 49 | 61 | 83 |
| Court order book | 78 | 111 | 168 |

**In nine more books.** After each of nine other books from the same county was read, a surname search
that allows for some misspellings was run on both texts. These figures can't be added to the exact counts
above.

| Books | Scans read | Scans where only the new AI reading showed the surname |
|---|---|---|
| Six court order books | 534 | 62 |
| Three deed books | 261 | 6 |
| **Total** | **795** | **68** |

One order book accounts for 35 of the 68. Some of these scans were read because the book's index, or an
earlier look at the image, had already shown the name, so the AI reading did not discover all 68. The
entries on 45 of them are recorded as checked against the image. For eight of the nine books, our notes
record no scan where only the existing transcript really had the surname; the ninth book's notes don't say.

**Against the images.** In one deed book, 22 of the 105 scans read were compared with the images, and no
misread names, dates or figures were found. In one order book, more than 50 entries with the surname were
compared, and ten misreadings were found and corrected.

**Against ordinary text recognition.** One page of an 18th-century court order book was scored against a
transcript we were given:

| Read by | Words found |
|---|---|
| JpgToSearchablePdf alone (RapidOCR) | 30% |
| Claude Haiku | 87% |
| Claude Opus | 90% |
| Claude Sonnet | 91% |

Most of Opus's remaining disagreement was errors in that transcript. One page is too little to rank the
models, but Haiku also invented names, so we don't use it.

**A second pass against a printed edition.** If a book has a published transcription, the handwriting
skill can check its reading against it. On a 207-scan order book this settled 531 of 576 uncertain
readings and corrected about 1,600 words, including names the first reading had shown no doubt about.
On the 202 scans that had both passes, 98.9% of about 130,800 words were unchanged. That shows how
much the two passes agree, not how accurate either is.

On those 202 scans, the surname spelled exactly went from 68 times to 84, and from 34 scans to 50. The
second pass had the printed edition as a guide, so this shows what cross-checking adds. It also shows that
a single reading of an older hand can miss names.

**Print.** On generated test pages, the text recognition in JpgToSearchablePdf (RapidOCR) found 97.8%
of the words; the one built into Windows found 70.8%. This says nothing about handwriting.

### Fixes that came from checking

- **Dark page edges.** Early versions could cut off the shadowed foot of a page before it was read. In one
  book that had lost 95 lines, with the surname on 4 scans. The handwriting skill now keeps the dark top
  and foot.
- **Names split at a line end.** A PDF search misses a name written half on one line and half on the next.
  The film skill now rejoins them in the PDF text. In one book, an exact search then found the surname on
  32 scans instead of 31.

### What these figures do not show

- **No overall accuracy.** Nobody has transcribed these scans by hand, so there is no percentage of
  words right to give.
- **One surname, mostly one county and one period of handwriting.** Other records may do better or worse.
- **Mostly scans already thought to have the name.** Most were chosen because the transcript that came
  with them suggested it, so this says nothing about names missed on scans that were not chosen.
- **Not a blind contest.** The AI was given the existing transcript as a hint and told to keep the
  surname as written. It improved on that transcript; it did not start from nothing.
- **Exact spelling only.** The existing transcript often had a near miss, with the first letter or the
  vowels wrong. A search that allows for misspellings, such as genealogy-film-processor's, can still
  catch those.
- **Limited checks.** An AI assistant did the image checks. The 25-scan check covered one occurrence per
  scan; the other extra occurrences were not checked one by one.
- **The AI still misreads names and figures.** Use the text to find things, and check the image before
  you cite it.
- **Finding the page is not the same as marking the spot.** In that check the first highlight was on
  the wrong line on 2 of the 25 scans, one of them a two-column index page.

## What you need

- Windows, and JPG images (`.jpg` or `.jpeg`). If you have a PDF instead, the handwriting skill
  and the JpgToSearchablePdf README say how to render its pages to numbered JPEGs first, using
  `pypdfium2` and Pillow.
- [Python](https://www.python.org/downloads/windows/), 64-bit. Tested with version 3.12.
  If your PC has an ARM processor (many "Copilot+" laptops), choose the "Windows installer (64-bit)",
  not the ARM64 one.
- For handwriting only: a coding agent that can follow `SKILL.md` instructions, open images, and
  run shell commands, with paid access to a vision-capable model. Subagents help on large folders
  but are not required. GitHub Copilot is one supported agent; its *dynamic workflows* (the Copilot
  app or Copilot CLI) remain an optional faster path and are not required.
- For genealogy-film-processor only: the page images **and** FamilySearch's transcripts, one JPG and
  one TXT per page, with the FamilySearch image ID in each name (such as
  `0001-3QS7-89GF-Y5RZ.jpg` and `0001-3QS7-89GF-Y5RZ.txt`). They must be files you already have and
  have the right to use. Nothing here downloads them. The agent will also ask to add one small free
  package, `pypdfium2`, which checks the finished PDF.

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

### 2. The agent skills (for handwriting)

1. Tell the skills where the tool is, using your own path:

   ```powershell
   setx JPG2PDF_HOME "C:\Genealogy\tools\JpgToSearchablePdf"
   ```

2. Install the skills into the skills folder your coding agent loads. Keep the two skill folders
   as siblings: genealogy-film-processor needs handwritten-scans-to-pdf beside it; the other way
   round, it does not. Copy both folders from this repository's `skills` directory. If your agent
   documents a different skills location, use that.

3. Close and reopen the agent so it loads the skills.

**GitHub Copilot install, labeled as such.** Copilot loads user skills from
`%USERPROFILE%\.copilot\skills`. In PowerShell, in the folder that holds this README:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.copilot\skills" | Out-Null
Copy-Item -Recurse -Force skills\* "$env:USERPROFILE\.copilot\skills\"
```

Or with the [GitHub CLI](https://cli.github.com), whose `gh skill` command is a preview and may
change:

```powershell
gh skill install dogbowl2/Genealogy handwritten-scans-to-pdf --agent github-copilot --scope user
gh skill install dogbowl2/Genealogy genealogy-film-processor --agent github-copilot --scope user
```

## First examples

**Printed pages.** In the `tools\JpgToSearchablePdf` folder:

```powershell
.\jpg2pdf.cmd "C:\Scans\County History" --text
```

This writes `County History.pdf` and `County History.txt` into the scan folder. Open the PDF and
search with Ctrl+F. More options are in the [tool's README](tools/JpgToSearchablePdf/README.md).

**Handwritten pages.** Ask your coding agent:

> Use the handwritten-scans-to-pdf skill on C:\Scans\Order Book 1794. It is a Virginia county court
> order book.

The agent looks at the scans, tells you how many there are and roughly what reading them will cost,
and waits for your yes before spending anything on reading.

**One family in a large film.** First make a *profile*: a small file listing the spellings, first
names and places to look for. Ask your coding agent:

> Use the genealogy-film-processor skill to make a profile for my surname, Covenhart. Save it in
> C:\Genealogy profiles.

It starts from the [example profile](skills/genealogy-film-processor/profiles/example.json), which is
for an invented family, and asks you about yours. Keep your own profile out of this folder if you
share it. Then:

> Process C:\Scans\FamilySearch-ABCD-123 using my Covenhart profile.

The agent searches the transcripts, shows you the pages it would have read and roughly what that will
cost, and waits for your yes. You can add or remove pages first.

## What handwriting costs

Reading spends paid model usage on the coding agent and model you choose. The agent must tell you
how many scans it will read and wait for your yes before spending anything. This repository has
measured figures only for GitHub Copilot; do not treat those numbers as a price for another agent.

**GitHub Copilot measurements, labeled as such.** Whole Copilot runs in December 2026 used **12 to
22 AI credits per scan**, so 100 scans is about 1,200 to 2,200 credits. Each scan was a two-page
spread, read by Claude Sonnet at high effort.

- **Claude Opus, the handwriting skill's Copilot default model, costs considerably more.** It has
  not been measured. Ask for Sonnet if you want the Copilot cost above; it got a few more names
  and places wrong in our comparison.
- A Copilot run of only a few scans costs about 25 credits per scan.
- An optional second pass, checking against a published transcription you supply, costs about as
  much again.

genealogy-film-processor costs the same per scan, but only for the pages you approve. It also picks
the page before and after each match.

Your own scans may fall outside this range. Prices and models change.

## Privacy

- **JpgToSearchablePdf** works entirely on your computer. Only setup uses the internet.
- **The skills** send images of the pages to be read, and any FamilySearch transcript of them, to
  the company that runs the AI model you choose (for example Anthropic, for Claude), through the
  coding agent you are using. Do not use the skills on records you are not willing or allowed to
  share that way.
- **genealogy-film-processor** sends for reading only the pages you approve. Its search runs on your
  computer, but the agent itself also sees the search results (names and lines of transcript), your
  profile, and any page it opens to check, such as a blank one.
- **GitHub Copilot, labeled as such.** When the agent is Copilot, those images and transcripts go
  to the model provider through Copilot.

## Limits

- **Names are the hard part.** The AI misreads some names, places and figures, sometimes without
  marking any doubt. `[?]` in the text file marks readings it was unsure of. `[illegible]` marks
  writing that could not be read, and `[struck through: ...]` marks struck-through text that could
  still be read. Always check the image before you rely on a reading, and do not take a failed
  search as proof that a name is absent.
- **A search hit on handwriting usually lands on or near the right line,** not necessarily on the exact
  word, and sometimes on the wrong line.
- **genealogy-film-processor can miss pages.** It searches FamilySearch's rough transcripts, and a
  name misread beyond recognition there is not found. If the film has an index, check it too.
- Pages scanned upside down are not turned over.
- The searchable text covers Western European letters only.

## What was tested

Windows 11 on an ARM laptop, with 64-bit (x64) Python 3.12: a fresh setup, the tool's own automatic
tests, ten generated printed pages, and the skills' scripts and PDF steps on made-up images. Paid
reading was not run again for this release; the reading results and Copilot costs above come from
earlier work on real handwritten records with GitHub Copilot. Other agents have not been measured
here.

Not tested: an ordinary Intel or AMD PC, other Python versions, macOS and Linux (the launchers are
Windows-only).

## Your scans, your responsibility

The sites that host scanned records (FamilySearch, Ancestry, archives and others) have their own
terms on downloading, automated processing and sharing. FamilySearch's, for example, prohibit bulk
downloading and scraping without its prior written permission; this project has no downloader. You
are responsible for following those terms, and for any copyright in the images or in a printed
edition you use. This project is not connected with any of those sites, and includes no records or
images from them.

## Licence

[MIT](LICENSE). Setup of JpgToSearchablePdf downloads other people's software, which is not part of this repository and has
its own licences: RapidOCR and its recognition models (Apache 2.0), ONNX Runtime (MIT), Pillow
(MIT-CMU), and the packages those depend on.

The online-research pieces keep the MIT notice of starl3xx and the notices of the third-party
material they carry. See [CITATIONS.md](CITATIONS.md).
