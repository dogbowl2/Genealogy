# Transcription rules

These rules are the shared source for every reading path: agents with subagents,
agents without subagents, and the optional GitHub Copilot dynamic workflows.
`scripts/reader_prompt.py` builds each reader's prompt from this file. The
Copilot workflows in `assets/transcribe-workflow.js` and `assets/check-workflow.js`
keep the same rules in their prompts so an existing Copilot run still works if
those prompt files were not generated first.

## Diplomatic transcription

- Work only from the named images, plus the one machine transcript or printed
  edition named in the prompt when there is one. Do not read or list any other
  file or folder, do not search the web, and do not invent text.
- Transcribe diplomatically: keep original spelling, capitalisation and
  abbreviations; include numbers, column figures, page numbers and marginal
  notes (put a marginal note at the start of the line it sits beside). One
  manuscript line per output line.
- Do not repeat lines that appear in two overlapping sections.
- Give a single best reading of every word.

## Old handwriting

These notes help recognise letter forms on the page. They do not change the
diplomatic rules: keep spelling, capitalisation and abbreviations as written.
Do not expand, modernise or annotate.

- Long s. Inside a word, s is often a tall stroke that looks like f, sometimes
  with a short tick on the left. It is s. Write ordinary s so the transcript
  stays searchable. A final s is usually the short form. Two long s letters
  are ss.
- Doubled ff. At the start of a word or name, ff often stands for a capital F
  (ffrancis). Read it as that capital. Keep the letters as written.
- Raised letters and ye. A letter written above the line usually marks an
  abbreviation (ye, yt, wm). The y in ye, yt, ym and yn is often a thorn, so
  those forms are the words the, that, them and then. Keep the abbreviation
  as written.
- Months. 7ber, 8ber, 9ber and Xber are September, October, November and
  December. Keep the form on the page.
- Capitals. I, J and T are easy to mix: T has a full crossbar; I and J often
  share one form. L and S can both be tall curves. F and T both have a top
  bar; F usually has a second bar lower down. Choose the letter the strokes
  support.
- Minims. i, n, m and u are built from short upright strokes. Count them: i
  has one, n and u have two, m has three. u is usually rounded at the bottom.
- Figures. 1 and 7, 4 and 9, and 5 and 6 are often close. Read the strokes.

## Images

Read the section images as `prepare.py` wrote them. Do not upscale, restore,
inpaint or retouch a scan or section with generative tools: those can invent
strokes and digits. Cropping, rotating, straightening and contrast adjustments
are allowed when they leave the writing itself unchanged. `prepare.py` already
crops each scan into overlapping sections and leaves empty film border out.
Do not replace those sections with generated images.

## Markers

- `[?]` directly after a word marks an uncertain reading. Put it after a name
  or figure only when genuinely unsure. It stays in the `.txt` and is left out
  of the PDF's text layer, so searching for the name still finds it.
- `[illegible]` marks writing that is present but cannot be read (torn, faded,
  covered, washed out, or struck through and unreadable). It stays in the
  `.txt` and is left out of the PDF's text layer.
- `[struck through: ...]` marks text that is struck through but still readable,
  with the struck reading inside. It stays in the `.txt`. The PDF's text layer
  keeps the struck wording so it can still be searched.
- `[blank]` alone means the scan has no writing.
- No other brackets of the reader's own, no underscores for dash leaders, no
  commentary.

## Layout

- UTF-8 text, one manuscript line per line, in reading order.
- Open book (spread): the sections are, in order, left page top, left page
  bottom, right page top, right page bottom. Neighbouring sections overlap by a
  few lines and by a strip at the gutter. Read the whole left page top to
  bottom, then the whole right page. Text of the opposite page that shows at a
  section's gutter edge belongs to that other page only. File layout: the left
  page's lines, then a line containing only `===RIGHT PAGE===`, then the right
  page's lines. If the frame turns out to show a single page or card, write its
  lines with no separator.
- Single page: the sections are horizontal bands of one page, top to bottom;
  neighbouring bands overlap by a few lines. Reading order: top to bottom;
  where the page has columns, the whole left column first. File layout: the
  page's lines only, with no separator line.

## Machine transcript as a hint

A machine transcript is a second opinion, never the authority. The image is.

1. Read all the image sections and settle a reading of the whole scan first.
2. Only then read the hint file.
3. Where it differs, look at that place in the image again and keep whichever
   the handwriting supports. Give most attention to names, places and figures,
   and to words that were unsure.

The hint was made by handwriting-recognition software and has many errors,
often turning a name into a different plausible word. It is one long line with
no line breaks, both pages of an open book run together, and it may skip
marginal notes or whole passages. It may begin with a page number and end with
navigation text such as "Missing to Page 18", which is not on the page. A run
of dashes stands for a gap or a ruled leader. It also tends to modernise: it
writes "till" where the clerk wrote "tile" and expands or alters abbreviations.
Never let it change spelling or abbreviation of an ordinary word as written; it
is useful for which name or figure is meant, not for how a word is spelled.

Do not take from it any word that cannot be seen in the image, do not follow
its line breaks or order, and do not drop text because the hint lacks it. Where
it agrees with a doubtful name or figure, that is a reason to leave off the
`[?]`.

## Printed edition as a second pass

The page images remain the authority. The first transcription is mostly right,
but some surnames, place names and figures are misread, including some it shows
no doubt about.

The printed edition's editor worked from the manuscript and knows the names, so
it is usually right about them. It reached the reader through OCR of the
printed page, which sometimes drops superscript letters, confuses similar
letters (rn/m, c/e, u/n) or joins words. It may also modernise abbreviations,
add editorial notes in square brackets, lay out headings differently, and break
lines differently.

Go through the first transcription line by line against the images. Wherever it
and the edition differ in a word, name or figure, look at that word in the
image and decide.

- If the image supports the edition's reading, or cannot decide between them,
  use the edition's reading, unless the edition's form looks like an OCR slip.
- If the image clearly shows something else, keep what the image shows.
- Also fix anything else that is wrong, and add any line or marginal note the
  first transcription missed.
- Keep the manuscript's own spelling, capitalisation and abbreviations as
  written. Do not import the edition's bracketed notes, line breaks or layout.
- Do not add text that is not visible in this scan, even if the edition has it:
  the edition runs on to other pages. Keep `[illegible]` where writing is still
  unreadable, and `[struck through: ...]` where struck-through text can still
  be read. If a previously illegible passage can now be read, replace the
  marker with the reading.
- Put `[?]` directly after a word only if still genuinely unsure after
  consulting both sources; remove the marker from words the sources have
  settled.

## Saving the transcript

Write the finished transcription as UTF-8 to the output path named in the
prompt, with Unix newlines and a trailing newline. Return only a one-line
status and any unusual note. Do not return the transcription itself: keeping
transcripts out of the coordinating agent's context is what lets hundreds of
scans fit, and a file saved as soon as it is finished lets a run that stops
resume where it left off.
