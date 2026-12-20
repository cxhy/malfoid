# malfoid

**本地优先、以文件为状态的长篇同人翻译工作台。**

[简体中文](README.md) · [English](README.en.md)

[![Tests](https://github.com/cxhy/malfoid/actions/workflows/tests.yml/badge.svg)](https://github.com/cxhy/malfoid/actions/workflows/tests.yml)
[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)
[![Python 3.11 | 3.13](https://img.shields.io/badge/python-3.11%20%7C%203.13-blue.svg)](pyproject.toml)

malfoid 把 AO3、FicHub、PDF、TXT、EPUB 和 Wattpad 原文接入成章节对齐的 Markdown 与段落级
状态，按术语表翻译和润色，在独立上下文中审查，再做中文流畅度检查和交付验证，最后生成
Markdown 与模板化 HTML。所有中间产物都是文件，可以检查、diff、归档和续跑；没有数据库和
常驻服务。

> **状态：** 当前只使用 v2 流程。v1 工具已归档到 `archive/v1/tools/`，不再用于日常翻译。

## 目录

- [它能做什么](#它能做什么)
- [支持的来源](#支持的来源)
- [安装](#安装)
- [配置](#配置)
- [快速开始](#快速开始)
- [交付](#交付)
- [质量门禁](#质量门禁)
- [仓库布局](#仓库布局)
- [开发](#开发)
- [贡献](#贡献)
- [免责声明](#免责声明)
- [许可](#许可)
- [致谢](#致谢)

## 它能做什么

长篇同人翻译的难点不在“翻一句”，而在几十万字里保持术语、称谓、时间线和伏笔不漂移，
并且每次中断后还能从断点继续。malfoid 把这些当作工程问题处理：

- **段落级状态**：每章记录每段的 `index`、`source`、`source_hash` 和 `target`；中断后从
  最后保存的批次续跑。
- **术语先行**：全局表、系列主表和书副本三层；翻译前审计原文专名覆盖，缺口未决则拒绝开始。
- **独立审查**：审查上下文同时读原文和译文，输出带证据、类别和严重度的结构化问题，不改正文。
- **确定性检查**：术语变体、英文残留、段落结构、章标题和译文覆盖率由脚本检查。
- **不可变原文快照**：未变化段按 `source_hash` 携带译文；变化章节和旧交付归档，不删除。
- **增量交付**：未完结长书可按 Part 或按章交付，不写未完成的全书文件。

仓库只放工具、profile、测试和文档；原文、译文和生成书籍默认不入库。

## 支持的来源

| 来源 | 转换器 |
|---|---|
| AO3 HTML 导出 | `tools/ao3_convert.py` |
| FicHub HTML 导出 | `tools/fic_convert.py` |
| 按章编号 PDF | `tools/pdf_convert.py` |
| 按章编号 TXT | `tools/txt_convert.py` |
| malfoid.lol EPUB | `tools/epub_convert.py` |
| SpaceBattles 抓取文本 | `tools/sb_convert.py` |
| Wattpad 网页 | `tools/wattpad_convert.py` |

## 安装

前置：[uv](https://docs.astral.sh/uv/)、Python 3.13（`.python-version` 固定）和 Pandoc
（由 `pypandoc-binary` 安装）。CI 矩阵也覆盖 Python 3.11。

```bash
git clone https://github.com/cxhy/malfoid.git
cd malfoid
uv sync --locked
uv sync --locked --extra scrape   # 可选：抓取工具
```

## 配置

调模型的工具按以下顺序解析 OpenAI 兼容端点：`MALFOID_BASE_URL` → `MALFOID_MODEL` →
本机 pi 模型注册表。流水线不绑定厂商。

| 变量 | 用途 | 默认 |
|---|---|---|
| `MALFOID_BASE_URL` | OpenAI 兼容端点 | 本机 pi 注册表 |
| `MALFOID_API_KEY` | 端点密钥（如需） | — |
| `MALFOID_MODEL` | 模型名覆盖 | 注册表模型 |
| `MALFOID_TIMEOUT` | 翻译/润色单次超时 | 900 秒 |
| `MALFOID_REVIEW_TIMEOUT` | 审查单次超时 | 900 秒 |
| `MALFOID_PROFILE` | 翻译 profile id | `hp-fanfic` |
| `MALFOID_LOCK_WAIT` | 锁被占用时等待 | 立即失败 |

effort 默认：翻译/润色 `low`，审查 `none`，预扫描 `none`，审查后修复 `low`，流畅度
`medium`。并行阶段前先跑 `tools/preflight_model.py`；本地端点最多支持 4 路并发。

## 快速开始

逐命令的操作手册见 [docs/usage.md](docs/usage.md)。最小闭环：

```bash
# 0. 转换下载并建成不可变快照
.venv/bin/python tools/ao3_convert.py downloads/<series>/inbox/<file>.html
.venv/bin/python tools/download_snapshot.py --series-root downloads/<series> \
  --source downloads/<series>/inbox/<file>.html \
  --derived downloads/<series>/inbox/<file>.md --converter ao3_convert

# 1. 建系列/书并接入章节状态
.venv/bin/python tools/ingest_book_v2.py --series-root works/<series-id>-<slug> \
  --series-id <series-id> --title "<series-title>" --author "<author>" \
  --book 1 --title-book "Book 1" --source downloads/<series>/inbox/<file>.md

# 2. 术语对齐、预扫描、翻译和润色
.venv/bin/python tools/glossary_align_ai.py works/<series-id>-<slug>/books/book-01
.venv/bin/python tools/prescan_book.py works/<series-id>-<slug>/books/book-01 --workers 1
.venv/bin/python tools/translate_book_v2.py works/<series-id>-<slug>/books/book-01 --effort low

# 3. 审查、修复、流畅度、验证和交付
.venv/bin/python tools/review_book_v2.py works/<series-id>-<slug>/books/book-01 --effort none
.venv/bin/python tools/fix_review_issues.py works/<series-id>-<slug>/books/book-01 --effort low
.venv/bin/python tools/readability_pass.py works/<series-id>-<slug>/books/book-01 \
  --chapters 1 --effort medium --apply
.venv/bin/python tools/verify_book.py works/<series-id>-<slug>/books/book-01 --strict-coverage
.venv/bin/python tools/book_delivery.py works/<series-id>-<slug>/books/book-01 \
  --title "<book-title>" --author "<author>"
```

预扫描要求源文完整（`source_complete: true`）。未完结的书先按章翻译和审查，再用 `--parts`
或 `--chapters` 交付。

审查范围必须和交付单元一致：按章交付审该章，按 Part 交付审该 Part 的章号集合，整本交付审
全书。每次交付前至少跑一次对应范围审查。

## 交付

- **整本**：`translation/<title>.md` + `<title>.html`。中文译文超过 90,000 字符时，再按章
  边界写 `<title> - Part N.md`。
- **增量 Part**：`--parts` 只为已完整翻译的章节写 Part 文件，不写未完成的全书文件。已交付
  Part 的边界由 `meta.json` 的 `part_anchor` 固定，后续新增章节不会改变前面的 Part。
- **按章**：`--chapters N` 写 `<title> - Ch NN.md` + `.html`。

HTML 必须走 `tools/build_html.py` 和自带模板，不用裸 Pandoc。交付前自动把书内新词回并
系列主表、同步全系列并跑 `verify_book.py`；有阻断 error 或术语冲突时拒绝交付。

## 质量门禁

- **翻译前**：原文专名覆盖审计；未决缺口阻止开始翻译。
- **翻译**：等长批协议，失败重试后逐段回退；每段最终有 target 或记录 failure。
- **审查**：结构化问题带证据；证据核对读术语表；审查只写报告。
- **修复**：只自动修忠实度和一致性问题；风格建议留人工判断。
- **流畅度**：只读标定后做源文对照的最小编辑，逐窗过结构、长度和忠实度校验；交付前必做。
- **交付**：确定性检查完整性、段落结构、称谓、英文残留、术语变体、章标题和覆盖率。
- **并发**：修改类入口持独占锁；审查/检查/导出持共享锁；瞬时传输错误有界退避重试。

## 仓库布局

```text
glossary/hp.json                 全局术语表（tracked；HP 正典 + 马尔福规则）
works/<series-id>-<slug>/        系列根（内容目录，git-ignored）
├── series.json                  系列元数据和书顺序
├── glossary.json                系列主表
├── story_bible.md               系列级设定
└── books/book-NN/               一本书一个子 work
    ├── meta.json                书元数据、章节表、source_complete
    ├── source/chapters/ch-NN.json   段落状态
    ├── work_temp/               术语副本、预扫描/审查缓存、运行统计
    ├── translation/             交付文件 + 审查报告
    └── archive/<timestamp>/     被替换的状态和交付
downloads/<series-id>/           inbox + 不可变快照 + current.json
tools/                           转换器、流水线驱动、检查与交付
profiles/                        翻译 profile（HP 同人规则）
tests/                           离线单元测试
.pi/skills/                      流水线运行时加载的 agent skills（MIT）
```

## 开发

```bash
uv run --locked ruff check tools tests
uv run --locked ruff format --check tools tests
uv run --locked pytest
uv run --locked pre-commit install   # 可选
```

测试默认离线；需要模型端点或网络的用例标记为 `network`，不在默认套件里。详见
[CONTRIBUTING.md](CONTRIBUTING.md)。

## 贡献

欢迎 issue 和 pull request。改动尽量小且可审计；改 prompt 或质量阈值时说明改动前后的效果，
并跑 lint 和测试。不要把原文或生成书籍提交进仓库。

## 免责声明

malfoid 只翻译你有权翻译的作品：公有领域文本、获得许可的作品，或适用法律允许的其他使用。
原文、译文和生成书籍默认不进入 Git。

## 许可

本项目采用 [MITNC-1.0（MIT + NO CLAUDE）](LICENSE)，即在 MIT 条款基础上排除 Anthropic, PBC（含 Claude、Claude Code 等）及其关联方。该协议属于 source-available，并非 OSI 批准的开源协议。

`.pi/skills/` 下的 vendored skills 保留各自的上游 MIT 许可，见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 致谢

- `translation-polish-zh`（提炼自 `HoraceLuBFA/en-zh-translation-polish`）用于对照原文的
  中文润色。
- `translate-book` 用于切块和合并辅助。
- `humanizer-zh` 与 `fiction-humanizer-zh` 作为参考/可选终稿编辑。
- `wenyi` 项目中适合文件式工作流的质量机制；见 [docs/wenyi-comparison.md](docs/wenyi-comparison.md)。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/usage.md](docs/usage.md) | 按任务的操作手册 |
| [docs/pipeline.md](docs/pipeline.md) | 流水线契约、产物布局和门禁 |
| [docs/tools.md](docs/tools.md) | 工具参考 |
| [docs/progress.md](docs/progress.md) | 各作品的进度与审查/修复记录 |
| [GLOSSARY.md](GLOSSARY.md) | 本仓库的领域术语 |
| [AGENTS.md](AGENTS.md) | 工作区规则和阶段约定 |
