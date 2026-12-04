# Malfoid vs. Wenyi: feature comparison and adopted changes

This document compares the current `malfoid` translation workspace with the `wenyi`
project (`/home/guodz/wenyi/wenyi`), then records what was adopted and what was
deliberately left out. The goal is not to turn malfoid into a product; it is to make
malfoid a **Harry Potter fanfiction translation workbench** with Wenyi's strongest
quality mechanisms, while keeping the file-based, script-driven workflow.

## 1. Two different kinds of system

| | Malfoid | Wenyi |
|---|---|---|
| Product shape | A workspace of standalone Python scripts and files | A full translation product: core library, CLI, Web API/worker, Tauri desktop |
| State | The work directory is the state (`work_temp/`, `translation/`, JSON/Markdown) | CLI files + SQLite; Web PostgreSQL/Redis/Arq; Desktop SQLite; explicit storage interfaces |
| Input | AO3 HTML, FicHub HTML, chapter-numbered PDF | EPUB, DOCX, PDF (MinerU / BabelDOC), TXT, SRT, FB2, HTML |
| Output | Markdown + templated HTML, per-volume | HTML, EPUB (template-preserving), DOCX, PDF, bilingual editions, SRT |
| Model wiring | Direct OpenAI-compatible HTTP; env override; local pi model registry fallback | Provider registry, per-operation routing, retry layer, usage ledger |
| Extensibility | Edit a script / profile file | Domain services, storage adapters, API contract, UI |
| Tests | Small offline unit suite | Large suite across core/CLI/backend/API/desktop, architecture boundaries |
| Scope | One translator's fanfic workflow | General long-form translation for many users and languages |

Malfoid's advantage is **operational transparency**: every intermediate artifact is a
file, every stage is inspectable, and a rerun is a shell command. Wenyi's advantage is
**quality engineering**: whole-book understanding, resumable book state, evidence-based
review, conflict arbitration, and a much more rigorous review protocol.

## 2. Pipeline comparison

### 2.1 Prescan / book understanding

| | Malfoid before this change | Wenyi | Malfoid now |
|---|---|---|---|
| Chapter digest | Optional, one digest per chapter, no cache | Required for nonempty chapters, content-addressed, resumable | Resumable, keyed by source hash + prompt/profile version |
| Whole-book synopsis | Optional, built from digests | Built from digests + style analysis + glossary; cached by input fingerprint | Cached by digest/style/profile fingerprint |
| Style analysis | Style brief from samples + digests | Dedicated analyzer: genre, tone, narration, pacing, register, dialogue, rhetoric, character voices | Same, HP-specialised |
| Book-level reference | None | Style brief + synopsis injected as a stable prefix | New `story_bible.md`: canon divergence, character registry, timeline, secrets/reveals, status |
| Cache identity | None | `source_sha256`, digest version, policy fingerprint | `source_sha256`, prescan version, profile version, input hashes |
| Resume behavior | Exits if `prescan/` exists unless `--force` | Reuses verified artifacts, regenerates only missing/changed | Reuses verified artifacts; `--reuse-digests` migrates legacy digests |

### 2.2 Context construction

| | Malfoid before | Wenyi | Malfoid now |
|---|---|---|---|
| Style | Style brief (optional) | Style guide prefix | Style brief |
| Plot | Book synopsis + chapter digest | Book synopsis + chapter digest | Book synopsis + chapter digest |
| Book-level facts | None | Synopsis, glossary, analysis | HP story bible |
| Glossary | Chunk-relevant subset | Chunk-relevant subset | Same |
| Rolling context | Recent translated paragraphs, char-bounded | Recent translated paragraphs, token-bounded, contiguous suffix | Same (char-bounded) |
| Lookahead | First paragraph of next chunk | One following source paragraph | Same |
| Neighbours | 250–400 char excerpts | Evidence queries / annotations | Same |
| Annotations | None | Paragraph-specific annotation references | Not adopted |

### 2.3 Translation protocol

| | Malfoid | Wenyi |
|---|---|---|
| Unit | Whole Markdown chunk | Numbered paragraph array, one output per paragraph |
| Output contract | Markdown body | JSON `{"translations": [...]}` |
| Paragraph integrity | Post-hoc structural checks | Enforced by array length/order |
| Batch boundary | Chunk boundary, no mid-sentence handling | Explicit unfinished-syntax rule at batch boundaries |
| Precision | None | Optional multi-draft independent translation + synthesis |
| Glossary extraction | Human-curated JSON | Real-time extraction, evidence, conflicts, resolution |
| Resume | Skip chunks with output files | Batch checkpoints + chapter status |

**Adopted now:** profile rules, story bible, lookahead/rolling context, resumable prescan,
whole-book review. **Not adopted yet:** JSON paragraph protocol, precision drafts,
automatic glossary extraction.

### 2.4 Polish

| | Malfoid | Wenyi |
|---|---|---|
| Unit | Whole chunk | Numbered paragraph array |
| Context | Glossary only | Style, glossary, next source; can continue the translation conversation |
| Structural checks | Headings, blocks, length ratio, terms, forbidden names, English residue | Paragraph count/order contract |
| Intensity | light / refine / rewrite; delivery fixed to light | Single polishing stage |

Malfoid keeps its light-edit delivery policy (faithful, no added detail). It now composes
the HP profile into polish rules, so setting-specific constraints are not duplicated.

### 2.5 Review / proofreading

| | Malfoid before | Wenyi | Malfoid now |
|---|---|---|---|
| Unit | One chunk | Whole book, parallel blocks | One chunk + book-level aggregation |
| Context | Source, polished text, glossary, neighbours | Whole-book evidence index: glossary, term occurrences, segment context, book context | Story bible, digest, glossary, bounded cross-chapter occurrence evidence |
| Evidence | None | Agent loop requests evidence before deciding | Bounded evidence supplied up front |
| Candidates | None | Preliminary issues verified/dismissed | Program candidates (term drift, structure, forbidden names) verified/dismissed |
| Consistency | None | Cross-block term/pronoun/fixed-expression conflicts, arbitration | Conflict grouping across chunks |
| Revision | Report only | Shadow revisions, fixer, blind rechecks, autofix publication | Report only |
| Output | Per-chunk report + PASS/FAIL | Review run directory + autofix index | Per-chunk report + book summary + conflicts JSON |

**Adopted now:** cross-chapter review, evidence, candidate verification, conflict list.
**Not adopted:** multi-round evidence agent loop, shadow revision/fixer/autofix. Malfoid
keeps review advisory and leaves edits to the existing proofread-fix-check loop, which is
easier to audit with `git diff`.

### 2.6 Delivery

| | Malfoid | Wenyi |
|---|---|---|
| Markdown | Yes | Text writer |
| HTML | Templated HTML | HTML writer, bilingual support |
| EPUB | Optional (Calibre), not installed | Template-preserving EPUB |
| DOCX/PDF | No | Yes |
| Volumes | School-year volumes, one HTML+MD per volume | Book-level output |
| Synopsis | Cover/illustration synopsis per volume | — |

Malfoid's volume delivery is already better suited to multi-year HP fanfic than Wenyi's
book-level export. This was kept unchanged.

## 3. What was adopted

### 3.1 `profiles/hp-fanfic/` — one source of truth for HP rules

Previously HP rules were copy-pasted into `translate_chunk.py`, `polish_chunk.py` and
`proofread_chunk.py`, with drift risk. Now:

```
profiles/hp-fanfic/
├── manifest.json          profile id, version, file map, forbidden names, Draco contract
├── translation.md         official names, female Draco, canon divergence, timeline, reveals, spells
├── polish.md              setting-preserving light polish, character voice, intensity
├── proofread.md           HP-specific fidelity checks
├── prescan_digest.md      HP chapter digest sections
├── story_bible.md         HP story bible sections
└── book_review.md         cross-chapter continuity review rules
```

`tools/prompt_profile.py` resolves the profile (`MALFOID_PROFILE` → `meta.json` →
`hp-fanfic`) and composes the stage rules. All model tools use it.

### 3.2 Resumable prescan + HP story bible

`tools/build_prescan.py` now mirrors Wenyi's book-understanding cache identity:

- chapter digest: `source_sha256` + prescan version + profile version;
- style brief: digest set + samples + profile version;
- synopsis: digest set + profile version;
- story bible: digest set + style brief + glossary + profile version;
- content-addressed digest cache under `prescan/cache/`;
- rerun reuses verified artifacts; `--force` regenerates; `--reuse-digests` migrates
  legacy digests without re-calling the model.

The new `story_bible.md` is HP-specific and covers the things that actually break fanfic
translations across chapters: canon divergence/AU facts, character registry (gender, age,
house, blood status, forms of address), relationships, timeline, magic/terms, secrets and
who-knows-what, character status, whole-book arc, tone/rating warnings.

### 3.3 Context injection

`tools/make_prompt_ctx.py` now injects, in order: style brief → story bible → synopsis →
chapter digest → glossary → rolling translated context → next-chunk lookahead → neighbour
source. This is the Wenyi context order, with the HP story bible added between style and
plot.

### 3.4 Whole-book continuity review

`tools/review_book.py` adds the cross-chapter layer Wenyi has and malfoid lacked:

- program candidates: paragraph-count drift, forbidden names, bare male-form Draco, term
  drift;
- model review with story bible, chapter digest, relevant glossary and bounded
  cross-chapter occurrence evidence;
- candidate verification (model-confirmed issues survive; unconfirmed term drift is
  dropped; definite program checks survive even if the model fails);
- per-chunk reports, book summary, conflict list for human arbitration.

This complements, rather than replaces, `proofread_chunk.py`: proofread handles local
fidelity, review handles book-level continuity and drift.

### 3.5 Tests and docs

Offline tests cover profile loading, prescan helpers, deterministic review checks,
conflict grouping and report merging. `docs/pipeline.md`, `docs/tools.md`, `README.md`
and `AGENTS.md` now document the prescan, story bible, profile and continuity review.

## 4. What was deliberately not adopted

| Wenyi feature | Why not (yet) |
|---|---|
| Web/Desktop/API/DB architecture | Malfoid is deliberately file-based and script-driven; adding a service layer would hide artifacts and add operational weight |
| Automatic glossary extraction / evidence store | The project uses a human-curated glossary; automatic extraction risks conflicting with official names and the Draco contract |
| Multi-round evidence agent loop | Too much complexity and model budget for the current local model; bounded evidence + candidate verification captures most of the benefit |
| Shadow revision + autofix publication | Malfoid's proofread → minimal fix → re-check → fresh proofread loop is already auditable; autofix would blur authorship and make diffs harder to review |
| JSON paragraph protocol | A larger refactor of the existing Markdown chunk pipeline; current structural checks catch most damage. This is the highest-value future change |
| Precision multi-draft | Useful for critical passages, but expensive; could be added per-chunk later |
| EPUB/DOCX/PDF | Calibre is not installed; HTML+Markdown is the delivery contract |
| Bilingual editions | Not requested for this project |

## 5. Remaining gaps and suggested next steps

1. **Paragraph-level JSON protocol.** Translate/polish numbered paragraphs and validate
   array length/order. This is the biggest remaining robustness gap versus Wenyi, and
   would eliminate merged/split paragraph damage at the source. *Closed in v2:* batches
   already return an equal-length JSON array validated for count, order and non-empty
   targets; see §7 for the remaining gaps.
2. **Evidence agent loop.** Add bounded on-demand evidence queries for review, rather
   than supplying all evidence up front. Useful for very long books.
3. **Precision mode.** Optional independent drafts + synthesis for chapters where names,
   dates, spells or reveal timing are dense.
4. **Automatic glossary candidate extraction.** Not to replace the curated table, but to
   suggest new fanfic-specific names/aliases for human review.
5. **Review resume/cache.** The review currently reuses existing reports by filename;
   Wenyi keys reuse to content/config/glossary fingerprints. Add hashes so a changed
   chunk or glossary invalidates only affected reports.
6. **Usage ledger.** Wenyi records per-operation usage. Malfoid prints usage per call;
   a per-work JSON ledger would help cost tracking.

## 6. HP fanfic specialisation summary

Malfoid is now specialised around the failure modes of HP fanfiction translation:

- **Female Draco contract** (德拉科妮娅 / 德拉 / 德拉科妮娅·马尔福, 她, no 达西).
- **Official HP terminology** (mainland People's Literature names; no Taiwan names).
- **Canon divergence** (AU facts are preserved, not "corrected" to canon).
- **Timeline and age** (school year, dates, event order).
- **Secrets and reveal timing** (who knows what, and when).
- **Character status** (alive/dead, injured, house, blood status, allegiance).
- **Forms of address** (British school register, nicknames, honorifics).
- **Spells and magic terms** (official Chinese names; invented spells consistent).
- **Voice and intensity** (character-specific register; slurs and threats not softened).

The glossary remains human-curated, as before; the new layer supplies the book-level
facts and cross-chapter checks that a glossary alone cannot provide.

## 7. Reassessment against Wenyi v1.9.0 (2026-12-04)

The upstream project is `BigDawnGhost/wenyi`; this reassessment reads commit `9fc331b`
(v1.9.0, 2026-12-03). The old local checkout `/home/guodz/wenyi/wenyi` no longer exists.

### 7.1 New upstream mechanisms worth learning from

- **Term extraction from completed pairs.** After a body batch is saved, Wenyi extracts
  terms from the source/target pairs, checkpoints that extraction, and refreshes the
  glossary snapshot before the next pending batch. Uncertain mappings are deferred,
  alternate translations become conflicts for human resolution, and a manual decision
  is never overwritten by cached uncertainty
  (`steps/agents/glossary_extractor.py`, `pipeline/translate/glossary_notes.py`,
  `docs/development/pipeline.md#translation-checkpoints`).
- **Inference identity in cache keys.** Review, precision and terminology reuse bind
  content, policy, options and reachable inference identities; a model, endpoint or
  semantic prompt change invalidates cached work, while an unrelated route change does
  not. Invalid responses are failures, not negative caches
  (`docs/development/pipeline.md#cache-identity`).
- **Review shadow state and issue lifecycle.** Review mutates only a shadow overlay,
  blind re-review reads revised text without earlier issue descriptions, and issues that
  disappear are recorded as `not_rereported` rather than claimed fixed
  (`review/session.py`, `pipeline/review/review_workflow.py`).
- **Atomic publication.** State files publish through exclusive same-directory temporary
  files and atomic replacement; chapter completion commits through a publication journal
  (`docs/development/pipeline.md#storage-and-artifacts`).
- **Autofix publication guard.** A publication index records expected target hashes
  before writes; already-applied replacements are recognized and an unrelated manual
  edit becomes a conflict (`pipeline/autofix/autofix_publish.py`).

### 7.2 Audit of malfoid v2 against those mechanisms

| Area | Malfoid v2 today | Gap |
|---|---|---|
| Prescan profile rules | `prescan_book.py` uses hardcoded digest/style/synopsis/bible prompts | `profiles/hp-fanfic/prescan_digest.md` and `story_bible.md` are unused; the §14 claim that all model tools compose from the profile is false for prescan |
| Prescan cache identity | digest keyed by source hash only; style/synopsis/bible by digest-context hash | prompt, profile, model and effort changes silently reuse stale artifacts |
| Review cache identity | key = cache version + rules hash + glossary hash + block content | model, effort and max-tokens are not bound; after a model update, old block results are reused |
| State publication | `segment_state.save_chapter` and `book_state._write_json` write in place | a crash mid-write can corrupt chapter state; no journal |
| Review protocol | completion receipt, exact reviewed count, bounded bisection, evidence rounds, arbitration | already matches the upstream contract |
| Fix guard | review-time target comparison, issue hash for idempotence | already matches the upstream publication guard; no cross-round issue ledger |
| Paragraph protocol | equal-length JSON array with count/order/non-empty validation | §5 item 1 is closed; keep the document from repeating it |
| Glossary | curated tables + pre-translation AI alignment from source only | invented names that first appear mid-book are not extracted from completed pairs |

### 7.3 Priorities

Implemented 2026-12-04 (commit `899bed2`): cache identity, atomic state writes and
prescan profile injection.

1. **P0 — bind cache identity.** Add model, effort, prompt/profile version and digest
   policy to prescan and review cache keys. This is the cheapest correctness fix and
   matters immediately after a model change.
2. **P0 — atomic state writes.** Publish chapter, meta and glossary JSON through a
   same-directory temporary file plus `os.replace`.
3. **P0 — restore prescan profile injection.** Compose digest/style/synopsis/bible
   prompts from the active profile and include the profile version in the cache key.
4. **P1 — post-batch term candidates.** Extract new source/target term pairs after each
   batch, write proposals and conflicts, and feed the next batch; never overwrite a
   curated entry automatically.
5. **P1 — issue lifecycle ledger.** Track confirmed, fixed, not-rereported and still
   failing across review rounds so a later PASS cannot silently erase history.
6. **P2 — precision drafts** for reveal-dense chapters (three drafts plus synthesis),
   **numbered output filenames** instead of silent overwrite, and structured progress
   payloads for long runs.

Not adopted: the importable SDK, SQL/Web/Desktop storage, EPUB/DOCX/PDF writers and
format annotation alignment. Malfoid keeps its file-based, per-book workflow.


### 7.4 Next candidates after the P0 fixes

Implemented 2026-12-04: cross-process book/series locks on every entry point,
classified transport retries with backoff and a retry event log, a cross-round issue
lifecycle ledger, structured glossary metadata in translation/review/evidence prompts,
and recurring-glossary injection into the story bible with a glossary-bound cache
identity. The remaining candidates below are deferred until a concrete failure shows
they are worth the cost.

- **Cross-process book lock.** Atomic publication prevents torn files but not lost
  updates: two modifying runs can load the same chapter, write different targets and
  keep only the later write. Wenyi separates a run lock, short state locks, an events
  lock and an assembly lock (`storage/locks.py`). A single advisory book lock around
  translate/polish/fix/ingest/delivery would close the gap; per-file state locks can
  follow if needed.
- **Shared transient-error retry.** Wenyi classifies provider failures (408/409/429/5xx,
  connection and timeout classes, `x-should-retry`) in one retry layer with backoff and
  retry events; permanent transport errors are not retried (`llm/retrying.py`). Malfoid
  retries protocol failures per batch but lets transport errors abort the run. Adding
  classified retries with a retry event log would make unattended long runs survive
  endpoint hiccups.
- **Issue lifecycle ledger.** Record confirmed, fixed, not-rereported and still-failing
  across review rounds, including the blind recheck result, so a later PASS cannot
  erase history (`review/session.py`).
- **Autofix publication journal.** Persist the before/after chain, decisions and target
  hashes before writing, and treat an unrelated manual edit as a conflict rather than a
  silent skip (`pipeline/autofix/autofix_publish.py`). Malfoid already checks the
  review-time target and keeps an issue hash; the missing piece is the durable chain.
- **Glossary recurrence filter.** Wenyi injects only existing terms that occur at least
  twice in the source corpus, so one-off names do not consume extraction or translation
  context (`steps/agents/glossary_extractor.py`). The same filter could apply to batch
  glossary injection.
- **Precision drafts.** Three independent drafts plus one synthesis for reveal-dense
  chapters; expensive but optional (`pipeline/translate/precision.py`).
- **Numbered output filenames.** Wenyi publishes a numbered filename instead of
  overwriting an existing output unless overwrite is requested. Malfoid archives
  manually; numbered delivery files would make accidental overwrite impossible.
- **Structured progress events.** Wenyi emits JSON-serializable progress payloads with
  chapter/batch locators (`docs/development/pipeline.md#progress-callbacks`); Malfoid
  writes a final JSON summary and a progress JSONL, without a live structured stream.

Still not worth adopting: the importable SDK, SQL/Web/Desktop storage, EPUB/DOCX/PDF
writers, annotation alignment and the glossary fact journal. Their cost is tied to
multi-user or multi-format products that Malfoid does not need.
