# Archived v1 pipeline contract

> Historical snapshot of the v1 chunk-based pipeline. v1 tools live under
> `archive/v1/tools/` and are not used. The active pipeline is documented in
> `docs/pipeline.md`.

> The snapshot below keeps the original text, including the old v1 directory
> layout and stage commands. It is preserved for migration reference only.

# Pipeline contract

Malfoid's pipeline is a sequence of scripts that read and write a **work directory**.
Nothing is stored in a database or daemon: the directory is the state.

> **v2 is the active pipeline.** v1 tools are archived under `archive/v1/tools/`
> and are not used. The v2 section below is the current contract; the v1 stages
> remain as historical reference.

## Work directory layout

A series has one root directory; each book is a sub-work and the unit of execution
(ADR 0001). Legacy single-book works keep the flat layout. The workspace global
glossary lives at `glossary/hp.json` (tracked): canonical HP terms and the
project-wide gender-swapped Malfoy rule only, never series-specific or AU terms.

```text
glossary/hp.json                global canonical glossary (tracked)
works/<series-id>-<slug>/
├── series.json               series title, author, book list, order, status
├── glossary.json             series master (global baseline + series terms/overrides)
├── story_bible.md            series-level reference
└── books/book-NN/            one book per sub-work
    ├── meta.json             title, author, tags, rating, chapters, source URL
    ├── source/
    │   ├── original.html|pdf the downloaded source
    │   └── work.md           chapter-aligned Markdown (v1)
    │   └── chapters/ch-NN.json  segment state (v2)
    ├── work_temp/            translation state (the source of truth)
    │   ├── chunk0001.md      source chunk (v1)
    │   ├── output_chunk0001.md  raw translation (v1)
    │   ├── prompt_ctx/       glossary + neighbour excerpts per chunk
    │   ├── manifest.json     chunk metadata
    │   ├── progress.jsonl    per-chapter translation progress
    │   ├── usage.jsonl       per-call model usage and duration
    │   ├── review_cache/     complete review blocks keyed by content + rules
    │   ├── review_traces/    raw responses from rejected review calls
    │   └── fix_review/       fix log + idempotency state
    ├── translation/
    │   ├── draft/            unpolished merged book
    │   ├── polished/         polished text + book.md + book.html
    │   ├── proofread/        per-chunk fidelity reports (legacy)
    │   ├── review/           structured review JSON + human summaries
    │   ├── <Title>.md / .html  final full Markdown + single HTML
    │   └── <Title> - Part N.md  balanced Markdown parts (when over the limit)
    └── archive/<timestamp>/  previous source version after an incremental update

works/<work-id>-<slug>/       legacy single-book work (unchanged)
```

Content directories (`works/`, source folders) are git-ignored. Only tooling lives in
the repository.

## Stages

### 1. Convert the source

| Source | Tool | Notes |
|---|---|---|
| AO3 HTML export | `tools/ao3_convert.py` | chapter divs, preface metadata |
| FicHub HTML export | `tools/fic_convert.py` | `div#chap_N` structure |
| Chapter-numbered PDF | `tools/pdf_convert.py` | rebuilds paragraphs from indentation |

All converters write `source/work.md` and `meta.json`.

### 1b. Source segments and hard boundaries

A standalone `---` line is a scene boundary, not text: it becomes a `separator`
segment with target `---`. Long paragraphs are split first at line boundaries and
then at sentence boundaries, so a segment does not start or end mid-dialogue when
the source has line breaks. `verify_book` reports translation-coverage suspects
(short targets, collapsed sentence density, possible missing scene tails); use
`--strict-translation-coverage` to make them blocking.

### 2. Chunk and glossary

```bash
python .pi/skills/translate-book/scripts/convert.py \
  works/<work>/source/work.md --olang zh --chunk-size 12000 --temp-root works/<work>
python .pi/skills/translate-book/scripts/glossary.py count-frequencies works/<work>/work_temp
python tools/make_prompt_ctx.py works/<work>/work_temp
```

`work_temp/glossary.json` holds terms as `{"source", "target", "aliases", "notes"}`.
Update it as new names appear, then rerun frequency counting and prompt-context
generation so later chunks see the updated table.

### 2b. Whole-book prescan (HP fanfic story bible)

```bash
python tools/build_prescan.py works/<work> --effort low
# reuse existing chapter digests without calling the model:
python tools/build_prescan.py works/<work> --reuse-digests
```

The prescan is the Wenyi-style book-understanding layer, specialised for Harry Potter
fanfiction. It writes under `work_temp/prescan/`:

| Artifact | Purpose |
|---|---|
| `chapter_digests/ch-NN.md` | per-chapter digest: plot, people, timeline, status, secrets, magic, voice, foreshadowing |
| `style_brief.md` | narrative voice and character voices |
| `book_synopsis.md` | translation-only whole-book arc and future facts |
| `story_bible.md` | HP-fanfic reference: canon divergence, character registry, timeline, secrets/reveals, status |
| `chunk_map.json` | chunk → chapter mapping |
| `meta.json` | source hashes, profile version, model usage, cache identity |

Digests are content-addressed (`cache/digest-<sha>.md`). A rerun reuses verified digests
and only calls the model for changed chapters or changed inputs; `--force` regenerates
everything.

### 3. Translate

```bash
python tools/translate_all.py works/<work>/work_temp --workers 1 --effort low
# single chunk:
python tools/translate_chunk.py works/<work>/work_temp chunk0001 --effort low
```

Each chunk gets its own prompt: the HP profile rules, glossary table, style brief, story
bible, book synopsis, chapter digest, recent translated context, next-chunk lookahead and
read-only neighbour excerpts. Output goes to `work_temp/output_chunkXXXX.md`; the raw
translation is never overwritten by polishing.

### 4. Polish

```bash
python tools/polish_all.py works/<work> --effort minimal
# validate existing polished chunks and retry structurally broken ones:
python tools/polish_all.py works/<work> --recheck --effort minimal
```

Polishing writes `translation/polished/chunkXXXX.md` and runs structural checks:
heading count, block count, Chinese-length ratio, glossary terms, forbidden names and
English residue. `--split 2/3/4` retries oversized chunks in smaller pieces.

### 5. Proofread

```bash
python tools/proofread_all.py works/<work> --workers 1 --effort low
```

Proofreading uses a **fresh context** per chunk: English source, polished Chinese and
the glossary only. Reports go to `translation/proofread/chunkXXXX.md` with a fixed
structure:

```markdown
## 严重（影响情节、人物、因果）
## 一般（信息点偏差、术语、语气强度）
## 轻微（标点、指代模糊、可读性）
结论：PASS | FAIL
```

Each item names the translated phrase, the source phrase and the minimal fix. FAIL
chunks are repaired with `tools/fix_proofread.py`, rechecked with
`tools/check_polished.py`, then proofread again in a new context.

### 6. Merge and deliver

```bash
python tools/merge_polished.py works/<work>
python tools/build_html.py works/<work>
python tools/finalize.py works/<work>
```

`build_html.py` renders through the bundled web template; do not use bare
`pandoc --standalone`, which loses typography. `finalize.py` copies the HTML and
Markdown deliverables to the top of `translation/` and moves superseded merged files
to `translation/draft/`.

### 7. Multi-year volumes

```bash
python tools/split_volumes.py works/<work>
python tools/finalize.py works/<work>
```

Chapter headings containing a school year (`一年级`… / `Year N`) define volumes.
Interludes attach to the following year; a trailing interlude stays with the previous
year. A work with fewer than two detected years is delivered as a single book.

### 8. Incremental updates

```bash
python tools/incremental_update.py works/<work> new_source.html --dry-run
python tools/incremental_update.py works/<work> new_source.html
```

The update is content-addressed: source chunks are realigned and re-chunked, chunks
whose hash is unchanged reuse their translation, polish and proofread report, and
changed chunks are marked pending. The previous `source/`, `work_temp/`, `meta.json`,
`polished/`, `proofread/` and deliverables are archived under
`works/<work>/archive/<timestamp>/`.

