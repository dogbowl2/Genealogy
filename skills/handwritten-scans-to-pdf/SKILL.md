---
name: handwritten-scans-to-pdf
license: MIT
description: Convert a folder of handwritten JPG scans (old court records, deeds, wills, parish registers, letters, diaries, ledgers, census or microfilm images from FamilySearch, Ancestry and similar) into one searchable PDF plus a text transcript, by having a vision-capable reader transcribe every scan and placing that text over the page images. Use this whenever the user points at a folder of scanned or photographed handwriting and wants OCR, a searchable or OCR'd PDF, a transcription, or to "do the same as last time" for another folder, and also when ordinary OCR has produced garbage on handwritten pages. Printed or typed scans do not need this skill's transcription step; it says how to handle them too.
---

# Handwritten scans to a searchable PDF

Ordinary OCR engines read print well and handwriting badly. Measured on an 18th-century court
order book, the local engine found 30% of the words on a page; Claude Opus reading the same page
found 90%, and most of the remaining disagreement was mistakes in the reference transcript. So for
handwriting the text comes from a vision-capable reader, and the local engine is used only
to find where the lines sit on the page so the text can be laid over the image.

Any coding agent that can follow this `SKILL.md`, open images, and run shell commands can do the
work. Use subagents when you have them, one scan at a time when you do not, or the optional
GitHub Copilot dynamic workflows if that is the agent you are running. Transcription rules live
in `assets/transcription-rules.md`, including a short guide to old handwriting and the rules
for handling scan images; `scripts/reader_prompt.py` builds each reader's prompt from the
prepared work folder.

The result is the user's scans, unchanged, in one PDF with an invisible searchable text layer,
plus a `.txt` transcript with a form feed between pages.

## What you need

- **This skill's own folder**, written `<skill>` below: the folder this `SKILL.md` was loaded
  from. It holds `scripts\` and `assets\`.
- **The jpg2pdf tool**, written `<tool>` below: a folder named `JpgToSearchablePdf` that holds
  `jpg2pdf.cmd` and `setup.cmd`. It is a separate download from this skill
  (https://github.com/dogbowl2/Genealogy, under `tools\JpgToSearchablePdf`), so find it first.
- **The tool's Python**, `<tool>\.venv\Scripts\python.exe`, which has Pillow and the OCR engine.
  `prepare.py` needs Pillow; `status.py`, `score.py`, `match_edition.py`, `crosscheck.py` and
  `finalise.py` run on any Python 3, but using this one everywhere means no other is needed.
- **A work folder** for sections and transcripts. Use a sibling of the scan folder named
  `<scan folder>-transcription`, so nothing extra lands among the user's scans.

### Find the tool

Do this once, before step 1, with the real path of this skill's folder on the first line. It looks
at the `JPG2PDF_HOME` environment variable, then for a copy of the whole repository around this
skill:

```powershell
$skill = '<skill>'
$places = @($env:JPG2PDF_HOME, [Environment]::GetEnvironmentVariable('JPG2PDF_HOME', 'User'), "$skill\..\..\tools\JpgToSearchablePdf")
$tool = $places | Where-Object { $_ -and (Test-Path -LiteralPath "$_\jpg2pdf.cmd") } | Select-Object -First 1
if ($tool) { $tool = (Resolve-Path -LiteralPath $tool).ProviderPath; "tool: $tool"; "set up: $(Test-Path -LiteralPath "$tool\.venv\Scripts\python.exe")" } else { 'tool: not found' }
```

- **Not found:** ask the user where their `JpgToSearchablePdf` folder is. If they do not have it,
  point them to the repository above and stop. Once it is known, suggest
  `setx JPG2PDF_HOME "<tool>"` so later sessions find it; run that only if they agree.
- **`set up: False`:** say so and stop. `<tool>\setup.cmd` creates the `.venv`, but it downloads
  packages, so ask first. On Windows on ARM it must be given the path of an x64 Python.

In every command below, replace `<tool>` and `<skill>` with those full paths. Variables such as
`$tool` do not last from one `powershell` call to the next. Use Windows backslash paths, put `&` in
front of quoted program paths, and quote every path: download folders often contain spaces.

## Steps

### 1. Look before converting

Find out what is in the folder before spending anything:

- **If the user has a PDF rather than JPGs**, first render each page to a numbered JPEG in a new
  folder, then treat that folder as the scan folder. The tool's Python has Pillow; `pypdfium2` is
  the same package the film skill uses to open a PDF. Ask before installing it. Do not write the
  JPEGs into the user's original folder:

  ```powershell
  & "<tool>\.venv\Scripts\python.exe" -c "import pypdfium2"
  ```

  If that fails, ask, then `& "<tool>\.venv\Scripts\python.exe" -m pip install pypdfium2`. Then,
  with the real paths:

  ```powershell
  & "<tool>\.venv\Scripts\python.exe" -c @"
  import pypdfium2 as pdfium
  from pathlib import Path
  pdf = pdfium.PdfDocument(r'<pdf file>')
  out = Path(r'<scan folder>')
  out.mkdir(parents=True, exist_ok=True)
  width = len(str(len(pdf)))
  for i in range(len(pdf)):
      image = pdf[i].render(scale=300/72).to_pil().convert('RGB')
      image.save(out / f'{i+1:0{width}d}.jpg', quality=90)
  print(len(pdf), 'pages')
  "@
  ```

  Check that the JPEG count equals the PDF page count and that a first, middle and last page look
  right. Use `--order name` afterwards: the files are numbered.
- Count the JPGs and open two or three as images. Is it handwriting at all?
  **Printed or typed pages** do not need readers: run
  `& "<tool>\jpg2pdf.cmd" "<scan folder>"` without `--transcripts` and finish.
  Open the user's scans as they are. Do not upscale, restore, inpaint or retouch
  them with generative tools: those can invent strokes and digits. Cropping,
  rotating, straightening and contrast adjustments are allowed when they leave
  the writing itself unchanged.
- **Page order.** If the file names are numbered, name order is right. Downloads from
  FamilySearch and similar have random names; there, creation time usually follows the order the
  user saved them, so use `--order created`. Do not assume it: check page numbers on a handful of
  scans spread through the folder (first, middle, last) and confirm they rise. Re-downloading or
  copying files resets creation times, so check again if the folder has changed.
- Note what the material is (period, place, kind of record, language, typical abbreviations).
  Readers do much better when told, and you need one or two sentences of this for step 4.
- **Machine transcripts beside the scans.** FamilySearch downloads may come with a `.txt` per
  image (`0001-XXXX.jpg` + `0001-XXXX.txt`): its own full-text transcript, one long line, with
  many errors. These do not replace the readers. `prepare.py` finds them and each reader uses its
  scan's one as a second opinion after reading the image (step 4). Nothing to do here except
  notice whether they exist, and never point `--transcripts` at the scan folder in step 6, or
  these would go into the PDF in place of the readers' text.
- Ask whether a printed transcription of the same records exists. If the user has one, plan for
  step 5 and include its cost in step 2.

### 2. Tell the user the cost and get a go-ahead

Reading spends the user's paid model usage on whichever agent and model they are running. Say how
many scans will be read, that each scan is sent as page images to the selected model provider
(for example Anthropic when using Claude), and give the best cost estimate you can for **this**
agent. Ask once, for the scans to be read and that estimate together, and wait for a yes before
any reading. That yes covers the whole run; no test scans are read first. Do not invent a price
for an agent or model that has not been measured.

**GitHub Copilot measurements, labeled as such.** On Copilot, each scan took roughly 75,000
tokens when it was a two-page spread at microfilm resolution; a single page at microfilm
resolution measured about 66,000 tokens. 207 spreads came to 15.5 million tokens and about seven
minutes of wall time. Whole Copilot runs in December 2026 used **12-22 AI credits per scan with
Sonnet at high effort** (11.8, about 16 and 21.8 on different films). 100 scans is therefore about
1,200-2,200 Copilot credits. Opus costs considerably more per scan than Sonnet and has no
measured Copilot figure here; say so when quoting it. On Copilot, roughly half the tokens are the
page images (about 4,900 tokens per section; see step 3), a quarter is output, and the rest is
re-reading context each turn. Every Copilot reader also starts with a fixed prompt of about
62,000 tokens. In a large parallel Copilot run that prompt is read from cache and costs about 2
credits, but readers that start with nothing to share it with pay about 16 credits each for it,
so a Copilot run of only a few scans costs about 25 credits per scan. Other agents have no
measured figures in this repository.

### 3. Prepare the scans

```powershell
& "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\prepare.py" "<scan folder>" "<work folder>" --order created
```

This cuts each scan into overlapping sections, because a whole microfilm frame is too large to
read at full detail in one image. An open book becomes four sections (each page's top and bottom);
a single page becomes horizontal bands. Empty film border is left out, but the page's dark,
shadowed top and foot are kept. It prints how many scans got each layout and lists
byte-identical duplicates.

- **Duplicates** (often `name (1).jpg` re-downloads) would become repeated pages. Tell the user and
  let them remove the extras; do not delete their files yourself. Re-run `prepare.py` afterwards.
- **Layout.** A scan wider than tall is treated as an open book, anything else as a single page.
  Open the sections of one scan as images. If lines are cut through the middle of a page, the
  automatic choice was wrong: re-run with `--layout single` or `--layout spread` after deleting
  the work folder's `tiles` directory. Text must be comfortably legible to you in a section; if it
  is not, a reader will not manage either, and the user should know before the run.
- **Leave the sections as `prepare.py` wrote them.** That script already crops each scan into
  overlapping sections, drops empty film border, and keeps the page's dark top and foot. Do not
  replace those sections, or the user's scans, with generative upscaling, restoration, inpainting
  or retouching. Cropping, rotating, straightening and contrast remain allowed. If a section is
  still too faint to read after an ordinary contrast adjustment, tell the user rather than
  generating a cleaner image.
- **Hints.** The summary says how many scans have a machine transcript to use as a hint. They are
  copied to `<work>\hints`; the user's files are not touched. They are looked for in the scan
  folder by image name, or by the image's own ID when the image number differs (FamilySearch
  downloads saved separately are often numbered differently: `film__0009-3QS7-89GF-Y5RZ.jpg`
  pairs with `film__0007-3QS7-89GF-Y5RZ.txt`). `--hints <folder>` looks elsewhere; `--hints none` ignores
  them. A hint added later needs `prepare.py` run again before the readers start.
- **Subset.** When only some scans will be read (for example those whose FamilySearch text
  mentions a family, plus their neighbours), add `--pages 12,40-42,97` or `--pages <file>` (page
  numbers, ranges or image names, one or more per line). Only those scans get sections; every
  scan stays in `manifest.json` with its whole-folder page number, so page numbers still match
  the PDF, and the rest are marked `"selected": false`, which `status.py` and the workflows skip.
  Re-run with a new list to change the selection.
- **Re-runs** never touch transcripts and keep sections that already show the whole page. Unread
  scans whose sections stop short of it (older versions cut lines off dark page feet) are cut
  again. Scans that already have a transcript keep the sections their reader saw and are listed:
  their first or last lines may be missing. Check the foot of those scans; re-reading one means
  deleting its transcript and re-running, and it costs credits, so ask first.
- Sections take real disk space (about 9 MB per spread). Say so for large folders.
- **Section size and cost.** The model scales down any image above about 3.7 megapixels, so a
  section costs at most about 4,900 tokens however large it is. Spread sections from FamilySearch
  microfilm are 5–6 MP, so trimming borders or overlap does not lower their cost. Smaller sections
  cost in proportion to their pixels (a 1.8 MP section costs about 2,400 tokens). Do not shrink
  sections to save credits: names are what suffer.

### 4. Read the scans, then check them

Do not start reading until the user has given the yes from step 2.

Keeping transcripts out of the coordinating agent's context is what lets hundreds of scans fit,
and saving each file as it arrives means a run that stops at a usage limit resumes cleanly where
it left off. Each reader writes `<work>\text\<image name>.txt` and returns only a one-line status
and any unusual note.

Check what is still pending:

```powershell
& "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\status.py" "<work folder>"
```

Build the reader prompts from the shared rules:

```powershell
& "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\reader_prompt.py" "<work folder>" --context "<one or two sentences about the material>" --write --for-subagent
```

Use `--for-self` instead of `--for-subagent` when you will read the scans yourself. The prompts
are written to `<work>\prompts`. Then follow **one** of the three paths below.

**Path A — agents with subagents.** Launch one reader subagent per pending scan. Give each
subagent only the matching prompt file and tell it to follow that prompt, write the transcript,
and return one line. Read the first pending scan on its own. Then run:

```powershell
& "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\reader_prompt.py" "<work folder>" --check-first
```

If that fails, stop, look at the scan and the error, tell the user, and start again once the
cause is clear. If the same scan stops it twice, set that scan aside and continue with the other
pending pages. After the first scan succeeds, read the rest in waves of at most 20 at a time.
Do not launch hundreds of readers at once. After each wave, `status.py` shows what is still
missing; resume only those scans.

**Path B — agents without subagents.** Read the scans yourself, one at a time, in page order.
For each pending scan, open the prompt in `<work>\prompts`, inspect the listed images, and write
the transcript to the path named in the prompt. Do not paste the transcription into the
conversation. After the first scan, run `--check-first` as in Path A and stop if it fails. After
each scan, continue with the next pending page. If the session is interrupted, run `status.py`
and resume from the missing transcripts.

**Path C — GitHub Copilot dynamic workflows (optional).** Use this only when the current agent
is GitHub Copilot and offers `dynamic_workflows_manage` and `run_dynamic_workflow`. The workflow
still works without the prompt files, using the same transcription rules inline. To keep that
run on the shared source, generate the prompts with `--return-json` instead of `--for-subagent`
so each Copilot reader returns JSON and the workflow saves the file. If prompt files from Path A
or B are already in `<work>\prompts`, regenerate them with `--return-json` before starting the
workflow.

**Register and run the Copilot Dynamic Workflow:**

1. Call `dynamic_workflows_manage` with `operation: "list"` to check if
   `transcribe-handwritten-scans` is already registered in this session.
2. If not registered, call `dynamic_workflows_manage` with `operation: "guide"` (required before
   authoring), `view` `<skill>\assets\transcribe-workflow.js`, and call
   `dynamic_workflows_manage` with `operation: "author"`, passing its `meta` object and its
   `async (ctx) => { ... }` `run` function expression string. Omit `meta.limits` unless the user
   specified a ceiling.
3. Run it with `run_dynamic_workflow` (`name: "transcribe-handwritten-scans"`), passing `args` as
   a JSON object:

```json
{
  "work": "C:\\path\\to\\work-folder",
  "context": "Facing pages of an 18th-century Virginia county court order book in English round hand, with the usual abbreviations (Plt, Deft, Gent, decd, &c).",
  "model": "claude-opus-5.5",
  "reasoningEffort": "high"
}
```

- `reasoningEffort` defaults to `"high"` when omitted; `null` uses the model's own default. Do
  not lower it for names: on a Sonnet test of one order-book spread, `"medium"` saved about 15%
  (10.1 credits against about 12) but misread a recurring firm name six times ("Spurs" for
  "Spiers"), a surname three times ("Bwell" for "Bevell") and dropped a phrase, where `"high"`
  had all three right.

- The workflow reads one scan on its own first, so the shared prompt is cached, then the rest in
  waves of `concurrency` (default 20). Do not split a run into small separate runs to pace it:
  readers that all start together in a fresh run each pay about 14 credits to write the cache
  (a run of 25 cost 26.6 credits per scan against 12). Launching about 220 readers at once
  failed with connection timeouts (`ETIMEDOUT`), losing all but four.

- If that first scan fails, or returns almost nothing where its hint has plenty, the run stops with
  an error before the others start. Look at the scan and the error, tell the user, and start a new
  run once the cause is clear. If the same scan stops it twice, pass the other pending page numbers
  as `pages` and deal with that scan separately.

- Omit both `pages` and `scans` for the full run, so the workflow reads all pending scans directly
  from `<work>\manifest.json`, or pass `"pages": [...]` for a subset
  (this avoids passing a huge JSON list in `args` for hundreds of scans). You can also pass an
  explicit `"scans"` array from `status.py "<work folder>" --pending`.
- `run_dynamic_workflow` returns a `runId` immediately and runs in the background; wait for the
  completion notification, or inspect progress/results with `dynamic_workflows_manage`
  (`operation: "inspect-run"`, `runId`).
- A scan listed with `"hint": true` in `manifest.json` has a machine transcript in `<work>\hints`.
  Its reader settles its own reading from the image first, then reads the hint and looks again
  wherever the two differ, keeping what the handwriting supports. The image stays the authority
  and nothing is taken from the hint that is not visible on the page. This adds a few thousand
  tokens per scan. Keep the `hint` field if passing an explicit `scans` array.

**Optional pilot.** Go straight to the full run unless the user asks for a pilot. Suggest one,
without requiring it, when the reader model or effort is new or the material is unlike anything
read before: pass three `pages` (a typical page, the first scan and one that looks hard), check
them as below, then run the rest. Pilot scans cost about twice as much each (step 2), so do not
scale the estimate up from their cost.

**Model.** Use a strong vision-capable model unless the user asks otherwise. On GitHub Copilot
the measured default was the current Claude Opus model (`claude-opus-5.5`, or the latest Opus
model ID available there). Measured on the same page against a supplied transcript: Opus and
Fable read it nearly identically (98% agreement); Sonnet was close but got a few names and places
wrong; Haiku invented plausible names and misread figures, which is the worst failure for anyone
searching for people, so do not use Haiku here. If the chosen model is not available, stop and
ask; do not silently substitute another model.

**Check the run before building the PDF.** `status.py "<work folder>"` shows what is missing, blank
or suspiciously short; look at those scans. Then open a few transcripts and their images,
including a hard page and one with figures, and compare their names and figures with the images.
If the user has a transcript of any page, score against it with `<skill>\scripts\score.py` and look at where they disagree,
because supplied transcripts have their own errors. If misreadings are widespread, tell the user
before going on.
Resume the same reading path (only missing transcripts) to fill gaps.
Read the readers' notes: they flag damaged, covered or washed-out areas, which the user will want
to know about.

**Optional fresh second reading.** After that check, a disputed name or figure may be read again.
This is optional. Ask before spending more paid usage. Use it for a name or number that is in
doubt.

The second reader must not see the first reading, the machine hint, a printed edition, or any
expected name or spelling. Give only the scan image or the relevant section, and ask for that
one name or figure as written.

- **With subagents:** launch a new reader that has not seen the first transcript. Give it the
  image path, the handwriting notes from `assets/transcription-rules.md`, and the same image
  rules (no generative retouching). Ask it to return only that name or figure.
- **Without subagents:** open the image again and read the disputed spot before looking at the
  first transcript, the hint, or any expected spelling.

If the two readings agree, keep that reading. If they differ, look at the image and keep the
reading the handwriting supports. If the image still does not decide, keep one best reading and
put `[?]` after it. If the writing cannot be read, use `[illegible]`. Do not invent a compromise
spelling and do not add commentary. Write the settled reading into the existing transcript.

### 5. Optional second pass against a printed edition

Many court, parish, deed and probate books have a published transcription. If one exists,
checking against it is well worth offering, so ask the user whether they have one (or a searchable PDF
or scans of one) before calling the first pass final. On a 207-scan order book this pass settled
531 of 576 uncertain readings and corrected about 1,600 words, including names the first reader
had shown no doubt about ("Covenhurt" for "Covenhart", with the real name changed). The count of `[?]` marks understates the
first pass's errors; say so when reporting a first pass on its own.

It costs about as much as the first pass again, so quote that and get a yes.

1. **Get the edition as text with a form feed between pages.** For page scans of a printed book,
   run `<tool>\jpg2pdf.cmd` on them with `--text` and no transcripts (print reads well locally).
2. **Match it to the scans:**
   ```powershell
   & "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\match_edition.py" "<work folder>" "<edition .txt>"
   ```
   This saves the matching edition pages for each scan to `<work>\printed`. A true match shows
   nearly every scan matched, edition pages rising in step with the scans, and only front matter
   unmatched or weak. A scattered or backwards mapping means it is a different text: stop.
3. **Read the edition's preface, editorial policy and index notes** and put what matters into the
   `edition` argument: how it marks page breaks and insertions, what it modernises, and above all
   any note about how a name is spelled. Readers only see the pages matched to their scan, so they
   will not see such notes otherwise. (One edition explained in its index that a family written
   "Roscon" in this volume is the "Roscow" of other records; readers who lacked that note split
   between the two spellings.)
4. **Recreate the sections** with `prepare.py` if they were deleted. Scans first cut by an older
   version may come back with more of a dark page's top or foot than the readers saw.
5. **Pilot three scans, then the rest.** Get a yes for this second pass first. Build the check
   prompts from the shared rules:
   ```powershell
   & "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\reader_prompt.py" "<work folder>" --mode check --context "<as in step 4>" --edition "<what the edition is and its quirks>" --write --for-subagent
   ```
   Use `--for-self` when you will check the scans yourself, or `--return-json` for the optional
   Copilot workflow. Then follow the same Path A, B or C as in step 4, writing corrected
   transcripts to `<work>\text2` and leaving the first pass in `text` so the change can be
   measured. Pending scans are those with a file in `<work>\printed` and no file yet in
   `<work>\text2` (`match_edition.py "<work>" "<edition .txt>" --pending`).
   - **Path C only — GitHub Copilot dynamic workflows.** Author
     `check-transcripts-against-edition` from `<skill>\assets\check-workflow.js` via
     `dynamic_workflows_manage` (`operation: "guide"` if not already called in this session, then
     `operation: "author"`). Run it via `run_dynamic_workflow` with `args`:
     ```json
     {
       "work": "C:\\path\\to\\work-folder",
       "context": "<as in step 4>",
       "edition": "<what the edition is and its quirks>",
       "model": "claude-opus-5.5",
       "pages": [1, 50, 100]
     }
     ```
     Omit `pages` (and `scans`) for the full run. `reasoningEffort` works as in step 4 and
     defaults to `"high"`. On this path, readers return the corrected transcripts and the
     workflow writes them.
   - The image remains the authority: the edition wins when the image agrees or cannot decide,
     the image wins when it clearly differs, and nothing is copied in that is not visible on the
     page. Compare a pilot scan's `text` and `text2` before the full run.
   - `<skill>\scripts\crosscheck.py` gives a free preview of what the edition would change, as a spreadsheet of each
     `[?]` word beside the edition's word; useful when the user is deciding whether to pay for this.
6. **Assemble and check names:**
   ```powershell
   & "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\finalise.py" "<work folder>"
   ```
   This writes `<work>\text-final` (checked transcript where there is one, first pass otherwise)
   and lists similar words that may be one name spelled two ways. Independent readers do not agree
   with each other on recurring names, and a name spelled two ways is found by only half of a
   search. Ignore ordinary word pairs; for real name variants, ask the user which spelling to
   keep (the edition's index is the usual tiebreaker) and apply it with `--replace OLD=NEW`.
  `--replace` matches whole words or phrases only, so `Covenhurt` does not change `Covenhurtson`.

Build from `text-final` in the next step when this pass was run.

### 6. Build the PDF

```powershell
& "<tool>\jpg2pdf.cmd" "<scan folder>" --order created --transcripts "<work folder>\text" --text
```

Use the same `--order` as in step 3, and `<work folder>\text-final` in place of `text` after a
second pass. The PDF and `.txt` are written into the scan folder, named after it (`-o` chooses
another place). This takes a few seconds per scan, so allow enough time for large folders. The
tool refuses to replace an existing PDF:
add `--force` only when the existing one came from an earlier run of this process or the user
agrees to replace it.

A scan without a transcript keeps the local engine's own (poor) text, so a partial run still
produces a complete PDF.

**FamilySearch text for unread scans.** After a subset run (`--pages`), the scans no reader saw
can carry FamilySearch's own text instead of the local engine's. Assemble a separate folder
(for example `<work>\pdf-text`): the reader transcript for each read scan, and a cleaned copy of
the hint from `<work>\hints` for the rest (strip `┃`, `⌨` and other box-drawing junk), with
nothing for scans whose hint is empty or nearly so. Point `--transcripts` at that folder, never
at the scan folder or `hints` directly. How to lay out the hint text depends on the file:

- **The hint has its own line breaks:** keep them, and for an open book add a `===RIGHT PAGE===`
  line at the midpoint. Run together as one line, this text was placed badly.
- **The hint is one long line** (the usual FamilySearch download): leave it as one line.
  jpg2pdf spreads it over the lines it finds on the page, and on a measured spread words landed
  within about 5% of the page width of the handwriting. Cutting it into fixed-length lines (11
  words each, `===RIGHT PAGE===` at the midpoint) moved them 15–20% along the line.

Placement varies between films, so before the full build make a one-page test from one unread
scan, search the result (step 7 says how) for three or four words that occur once in its text, and
compare each hit with where the word is written on the scan. Record each page's source (reader,
familysearch or none) in a `sources.csv` so the report can say which pages came from where.

### 7. Check and report

- The tool's last line gives pages, words and how many pages came from transcripts. Pages should
  equal the scan count and "from transcripts" should equal the transcript count.
- Open the PDF with `pypdfium2` if some Python on the machine has it (`PdfDocument`,
  `get_textpage()`, `search()`; the tool's own does not), or else ask the user to search in their
  PDF viewer. Look for three or four names you saw in the transcripts, and confirm each hit lands
  near where the name is written. Placement is by line: a hit is on or next to the right line, not
  necessarily on the exact word, and the user should hear that.
- Report in plain terms: where the PDF and text file are, page and word counts, how many readings
  are marked uncertain, which scans the readers flagged as damaged or unreadable, and anything not
  verified. Offer to delete the work folder's `tiles` directory to free space, keeping `text`,
  which is the valuable part and lets the PDF be rebuilt without re-reading anything.

### 8. Deliver the finished pair

Ask the user for the destination folder (their "Source" folder, or whatever folder they name).
Do not assume a path. Then copy the finished PDF and `.txt` there with `deliver.py`:

```powershell
& "<tool>\.venv\Scripts\python.exe" "<skill>\scripts\deliver.py" "<pdf>" "<txt>" "<destination folder>" --name "<descriptive base name>"
```

- Give `--name` a descriptive base name. The delivered `.pdf` and `.txt` share that name exactly.
- The script refuses to deliver unless the PDF page count equals the number of pages in the `.txt`
  (pages are separated by form feeds). Do not insert headers or page labels into the `.txt`.
- Both files go into the top level of the destination folder, together. A downstream watcher only
  notices top-level files, so do not put them in a subfolder. `deliver.py` copies both into a
  subfolder first, then moves them to the top level one after the other.
- If that folder already has a `.txt` of the same name, the script copies it into
  `<destination>\_backups\` before replacing it. Delivered transcripts may hold later manual
  corrections. Do not skip that backup, and do not weaken the existing `--force` rule for PDFs:
  pass `--force` only when the user agrees to replace an existing destination PDF.
- Leave the work-folder transcripts and the build outputs where they are.

## Transcript format

Readers write this, and a person can correct a transcript by hand in the same format and rebuild
the PDF with step 6:

- UTF-8 text, one manuscript line per line, in reading order.
- For an open book, a line holding only `===RIGHT PAGE===` between the left and right pages.
- `[?]` directly after a word marks an uncertain reading. It stays in the `.txt` and is left out
  of the PDF's text layer, so searching for the name still finds it.
- `[illegible]` marks writing that is present but cannot be read (torn, faded, covered or washed
  out). It stays in the `.txt` and is left out of the PDF's text layer.
- `[struck through: ...]` marks text that is struck through but still readable, with the struck
  reading inside. It stays in the `.txt`. The PDF's text layer keeps the struck wording so it can
  still be searched.
- `[blank]` alone means the scan has no writing.

## Things that have gone wrong before

- **The folder changes mid-run.** If the user is still downloading, the page count and order
  shift under you. Count the scans again just before step 6 and re-run `prepare.py` and the
  pending readers for any new ones.
- **Sideways or upside-down scans.** Readers cope, but say so in `context` if the whole folder
  is rotated. Rotating or straightening a scan is allowed. Generative upscaling, restoration,
  inpainting or retouching is not: those can invent strokes and digits.
- **A long s is s.** If a reader writes f for a long s, the transcript will not match a search
  for the ordinary spelling. Readers are told to write ordinary s.
- **Supplied transcripts are not ground truth.** One provided for a test page read "Grand my of
  Request" for "Grand Jury of Inquest" and "1838 Tithables" where the arithmetic on the page only
  balances with 838. Check disagreements against the image before calling a reader wrong.
- **A machine transcript is a hint, not a source.** FamilySearch's full text turned "Roscon" into
  "Roseon" and "Tarrant" into "Tarrent" on one page. Readers are told to read the image first and
  only then consult it; if a transcript starts repeating the hint's odd spellings, run that
  folder with `--hints none`.
- **Names are the hard part.** Stock phrases come out right even from weak readers; surnames and
  place names are where they differ. Judge quality on names and figures.
- **A printed edition is not ground truth either.** It reaches the readers through OCR, and its
  editor made choices. Expect readers to overrule it often on spelling and abbreviation as
  written, and sometimes on figures and page numbers.
- **Front matter matches an edition poorly.** The manuscript's own index, title cards and film
  targets get weak or no matches, and blank left pages are common there. That is expected.
- **Keep `text`, `text2` and `text-final` apart.** Overwriting the first pass loses the ability to
  show what the second pass changed, and `finalise.py` rebuilds `text-final` from the other two.
