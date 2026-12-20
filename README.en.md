# malfoid

**A local-first, file-based translation workbench for long-form fanfiction.**

[简体中文](README.md) · [English](README.en.md)

> This is a secondary English translation. The Chinese [README.md](README.md) is the
> primary document, and the detailed operations runbook is
> [docs/usage.md](docs/usage.md) (Chinese).

[![Tests](https://github.com/cxhy/malfoid/actions/workflows/tests.yml/badge.svg)](https://github.com/cxhy/malfoid/actions/workflows/tests.yml)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)
[![Python 3.11 | 3.13](https://img.shields.io/badge/python-3.11%20%7C%203.13-blue.svg)](pyproject.toml)

Malfoid turns AO3, FicHub, PDF, TXT, EPUB and Wattpad sources into chapter-aligned
Markdown and segment-level state, translates and polishes them with a glossary-first
workflow, reviews the result in a separate context, checks Chinese fluency, and renders
Markdown plus templated HTML. Every intermediate artifact is a file you can inspect,
diff, archive and resume from. There is no database and no daemon.

> **Status:** the v2 pipeline is active. v1 tools are archived under
> `archive/v1/tools/` and are no longer used for daily work.

## Contents

- [What it does](#what-it-does)
- [Supported sources](#supported-sources)
- [Installation](#installation)
- [Configuration](#configuration)
- [Quick start](#quick-start)
- [Delivery](#delivery)
- [Quality gates](#quality-gates)
- [Repository layout](#repository-layout)
- [Development](#development)
- [Contributing](#contributing)
- [Disclaimer](#disclaimer)
- [License](#license)
- [Acknowledgements](#acknowledgements)

## What it does

Long fanfiction breaks translation pipelines in specific ways: names and pronouns drift
across hundreds of thousands of words, timeline and reveal order get lost, a run dies
mid-chapter and cannot resume, and source updates renumber chapters. Malfoid treats those
as engineering problems:

- **Segment-level state.** Each chapter stores `index`, `source`, `source_hash` and
  `target` per paragraph. Interrupted runs resume from the last saved batch.
- **Glossary-first translation.** A tracked global table, a series master and a book
  working copy; source proper nouns are audited before translation starts.
- **Separate review context.** Review reads source and target independently, returns
  structured issues with evidence, severity and category, and never edits text.
- **Deterministic checks.** Glossary variants, English residue, paragraph structure,
  headings and translation coverage are checked by scripts, not by vibes.
- **Immutable source snapshots.** Unchanged segments carry translations by source hash;
  changed chapters and stale deliveries are archived, never deleted.
- **Incremental delivery.** Unfinished long books can be delivered Part by Part or
  chapter by chapter without writing a fake full-book file.

The repository ships tooling, profiles, tests and documentation. Source texts,
translations and generated books are git-ignored.

## Supported sources

| Source | Converter |
|---|---|
| AO3 HTML export | `tools/ao3_convert.py` |
| FicHub HTML export | `tools/fic_convert.py` |
| Chapter-numbered PDF | `tools/pdf_convert.py` |
| Chapter-numbered TXT | `tools/txt_convert.py` |
| malfoid.lol EPUB | `tools/epub_convert.py` |
| SpaceBattles scrape | `tools/sb_convert.py` |
| Wattpad story page | `tools/wattpad_convert.py` |

## Installation

Requirements: [uv](https://docs.astral.sh/uv/), Python 3.13 (pinned in `.python-version`)
and Pandoc (installed by `pypandoc-binary`). The CI matrix also covers Python 3.11.

```bash
git clone https://github.com/cxhy/malfoid.git
cd malfoid
uv sync --locked
uv sync --locked --extra scrape   # optional: source-fetching tools
```

## Configuration

Model-calling tools resolve an OpenAI-compatible chat-completions endpoint in this
order: `MALFOID_BASE_URL` → `MALFOID_MODEL` → the local pi model registry. The pipeline
does not hard-code a vendor.

| Variable | Purpose | Default |
|---|---|---|
| `MALFOID_BASE_URL` | OpenAI-compatible endpoint | local pi registry |
| `MALFOID_API_KEY` | endpoint key, if required | — |
| `MALFOID_MODEL` | model name override | registry model |
| `MALFOID_TIMEOUT` | translation/polish per-call timeout | 900 s |
| `MALFOID_REVIEW_TIMEOUT` | review per-call timeout | 900 s |
| `MALFOID_PROFILE` | translation profile id | `hp-fanfic` |
| `MALFOID_LOCK_WAIT` | wait for a busy lock | fail immediately |

Effort defaults: translation/polish `low`, review `none`, prescan `none`, post-review fix
`low`, readability `medium`. Run `tools/preflight_model.py` before parallel stages; the
local endpoint supports at most four concurrent requests.

## Quick start

A full command-by-command runbook is in [docs/usage.md](docs/usage.md) (Chinese). The
minimal closed loop:

```bash
# 0. Convert a download and make it an immutable snapshot
.venv/bin/python tools/ao3_convert.py downloads/<series>/inbox/<file>.html
.venv/bin/python tools/download_snapshot.py --series-root downloads/<series> \
  --source downloads/<series>/inbox/<file>.html \
  --derived downloads/<series>/inbox/<file>.md --converter ao3_convert

# 1. Create the series/book and ingest chapter state
.venv/bin/python tools/ingest_book_v2.py --series-root works/<series-id>-<slug> \
  --series-id <series-id> --title "<series-title>" --author "<author>" \
  --book 1 --title-book "Book 1" --source downloads/<series>/inbox/<file>.md

# 2. Align terminology, prescan, translate and polish
.venv/bin/python tools/glossary_align_ai.py works/<series-id>-<slug>/books/book-01
.venv/bin/python tools/prescan_book.py works/<series-id>-<slug>/books/book-01 --workers 1
.venv/bin/python tools/translate_book_v2.py works/<series-id>-<slug>/books/book-01 --effort low

# 3. Review, fix, fluency pass, verify and deliver
.venv/bin/python tools/review_book_v2.py works/<series-id>-<slug>/books/book-01 --effort none
.venv/bin/python tools/fix_review_issues.py works/<series-id>-<slug>/books/book-01 --effort low
.venv/bin/python tools/readability_pass.py works/<series-id>-<slug>/books/book-01 \
  --chapters 1 --effort medium --apply
.venv/bin/python tools/verify_book.py works/<series-id>-<slug>/books/book-01 --strict-coverage
.venv/bin/python tools/book_delivery.py works/<series-id>-<slug>/books/book-01 \
  --title "<book-title>" --author "<author>"
```

Prescan requires a complete source (`source_complete: true`). For an unfinished book,
translate and review chapter by chapter first and deliver with `--parts` or `--chapters`.

Review scope must match the delivery unit: a chapter delivery is reviewed chapter-scoped,
a Part delivery over that Part's chapter set, and a full-book delivery book-wide. Every
delivery needs at least one review round at its own scope.

## Delivery

- **Full book:** `translation/<title>.md` + `<title>.html`. Markdown over 90,000
  translated Chinese characters is also split into `<title> - Part N.md` at chapter
  boundaries.
- **Incremental Parts:** `--parts` writes Part files for fully translated chapters and
  never writes an unfinished full-book file. Delivered Part boundaries are pinned by
  `part_anchor` in `meta.json`, so later chapters do not renumber earlier Parts.
- **Per chapter:** `--chapters N` writes `<title> - Ch NN.md` + `.html`.

HTML is always built through `tools/build_html.py` and the bundled template, not bare
Pandoc. Delivery first merges book-local glossary terms into the series master, syncs the
series, and runs `verify_book.py`; blocking errors or glossary conflicts refuse delivery.

## Quality gates

- **Pre-translation:** source proper-noun coverage audit; unresolved gaps block translation.
- **Translation:** equal-length batch protocol, retry, then per-segment fallback; a segment
  ends with a target or a recorded failure.
- **Review:** structured issues with evidence; evidence checks read the glossary; review
  only writes reports.
- **Fix:** only fidelity and consistency categories are auto-fixed; style stays human.
- **Fluency:** read-only calibration, then a source-aware minimal-edit pass with structure,
  length and fidelity checks; mandatory before delivery.
- **Delivery:** deterministic verification of completeness, structure, names, English
  residue, glossary variants, headings and coverage.
- **Concurrency:** modifying runs hold exclusive locks; review/check/export hold shared
  locks; transient transport errors retry with bounded backoff.

## Repository layout

```text
glossary/hp.json                  tracked global glossary (HP canon + Malfoy rule)
works/<series-id>-<slug>/         series root (content, git-ignored)
├── series.json                   series metadata and book order
├── glossary.json                 series master glossary
├── story_bible.md                series-level reference
└── books/book-NN/                one book per sub-work
    ├── meta.json                 book metadata, chapters, source_complete
    ├── source/chapters/ch-NN.json   segment state
    ├── work_temp/                glossary copy, prescan/review caches, run stats
    ├── translation/              delivery files + review reports
    └── archive/<timestamp>/      superseded state and deliveries
downloads/<series-id>/            inbox + immutable snapshots + current.json
tools/                            converters, pipeline drivers, QA and delivery
profiles/                         translation profiles (HP fanfic rules)
tests/                            offline unit tests
.pi/skills/                       vendored agent skills (MIT)
```

## Development

```bash
uv run --locked ruff check tools tests
uv run --locked ruff format --check tools tests
uv run --locked pytest
uv run --locked pre-commit install   # optional
```

Tests are offline by default; cases that need a model endpoint or network are marked
`network` and excluded from the default suite. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Contributing

Issues and pull requests are welcome. Please keep changes small and auditable, describe
the before/after effect of prompt or threshold changes, and run lint and tests. Do not
commit source texts or generated books.

## Disclaimer

Malfoid translates works you have the right to translate: public-domain texts, suitably
licensed works, or uses otherwise permitted by applicable law. Source texts,
translations and generated books stay out of Git by default.

## License

This project is licensed under [MITNC-1.0 (MIT + NO CLAUDE)](LICENSE), MIT-style terms excluding Anthropic, PBC (including Claude, Claude Code, and affiliates). It is source-available, not an OSI-approved open-source license.

Vendored skills under `.pi/skills/` retain their upstream MIT licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Acknowledgements

- `translation-polish-zh` (distilled from `HoraceLuBFA/en-zh-translation-polish`) for
  source-grounded Chinese polish.
- `translate-book` for chunking and merge helpers.
- `humanizer-zh` and `fiction-humanizer-zh` as reference/optional final-pass editors.
- The `wenyi` project for quality mechanisms adopted where they fit a file-based
  workflow; see [docs/wenyi-comparison.md](docs/wenyi-comparison.md).

## Documentation

| Document | Contents |
|---|---|
| [docs/usage.md](docs/usage.md) | task-by-task operations runbook (Chinese) |
| [docs/pipeline.md](docs/pipeline.md) | pipeline contract, artifact layout, gates |
| [docs/tools.md](docs/tools.md) | tool reference |
| [docs/progress.md](docs/progress.md) | per-work progress and review/fix history |
| [GLOSSARY.md](GLOSSARY.md) | domain terms used by this repository |
| [AGENTS.md](AGENTS.md) | workspace rules and stage conventions |
