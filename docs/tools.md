# Tool reference

Every tool is a standalone Python script under `tools/`. Run them with the project
virtualenv; most accept `--help`.

> **v2 is the active pipeline.** v1 tools marked archived now live under
> `archive/v1/tools/` and are not used. Converters, `build_html.py` and
> `export_glossary.py` remain active.

## Source conversion

| Tool | Purpose |
|---|---|
| `ao3_convert.py` | AO3 "Download → HTML" export → `source/work.md` + `meta.json` |
| `fic_convert.py` | FicHub HTML export (`div#chap_N`) → same layout |
| `pdf_convert.py` | chapter-numbered PDF → Markdown, paragraphs rebuilt from indentation |
| `epub_convert.py` | malfoid.lol EPUB (OPF spine + nav titles) → `Ch N:` source bundle; keeps interludes as decimal chapters |
| `sb_convert.py` | SpaceBattles plain-text scrape (`第 N 章` headers) → per-book Markdown chapters + manifest |

## Glossary and context (v1; export_glossary remains active)

Global canonical glossary: `glossary/hp.json` (tracked; canonical HP terms plus the gender-swapped Malfoy rule). Series master: `works/<series>/glossary.json`. Book working copy: `works/<series>/books/book-NN/work_temp/glossary.json`.

| Tool | Purpose |
|---|---|
| `build_prescan.py` | resumable chapter digests, style brief, synopsis and HP story bible |
| `make_prompt_ctx.py` | per-chunk prompt context: style brief, story bible, synopsis, digest, glossary, rolling context, neighbour excerpts |
| `prompt_profile.py` | load the active HP fanfic profile and its per-stage rule sections |
| `export_glossary.py` | human-readable `glossary.md` from the effective v2 glossary (global + series + book) |
| `qa_translation.py` | residue and structure checks over translated chunks |

## Translation (v1, archived)

| Tool | Purpose |
|---|---|
| `translate_chunk.py` | translate one chunk; writes `output_chunkXXXX.md` |
| `translate_all.py` | translate pending chunks, repair residue, retry structure failures |
| `fix_residue.py` | rewrite only lines that still contain untranslated Latin words |

## Polish (v1, archived)

| Tool | Purpose |
|---|---|
| `polish_chunk.py` | light-touch polish of one chunk, with structural checks |
| `polish_all.py` | polish pending chunks with a 1→2→4→8 split ladder; `--recheck` validates existing polished files and retries broken ones |
| `check_polished.py` | re-run the structural/term/residue checks after manual edits |

## Proofreading (v1, archived)

| Tool | Purpose |
|---|---|
| `proofread_chunk.py` | independent fidelity report for one chunk |
| `proofread_all.py` | batch proofreading, resumable; reports without a PASS/FAIL verdict are retried, writes `summary.md` |
| `fix_proofread.py` | minimal fixes guided by a proofread report |
| `review_book.py` | whole-book continuity review: term/pronoun/timeline/status/reveal drift, with cross-chapter evidence and conflict list |

## Delivery (v1; build_html remains active)

| Tool | Purpose |
|---|---|
| `merge_polished.py` | merge polished chunks into `book.md` |
| `build_html.py` | render `book.html` through the bundled template |
| `finalize.py` | copy final HTML/Markdown, move superseded files to `draft/` |
| `split_volumes.py` | split multi-year works into one volume per school year |
| `build_synopsis.py` | generate per-volume synopsis for cover/illustration work |

## Profiles

`profiles/hp-fanfic/` holds the project’s translation profile: one manifest and Markdown
rule files for translation, polish, proofread, chapter digest, story bible and book
review. The profile is resolved from `MALFOID_PROFILE`, `meta.json`’s `profile` field, or
the default `hp-fanfic`.

## Maintenance (v1, archived)

| Tool | Purpose |
|---|---|
| `incremental_update.py` | content-addressed rechunking after a source revision |

## Pipeline v2

| Tool | Purpose |
|---|---|
| `ingest_book_v2.py` | create a series/book and ingest source files into chapter state; `--snapshot` ingests an immutable download snapshot after comparing its chapter map with existing state; `--append` adds newly published chapters without rewriting existing chapter state; records `covered_chapters` for range markers, keeps standalone `---` as separator segments and records source offsets |
| `txt_convert.py` | convert chapter-numbered TXT into Markdown + `meta.json` |
| `wattpad_convert.py` | manually fetch selected Wattpad parts into chapter-aligned Markdown; reads the story API once, caches part HTML, waits between network requests and can prepend an existing source file |
| `translate_book_v2.py` | translate pending segments and polish them end-to-end; saves per batch and per fallback segment, caps batches at 40 segments, checks `--max-seconds` before retries and fallback, prints protocol-failure events; uses the merged series + book glossary and the configured polish skill in light-edit mode; reports uncovered source proper nouns before translating |
| `prescan_book.py` | per-book prescan CLI: parallel digests, style/synopsis/bible; composes digest and bible prompts from the active profile and binds caches to profile, rules and model identity |
| `book_state.py` | series root, book sub-work, and global/series/book glossary resolution |
| `download_snapshot.py` | create an immutable download snapshot under `downloads/<series>/snapshots/`, with raw/derived hashes, chapter map, duplicate detection and `current.json`; `--url` can fetch a full download page |
| `source_snapshot.py` | snapshot storage primitives: manifest/current/history, hash verification, chapter plan comparison |
| `book_progress.py` | derive per-chapter translation/review/delivery progress from chapter state and artifacts; `polished` is inferred from the latest `progress.jsonl` record and is null when no record exists; `--write` stores `work_temp/progress.json` |
| `sync_glossary.py` | merge global + series into book copies; `--merge-back` merges book-local terms into the series master (never the global table) |
| `segment_state.py` | source parsing with hard blank-line/scene-separator boundaries, line-aware long-segment splitting, source offsets, chapter/segment state, Markdown rendering (single-newline source lines become paragraph breaks in translated output), deterministic chapter headings |
| `atomic_io.py` | atomic state publication: exclusive same-directory temporary file, flush/fsync, `os.replace`; `write_json` is the shared writer for state and report JSON, and a failed write keeps the previous file |
| `book_lock.py` | cross-process advisory locks: exclusive book/series locks for modifying runs, shared locks for read-only runs, owner record and `--lock-wait`; converters lock their output root |
| `token_budget.py` | shared deterministic token estimator |
| `glossary_render.py` | structured glossary term rendering: aliases, gender, type, forbidden targets and capped notes, shared by translation, review and evidence prompts |
| `model_api.py` | local OpenAI-compatible model endpoint; routes through the shared transport |
| `model_transport.py` | shared chat-completion transport: transient-error classification, bounded backoff, `Retry-After`, retry events in `work_temp/retry.jsonl`; permanent failures raise immediately |
| `profile_rules.py` | resolve the active profile and compose stage rules |
| `preflight_model.py` | probe endpoint concurrency (two-way and four-way, up to 4 workers) and recommend a worker count; review uses it when `--workers` is omitted |
| `model_client.py` | callable/object client adapter |
| `batch_translate.py` | translation batch protocol |
| `polish_batch.py` | polish batch protocol with relevant glossary injection and skill light-edit rules; hard structure checks cover paragraph breaks and separators, while quote-boundary changes are returned as warnings |
| `repolish_book_v2.py` | re-polish existing targets against the source with the configured polish skill; backs up chapter state under `archive/repolish-<timestamp>/`, saves per batch, `--chapters` and `--dry-run` select scope |
| `readability_calibrate.py` | read-only Chinese fluency calibration: build reader-facing paragraph windows from translated chapter state, run target-only detection at a chosen effort, select windows by id / known phrase / controls, write windows/results/summary under `work_temp/readability/calibration`; never edits chapter state |
| `readability_pass.py` | source-aware fluency edit pass: detect on target only, send flagged windows to a minimal-edit phase, apply only single-segment edits that preserve paragraph/separator structure and pass source-vs-target fidelity; quote-boundary changes are accepted with `quote_boundary_changed` warnings; backs up chapter state under `archive/readability-<timestamp>/`; `--apply` writes, without it the run is dry-run |
| `issue_ledger.py` | cross-round issue lifecycle ledger: stable chapter/segment/source-hash slots, confirmed/unresolved/not_rereported/dismissed/fixed/still_failing/manual_edit statuses, observations and fix history; CLI prints a summary or filtered ledger |
| `review_book_v2.py` | whole-book or chapter-scoped review runner (glossary + story-bible terms in blocks, category/severity issues, evidence, reports, `--limit-blocks`); `--chapters` writes per-chapter reports under `translation/review/ch-NN` (a multi-chapter selection uses `ch-08-ch-09`) |
| `fix_review_issues.py` | apply actionable review categories at high/medium severity; deterministic glossary-variant violations bypass the severity gate; validates fixes against glossary forbidden variants and canonical targets; skips segments edited after review; `--dry-run` is plan-only; failures go to `work_temp/fix_review/manual_queue.md` |
| `glossary_from_review.py` | post-review glossary maintenance: read confirmed `terminology` issues from a review report, ask a low-effort model for alias/new/variant/ignore/unresolved decisions, validate them deterministically, write the series master, and sync book copies; `--dry-run` is model-only, unresolved decisions block writes unless `--allow-unresolved` |
| `align_glossary.py` | deterministic glossary coverage and canonical-target alignment: source proper-noun coverage audit with series `coverage_ignore`, forbidden-variant scan, canonical component check, variant discovery, optional source-scoped forbidden replacement, archive restore by index + source_hash |
| `glossary_align_ai.py` | pre-translation AI glossary alignment: deterministic missing candidates + low-effort model decisions (alias/new/ignore/unresolved), validated before writing series master and syncing books; global glossary untouched |
| `book_delivery.py` | auto-merge book glossary into the series master and sync the series; render full Markdown + HTML with deterministic chapter headings; split Markdown into `Part N` files (the limit counts translated Chinese characters, not source English characters; `greedy` by default: consecutive chapters in order, each Part filled up to but not over the limit; `per-chapter` via meta/`--split-mode` writes `Ch NN` files instead; a chapter that alone exceeds the limit is split at paragraph boundaries, the only allowed in-chapter split); `--chapters` delivers selected chapters as `<title> - Ch NN.md/.html` without writing the full-book files; `--parts` writes `<title> - Part N.md/.html` for every fully translated chapter (no full-book files) so an unfinished book can be delivered incrementally; `meta.json` `part_anchor` pins the first rewritable Part so already-delivered Parts keep their numbering and chapter sets; delivery rendering repairs repairable paragraph-structure mismatches from the source, and runs `verify_book` first with strict glossary coverage for series books; `--strict-translation-coverage` makes coverage suspects blocking |
| `verify_book.py` | deterministic delivery checks: completeness, paragraph structure vs source, names, English residue, glossary variants, canonical missing warnings, glossary coverage gate (`--strict-coverage`), translation coverage (`--strict-translation-coverage`), headings; quote-count mismatches are advisory `quote_structure` warnings; `--chapters` limits checks to selected chapters |
| `translation_coverage.py` | deterministic source-to-target coverage report: chapter median length ratio, sentence-density outliers, scene-separator/tail suspects; errors for extreme short targets, warnings for suspects; `chapters` limits the report to selected chapters |
| `review_blocks.py` | plan review blocks, JSON repair, recursive bisection, traces, call budget |
| `review_evidence.py` | verify review candidates with glossary context and deterministic confirmation when the anchor target hits a forbidden variant; arbitrate conflicts |
| `review_reports.py` | write review JSON/Markdown reports and PASS/FAIL summaries |

The v1 preview migration tools (`preview_migration.py`, `preview_pipeline.py`,
`review_preview.py`) are archived under `archive/v1/tools/`; v2 works go directly
from ingest to translation and review. v2 review artifacts live under
`translation/review/`.

## Vendored skills

The pipeline uses these MIT-licensed agent skills under `.pi/skills/`:

- `translate-book` — chunking, glossary scripts and merge/build helpers;
- `translation-polish-zh` — loaded at runtime for v2 polish in `轻改` mode; source-grounded translation polish, distilled from `HoraceLuBFA/en-zh-translation-polish`; the profile's `polish.md` is appended last as a highest-priority override;
- `fiction-humanizer-zh` — community fork by 歸藏 for restrained final-pass de-AI editing of native fiction; user-invoked and not used by the automated polish pipeline;
- `humanizer-zh` — reference only; not used by the automated pipeline.

See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).
