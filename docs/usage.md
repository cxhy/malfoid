# 使用说明

按任务顺序操作。每个命令都在项目根目录运行，使用项目虚拟环境；参数语义和产物契约见
[流水线契约](pipeline.md)，脚本清单见[工具参考](tools.md)。

> v1 工具已归档，不再作为日常入口。内容目录（`works/`、`downloads/`、源文件）不入库。

## 0. 准备

```bash
uv sync --locked                 # 按 uv.lock 建 .venv
uv sync --locked --extra scrape  # 需要抓取工具时
```

模型端点按以下顺序解析：`MALFOID_BASE_URL`（+ `MALFOID_API_KEY`）→ `MALFOID_MODEL`
→ 本机 pi 模型注册表。当前工作区约定使用本机 pi 的本地模型；工具本身不绑定厂商。

```bash
export MALFOID_BASE_URL="http://127.0.0.1:8000/v1"
export MALFOID_API_KEY="..."
export MALFOID_MODEL="..."
```

开始并行任务（预扫描 digest、审查块）前先测并发：

```bash
.venv/bin/python tools/preflight_model.py
```

按实测推荐值设置 `--workers`，不要无条件开满；本地端点最多支持 4 路并发。

## 1. 原文转换

| 来源 | 命令 |
|---|---|
| AO3 HTML 导出 | `.venv/bin/python tools/ao3_convert.py <file>.html` |
| FicHub HTML | `.venv/bin/python tools/fic_convert.py <file>.html` |
| 按章编号 PDF | `.venv/bin/python tools/pdf_convert.py <file>.pdf --meta-from <ao3>.html --work-id <id>` |
| 按章编号 TXT 目录 | `.venv/bin/python tools/txt_convert.py "<source-dir>"` |
| malfoid.lol EPUB | `.venv/bin/python tools/epub_convert.py <file>.epub` |
| SpaceBattles 抓取文本 | `.venv/bin/python tools/sb_convert.py ...` |
| Wattpad 网页 | 见下方 |

Wattpad 只抓选定 part，缓存 HTML，请求间留延迟：

```bash
.venv/bin/python tools/wattpad_convert.py \
  --story-id <story-id> --book <book> --after-chapter <chapter> \
  --base "<existing-book.md>" --output "<combined.md>" \
  --cache-dir downloads/<series-id>/cache/<story-id> --delay 1.5
```

转换器输出 Markdown 和 `meta.json`。转换器会持有输出根的独占锁。

## 2. 下载快照

全量下载先放 `downloads/<series-id>/inbox/`，转换后建成不可变快照：

```bash
.venv/bin/python tools/download_snapshot.py \
  --series-root downloads/<series-id> \
  --source downloads/<series-id>/inbox/<download-file> \
  --derived downloads/<series-id>/inbox/<converted-file> \
  --converter <converter>
```

内容相同只记重复、不再建快照。`current.json` 指向最新快照，`ingested_snapshot` 只由成功接入推进。
原始件和派生件都保留哈希和章节表；后续更新优先用快照接入，不直接覆盖源文件。

## 3. 接入书

新建系列/书并接入一个或多个源文件（连续章号，标记完成）：

```bash
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book 1 --title-book "Book 1" \
  --source "<source-file-1>" "<source-file-2>"
```

要点：

- 范围标记（`Ch 1-4`、`Ch18-19-20`）会记录 `covered_chapters`。
- 独立 `---` 行接入为 `separator` 段，target 固定为 `---`。
- 长段落先按行、再按句切分，并记录 `source_start` / `source_end`。
- 源文未完结时保持 `source_complete: false`（新建时用 `--incomplete`）；预扫描要等完结后再跑。

作者只新增一章时，用 `--append` 追加，不动已接入章节：

```bash
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book 2 --title-book "Book 2" \
  --source downloads/<series-id>/ch16 --append
```

`--append` 只能配 `--source`。无章标记的源文件会补 `Chapter N` 并从现有最大章号续号；
章号冲突直接拒绝，失败后重跑是安全的。

已有书接入完整快照时用 `--snapshot`：

```bash
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book 2 --title-book "Book 2" \
  --snapshot downloads/<series-id>/snapshots/<timestamp>
```

接入前先比对章节表；快照会让已有章节缺失时默认拒绝，避免编号错位。`--allow-renumber`
仅用于排障。未变化段按 `source_hash` 携带译文，变化章节和旧交付归档到
`archive/<timestamp>/`，不删除。

## 4. 术语表

三层：全局 `glossary/hp.json`（tracked）、系列 `works/<series>/glossary.json`、书副本
`books/book-NN/work_temp/glossary.json`。翻译、审查和证据提示只注入当前批实际出现的术语。

常用命令：

```bash
# 同步全局 + 系列到书副本（修改类入口会自动做）
.venv/bin/python tools/sync_glossary.py works/<series>

# 书内新词回并系列主表（不回并全局表）
.venv/bin/python tools/sync_glossary.py works/<series> --merge-back

# 确定性覆盖审计：缺覆盖专名、forbidden 变体、canonical 缺失
.venv/bin/python tools/align_glossary.py works/<series>/books/book-NN --strict-coverage --min-count 3
.venv/bin/python tools/align_glossary.py works/<series>/books/book-NN --discover

# 翻译前 AI 对齐（模型判 alias/新词/忽略/未决，校验后写系列主表并同步书副本）
.venv/bin/python tools/glossary_align_ai.py works/<series>/books/book-NN --dry-run
.venv/bin/python tools/glossary_align_ai.py works/<series>/books/book-NN
```

未决或仍有覆盖缺口时，`translate_book_v2.py` 拒绝开始翻译。全局表不自动修改；
`export_glossary.py` 可导出人读版。

## 5. 预扫描

整本书源齐了再做。预扫描要求 `source_complete: true` 且所有章都有段落状态。

```bash
.venv/bin/python tools/prescan_book.py works/<series>/books/book-NN --workers 1
```

产物在 `work_temp/prescan/`：章节 digest、style brief、synopsis、book story bible，
并合并进系列 `story_bible.md`。digest 按内容哈希缓存，style/synopsis/bible 另绑定 profile、
规则和模型身份；改模型或改术语会失效。当前翻译 prompt 只消费 profile 规则、相关术语和
相邻章上下文；digest 和 synopsis 是参考材料，不强制注入。

## 6. 翻译 + 润色

```bash
.venv/bin/python tools/translate_book_v2.py works/<series>/books/book-01 --effort low
.venv/bin/python tools/translate_book_v2.py works/<series>/books/book-01 --max-seconds 3000
.venv/bin/python tools/translate_book_v2.py works/<series>/books/book-02 --chapters 8 --effort low
```

- 只翻未完成段，重跑同一命令即续跑。
- 按批落盘；`--max-seconds` 在批次间优雅退出。
- 润色默认接着跑，固定轻改；只改句子、节奏、对白和翻译腔，不改段落顺序和原文没有的细节。
- 协议失败重试 2 次后逐段回退；每段最终有 target 或记录 failure，不静默丢段。
- 大章反复失败时先降预算再降 effort：`--budget 600 --max-tokens 8192`。

## 7. 审查

```bash
.venv/bin/python tools/review_book_v2.py works/<series>/books/book-01 --effort none
.venv/bin/python tools/review_book_v2.py works/<series>/books/book-01 --chapters 8 --effort none
.venv/bin/python tools/review_book_v2.py works/<series>/books/book-01 --effort none --limit-blocks 1
```

- 默认按全书连续块审查；`--chapters` 只审选定章，报告写到 `translation/review/ch-NN`。
- `--limit-blocks 1` 写 smoke 报告，改 prompt/effort/profile 后先小样验证。
- 审查只出建议，不改正文；结构化 JSON 非法时才递归二分到单段。
- 证据核对会读术语表；命中 `forbidden_targets` 的 terminology 候选确定性确认。
- 审查范围与交付单元一致：按章交付审该章，按 Part 交付审该 Part 的章号集合，整本交付审全书。
  每次交付前至少跑一次对应范围审查。
- 默认 `--workers` 会先跑 preflight；high effort 下请求可能超过默认 900 秒，必要时设置
  `MALFOID_REVIEW_TIMEOUT`。

## 8. 按审查建议修复

```bash
.venv/bin/python tools/fix_review_issues.py works/<series>/books/book-01 --effort low
.venv/bin/python tools/fix_review_issues.py works/<series>/books/book-02 \
  --review-dir works/<series>/books/book-02/translation/review/ch-08 --effort low
```

只自动修复误译/漏译/增译/语义反转/一致性问题；风格建议跳过。确定性术语变体命中
`forbidden_targets` 时不受 low severity 限制。审查后手工改过的段会按审查时译文识别并跳过。
`--dry-run` 只出计划，不调模型。失败项进 `work_temp/fix_review/manual_queue.md`。

## 9. 审查术语回写术语表

```bash
.venv/bin/python tools/glossary_from_review.py works/<series>/books/book-01 \
  --review-dir works/<series>/books/book-01/translation/review/ch-01 --dry-run
.venv/bin/python tools/glossary_from_review.py works/<series>/books/book-01 \
  --review-dir works/<series>/books/book-01/translation/review/ch-01 --effort low
```

读取已确认的 terminology 问题，模型判 alias/new/variant/ignore/unresolved，确定性校验后写
系列主表并同步书副本；未决默认拒绝写入。

## 10. 中文流畅度

交付前必须做。先只读标定，确认检测不会把自然但不完美的中文当成缺陷，再写回。

```bash
# 标定：只读，不碰章节状态
.venv/bin/python tools/readability_calibrate.py works/<series>/books/book-01 \
  --chapters 1 --known-phrase "<已知别扭句子>" --controls 7 --effort medium

# 编辑：默认 dry-run，只出报告
.venv/bin/python tools/readability_pass.py works/<series>/books/book-01 --chapters 1 --effort medium

# 写回：逐窗过结构/长度/忠实度检查，失败回滚并备份
.venv/bin/python tools/readability_pass.py works/<series>/books/book-01 --chapters 1 --effort medium --apply
```

报告在 `work_temp/readability/`；`--apply` 前章节状态备份到 `archive/readability-<timestamp>/`。

## 11. 验证与交付

```bash
.venv/bin/python tools/verify_book.py works/<series>/books/book-02 --chapters 8 --strict-coverage
.venv/bin/python tools/book_delivery.py works/<series>/books/book-01 \
  --title "<book-title>" --author "<author>"
```

交付模式：

```bash
# 完整书：<title>.md/.html；超限再写 <title> - Part N.md
.venv/bin/python tools/book_delivery.py works/<series>/books/book-01 \
  --title "<book-title>" --author "<author>"

# 未完结长书按 Part 增量交付：只渲染已完整翻译的章节，不写未完成的全书文件
.venv/bin/python tools/book_delivery.py works/<series>/books/book-02 --parts \
  --title "<book-title>" --author "<author>"

# 按章交付：每章写 <title> - Ch NN.md/.html
.venv/bin/python tools/book_delivery.py works/<series>/books/book-02 --chapters 8 \
  --title "<book-title>" --author "<author>"
```

交付前自动做三件事：把书内新词回并系列主表并同步全系列、跑 `verify_book.py`、按段落状态
渲染 Markdown 并用 `build_html.py` + 模板生成 HTML。有 error 或术语冲突时不交付；
`--skip-verify` 和 `--allow-glossary-conflicts` 仅用于排障。

分卷上限按中文译文字符计，不按源文英文字符；按章节边界切，每 Part 尽量接近但不超
90,000 字符。只有单章译文本身超过上限时才在章内按段落边界拆分。已交付 Part 的边界由
`meta.json` 的 `part_anchor` 固定，后续新增章节不会改变前面的 Part。

## 12. 进度

```bash
.venv/bin/python tools/book_progress.py works/<series>/books/book-01
.venv/bin/python tools/book_progress.py works/<series>/books/book-01 --write
```

进度从章节状态和交付产物派生；`--write` 只写 `work_temp/progress.json`，不要手工维护第二份状态。

## 13. 并发、重试与排障

**锁**：翻译、润色、修复、流畅度 `--apply`、交付、接入、术语合并/对齐和转换器持独占锁；
审查、检查、导出持共享锁。锁被占用默认立即失败并打印持有者记录；用 `--lock-wait` 或
`MALFOID_LOCK_WAIT` 等待。进程退出后残留锁文件不影响 `flock`。

**传输重试**：408/409/429/5xx、超时和连接错误做有界退避重试并写 `work_temp/retry.jsonl`；
400/401/403/404/422、证书错误和非法 JSON 立即失败。preflight 不重试。

**常见问题**：

| 现象 | 先查 |
|---|---|
| 命令立即失败并提示锁占用 | 是否有其他运行中的入口；必要时加 `--lock-wait` |
| 翻译/润色批量协议失败 | 降低 `--budget`、限制 `--max-tokens`；仍失败再降 effort |
| 审查请求超时 | 提高 `MALFOID_REVIEW_TIMEOUT`；确认 preflight 推荐值 |
| 模型空输出/截断 | 先切小批次；只在最小单元降 effort；最后才考虑提高 `--max-tokens` |
| 翻译拒绝开始 | 术语覆盖缺口；跑 `glossary_align_ai.py` / `align_glossary.py --discover` |
| 交付被拒绝 | 先看 `verify_book.py` 的 error；术语冲突需先在系列主表处理 |
| 段落结构 warning | 交付渲染会修复可修复项；不可修复才报 error |
| 引号结构 warning | 跨段对话允许未闭合引号；warning 不阻断交付，按审查和人工判断处理 |

**原文更新**：不要手工改 `source/chapters/`。走“全量下载 → 快照 → `--snapshot` 接入”，
未变化段按哈希保留译文，变化章节归档。只新增一章时用 `--append`，然后只对该章翻译、审查、
修复和交付。

**v1 作品**：保持原样，不迁移。需要对照时看 `archive/v1/docs/pipeline-v1.md` 和
`archive/v1/tools/`。

## 14. 命令速查

| 阶段 | 工具 | 主要产物 |
|---|---|---|
| 转换 | `ao3_convert.py` / `fic_convert.py` / `pdf_convert.py` / `txt_convert.py` / `epub_convert.py` / `sb_convert.py` | Markdown + `meta.json` |
| 快照 | `download_snapshot.py` | `snapshots/<ts>/` + manifest |
| 接入 | `ingest_book_v2.py` | `source/chapters/ch-NN.json` |
| 术语审计 | `align_glossary.py` / `glossary_align_ai.py` | 覆盖报告 / 校验后的系列术语 |
| 预扫描 | `prescan_book.py` | `work_temp/prescan/` + 系列 bible |
| 翻译 + 润色 | `translate_book_v2.py` | 段落 `target` |
| 重新润色 | `repolish_book_v2.py` | 改写后的 target + 备份 |
| 审查 | `review_book_v2.py` | `translation/review/` |
| 修复 | `fix_review_issues.py` | 修正后的 target + manual queue |
| 术语回写 | `glossary_from_review.py` | 系列术语/别名/禁用变体 |
| 流畅度标定 | `readability_calibrate.py` | `work_temp/readability/calibration/` |
| 流畅度编辑 | `readability_pass.py` | `work_temp/readability/pass/ch-NN/` |
| 验证 | `verify_book.py` | 机器可读报告 |
| 交付 | `book_delivery.py` | Markdown + HTML（+ Part/Ch） |
| 进度 | `book_progress.py` | `work_temp/progress.json` |

更多参数用 `--help` 查看；产物字段和校验规则以[流水线契约](pipeline.md)为准。
