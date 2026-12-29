// Optional GitHub Copilot Dynamic Workflow for step 5 of the handwritten-scans-to-pdf skill.
// Other agents use scripts/reader_prompt.py and assets/transcription-rules.md instead.
// Author into the current session with:
//   1. dynamic_workflows_manage({ operation: "guide" })
//   2. dynamic_workflows_manage({ operation: "author", meta, run: <the run function expression below> })
// Then invoke with run_dynamic_workflow({ name: "check-transcripts-against-edition", args: { ... } }).
//
// args:
//   work    (required): absolute path to the work folder created by prepare.py
//   context (required): one or two sentences describing the material
//   edition (required): one or two sentences on the printed edition and its known quirks
//   model   (optional): Copilot model ID (defaults to "claude-opus-5.5"; pass null for session default)
//   reasoningEffort (optional): reader reasoning effort (defaults to "high"; pass null for the model default)
//   scans   (optional): JSON list from match_edition.py --pending (if omitted, discovers matched pending scans)
//   pages   (optional): array of page numbers to include when discovering pending scans
//
// Readers return the corrected transcription in their JSON result and the workflow saves it, which
// saves each reader a whole extra turn over writing the file itself and returning a status afterwards.

export const meta = {
  name: 'check-transcripts-against-edition',
  description: 'One reader per scan checks its transcript against the page image and a printed edition, and saves a corrected transcript',
  phases: [{ title: 'Check', detail: 'one reader per scan' }],
  argsSchema: {
    type: 'object',
    required: ['work', 'context', 'edition'],
    properties: {
      work: { type: 'string' },
      context: { type: 'string' },
      edition: { type: 'string' },
      model: { type: ['string', 'null'] },
      reasoningEffort: { type: ['string', 'null'] },
      pages: { type: 'array', items: { type: 'integer' } },
      scans: {
        type: 'array',
        items: {
          type: 'object',
          required: ['page', 'stem', 'tiles', 'layout'],
          properties: {
            page: { type: 'integer' },
            stem: { type: 'string' },
            tiles: { type: 'array', items: { type: 'string' } },
            layout: { type: 'string', enum: ['spread', 'single'] },
          },
        },
      },
    },
  },
};

export const run = async (ctx) => {
  const fs = await import('node:fs/promises');
  const path = await import('node:path');

  const args = ctx.args || {};
  if (!args.work || !args.context || !args.edition) {
    throw new Error('args.work, args.context, and args.edition are required.');
  }

  const SEP = args.work.includes('/') && !args.work.includes('\\') ? '/' : '\\';
  const WORK = args.work.replace(/[\\/]+$/, '');
  const model = args.model === undefined ? 'claude-opus-5.5' : args.model;
  const effort = args.reasoningEffort === undefined ? 'high' : args.reasoningEffort;

  const exists = async (filePath) => {
    try {
      await fs.access(filePath);
      return true;
    } catch {
      return false;
    }
  };

  await fs.mkdir(path.join(WORK, 'text2'), { recursive: true });

  const scans = await ctx.step('resolve-scans', async () => {
    if (Array.isArray(args.scans)) {
      return args.scans;
    }
    const raw = await fs.readFile(path.join(WORK, 'manifest.json'), 'utf-8');
    const manifest = JSON.parse(raw);
    const pageFilter = Array.isArray(args.pages) ? new Set(args.pages) : null;
    const pending = [];
    for (const entry of manifest.pages || []) {
      if (pageFilter && !pageFilter.has(entry.page)) continue;
      if (entry.selected === false) continue;
      const printedPath = path.join(WORK, 'printed', `${entry.stem}.txt`);
      const outPath = path.join(WORK, 'text2', `${entry.stem}.txt`);
      if ((await exists(printedPath)) && !(await exists(outPath))) {
        pending.push({
          page: entry.page,
          stem: entry.stem,
          tiles: entry.tiles,
          layout: entry.layout,
        });
      }
    }
    return pending;
  });

  if (scans.length === 0) {
    ctx.log('No pending edition-matched scans to check.');
    return {
      done: 0,
      total: 0,
      failed: [],
      words_changed: 0,
      printed_overruled: 0,
      uncertain_left: 0,
      notes: [],
    };
  }

  const SCHEMA = {
    type: 'object',
    additionalProperties: false,
    properties: {
      text: { type: 'string' },
      words_changed: { type: 'integer' },
      printed_overruled: { type: 'integer' },
      uncertain_left: { type: 'integer' },
      note: { type: 'string' },
    },
    required: ['text', 'words_changed', 'printed_overruled', 'uncertain_left', 'note'],
  };

  const SPREAD = "The sections are, in order: left page top, left page bottom, right page top, right page bottom; neighbouring sections overlap. File layout: the left page's lines, then a line containing only ===RIGHT PAGE===, then the right page's lines. If the left page is blank, the file starts with the ===RIGHT PAGE=== line.";
  const SINGLE = "The sections are horizontal bands of one page, top to bottom; neighbouring bands overlap. File layout: the page's lines only, with no separator line.";

  const buildPrompt = (s) => `Produce the most accurate transcription you can of one scan of handwriting. You have three sources.

About the material: ${args.context}

Old handwriting (recognition only; keep spelling and abbreviations as written; do not expand, modernise or annotate):
- Long s: a tall stroke like f, sometimes with a short left tick, is s. Write ordinary s. Two long s letters are ss.
- Doubled ff at the start of a word or name often stands for capital F (ffrancis). Read it as that capital. Keep the letters as written.
- Raised letters usually mark an abbreviation (ye, yt, wm). ye, yt, ym and yn are often thorn forms of the, that, them and then. Keep the abbreviation as written.
- 7ber, 8ber, 9ber and Xber are September, October, November and December. Keep the form on the page.
- Capitals: T has a full crossbar; I and J often share one form. L and S can both be tall curves. F and T both have a top bar; F usually has a second bar lower down.
- Count minims: i has one, n and u have two, m has three. u is usually rounded at the bottom.
- Figures 1/7, 4/9 and 5/6 are often close. Read the strokes.

Read the section images as they are. Do not upscale, restore, inpaint or retouch them with generative tools: those can invent strokes and digits. Cropping, rotating, straightening and contrast adjustments are allowed when they leave the writing itself unchanged. Do not replace a section with a generated image.

1. The page images, which are the authority. Read these JPEG sections with the view tool, in this order:
${s.tiles.map((t) => `- ${WORK}${SEP}tiles${SEP}${s.stem}${SEP}${t}`).join('\n')}
${s.layout === 'spread' ? SPREAD : SINGLE}

2. A first transcription made from these same images, line by line (read it with the view tool):
${WORK}${SEP}text${SEP}${s.stem}.txt
It is mostly right, but some surnames, place names and figures are misread, including some it shows no doubt about. [?] marks words its reader was unsure of, [illegible] marks writing that could not be read, and [struck through: ...] marks struck-through text that could still be read.

3. A printed edition's text for this stretch (read it with the view tool; it covers more than this scan, so find the part that matches):
${WORK}${SEP}printed${SEP}${s.stem}.txt
About the edition: ${args.edition}
Its editor worked from the manuscript and knows the names, so it is usually right about them. But it reached you through OCR of the printed page, which sometimes drops superscript letters, confuses similar letters (rn/m, c/e, u/n) or joins words. It may also modernise abbreviations, add editorial notes in square brackets, lay out headings differently, and break lines differently.

Method: go through the first transcription line by line against the images. Wherever it and the edition differ in a word, name or figure, look at that word in the image and decide.
- If the image supports the edition's reading, or cannot decide between them, use the edition's reading, unless the edition's form looks like an OCR slip.
- If the image clearly shows something else, keep what the image shows.
- Also fix anything else you see is wrong, and add any line or marginal note the first transcription missed.
- Keep the manuscript's own spelling, capitalisation and abbreviations as written. Do not import the edition's bracketed notes, line breaks or layout.
- Do not add text that is not visible in this scan, even if the edition has it: the edition runs on to other pages. Keep [illegible] where writing is still unreadable, and [struck through: ...] where struck-through text can still be read. If a previously illegible passage can now be read, replace the marker with the reading.

Output format, same as the first transcription: one manuscript line per line, marginal notes at the start of the line they sit beside. Put [?] directly after a word only if you are still genuinely unsure after consulting both sources; remove the marker from words the sources have settled. Use [illegible] and [struck through: ...] as in the first transcription. No other brackets of your own and no commentary. A scan with no writing is the single line [blank].

Work only from the files named above; do not read or list anything else, do not search the web, and do not create or write any files.

As soon as you have finished, give your final answer as JSON with:
- text: the whole corrected transcription as plain text, lines separated by newline characters, in the output format above (it is saved to a file for you)
- words_changed: how many words you changed from the first transcription
- printed_overruled: in how many disagreements you kept a reading against the edition because the image clearly contradicted it
- uncertain_left: how many [?] markers remain
- note: an empty string "" if nothing was unusual, or a brief note if something was unusual (name any word that recurs and where you chose between two spellings of a name).`;

  const save = async (s, result) => {
    const outPath = path.join(WORK, 'text2', `${s.stem}.txt`);
    let text = result && typeof result.text === 'string' ? result.text.replace(/\r\n?/g, '\n').trim() : '';
    if (!text && await exists(outPath)) {
      text = (await fs.readFile(outPath, 'utf-8')).replace(/\r\n?/g, '\n').trim();
    }
    const counts = {
      words_changed: (result && result.words_changed) || 0,
      printed_overruled: (result && result.printed_overruled) || 0,
      uncertain_left: (result && result.uncertain_left) || 0,
      note: (result && result.note) || '',
    };
    if (!text) return { stem: s.stem, written: false, lines: 0, ...counts };
    await fs.writeFile(outPath, text + '\n', 'utf-8');
    return { stem: s.stem, written: true, lines: text.split('\n').filter((line) => line.trim()).length, ...counts };
  };

  ctx.phase('Check');
  const results = await ctx.parallel(
    scans.map((s) => async () => {
      const options = {
        label: `scan ${s.page} (${s.stem})`,
        schema: SCHEMA,
      };
      if (model) options.model = model;
      if (effort) options.reasoningEffort = effort;
      // Prefer a prompt written by reader_prompt.py; fall back to the inline prompt.
      const shared = path.join(WORK, 'prompts2', `${s.stem}.txt`);
      const prompt = (await exists(shared)) ? await fs.readFile(shared, 'utf-8') : buildPrompt(s);
      // Saved as each reader finishes, so an interrupted run keeps every finished scan.
      return save(s, await ctx.agent(prompt, options));
    })
  );

  const ok = results.filter((r) => r !== null && r !== undefined && r.written);
  const sum = (k) => ok.reduce((n, r) => n + (r[k] || 0), 0);
  ctx.log(`${ok.length} of ${scans.length} scans checked`);
  return {
    done: ok.length,
    total: scans.length,
    failed: scans.filter((_, i) => !results[i] || !results[i].written).map((s) => s.page),
    words_changed: sum('words_changed'),
    printed_overruled: sum('printed_overruled'),
    uncertain_left: sum('uncertain_left'),
    notes: results
      .filter((r) => r !== null && r !== undefined && r.note && r.note.trim())
      .map((r) => `${r.stem}: ${r.note.trim()}`),
  };
};
