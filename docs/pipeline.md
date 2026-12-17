# Pipeline contract (v2)

v2 is the active pipeline. The v1 chunk-based contract is archived at
[`archive/v1/docs/pipeline-v1.md`](../archive/v1/docs/pipeline-v1.md); v1 tools live
under `archive/v1/tools/` and are not used. This document describes only the current
v2 workflow.

The pipeline is file-based: **the work directory is the state**. There is no database
or daemon. A book is the unit of execution; a chapter stores its progress as one JSON
document; a translated paragraph (a **segment**) is the smallest state unit.

## 1. Directory layout

```text
glossary/hp.json                     global canonical glossary (tracked)
works/<series-id>-<slug>/
├── series.json                      series title, author, book list, status
├── glossary.json                    series master glossary (global baseline + series terms)
├── story_bible.md                   series-level reference (built from prescan)
└── books/book-NN/                   one book per sub-work
    ├── meta.json                    title, author, chapters, source_complete, source_snapshot, source files
    ├── source/
    │   ├── work.md                  chapter-aligned source Markdown (generated)
    │   └── chapters/ch-NN.json      segment state: source, source_hash, target
    ├── work_temp/
    │   ├── glossary.json            book working glossary (global + series + local)
    │   ├── progress.jsonl           translation run/batch stats (derived progress.json is the chapter summary)
    │   ├── usage.jsonl              translation/polish model usage
    │   ├── glossary_alignment_usage.jsonl
    │   ├── prescan/                 chapter digests, style brief, synopsis, book story bible
    │   ├── review_cache/            completed review blocks (content + rules fingerprint)
    │   ├── review_traces/           raw responses from failed review calls
    │   ├── readability/calibration/ read-only fluency reports
    │   ├── readability/pass/        fluency edit reports
    │   └── fix_review/              fix log, state, manual queue
    ├── translation/
    │   ├── <Title>.md / .html       full-book delivery
    │   ├── <Title> - Part N.md      chapter-boundary parts when over the split limit
    │   ├── <Title> - Ch NN.md/.html per-chapter delivery
    │   └── review/                  structured review reports + summaries
    └── archive/<timestamp>/         superseded chapters, meta and delivery artifacts
```

Content directories (`works/`, `downloads/`, source folders) are git-ignored. The global glossary
`glossary/hp.json` is tracked; only canonical HP terms and the project-wide
gender-swapped Malfoy rule belong there.

## 2. Source intake

Converters turn a download into Markdown and metadata:

| Source | Tool |
|---|---|
| AO3 HTML export | `tools/ao3_convert.py` |
| FicHub HTML export | `tools/fic_convert.py` |
| Chapter-numbered PDF | `tools/pdf_convert.py` |
| Chapter-numbered TXT | `tools/txt_convert.py` |
| Wattpad story page | `tools/wattpad_convert.py` |
| malfoid.lol EPUB | `tools/epub_convert.py` |
| SpaceBattles scrape | `tools/sb_convert.py` |

`tools/ingest_book_v2.py` creates the series root and book sub-work if needed, then
ingests one or more source files into `source/chapters/`:

```bash
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book 1 --title-book "Book 1" \
  --source "<source-file-1>" "<source-file-2>" \
  [--incomplete]
```

Source parsing rules:

- Serialized chapter markers (`Ch 6`, `Ch 23.5`, `Ch 9 (Combination)`, `Chapter 13 —
  Turning the Tables`) are authoritative. Range markers such as `Ch 1-4` and
  `Ch18-19-20` also record `covered_chapters`.
- A standalone `---` line is a scene boundary: it becomes a `separator` segment with
  target `---`, not prose.
- Long paragraphs split first at line boundaries, then at sentence boundaries, so a
  segment does not begin or end mid-dialogue when the source has line breaks.
- `source_start` / `source_end` record source offsets for diagnostics.
- Sources without chapter markers continue numbering after the last ingested chapter.
- `--incomplete` leaves `source_complete: false`; a whole-book prescan refuses to run
  until the source is complete.
- Re-ingesting the same book carries targets forward by `source_hash` for segments
  whose source text is byte-for-byte unchanged. Changed chapters and stale chapter
  files are archived under `archive/<timestamp>/`, not deleted.

**Re-ingest caution.** Prefer `--snapshot` for an existing book: it compares the
snapshot chapter map with current state and refuses to drop existing chapters unless
`--allow-renumber` is given. A direct `--source` re-ingest with files that lack
serialized markers can start numbering from 1 and renumber existing chapters; verify
the resulting chapter numbers and restore from `archive/` if necessary. Chapter markers
in the source are the reliable mapping.

**Appending a newly published chapter.** Use `--append` with `--source` when the author
adds a chapter to an already ingested book and everything before it stays unchanged:

```bash
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book <N> --title-book "Book <N>" \
  --source <new-chapter-file> --append
```

Append mode only writes the new chapters: existing chapter files are not archived or
rewritten. A source without a chapter marker gets a synthesized `Chapter N` heading and
continues from the current highest chapter number; a source with markers keeps its own
numbering. A chapter number that already exists is rejected, so the run is safe to
repeat after a failed attempt. `source_complete` stays unchanged unless `--complete` or
`--incomplete` is passed. Then run the per-chapter pipeline (`translate_book_v2.py`,
`review_book_v2.py`, `fix_review_issues.py`, `book_delivery.py` with `--chapters N`)
for that chapter only.

## 3. Glossary

There are three layers:

| Layer | File | Scope |
|---|---|---|
| Global | `glossary/hp.json` | Canonical HP terms + gender-swapped Malfoy rule; tracked |
| Series | `works/<series>/glossary.json` | Global baseline + series-specific terms/overrides |
| Book | `books/book-NN/work_temp/glossary.json` | Working copy: global + series + book-local additions |

Resolution is global → series → book. A global canonical target wins unless a series
term sets `override_global`. Book-local terms supplement the series master and are
merged back before delivery; the global table is never modified by book work.

Before translation, `translate_book_v2.py` audits source proper-noun coverage against
the glossary. For a series book with missing candidates it calls
`tools/glossary_align_ai.py`: a low-effort model classifies each candidate as an alias
of an existing term, a new series term, a deliberate coverage exception, or
unresolved. The model only proposes structured decisions; deterministic validation
rejects invalid targets, unknown term ids, duplicates, and unresolved candidates.
New terms are inserted before aliases are resolved, so an alias may point to a term
introduced in the same batch. Valid decisions are written to the series master and
synced to every book. If coverage remains non-zero, translation refuses to start.

Glossary entries may carry:

- `forbidden_targets` — delivery and fix scan for these variants;
- `canonical_forms` — accepted abbreviations or alternate target components;
- `forbidden_source_scoped` — check/replace a variant only when the source contains
  the term;
- `coverage_ignore` — series-level common words/title fragments that look like proper
  nouns but are not terms.

`tools/align_glossary.py` performs the deterministic audit without model calls:
coverage, forbidden variants, canonical component checks, variant discovery, and
optional source-scoped replacement. `tools/sync_glossary.py` refreshes book copies;
`--merge-back` merges book-local terms into the series master only. Modifying entry
points refresh the book copy before reading; read-only entry points (review, verify,
export) read the merged global + series + book view without writing it.

## 4. Translation and polish

```bash
.venv/bin/python tools/translate_book_v2.py works/<series>/books/book-NN \
  --effort low [--chapters 8,9] [--max-seconds 1500]
```

The tool translates **pending** segments only, then polishes them. Existing targets
are left alone, so rerunning the same command resumes where the previous run stopped.
`--chapters` limits the run to selected chapters; `--max-seconds` stops gracefully
between saved batches and returns `stopped=true`.

For an unfinished long book, translate and polish chapters independently first. When
the translated chapters are enough to form one Part, review and fix that Part's chapter
set, then deliver it with `--parts`. Repeat for the next batch of chapters; do not run
a Part-scoped review until the Part's chapter set is complete. A short book, or a book
that needs chapter-by-chapter delivery, uses `--chapters` instead.

Prompt content for a translation batch:

- active profile translation rules;
- glossary entries whose source or alias occurs in the batch (not the whole table);
- the last two logical blocks of the previous chapter as read-only neighbour context;
- the numbered source segments.

The batch protocol is an equal-length JSON array. Validation checks count, completeness,
and non-empty targets. A protocol failure retries up to two additional times; if the
batch still fails, each segment gets a single fallback call. Results are saved after
every batch; during fallback they are saved one segment at a time, so an interrupted
fallback keeps what it already produced. A segment either ends with a target or records
a failure; nothing is silently dropped. Batches are also capped at 40 segments so a run
of short dialogue lines cannot become one oversized request. `--max-seconds` is checked
before each retry and fallback call, not only after a batch saves.

If a chapter stalls on repeated protocol failures and per-segment fallback, lower the
batch budget and cap the completion size (`--budget 600 --max-tokens 8192` worked for a
387-segment chapter that stalled at the 2,000-token default). The default budget can
pack dozens of short dialogue segments into one request; one oversized batch makes the
whole batch retry, then fall back one segment at a time.

Polish runs in the same command by default. It loads the `translation-polish-zh` skill
in `轻改` mode and appends the profile's `polish.md` last as a highest-priority
override. The prompt carries each segment's source alongside its target, so polish can
check fidelity as well as translationese. It only changes sentences, rhythm, dialogue,
and translation-like phrasing; paragraph order and story facts stay fixed. Structural
validation checks paragraph breaks and separators. Quote-boundary changes are accepted
with a `quote_boundary_changed` warning instead of a rejection: punctuation
normalization, a segment-internal quote move, or repairing an author's unbalanced quote
are editorial decisions. The warning is recorded in the polish result and progress log,
and `verify_book.py` adds its own advisory `quote_structure` warning by comparing source
and target quote counts. Semantic and dialogue-boundary errors remain the review stage's
job. Polish protocol failures retry, then fall back to the original target and are
recorded.

There is no separate per-chunk proofread stage in v2. Fidelity is checked by review.

## 5. Review

```bash
.venv/bin/python tools/review_book_v2.py works/<series>/books/book-NN \
  --effort none [--chapters 8] [--limit-blocks 1] \
  [--max-calls 256] [--max-review-segments 60]
```

Review blocks are planned over the whole book as one contiguous segment sequence, or
over selected chapters with `--chapters`. Each segment gets an unambiguous global
review index; issues are mapped back to chapter/local positions before evidence
verification.

Each block prompt receives the active profile's proofread and book-review rules, the
merged glossary, and unambiguous English→Chinese rows from the book/series story
bibles. Review covers sentence-level fidelity (omission, addition, mistranslation,
semantic reversal, term/spell accuracy) and cross-chapter consistency. It is advisory:
it writes only under `translation/review/` and never edits chapter state.

Output handling:

- Structured JSON with `category`, `severity`, evidence, and a proposed fix.
- Invalid JSON is repaired only at boundaries (fence, missing outer delimiter);
  structural repairs are rejected.
- A rejected block bisects recursively down to single segments, then retries each
  segment a bounded number of times.
- `--max-calls` (default 128) bounds total calls per block; `--max-review-segments`
  (default 40) caps segments per prompt.
- Every round updates `translation/review/issue_ledger.json`: confirmed and unresolved
  observations, `not_rereported` after a full-scope round, `dismissed` on rejection,
  and fix outcomes (`fixed`, `still_failing`, `manual_edit`). The ledger is advisory
  and never edits text; `issue_ledger.py` reads it.
- Raw failure responses go to `work_temp/review_traces/`; completed blocks are cached
  under `work_temp/review_cache/` by content, rules, glossary and model/recovery
  identity, so a model or effort change invalidates the cache.
- Evidence verification checks candidates against the text and glossary; conflicting
  candidates go to arbitration. A candidate whose anchor target exactly hits a
  glossary `forbidden_targets` variant is confirmed deterministically without a model
  call.

Review defaults to effort `none`; low reasoning stalls large review blocks on the local
model. The per-call timeout is `MALFOID_REVIEW_TIMEOUT` (default 900s). When `--workers`
is omitted, the runner probes the endpoint with `preflight_model.py`; the local endpoint
supports up to four concurrent requests, so the probe can recommend up to 4 workers
based on measured throughput gain.

Chapter-scoped reports go under `translation/review/ch-NN` (multiple chapters use
`ch-08-ch-09`); `--limit-blocks 1` writes a smoke report under `.../smoke` so prompt
changes can be tested without overwriting the full review.

Review scope must match the delivery unit: a chapter delivery is reviewed
chapter-scoped, a Part delivery is reviewed over that Part's chapter set, and a
full-book delivery is reviewed book-wide. Every delivery needs at least one review
round at its own scope. `--parts` fills each Part with consecutive chapters up to the
split limit, so a Part's boundary depends only on the chapters before it; adding
later chapters never changes an already-delivered Part's chapter set. The only
exception is a chapter whose translated text alone exceeds the limit: that chapter
is split at paragraph boundaries. A book can pin
that boundary with `part_anchor: {"index": N, "chapter": X}` in `meta.json`:
incremental `--parts` delivery then starts numbering at Part N from chapter X and
leaves every earlier Part file untouched.

## 6. Fix review issues

```bash
.venv/bin/python tools/fix_review_issues.py works/<series>/books/book-NN \
  --review-dir works/<series>/books/book-NN/translation/review/ch-NN \
  --effort low [--dry-run]
```

The fixer reads confirmed issues and applies one target per affected segment. It only
auto-fixes omission, addition, mistranslation, semantic reversal, consistency, and
terminology issues at high or medium severity. Low-severity advisory checks and style
suggestions are skipped for human triage. A confirmed issue whose review-time target
contains a glossary `forbidden_targets` variant is deterministic and is collected even
when marked low.

Before calling the model, the fixer compares the current target with the target
recorded at review time and skips segments edited after review, so manual repairs are
not overwritten. It validates the corrected target against the source length, not the
previous target. Applied segments are recorded in `work_temp/fix_review/state.json`;
reruns are idempotent. `--dry-run` is plan-only and makes no model calls or writes.
Failed targets go to `work_temp/fix_review/manual_queue.json` and `.md`.

## 6a. Update glossary from review

```bash
.venv/bin/python tools/glossary_from_review.py works/<series>/books/book-NN \
  --review-dir works/<series>/books/book-NN/translation/review/ch-NN \
  [--dry-run] [--allow-unresolved]
```

Review terminology candidates are not written back by the review or fix runner.
This tool reads confirmed `terminology` issues from a review report and sends them in
small batches to a low-effort model. Decisions are `alias` (add an alias to an
existing term), `variant` (add a forbidden Chinese variant without changing the
canonical target), `new` (add a series term), `ignore` (no glossary change), or
`unresolved`. Validation rejects unknown term ids, English or non-Chinese new targets,
missing forbidden variants, duplicate ids, and incomplete decisions. Valid decisions
write the series master and sync every book copy; the global glossary is untouched.
Unresolved decisions block writes by default, so the report stays auditable.

## 7. Chinese fluency check

The translation/polish path optimizes fidelity and removes translationese. The
readability path is a separate, reader-facing check: it asks whether the Chinese reads
naturally **without seeing the English source**, then optionally applies minimal
source-aware edits. It has two tools.

### 7a. Read-only calibration

```bash
.venv/bin/python tools/readability_calibrate.py works/<series>/books/book-NN \
  --chapters 9 --list-only
.venv/bin/python tools/readability_calibrate.py works/<series>/books/book-NN \
  --chapters 9 --known-phrase "我的家已经变成一场阴谋" --controls 7 --effort medium
```

`readability_calibrate.py` builds reader-facing paragraph windows from translated
chapter state. It never edits chapter state.

Windowing contract:

- Rendered target paragraphs are used, including `render_markdown` paragraph repair
  and line-break normalization.
- Headings and `---` separators are hard boundaries.
- Normal windows target 600 characters (hard max 1000, max 12 paragraphs); dialogue-
  heavy windows target 800 characters (hard max 1200, max 15 paragraphs) so an exchange
  is not cut in half.
- Each window carries read-only context paragraphs before/after; dialogue windows use
  a wider context.

The detection prompt is target-only. It presents the model as a first-time reader and
only marks `not_fluent` when the reader would understand a different meaning, must
re-read to know who did what, or the sentence is not viable Chinese without mentally
supplying a word. Merely imperfect or less elegant wording stays `fluent`. Symptoms
are limited to collocation failure, unclear reference, broken syntax, register mismatch,
overly broad wording causing misunderstanding, and literal English metaphor.

Outputs under `work_temp/readability/calibration/` (or `--output-dir`):

| File | Content |
|---|---|
| `windows.json` | window plan: ids, paragraphs, context, character counts |
| `results.json` | per-window verdict and issues |
| `summary.md` | fluent / not-fluent / protocol-failure summary table |
| `usage.jsonl` | model usage |
| `traces/` | raw responses for protocol failures |

Selection options: all windows by default; `--window-ids` for specific windows;
`--known-phrase` to find a known awkward passage; `--controls N` to add N evenly spaced
control windows. `--list-only` writes the window plan without calling the model.
The default chapter selection is 9, so pass `--chapters` explicitly.

Calibrate first on a known awkward passage plus controls. If detection treats natural
but imperfect prose as defects, adjust the prompt/window contract before applying edits.

### 7b. Source-aware edit pass

```bash
# dry run: detect and propose edits, write reports, do not touch chapter state
.venv/bin/python tools/readability_pass.py works/<series>/books/book-NN \
  --chapters 9 --effort medium

# apply validated edits
.venv/bin/python tools/readability_pass.py works/<series>/books/book-NN \
  --chapters 9 --effort medium --apply
```

`readability_pass.py` is the edit companion. It runs the same target-only detection,
then sends only flagged windows to a source-aware edit phase. The edit prompt asks for
minimal expression changes only, preserving facts, numbers, names, terminology,
speakers, negation, AU settings, and paragraph order.

An edit is applied only when:

- `before` text is uniquely located in one segment target;
- the replacement stays inside one segment;
- paragraph breaks and segment structure are preserved; quote-boundary changes are
  accepted and recorded as `quote_boundary_changed` warnings;
- target length changes by no more than 20% or 20 characters.

After applying a window, each changed segment gets a source-vs-target fidelity check
with relevant glossary terms. If any changed segment fails fidelity, the whole window is
reverted. Chapter state is backed up under
`archive/readability-<timestamp>/source/chapters/` before the first write. Without
`--apply`, the tool detects and proposes edits but does not write chapter state.

Outputs under `work_temp/readability/pass/ch-NN/`:

| File | Content |
|---|---|
| `windows.json` | window plan |
| `detection.json` | target-only verdicts |
| `edits.json` | proposed edits and apply results |
| `fidelity.json` | source-vs-target checks for changed segments |
| `chapter-before.md` / `chapter-after.md` | rendered chapter before/after |
| `diff.md` | unified diff |
| `progress.jsonl` | per-window progress |
| `summary.md` | applied / reverted / not-fluent counts |

Required order before delivery: calibrate → edit pass (`--apply`) → `verify_book.py` →
delivery. The readability pass is a mandatory pre-delivery step for Chinese fluency,
not an optional polish; it does not run automatically, so run it explicitly for the
delivery scope.

## 8. Verify and deliver

```bash
.venv/bin/python tools/verify_book.py works/<series>/books/book-NN \
  --chapters 8 --strict-coverage --coverage-min-count 3

.venv/bin/python tools/book_delivery.py works/<series>/books/book-NN \
  --chapters 8 --title "<book-title>" --author "<author>"
```

`verify_book.py` is deterministic and makes no model calls. It checks completeness,
paragraph structure against the source, forbidden names, English residue, glossary
variant drift, chapter headings, glossary coverage, and translation coverage.

Blocking errors: missing targets, unrepairable paragraph-structure mismatches, forbidden
names, English residue, glossary variants, and (for series books) uncovered source
proper nouns. Warnings: repairable paragraph mismatches, canonical target misses,
heading-format issues, and translation-coverage suspects (short targets, collapsed
sentence density, possible missing scene tails). `--strict-translation-coverage`
upgrades coverage suspects to errors. `--allow-coverage-gaps` is for triage only.

`book_delivery.py` first merges book-local glossary terms into the series master and
syncs every book in the series (conflicts block delivery unless
`--allow-glossary-conflicts` is passed). It then renders translated segment state to
`translation/<title>.md` and builds HTML through `tools/build_html.py` and the bundled
template. It does not use bare Pandoc.

Delivery modes:

- **Full book** — writes `<title>.md` + `<title>.html`. If Markdown exceeds
  `--split-md-chars` (default 90,000), it also writes chapter-boundary parts
  `<title> - Part N.md`. The limit counts translated Chinese characters, not
  source English characters. `greedy` (the default) fills each Part with
  consecutive chapters in order, taking the next chapter while it stays under the
  limit; it does not compute an average Part length from the total. `per-chapter`
  writes one `<title> - Ch NN.md` + `.html` per chapter instead of Part files.
  Parts split inside a chapter only when that chapter alone exceeds the limit, at
  paragraph boundaries; this is the only allowed in-chapter split.
- **Selected chapters** — `--chapters` writes `<title> - Ch NN.md` + `.html` and does
  not write full-book files, so an unfinished book never looks complete.

Chapter headings are generated deterministically from recorded chapter numbers/ranges,
so model heading drift cannot reach the reader-facing Markdown. `--skip-verify` is for
debugging only.

## 9. Prescan and story bible

```bash
.venv/bin/python tools/prescan_book.py works/<series>/books/book-NN --workers 1 --effort none
```

Prescan requires `source_complete: true` and chapter state for every chapter. It writes
under `work_temp/prescan/`:

| Artifact | Purpose |
|---|---|
| `chapter_digests/ch-NN.md` | plot, people, timeline, status, secrets, magic, voice, foreshadowing |
| `style_brief.md` | narrative voice and character voices |
| `book_synopsis.md` | whole-book arc and future facts for translation |
| `story_bible.md` | HP-fanfic reference: canon divergence, characters, timeline, secrets, status |
| `chunk_map.json` | chapter mapping |
| `meta.json` | source hashes, profile version, usage, cache identity |

Digests are content-addressed (`digests/<sha>-<identity>.md`) where the digest identity
binds the profile version, digest rule text and the caller-supplied model/effort. Style,
synopsis and bible caches use a separate artifact identity that also binds the story-bible
rules and the rendered glossary; a glossary change therefore invalidates the bible but
not the digests. A rerun reuses unchanged chapters only when the prompt and model identity
also match. `--force` regenerates everything. Prescan composes digest and story-bible
prompts from the active profile, injects glossary terms that occur at least twice in the
book source (aliases, gender, forbidden targets and capped notes included), and merges
the book story bible into the series `story_bible.md`.

**Current consumption.** The series/book story-bible **term tables** feed review and
fix through `book_state.load_context_terms`; the glossary wins on conflicts. The
digests, style brief, and synopsis are not currently injected into translation or
polish prompts. Translation prompts use the profile rules, relevant glossary terms rendered with
aliases, gender, forbidden targets and capped notes,
and neighbour context only. Treat prescan as a reference/term source, not a mandatory
translation-context stage.

## 10. Model configuration

All model-calling tools resolve the endpoint in this order:

1. `MALFOID_BASE_URL` (+ optional `MALFOID_API_KEY`) — any OpenAI-compatible
   chat-completions endpoint;
2. `MALFOID_MODEL` — model name override where supported;
3. fallback: the local pi model registry at `~/.pi/agent/models.json`.

Environment variables:

- `MALFOID_TIMEOUT` — per-call timeout for translation/polish (default 900s);
- `MALFOID_REVIEW_TIMEOUT` — per-call timeout for review (default 900s);
- `MALFOID_PROFILE` — profile id override (default `hp-fanfic`).

Effort defaults:

- translation and polish: `low` (quality first; reasoning overhead accepted);
- review: `none` (low reasoning stalls large blocks);
- prescan: `none`;
- post-review fix: `low`;
- readability calibration/pass: `medium` by default (a reader-facing judgement).

Run `tools/preflight_model.py` before parallel work. It measures two-way and four-way
concurrency against the same number of sequential calls and recommends 4, 2 or 1 worker;
the endpoint supports at most four concurrent requests, and the probe never recommends
more. Only stages with a worker pool (prescan digests and review blocks) use the
recommendation; translation, polish, fix and readability run batches serially.

### Concurrency locks and transport retries

Modifying runs hold an exclusive advisory lock (`book_lock.py`): translate, polish, fix,
readability `--apply`, delivery, ingest, glossary merge/alignment and converters.
Review, verify, export and read-only readability hold a shared lock, so they exclude
writers but can run together. Delivery and glossary merge take the series lock plus all
book locks; locks are acquired in sorted path order. A busy lock fails immediately with
the owner record unless `--lock-wait` (or `MALFOID_LOCK_WAIT`) is set. A leftover lock
file is harmless because `flock` releases on process exit.

`model_transport.py` retries transient provider failures (408/409/429/5xx, timeouts and
connection errors) with bounded backoff and jitter, honors `Retry-After`, and writes a
row to `work_temp/retry.jsonl`. Permanent failures (400/401/403/404/422, certificate,
invalid JSON) raise immediately. Preflight probes set attempts to 1 so latency
measurements stay clean. Semantic protocol retries sit above transport retries, so the
worst case multiplies; transport attempts default to 3.

## 11. Reasoning budget and overflow recovery

Reasoning tokens count toward `max_tokens`. The model can spend the whole completion
budget thinking and return empty content (`finish_reason=length`, reasoning at the cap).
The pipeline treats that as an overflow, not a valid empty translation.

Recovery ladder:

1. **Smaller prompt first.** Translation/polish inject only glossary terms relevant to
   the current batch, not the whole book table.
2. **Split before dropping reasoning.** Translation splits batches at the token budget;
   polish retries oversized parts in smaller pieces; review bisects a rejected block
   down to single segments; prescan recursively splits an overflowing digest.
3. **Disable reasoning only at the smallest unit.** Small fallback calls may retry with
   `reasoning_effort=none`. If that still overflows, the tool fails loudly.
4. **No broken artifacts count as done.** A failed translation/polish segment records a
   failure instead of writing empty text; prescan raises rather than saving a partial
   artifact.

Raise `--max-tokens` only after the split ladder, not before it.

## 12. Source updates and archives

Incremental updates use immutable download snapshots:

```text
downloads/<series-id>/
├── inbox/                       # raw downloads awaiting conversion
├── snapshots/<timestamp>/       # immutable full download
│   ├── manifest.json            # source URL, file hashes, chapter map
│   ├── raw/                     # untouched download
│   └── derived/                 # converted Markdown
├── current.json                 # latest snapshot; ingested_snapshot advances last
└── history.jsonl                # attempts, including duplicates
```

1. Convert the full download, then create a snapshot with
   `download_snapshot.py`. Identical content is recorded as a duplicate and does
   not create another copy.
2. Ingest the complete snapshot with `ingest_book_v2.py --snapshot`. The command
   compares the snapshot chapter map with existing chapter state. A snapshot that
   would drop an existing chapter is refused unless `--allow-renumber` is given.
3. Unchanged segments carry targets forward by `source_hash`; changed chapters and
   stale chapter files are archived under `archive/<timestamp>/`.
4. Translate and polish only the added or changed chapters. When enough translated
   chapters form one Part under the split limit, review and fix that Part's chapter
   set and deliver it with `--parts`; Part boundaries stay fixed once formed, so
   later chapters do not shift earlier Parts; a short book or chapter-by-chapter delivery uses `--chapters`. Keep
   `source_complete: false` until the author finishes the book.
5. Run `book_progress.py` to derive `work_temp/progress.json`; do not maintain a
   second hand-written progress table.

Old source versions, `meta.json`, and delivery files are archived, never deleted.
Per-run backups also exist for polish/readability (`archive/repolish-<timestamp>/`,
`archive/readability-<timestamp>/`) and marker fixes.

## 13. Quick reference

| Stage | Tool | Output |
|---|---|---|
| Convert | `ao3_convert.py`, `fic_convert.py`, `pdf_convert.py`, `txt_convert.py`, `epub_convert.py`, `sb_convert.py` | `source/work.md` + `meta.json` |
| Snapshot | `download_snapshot.py` | immutable `downloads/<series>/snapshots/<ts>/` + manifest |
| Ingest | `ingest_book_v2.py` | `source/chapters/ch-NN.json`; `--snapshot` checks the chapter map first |
| Prescan | `prescan_book.py` | `work_temp/prescan/`, series `story_bible.md` |
| Glossary sync | `sync_glossary.py` | book copies; `--merge-back` series master |
| Glossary audit | `align_glossary.py` | coverage/variant report |
| Glossary AI align | `glossary_align_ai.py` | validated series terms |
| Translate + polish | `translate_book_v2.py` | segment `target` fields |
| Repolish | `repolish_book_v2.py` | rewritten targets with backup |
| Review | `review_book_v2.py` | `translation/review/` |
| Fix | `fix_review_issues.py` | corrected targets + manual queue |
| Glossary from review | `glossary_from_review.py` | validated series terms/aliases/forbidden variants |
| Fluency calibrate | `readability_calibrate.py` | `work_temp/readability/calibration/` |
| Fluency edit | `readability_pass.py` | `work_temp/readability/pass/ch-NN/` |
| Verify | `verify_book.py` | machine-readable report |
| Deliver | `book_delivery.py` | Markdown + HTML (+ parts) |
| Progress | `book_progress.py` | derived `work_temp/progress.json` |

## 14. Profile

The active profile lives in `profiles/hp-fanfic/`: a `manifest.json` plus one Markdown
rule file per stage (`translation`, `polish`, `proofread`, `prescan_digest`,
`story_bible`, `book_review`). Translation, polish, review and prescan (digest and
story bible) compose prompts from the profile, so HP-specific rules are defined once;
the generic style/synopsis prompts do not have a profile section.

Resolution order: `MALFOID_PROFILE` → `profile` in `meta.json` → `hp-fanfic`.

The profile fixes the female-Draco naming contract (德拉科妮娅 / 德拉 / 德拉科妮娅·马尔福,
pronoun 她, forbidden 达西), HP official terminology policy, canon-divergence handling,
timeline/age tracking, reveal timing, British school address conventions, and spell
conventions.
