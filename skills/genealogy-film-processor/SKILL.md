---
name: genealogy-film-processor
license: MIT
description: Find one family in a folder of FamilySearch film images and transcripts the user already has, using a surname profile (including "Process FamilySearch-... using my Covenhart profile"). Search local transcripts, review selective reader pages and combine reader and FamilySearch text into a searchable PDF. Use for profile searches, manual additions, resuming selective transcription, comparing reader results, or making a profile for a surname. Stop for review before sending any pages to readers.
---

# Process a film using a profile

Use `film.py` beside this file. It makes no AI requests. Use the sibling
[handwritten-scans-to-pdf](../handwritten-scans-to-pdf/SKILL.md) skill for image
inspection, preparation details, the reading paths and placement checks.
Keep both directories together: the scripts look for it in the same parent folder.
Preserve original scans, raw text and all prior work.
Never commit private outputs or install tools without permission. Keep chat updates
short; don't paste transcripts, full hit lists or reader notes.

**Input is image and transcript files the user already has and has the right to use**: one
JPG per page and, where there is one, FamilySearch's own transcript of it as a TXT. This skill
downloads nothing. FamilySearch's terms prohibit bulk downloading without its prior written
permission, so don't write, look for or suggest a bulk downloader; the user is responsible
for the terms of the site the files came from.

**Paid reading always needs one explicit yes from the user to the page list and the
estimated cost together.** Preflight and review are free and need no approval. A request
to process a film is not that yes.

## Make a surname profile (first use)

A profile is a JSON file saying which spellings to look for. `profiles\example.json` is a
complete example for an invented family, the Covenharts, whose name is easily confused with
the legal word "covenant". Never review a user's film with it: every review must name the
user's own profile, and prints the surname it searched for.

1. Copy `profiles\example.json` to a file named after the surname in the user's own folder,
   outside this skill and any Git repository. A family's names and places are private, and
   reinstalling the skill would overwrite a file kept inside it.
2. Ask the user for the surname, the spellings they have met, first names, related families
   and places. Replace **every** example value except the settings in the last two rows:

| Field | What to put in it |
| --- | --- |
| `surname` | One word, letters only. |
| `exact` | Spellings that are certainly this name, including known misreadings. `?` may stand for a lost first letter (`?ovenhart`). These count as strong. |
| `fragments` | Pieces found in no other word (`venhart`). Strong wherever they occur, so keep them distinctive. |
| `patterns` | Regular expressions for the whole word, for looser matches (`Coven\\w*`). Medium. In JSON write each backslash twice. |
| `ordinary` | Everyday words that the patterns, or two changed letters, would catch by mistake (`covenant\\w*`). Ignored. |
| `review_only` | Broken bits such as `cov`. Listed for the user, never selecting a page. |
| `balanced_review_only` | Misreadings of those everyday words (`covenaut`). Select pages only under the `thorough` policy. |
| `soundex` | Soundex codes of the surname and of likely wrong first letters: the initial, then three digits (`soundex()` in `search.py` gives them for lowercase words). Listed, never selecting a page. |
| `first_names`, `families`, `places` | Tier 2 names. They only support a surname match near them and never select a page. Leave out apostrophes and full stops: `St Swithin Parish`. |
| `distance`, `window`, `min_words`, `min_letters` | Leave as they are: letters that may differ, words around a match searched for Tier 2 names, and what counts as usable text. |
| `reader` | The AI reader's model and settings. Leave as they are unless the user chooses otherwise. |

3. Run a review (free) and look at `hits.csv`. Move everyday words that keep turning up into
   `ordinary`, add real spellings to `exact`, and review again in a fresh `--work` folder. A
   short surname, or one that is also a word, needs more exclusions.

A profile finds only spellings close to what it lists. If the film has an index, compare its
page numbers for the family with the hits before settling the selection.

## 1. Review locally, then stop

Resolve the requested scan folder and profile. If a previous work folder exists,
resume it rather than overwriting it, or use a separate empty `--work` folder.
Check representative scans at the start, middle and end for material and page order.
Use natural `name` for numbered files; `created` or `modified` only if verified
(re-downloads can break time order; mixed prefixes can break name order).
Do not rename, remove or reorder user files. The same order drives every stage.

PowerShell examples use the resolved skill directory, scan folder and **existing**
JpgToSearchablePdf directory. Find that with "Find the tool" in the
[handwriting skill](../handwritten-scans-to-pdf/SKILL.md#find-the-tool); if it is not set
up, stop as described there. `$profile` belongs to PowerShell, so use another name.

```powershell
$skill = "<genealogy-film-processor folder>"
$cli = Join-Path $skill "film.py"
$tool = "<JpgToSearchablePdf folder>"
$py = Join-Path $tool ".venv\Scripts\python.exe"
$surname = "<the user's surname profile>.json"
$raw = "<folder of images and transcripts>"
$audit = "$raw-preflight"
$scans = "$raw-ordered"
$work = "$raw-transcription"
& $py $cli preflight $raw --work $audit
```

Variables don't last from one `powershell` call to the next: repeat these assignments at the
start of every call below. `trial` and `verify` also need `pypdfium2`, which the tool's setup
does not install. Test with `& $py -c "import pypdfium2"`; if it is missing, ask before running
`& $py -m pip install pypdfium2`.

**File names.** Pages and transcripts are paired by FamilySearch image ID, so names must end in
it: `<film>__0001-3QS7-89GF-Y5RZ.jpg`, `0001-3QS7-89GF-Y5RZ.jpg` or `3QS7-89GF-Y5RZ.jpg`, and the
same with `.txt`. Files without an ID are listed but their text is not searched.

**For a new folder, preflight first.** Use the existing Pillow environment.
The expected group comes from `FamilySearch-<group>`; pass `--film <group>` if
the folder was renamed. Inspect `preflight.json` (all input hashes, flags,
unpaired files and gaps) and `mapping.csv` (one row per full image ID). Check
film groups, partial downloads, repeated counters, missing or ambiguous transcripts
and possible mislabels. Exact hashes identify duplicates. Similar thumbnails
of same-size images with different IDs are **warnings**, not proof. Complete
unfinished downloads and rerun in a fresh folder. No filenames or originals
are changed. If already working from a checked ordered set, set `$scans` to that
folder and skip preflight and normalization.

**Clean preflight.** Go on to the review without asking when both hold:

* `issues` is empty, or names only a gap before the volume's first image that the user has
  confirmed (some volumes start at 0006, for example).
* The only flag on any image is `missing text`, and you have looked at those images and they
  are title cards, blank pages or pages with only a few words.

If clean, set `$scans = $raw`, skip `normalize`, and run the `review` command below on it.
Anything else, including `possible mislabeled copy`, is a discrepancy: show it to the user
and stop before the review.

For messy inputs, review discrepancies with the user before copying. Save a
UTF-8 CSV copy `approved.csv` with the same rows and headers. Keep `image_id`
unchanged. Choose `original_jpg` from the listed alternatives after checking
the images, resolve unique positive counters and set `source_txt` to the
correct filename. Use `SKIP` in `original_jpg` to exclude an ID explicitly;
use `NONE` in `source_txt` for no usable transcript. Unidentified images and
unpaired files stay listed, never inferred into the film. If an essential image
has no ID, stop for a correctly identified copy before continuing.

Named ID matches take precedence. `proposed_txt` is only a suggestion for
an otherwise unmatched ID: an unnamed download immediately following a JPG
within 1.5 seconds, without competing timestamps. Check `adjacent_jpg` and
`delay_seconds`, including cases where the saved image is a different copy.
Prefer explicit `source_txt` for individual resolutions. **Only if the user
accepts the remaining proposals together**, add `--accept-adjacent` to
`normalize` for those blank cells. Never infer consent from proximity.

```powershell
& $py $cli normalize $audit --approved-map "$audit\approved.csv" --output $scans
& $py $cli review $scans --profile $surname --policy balanced --order name --work $work
```

Normalization checks the input hashes and copies into a **new** folder with
`source-map.csv` and `unused.csv`. Check the ordered page count and spot-check
pairing. Keep the audit, approved map and all original files. Use name order
for the normalized set. The policies are:

| `--policy` | Automatic seeds, before adding immediate neighbors |
| --- | --- |
| `economical` | Strong only. Medium matches remain visible. |
| `balanced` (recommended default) | Strong plus medium except profile `balanced_review_only` words, e.g. the misread legal word `covenaut`. |
| `thorough` | Strong plus all legacy medium matches, including that boilerplate. |

The selected policy is frozen with the profile. Existing jobs without a policy
retain legacy selection; start a new review to change policy. Profiles
must keep every field of the example, including `reader`.

* `film.json` freezes the profile, scan order, image sizes/timestamps, paired TXT
  names and checksums, and selection. The film must be finished downloading.
  `film__0001-ID` and `0001-ID` use the **entire** image ID, including short
  trailing segments. Counters may differ. Conflicting TXT copies are left unpaired;
  identical copies are reported. Combined/unmatched text is not searched.
* `hits.csv` contains `page,file,term,tier,strength,snippet` (`file` is the JPG).
  Search includes weak text, split spellings and words broken at a line end
  by a hyphen or `=` (`Coven=` / `hart`, `Coven=` / `=hart`). Exact spellings
  and fragments are strong. Patterns and edit distance up to two are medium after
  ordinary-word exclusions. `review_only` lists suspected OCR fragments such as
  `cov` and `covn`; these stay visible as `review`. A `soundex` code alone is `sound-alike`,
  never a selection. Tier 2 only confirms within 60 words of strong/medium hits.
  A common first name, or a surname that is also a word such as Field, can be coincidental.
* `review.json` lists gaps, duplicate IDs/counters, out-of-order scans, ignored
  files, missing/weak text, strongest hit per page, sound-only, Tier 2-only,
  repeated candidates, page-level `reasons` and common exclusions. Inspect snippets before treating a
  pattern match such as Covenley as the family. No automatic exclusion by frequency.
* `selected.txt` is one **1-based whole-folder position** per line, not the
  counter in the file name. Each seed adds its immediate neighbors, clipped to the film.
  A zero-hit review is valid. Never pass an empty selection to readers.

Report material, ordering concerns, scan/TXT counts, missing and weak text, seed
and neighbor counts, and the short review lists (point to the file for long lists).
Give the cost of reading the selection beside the totals. On GitHub Copilot, selected
scans times **12-22 credits** with Sonnet at high effort (whole Copilot runs measured
11.8, about 16 and 21.8 per scan on different films), as a range, e.g. 100 scans = about
1,200-2,200 Copilot credits. A Copilot run of only a few scans costs about 25 each. No
other agent, model or effort has a measured figure here; say so if one is configured, and
do not invent a price.
**Stop. Ask once for approval of the page list and the estimated cost together.**
That one yes covers preparation and the whole reading run; no test pages are read first
and there is no second question. Explain that selected scans and hints go to the model
provider and reading spends the user's paid model usage.
Apply only requested changes, then show the revised totals and estimate
and get the yes for those:

```powershell
& $py $cli select $work --add 12,40-42
& $py $cli select $work --exclude 18
```

Additions persist and include both neighbors, clipped at film ends. Exclusions
remove seeds and explicitly exclude those pages even as neighbors. `--add` undoes
an exclusion. Don't edit `selected.txt` directly. After preparation only expansion
is allowed. Prior selections are kept under `history`. Changed inputs, different
profiles or new order require a fresh review.
Patterns and ordinary exclusions are full-word regular expressions. For unread
PDF text, `min_words` (5) counts alphabetic words of at least `min_letters` (2)
letters. Set these before review; short text below the cutoff is marked weak.

## 2. Prepare and read the approved selection

```powershell
$readers = Join-Path $work "readers"
& $py $cli prepare $work
```

This runs the existing `prepare.py` with the recorded `--order`, `--pages selected.txt`
and correctly paired hints staged by JPG stem, then `status.py`. **Use `$readers`,
not `$work`, as the handwriting skill's work folder**. Inspect duplicate warnings,
tile legibility and layout before continuing. If zero pages are approved, skip
preparation and readers entirely. Never infer consent to read everything.

Follow step 4 of the handwriting skill: Path A if you have subagents, Path B if
you do not, or Path C only when this session is GitHub Copilot with dynamic
workflows. Do not invent a new workflow. Check `status.py "$readers" --pending`.
Readers get that skill's old-handwriting notes and its ban on generative
upscaling, restoration, inpainting or retouching of scans. Leave the user's
scans and the prepared sections as they are, apart from ordinary cropping,
rotating, straightening or contrast.
Read the **frozen** `film.json` profile's `reader` settings. The example's
settings are `claude-sonnet-5.6`, `high`, `concurrency: 20`,
`fallback_requires_approval: true`. Before reading check the current agent's
available model list for the **exact** reader ID and effort.
If you cannot verify availability, stop and request confirmation. Do not probe
availability by launching readers. Do not assume the profile is proof of access.

```powershell
$model = "<confirmed available reader model ID>"
$context = "<record type, period, language, layout>"
& $py $cli handoff $work full --available-model $model --context $context --approved
```

`--approved` records your confirmation that the user approved this page list, model and
estimated cost; it is not permission by itself. If the selection, model or effort has
changed since that yes, ask again with the new estimate.
The CLI only emits and saves arguments. It appends the profile-specific exact-spelling
instruction, and omits `pages` and `scans` so reading covers only pending selected
manifest entries. Resume interruptions with the same command, never rerunning completed
pages.

Use the returned JSON as the reading-run settings: `work` is the readers folder,
`context`, `model`, `reasoningEffort` and `concurrency` come from the profile.
Then follow the handwriting skill's Path A or Path B with those settings. Build
prompts with `reader_prompt.py` against `$readers`.

**Path C only — GitHub Copilot.** Use the returned JSON object unchanged as `args`
for `run_dynamic_workflow` with name `transcribe-handwritten-scans`. Optionally
generate prompts first with `reader_prompt.py --return-json`.

Read one scan alone, then work in configured waves. If that first scan
fails, or returns almost nothing where its hint has plenty, the run stops there
and the other scans are not sent. Look at the scan and the error, tell the user,
and run again once the cause is clear. If the same scan
stops it twice, read the other pending page numbers and deal
with that scan separately.

Unavailable or failed model: stop, report it, and get explicit approval before
changing model or effort. Only then supply `--reader-profile "<approved.json>"`
to `handoff`. This overrides reader settings only;
it never rewrites frozen profiles. For older jobs missing `reader`, use that
option with an approved current profile.

Save each run's usage and returned notes in a new private file under `$work`
as it finishes, and report the actual cost against the estimate.

**Check quality after the run, before section 4.** Run `status.py "$readers"` and
investigate missing, blank or short results against the original. Then open a few read
pages, including a surname hit, a difficult page and one with figures, and compare their
names and figures with the images. Tell the user what you checked and any misreadings;
if they are widespread, stop and discuss before building. Back up suspect files and get
permission before paying to read a page again. A disputed name or figure may
optionally get the handwriting skill's fresh second reading. That second reader
must not see the first transcript, the machine hint, or any expected name,
including the profile surname. The first-pass `handoff` context still names
that surname exactly as the CLI writes it.

**Optional pilot.** Run one only when the user asks. Suggest it, without requiring it,
when the reader model or effort is new or the material is unlike anything read before.
Include it in the same approval if it is agreed then.

```powershell
& $py $cli handoff $work pilot --available-model $model --context $context --approved
```

This picks three pending scans spread across the film (`pilot_size` in the profile's
`reader` settings changes the number); `--pages 2,12,27` chooses that many yourself.
Use the JSON with the same reading path as the full run, repeat the command to finish an interrupted pilot,
and compare the results with the images. Pilot scans cost about twice as much each
as in a full run. Once a pilot is started, `full` waits until its pages are read, and
refuses settings other than the pilot's unless the approved ones are passed with
`--reader-profile`. For a legacy job without a saved pilot, `--legacy-pilot 2,12,27` on
`full` checks that those pages were read.

## 3. Compare and review boundaries

```powershell
& $py $cli compare $work
```

`comparison-v1\reader-hits.csv` and `comparison.json` compare only completed
readers with their paired originals. Report spelling/count changes, reader-only
and FamilySearch-only pages, missing/short readers and hits at the first/last
page of each selected group. `boundaries` maps hits to adjacent unread pages.
**Ask before adding pages.** Show the added pages including neighbors and their estimated cost;
after approval run `select --add`, `prepare`, then the approved `handoff ... full`
and the same pending-only reading path. Keep existing tiles and reader texts. `prepare` cuts again
only unread pages whose tiles stop short of the page, and lists any page already read
from such tiles: show the user that list, since its first or last lines may be missing.

To reuse a previous handwriting job, pass `--readers "<existing work folder>"`
to compare, assemble, build and verify. It must contain `manifest.json` and
`text`, with identical scan folder, page mapping, order and selected set.
Missing/empty selected readers stop assembly, never silently fall back. Inspect
short results (under 40 words, including `[blank]`); pass `--accept-short 3,7`
only for individually checked pages. Reruns accept identical inputs. For changed
results choose a fresh `--label v2` rather than overwriting. Repeat the same
label, reader, mode and short-page options for later commands.

`combined-v1\sources.csv` records every page: `reader`, `familysearch`, or `none`
(jpg2pdf uses local OCR). `pdf-text` uses separate copies, never the raw input
or flattened hints. Copies join lowercase continuations after a line-end hyphen or
`=`. An assembly made before `=` was joined still builds and verifies unchanged; use a
fresh `--label` to make those names searchable.
FamilySearch copies remove box drawing and follow the approved layout strategy.

## 4. Test placement, build and verify

Before assembly run local trials (these need `pypdfium2`; see section 1). Skip trials
only if no unread scans have usable FamilySearch text.
Use `--index 4-18` for known index positions (otherwise a leading index heading
is a hint), and optionally `--pages 23,91` to include specific **unread** samples.
The CLI adds representatives of unsampled index/single/spread groups and
separates multiline from running text. The trial uses at most 12 pages.

```powershell
& $py $cli trial $work --tool $tool
```

In `placement-v1`, compare the engine baseline with three local sample PDFs:
`lines` preserves lines and adds `===RIGHT PAGE===` at the midpoint of multiline
spreads; `oneline` uses running text; `wrapped` tests artificial 11-word lines
and a spread midpoint. Running originals may produce identical first two variants.
`review-<page>.png` shows red predicted boxes side by side for up to five unique
words absent from the local OCR text. Check them against the handwriting:
distinguish **on word**, **same line but offset**, **wrong line/side**, and
**unclear or bad machine transcription**. A crop labelled **off the page** shows the nearest
part of the page because the word was placed past its edge: count it as misplaced. Record observations per strategy;
don't grade by search presence, reuse the OCR prediction as truth or report
precision for ambiguous words. If no probes qualify, inspect the sample PDFs
directly. `trial.json` records centers as fractions from the top left. If no
strategy fits, stop, report limitations and try other samples with a new label.

Copy `decisions.csv` to `reviewed.csv`. Fill in `mode` and `visual_evidence`
for each group based on those checks, then persist decisions. Use the same
`--label` for trial, choose, assemble, build and verify. Don't pass `--mode`
with a trial. Existing jobs without trials retain the prior `lines` default
or explicit `--mode`. After selection changes use a fresh label and repeat trials.
Never edit original transcripts or point `--transcripts` at raw scans or hints.

```powershell
& $py $cli choose $work --approved-map "$work\placement-v1\reviewed.csv"
& $py $cli assemble $work
& $py $cli build $work --tool $tool
& $py $cli verify $work --term Covenhart --term Thomas --term Keziah
```

`approved.json` controls every unread page in its group. Build rechecks
`pdf-text` against those decisions. Verify compares the final sample centers
against the reviewed trial; reproduction alone is **not** proof of accuracy.

Build runs the existing tool's virtual-environment Python with `-m jpg2pdf`,
the recorded order, `--transcripts` set to the checked `pdf-text` directory,
and `--text`. No `--force`. Compare the tool's page and transcript counts with
the inventory and `sources.csv`. Choose spellings actually present plus
two or three Tier 2 names covering both reader and FamilySearch pages when
available. `verification.csv` gives the first hit's character box in PDF points
from the lower left per page and term, and flags missing expected hits.
Check the boxes visually against the scans: a page hit alone does not verify
line placement. Report any unverified results or missing tools explicitly.

Report `combined-v1\film.pdf` and `film.txt`, pages, words, source counts,
uncertain `[?]` readings, `[illegible]` and `[struck through: ...]` markers,
damaged pages, search/placement findings and the actual total cost when the agent
reports one. **Ask before deleting even the tiles.** Keep all raw text, hints, notes, selections, reports,
manifest and PDF inputs for rebuilding.

Readers follow the handwriting skill's reading paths and its
`assets/transcription-rules.md`, including the old-handwriting notes and the
rule against generative retouching of scans. They mark unread
writing with `[illegible]` and readable struck-through text with
`[struck through: ...]`, and still use `[?]` for uncertain readings. Those
markers stay in the delivered `.txt`. Search and page-count checks do not treat
them as a failed transcript. An optional fresh second reading of a disputed
name or figure follows the handwriting skill and must not be shown the first
reading or any expected name.

## 5. Deliver the finished pair

Ask the user for the destination folder (their "Source" folder, or whatever
folder they name). Do not assume a path. Copy the finished PDF and `.txt` with
the handwriting skill's `deliver.py`:

Repeat the `$skill`, `$py` and `$work` assignments from section 1 first.

```powershell
$hand = Join-Path $skill "..\handwritten-scans-to-pdf"
& $py (Join-Path $hand "scripts\deliver.py") "$work\combined-v1\film.pdf" "$work\combined-v1\film.txt" "<destination folder>" --name "<descriptive base name>"
```

Use the same `--label` as the build. The delivered `.pdf` and `.txt` share that
descriptive base name. The script checks that the PDF page count equals the
number of form-feed-separated pages in the `.txt`, writes both files at the top
level of the destination folder, and does not add headers or page labels to the
`.txt`. It copies both into a subfolder first, then moves them to the top level
one after the other, so a watcher sees the pair nearly together. If a `.txt` of
that name is already there, it is copied into
`<destination>\_backups\` first. Pass `--force` only when the user agrees to
replace an existing destination PDF.
