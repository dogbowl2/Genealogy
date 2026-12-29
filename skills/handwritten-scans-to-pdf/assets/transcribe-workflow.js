// Optional GitHub Copilot Dynamic Workflow for step 4 of the handwritten-scans-to-pdf skill.
// Other agents use scripts/reader_prompt.py and assets/transcription-rules.md instead.
// Author into the current session with:
//   1. dynamic_workflows_manage({ operation: "guide" })
//   2. dynamic_workflows_manage({ operation: "author", meta, run: <the run function expression below> })
// Then invoke with run_dynamic_workflow({ name: "transcribe-handwritten-scans", args: { ... } }).
//
// args:
//   work    (required): absolute path to the work folder created by prepare.py
//   context (required): one or two sentences describing the material
//   model   (optional): Copilot model ID (defaults to "claude-opus-5.5"; pass null for session default)
//   reasoningEffort (optional): reader reasoning effort (defaults to "high"; pass null for the model default)
//   concurrency (optional): readers per wave after the first cache-warming reader (default 20)
//   scans   (optional): JSON list from status.py --pending (if omitted, reads pending scans from manifest.json)
//
// Readers return the transcription in their JSON result and the workflow saves it, which saves each
// reader a whole extra turn over writing the file itself and returning a status afterwards.
//   pages   (optional): array of page numbers to include when discovering pending scans from manifest.json
//           (scans that prepare.py --pages left without sections are always skipped)

export const meta = {
  name: 'transcribe-handwritten-scans',
  description: 'One reader per scan transcribes its image sections and saves the text to a file',
  phases: [{ title: 'Transcribe', detail: 'one reader per scan' }],
  argsSchema: {
    type: 'object',
    required: ['work', 'context'],
    properties: {
      work: { type: 'string' },
      context: { type: 'string' },
      model: { type: ['string', 'null'] },
      reasoningEffort: { type: ['string', 'null'] },
      concurrency: { type: 'integer' },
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
            hint: { type: 'boolean' },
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
  if (!args.work || !args.context) {
    throw new Error('Both args.work and args.context are required.');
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

  await fs.mkdir(path.join(WORK, 'text'), { recursive: true });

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
      if (entry.selected === false) {
        if (pageFilter) ctx.log(`Page ${entry.page} has no sections (not in prepare.py --pages); skipped.`);
        continue;
      }
      const outPath = path.join(WORK, 'text', `${entry.stem}.txt`);
      if (!(await exists(outPath))) {
        const item = {
          page: entry.page,
          stem: entry.stem,
          tiles: entry.tiles,
          layout: entry.layout,
        };
        if (entry.hint) item.hint = true;
        pending.push(item);
      }
    }
    return pending;
  });

  if (scans.length === 0) {
    ctx.log('No pending scans to transcribe.');
    return { done: 0, total: 0, failed: [], notes: [] };
  }

  const SCHEMA = {
    type: 'object',
    additionalProperties: false,
    properties: {
      text: { type: 'string' },
      note: { type: 'string' },
    },
    required: ['text', 'note'],
  };

  const SPREAD = `The sections are, in order: left page top, left page bottom, right page top, right page bottom. Neighbouring sections overlap by a few lines and by a strip at the gutter.
Reading order: the whole left page top to bottom, then the whole right page. Text of the opposite page that shows at a section's gutter edge belongs to that other page only.
File layout: the left page's lines, then a line containing only ===RIGHT PAGE===, then the right page's lines. If the frame turns out to show a single page or card, write its lines with no separator.`;

  const SINGLE = `The sections are horizontal bands of one page, top to bottom; neighbouring bands overlap by a few lines.
Reading order: top to bottom; where the page has columns, the whole left column first.
File layout: the page's lines only, with no separator line.`;

  const HINT = (s) => `
A machine transcript of this scan exists. Use it as a second opinion, in this order:
1. Read all the image sections and settle your own reading of the whole scan first.
2. Only then read this file with the view tool: ${WORK}${SEP}hints${SEP}${s.stem}.txt
3. Where it differs from your reading, look at that place in the image again and keep whichever the handwriting supports. Give most attention to names, places and figures, and to words you were unsure of.
What to know about it: it was made by handwriting-recognition software and has many errors, often turning a name into a different plausible word, so it is never the authority; the image is. It is one long line with no line breaks, both pages of an open book run together, and it may skip marginal notes or whole passages. It may begin with a page number and end with navigation text such as "Missing to Page 18", which is not on the page. A run of dashes stands for a gap or a ruled leader.
It also tends to modernise: it writes "till" where the clerk wrote "tile" and expands or alters abbreviations. Never let it change your spelling or abbreviation of an ordinary word as written; it is useful for which name or figure is meant, not for how a word is spelled.
Do not take from it any word you cannot see in the image, do not follow its line breaks or order, and do not drop text of yours because it lacks it. Where it agrees with your reading of a doubtful name or figure, that is a reason to leave off the [?].
`;

  const buildPrompt = (s) => `Transcribe handwritten text from image sections of one scan and save it to a file.

About the material: ${args.context}
A few scans may be title cards, indexes, film leaders or blank.

Old handwriting (recognition only; keep spelling and abbreviations as written; do not expand, modernise or annotate):
- Long s: a tall stroke like f, sometimes with a short left tick, is s. Write ordinary s. Two long s letters are ss.
- Doubled ff at the start of a word or name often stands for capital F (ffrancis). Read it as that capital. Keep the letters as written.
- Raised letters usually mark an abbreviation (ye, yt, wm). ye, yt, ym and yn are often thorn forms of the, that, them and then. Keep the abbreviation as written.
- 7ber, 8ber, 9ber and Xber are September, October, November and December. Keep the form on the page.
- Capitals: T has a full crossbar; I and J often share one form. L and S can both be tall curves. F and T both have a top bar; F usually has a second bar lower down.
- Count minims: i has one, n and u have two, m has three. u is usually rounded at the bottom.
- Figures 1/7, 4/9 and 5/6 are often close. Read the strokes.

Read the section images as they are. Do not upscale, restore, inpaint or retouch them with generative tools: those can invent strokes and digits. Cropping, rotating, straightening and contrast adjustments are allowed when they leave the writing itself unchanged. Do not replace a section with a generated image.

Read these JPEG files with the view tool, in this order:
${s.tiles.map((t) => `- ${WORK}${SEP}tiles${SEP}${s.stem}${SEP}${t}`).join('\n')}

${s.layout === 'spread' ? SPREAD : SINGLE}
${s.hint ? HINT(s) : ''}
Rules:
- Work only from these images${s.hint ? ' and the one machine transcript named above' : ''}. Do not read or list any other file or folder, do not search the web, and do not create or write any files.
- Transcribe diplomatically: keep original spelling, capitalisation and abbreviations; include numbers, column figures, page numbers and marginal notes (put a marginal note at the start of the line it sits beside). One manuscript line per output line.
- Do not repeat lines that appear in two overlapping sections.
- Give your single best reading of every word. Put [?] directly after a name or figure only when you are genuinely unsure of it. Use [illegible] where writing is present but cannot be read (torn, faded, covered, washed out, or struck through and unreadable). Use [struck through: ...] for text that is struck through but still readable, putting the struck reading inside. Keep [?] for uncertain readings. No other brackets of your own, no underscores for dash leaders, no commentary.
- Do not invent text. Where part of a page is covered, torn or washed out, transcribe what is visible and mark the unread part with [illegible]. If the scan has no writing, the file holds the single line [blank].

As soon as you have finished reading, give your final answer as JSON with:
- text: the whole transcription as plain text, lines separated by newline characters, in the file layout described above (it is saved to a file for you)
- note: an empty string "" if nothing was unusual, or a brief note if something was unusual (single page, blank, damage, unreadable area${s.hint ? '; and how many readings the machine transcript made you change' : ''}).`;

  const save = async (s, result) => {
    const outPath = path.join(WORK, 'text', `${s.stem}.txt`);
    let text = result && typeof result.text === 'string' ? result.text.replace(/\r\n?/g, '\n').trim() : '';
    if (!text && await exists(outPath)) {
      text = (await fs.readFile(outPath, 'utf-8')).replace(/\r\n?/g, '\n').trim();
    }
    if (!text) return { stem: s.stem, written: false, lines: 0, note: result && result.note ? result.note : '' };
    await fs.writeFile(outPath, text + '\n', 'utf-8');
    return {
      stem: s.stem,
      written: true,
      lines: text.split('\n').filter((line) => line.trim()).length,
      note: (result && result.note) || '',
    };
  };

  const promptFor = async (s) => {
    // Prefer a prompt written by reader_prompt.py so the generic and Copilot paths share rules.
    // Fall back to the inline prompt so an existing Copilot run still works without that step.
    const shared = path.join(WORK, 'prompts', `${s.stem}.txt`);
    if (await exists(shared)) return fs.readFile(shared, 'utf-8');
    return buildPrompt(s);
  };

  const readOne = async (s) => {
    const options = {
      label: `scan ${s.page} (${s.stem})`,
      schema: SCHEMA,
    };
    if (model) options.model = model;
    if (effort) options.reasoningEffort = effort;
    // Saved as each reader finishes, so an interrupted run keeps every finished scan.
    return save(s, await ctx.agent(await promptFor(s), options));
  };

  // One reader first, so the ~62K-token prompt every reader shares is in the model's cache before
  // the rest start (readers that all start at once each pay ~14 credits extra to write it). Then
  // waves of `concurrency`; hundreds of simultaneous readers have failed with connection timeouts.
  // If that first scan goes wrong, stop there: the others would probably fail, and cost, the same way.
  const firstScanProblem = async (s, result) => {
    if (!result || !result.written) return `no text came back. ${(result && result.note) || ''}`.trim();
    if (!s.hint) return '';
    const file = path.join(WORK, 'text', `${s.stem}.txt`);
    const words = async (name) => (await fs.readFile(name, 'utf-8').catch(() => '')).split(/\s+/).filter(Boolean).length;
    const [read, hinted] = [await words(file), await words(path.join(WORK, 'hints', `${s.stem}.txt`))];
    // No good page has come near this: 607 finished pages all had over a tenth of their hint's words.
    if (hinted < 100 || read * 10 >= hinted) return '';
    await fs.rename(file, `${file}.rejected`);
    return `only ${read} words came back where the machine transcript has ${hinted} (kept as ${s.stem}.txt.rejected).`;
  };

  ctx.phase('Transcribe');
  const wave = Number.isInteger(args.concurrency) && args.concurrency > 0 ? args.concurrency : 20;
  const results = [];
  for (let i = 0; i < scans.length; ) {
    const size = i === 0 ? 1 : wave;
    const chunk = scans.slice(i, i + size);
    results.push(...(await ctx.parallel(chunk.map((s) => () => readOne(s)))));
    i += chunk.length;
    ctx.log(`${i} of ${scans.length} scans read`);
    if (i === 1 && scans.length > 1) {
      const problem = await firstScanProblem(scans[0], results[0]);
      if (problem) {
        throw new Error(`Stopped after the first scan (page ${scans[0].page}), before the other ${scans.length - 1}: ${problem}`);
      }
    }
  }

  const written = results.filter((r) => r !== null && r !== undefined && r.written);
  ctx.log(`${written.length} of ${scans.length} scans transcribed`);
  return {
    done: written.length,
    total: scans.length,
    failed: scans.filter((_, i) => !results[i] || !results[i].written).map((s) => s.page),
    notes: results
      .filter((r) => r !== null && r !== undefined && r.note && r.note.trim())
      .map((r) => `${r.stem}: ${r.note.trim()}`),
  };
};
