# malfoid — AO3 性转马尔福同人翻译工作区

源文本是 AO3 / FicHub / PDF / Wattpad 上的 Draco Malfoy 性转同人，目标语言中文，交付 Markdown + HTML。所有状态都在工作目录里，仓库只放工具、规则和文档。

**当前只使用 v2 流程。** v1 工具已归档到 `archive/v1/tools/`，不再作为日常入口；v1 作品保持原样，不迁移。

## 目录约定

```text
glossary/hp.json                   # 全局术语表（原著正典 + 马尔福统一规则；tracked）
works/<series-id>-<slug>/          # 一个系列一个根目录
├── series.json                    # 系列标题、作者、书列表、顺序、状态
├── glossary.json                  # 系列主表（全局基线 + 本系列补充/覆盖）
├── story_bible.md                 # 系列级设定（每本书完成后合并）
└── books/book-NN/                 # 一本书一个子 work，翻译任务的执行粒度
    ├── meta.json
    ├── source/chapters/ch-NN.json # 段落状态（index/source/source_hash/target）
    ├── work_temp/                 # 术语副本、预扫描缓存
    └── translation/
        ├── <Title>.md / .html     # 完整 Markdown + 单份 HTML
        └── <Title> - Part N.md    # 按章顺序装填，每 Part 尽量接近但不超 90,000 中文译文字符（per-chapter 模式写 Ch NN；仅单章译文超限时才切章内）
                                   # 未完结长书用 --parts 按 Part 增量交付
        └── review/                # 结构化审查报告 + 汇总
```

内容目录（`works/`、`downloads/`、源文件）git-ignored；全局术语表 `glossary/hp.json` 入库，修改需单独审阅。

## 翻译流程（v2）

0. **下载快照**：全量下载先放到 `downloads/<series-id>/inbox/`，用转换器生成 Markdown（Wattpad 网页用 `wattpad_convert.py` 按需抓取并缓存），再用 `download_snapshot.py` 把原始件和派生件建成不可变快照（`snapshots/<时间戳>/raw` + `derived` + `manifest.json`）；内容相同只记重复、不再建快照。`current.json` 指向最新快照，`ingested_snapshot` 只由成功接入推进。
1. **建系列/书 + 接入**：`ingest_book_v2.py` 创建系列根、书子 work，把多个源文件接成连续章号，写 `source/chapters/ch-NN.json`，并设置 `source_complete`；增量更新用 `--snapshot` 接入完整快照，先比对章节表，已有章节缺失时默认拒绝，避免编号错位。范围标记（如 `Ch 1-4`、`Ch18-19-20`）会记录 `covered_chapters`。独立 `---` 行按场景边界接入为 `separator` 段（target 固定为 `---`），长段落先按行、再按句切分，并记录 `source_start`/`source_end`。
2. **术语表**：三层——全局表（`glossary/hp.json`，只收原著 HP 正典译名和性转马尔福统一规则）、系列主表（本系列所有书共用，可补系列特有词，覆盖正典须标 `override_global`）、书副本（全局 + 系列 + 本书本地补充）。书内新词先写副本，交付前用 `sync_glossary.py --merge-back` 回并系列主表，不回并全局表；翻译时只注入当前批实际出现的术语。
3. **预扫描**：整本书源齐了再做；`prescan_book.py` 按章并行（默认 2），生成 digest、style brief、synopsis、book story bible，并合并进系列 bible。
4. **翻译**：`translate_book_v2.py` 先做 AI 术语对齐（系列书默认；low effort；覆盖缺口先由模型提出 alias/新词/忽略/未决，确定性校验后写入系列主表并同步书副本，未决或仍有缺口则拒绝开始翻译），再按 token 预算打包，等长 JSON 数组，校验数量/完整/非空；协议失败重试 2 次，最后逐段回退，不静默丢段。
5. **润色**：翻译入口默认接着润色，固定轻改；加载 `translation-polish-zh` skill 的轻改模式（只取对照原文润色的部分，不含翻译流程），项目 `polish.md` 作为最高优先级覆盖；只改句子、节奏、对白和翻译腔，段落顺序不变，不新增原文没有的动作、感官细节或心理活动。润色的硬约束只保留段落分隔符和场景分隔符；段首/段尾引号变化作为 warning 放行，交给审查和交付检查兜底，不把原作者标点或错别字当成结构错误。
6. **审查**：`review_book_v2.py` 默认按全书连续块审查；`--chapters` 只审选定章，报告写到 `translation/review/ch-NN`（多章为 `ch-08-ch-09`），`--limit-blocks` 的冒烟结果写到 `ch-NN/smoke`。审查范围与本次交付单元一致：按章交付审该章，按 Part 交付审该 Part 的章号集合，整本交付审全书；每次交付前至少跑一次对应范围审查。结构化 JSON + JSON mode，非法输出递归二分到单段，单段有限重试，总调用有预算；原始失败响应落 `work_temp/review_traces/`；候选经证据核对，矛盾做冲突仲裁；只出建议，不改正文。审查注入 profile 规则，避免把 AU 改动“纠正”回原著。v2 审查同时承担忠实度（漏译/增译/误译/语义反转）和跨章一致性；证据核对会读取术语表，`terminology` 候选精确命中 `forbidden_targets` 时确定性确认，不再被证据层自我否决。审查轮次和修复结果写入 `translation/review/issue_ledger.json`：每条问题按章节/段/原文哈希建稳定槽位，记录 confirmed、unresolved、not_rereported（全范围复审未再报）、dismissed、fixed、still_failing、manual_edit；台账只作审计，不改正文。审查发现的 terminology 候选用 `glossary_from_review.py` 回写系列主表：模型判 alias/new/variant/ignore/unresolved，确定性校验后写系列主表并同步书副本；未决默认拒绝写入。
7. **交付**：`book_delivery.py` 先自动把书内新词回并系列主表并同步全系列（不回并全局表；有冲突默认拒绝交付，`--allow-glossary-conflicts` 仅排障），再从段落状态渲染完整 `translation/<Title>.md`，用 `build_html.py` + `template.html` 生成单份 HTML；Markdown 超过 90,000 字符时，额外按章边界顺序装填出 `translation/<Title> - Part N.md`（不按总长算平均，每 Part 尽量装满但不超过 90,000 字符）。上限按中文译文字符数计，不按源文英文字符数；只有单章译文本身超过上限时才在章内按段落边界拆分，这是唯一允许章内拆分的情况；书 `meta.json` 设 `split_mode: per-chapter` 时，每章写 `translation/<Title> - Ch NN.md` + `.html`。`--chapters` 则只交付选定章，每章写 `translation/<Title> - Ch NN.md` + `.html`，不写未完成的全书文件。

## 关键规则

- **性转马尔福**：全名德拉科妮娅·马尔福，单独出现德拉科妮娅，昵称德拉；代词“她”；禁止“达西”和“德拉科”。
- **术语先行**：人物、地名、咒语、学院、专有物品按官方译名固定；全局表只和原著 HP 对齐（性转马尔福统一为德拉科妮娅是唯一项目例外），系列特有词进系列主表，书内新词回并系列主表。表里没有的专名按通行译法音译并全书一致。术语表支持 `forbidden_targets`，交付前的漂移扫描会拦截旧译名；翻译、审查和证据提示会渲染术语的 aliases、gender、type、forbidden_targets 和截断后的 notes。系列书翻译前和交付前都会做覆盖审计：翻译前由 `glossary_align_ai.py` 让 low effort 模型判断半名/别名/新词，校验后写入系列主表；未决或仍有缺口则拒绝开始翻译。交付前仍由 `align_glossary.py` 做确定性覆盖审计，原文专名未进术语表时拒绝交付。
- **译文标准**：读起来像中文原创小说；中文标点、中文引号；不保留英文原词；不添加译者注。
- **并发与重试**：修改类入口（翻译、润色、修复、`--apply` 流畅度、交付、接入、术语合并/对齐、转换器）持独占跨进程锁；审查、检查、导出持共享锁；交付和术语合并同时锁系列和全部书。默认锁被占用立即失败，`--lock-wait` 或 `MALFOID_LOCK_WAIT` 可等待。模型传输层对 408/409/429/5xx、超时和连接错误做有界退避重试并写 `work_temp/retry.jsonl`；永久错误立即失败，preflight 不重试。
- **模型**：只用本机 pi 的本地模型 `deepseek-v4-1-flash/DeepSeek-V4.1-Flash-1017-TensorFold-Zig`；推理 token 计入 `max_tokens`；翻译/润色默认 low（质量优先，慢一点可以接受）；预扫描和审查默认 none；审查后的修复默认 low；中文流畅度检查默认 medium。本地端点支持最多 4 路并发（并行提高 tps）；有 worker 池的阶段（预扫描 digest、审查块）可用 `--workers` 并行，上限 4，翻译/润色/修复/流畅度检查按批串行。启动并行任务前先跑 `tools/preflight_model.py`，按实测推荐值设置 worker 数，不要无条件开满。
- **原文更新**：每次全量下载生成新的不可变快照；接入完整快照时，未变化段按 `source_hash` 携带译文，变化章节和旧交付归档到 `<book>/archive/<时间戳>/`，不删除。新增章节用 `--chapters` 只翻译/审查/交付该章；整本书源未完结时保持 `source_complete: false`，预扫描等完结后再跑。每本书的派生进度用 `book_progress.py` 生成 `work_temp/progress.json`，不手工维护第二份状态。

## 失败处理（v2）

- 翻译/润色：等长/完整/非空校验失败先重试 2 次；仍失败逐段回退；每段最终有 target 或记录 failure。
- 审查：结构化输出不合法才递归二分到单段；单段重试有上限，单块总调用有预算；失败响应落 trace，已完成的块按 content + rules 指纹缓存；术语候选命中 glossary variant 时确定性 confirmed，不消耗模型调用。
- 预扫描：digest 溢出按段落递归切半再合并；style/synopsis/bible 按 digest 上下文哈希缓存，失败不写半成品。
- 模型溢出：推理 token 计入 completion；空输出或截断时先切小，再降 effort。

## 操作命令（v2）

```bash
# 0. 原文 -> Markdown（可选；TXT/Markdown 可直接接入 v2）
.venv/bin/python tools/ao3_convert.py <下载的.html>
.venv/bin/python tools/fic_convert.py <FicHub下载的.html>
.venv/bin/python tools/pdf_convert.py <下载的.pdf> --meta-from <AO3.html> --work-id <id>
.venv/bin/python tools/txt_convert.py "<source-dir>"
# Wattpad 网页：只抓选定 part，缓存 HTML，请求间留延迟
.venv/bin/python tools/wattpad_convert.py \
  --story-id <story-id> --book <book> --after-chapter <chapter> \
  --base "<existing-book.md>" --output "<combined.md>" \
  --cache-dir downloads/<series-id>/cache/<story-id> --delay 1.5

# 0a. 下载快照（原始件 + 派生件；内容相同只记重复）
.venv/bin/python tools/download_snapshot.py \
  --series-root downloads/<series-id> \
  --source downloads/<series-id>/inbox/<download-file> \
  --derived downloads/<series-id>/inbox/<converted-file> \
  --converter <converter>

# 1. 建系列/书 + 接入多个源文件（连续章号，标记完成）
# 增量更新改用 --snapshot <snapshots/时间戳>，只接入完整快照
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book 1 --title-book "Book 1" \
  --source "<source-file-1>" "<source-file-2>"
# 增量更新：接入完整快照（默认 source_complete=false；--complete 标记完结）
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book 2 --title-book "Book 2" \
  --snapshot downloads/<series-id>/snapshots/<timestamp>
# 作者只更新一章：追加新章，不动已接入章节（--append 只能配 --source）
.venv/bin/python tools/ingest_book_v2.py \
  --series-root works/<series-id>-<slug> \
  --series-id <series-id> \
  --title "<series-title>" \
  --author "<author>" \
  --book 2 --title-book "Book 2" \
  --source downloads/<series-id>/ch16 --append

# 2. 预扫描（整本书源齐了再跑；默认 effort none）
.venv/bin/python tools/prescan_book.py works/<series>/books/book-01 --workers 1

# 3. 翻译 + 润色（默认润色、effort low；按批落盘，--max-seconds 到时优雅退出）
.venv/bin/python tools/translate_book_v2.py works/<series>/books/book-01 --effort low
.venv/bin/python tools/translate_book_v2.py works/<series>/books/book-01 --max-seconds 3000
# 按章翻译：一次只跑选定章，完成一章就停；续跑同一命令
.venv/bin/python tools/translate_book_v2.py works/<series>/books/book-02 --chapters 8 --effort low

# 3b. 重新润色已有译文（对照原文；先备份章节状态）
.venv/bin/python tools/repolish_book_v2.py works/<series>/books/book-01 --effort low
.venv/bin/python tools/repolish_book_v2.py works/<series>/books/book-01 --chapters 1 --dry-run

# 3c. 中文流畅度检查（交付前必须做；先只读标定，再用 --apply 写回）
# 标定：只读，不碰章节状态；先看已知别扭段落 + 对照窗口
.venv/bin/python tools/readability_calibrate.py works/<series>/books/book-01 \
  --chapters 1 --known-phrase "<已知别扭句子>" --controls 7 --effort medium
# 编辑：默认 dry-run，只出报告；--apply 才写回，逐窗过结构/长度/忠实度检查，失败回滚并备份
.venv/bin/python tools/readability_pass.py works/<series>/books/book-01 --chapters 1 --effort medium
.venv/bin/python tools/readability_pass.py works/<series>/books/book-01 --chapters 1 --effort medium --apply

# 4. 审查（issues 带 category/severity；风格建议单独列；--workers 省略时自动跑 preflight；改 prompt/effort/profile 后先 --limit-blocks 1 小样验证（全书写到 review/smoke，按章写到 ch-NN/smoke））
.venv/bin/python tools/review_book_v2.py works/<series>/books/book-01 --effort none
.venv/bin/python tools/review_book_v2.py works/<series>/books/book-01 --effort none --limit-blocks 1
# 按章审查：报告写到 translation/review/ch-NN，不覆盖全书报告
.venv/bin/python tools/review_book_v2.py works/<series>/books/book-02 --chapters 8 --effort none

# 5. 按审查建议修复（只自动修复误译/漏译/增译/语义反转/一致性问题；风格建议跳过；确定性术语变体命中 forbidden_targets 时不受 low severity 限制；审查后手工改过的段会按审查时译文识别并跳过；--dry-run 只出计划、不调模型；默认幂等续跑、effort low）
.venv/bin/python tools/fix_review_issues.py works/<series>/books/book-01 --effort low
# 按章修复：指向该章的审查目录
.venv/bin/python tools/fix_review_issues.py works/<series>/books/book-02 \
  --review-dir works/<series>/books/book-02/translation/review/ch-08 --effort low

# 5b. 审查术语回写术语表（读取已确认 terminology 问题；模型判 alias/new/variant/ignore/unresolved，校验后写系列主表并同步；未决默认拒绝）
.venv/bin/python tools/glossary_from_review.py works/<series>/books/book-01 \
  --review-dir works/<series>/books/book-01/translation/review/ch-01 --dry-run
.venv/bin/python tools/glossary_from_review.py works/<series>/books/book-01 \
  --review-dir works/<series>/books/book-01/translation/review/ch-01 --effort low

# 6. 交付 Markdown + HTML（先自动回并术语到系列主表并同步全系列；默认先跑 verify_book，失败不交付；章标题按章号/范围确定性生成）
.venv/bin/python tools/book_delivery.py works/<series>/books/book-01 \
  --title "<book-title>" --author "<author>"
# 未完结长书按 Part 增量交付：只渲染已完整翻译的章节，按章边界切 Part，不写未完成的全书文件
.venv/bin/python tools/book_delivery.py works/<series>/books/book-02 --parts \
  --title "<book-title>" --author "<author>"
# 按章交付（短书或逐章推进）：每章单独写 <title> - Ch NN.md/.html
.venv/bin/python tools/book_delivery.py works/<series>/books/book-02 --chapters 8 \
  --title "<book-title>" --author "<author>"
# 章节级检查（也可用 --chapters 只查选定章）
.venv/bin/python tools/verify_book.py works/<series>/books/book-02 --chapters 8 --strict-coverage

# 6b. 术语表同步（全局 + 系列 -> 书级副本；交付会自动回并，手动 --merge-back 用于交付前单独整理）
.venv/bin/python tools/sync_glossary.py works/<series>
.venv/bin/python tools/sync_glossary.py works/<series> --merge-back

# 6c. 术语覆盖与 canonical 对齐（不调模型；报告缺覆盖专名、forbidden 变体、canonical 缺失）
.venv/bin/python tools/align_glossary.py works/<series>/books/book-01 --strict-coverage --min-count 3
.venv/bin/python tools/align_glossary.py works/<series>/books/book-01 --discover
.venv/bin/python tools/align_glossary.py works/<series>/books/book-01 --apply-forbidden --dry-run
.venv/bin/python tools/glossary_align_ai.py works/<series>/books/book-01 --dry-run

# 7. 导出人读版术语表
.venv/bin/python tools/export_glossary.py works/<series>/books/book-01

# 7b. 派生翻译进度（只读；--write 写 work_temp/progress.json）
.venv/bin/python tools/book_progress.py works/<series>/books/book-01
```

v1 试译迁移工具（`preview_migration.py`、`preview_pipeline.py`、`review_preview.py`）已归档到 `archive/v1/tools/`，日常 v2 流程不再经过它们。

Pandoc 在项目 venv 里；`build_html.py` 需要 PATH 中包含 pypandoc 自带的 pandoc。

## 交付规则

- 一本书一个 work；单学年/单卷作品交付完整 `translation/<作品原名>.md` + 单份 `.html`；超过 90,000 字符时再交付按章顺序装填的 `Part N.md`（按中文译文字符计，不按源文英文字符；按章节边界切，每 Part 尽量接近但不超 90,000 字符，不按总长算平均），`split_mode: per-chapter` 的书改按章交付 `Ch NN.md` + `.html`。
- **未完结长书按 Part 闭环**：源文尚未完结且篇幅较长的书，按章号顺序逐章独立翻译 + 润色并落盘；累计到足够拼接成一个 Part 时，针对该 Part 的章号集合做审查和按审查修复，然后交付该 Part（`--parts`，写 `<title> - Part N.md` + `.html`）；Part 边界只由之前的章节决定，后续新增章节不会改变已交付 Part 的章节范围。已交付的 Part 在书 `meta.json` 里用 `part_anchor: {"index": N, "chapter": X}` 固定：增量交付只从第 N 个 Part、第 X 章开始装填，前面的 Part 文件不重写也不重编号。再进入下一批章节。全部章节交付完成后再做整本合并。不提前生成未完成的全书文件，也不跨 Part 跳过审查。
- **短书或按章推进**：整体篇幅较短，或需要逐章交付时，用 `--chapters` 按章翻译、审查、修复和交付：每章写 `<title> - Ch NN.md` + `.html`，不生成未完成的全书文件；书目录仍按 `books/book-NN` 管理。
- 分卷按中文译文字符计，不按源文英文字符；只在单章译文本身超过上限时在章内按段落边界拆分，这是唯一允许章内拆分的情况。完整 Markdown 保留为母版，不计入分卷上限。
- 跨学年作品按书拆成多个 work，每本书单独交付，不再用 v1 的分卷脚本。
- 最终 HTML 必须走 `tools/build_html.py` 套 `template.html`，不能裸 Pandoc。
- 交付前自动跑 `tools/verify_book.py`：完整性、段落结构与源文一致、禁用称谓、英文残留、术语变体、章标题、译文覆盖率；有 error 就拒绝交付，`--skip-verify` 仅供排障。译文覆盖率默认出 warning（目标过短、句子密度骤降、疑似漏掉场景尾段），`--strict-translation-coverage` 可将其升级为 error。
- 交付前必须跑中文流畅度检查：审查和修复之后，用 `readability_calibrate.py` 只读标定，再用 `readability_pass.py --apply` 写回通过校验的编辑；它是交付流程的必做环节，不是可选步骤。
- `translation/` 顶层只放最终文件；中间产物放 `translation/review/`、`work_temp/prescan/` 等。

## 开发进度

| 阶段 | 内容 | 状态 |
|---|---|---|
| A | 系列根 + 书子 work；段落状态 + 多源接入 + Markdown 重建 | ✅ |
| B | 翻译/润色等长 JSON 批协议；试译迁移 | ✅ |
| C | 审查：全书块、并行、结构化校验、证据核对、冲突仲裁、报告 | ✅ |
| D | 增量更新：段落级持久化 + 源哈希，chunk-size 不再影响复用 | 设计已定，未开始 |

具体作品的翻译、润色、审查、修复和交付状态见 `docs/progress.md`。

## 参考

- `docs/pipeline.md`：流水线契约和目录布局。
- `docs/usage.md`：按任务的操作手册（下载、接入、翻译、审查、修复、交付）。
- `CONTRIBUTING.md`：开发验证入口（ruff 检查/格式、pytest）和提交约定。
- `docs/tools.md`：工具输入输出。
- `docs/progress.md`：具体作品进度、待办和审查修复记录。
- `profiles/hp-fanfic/`：HP 同人专用规则。
- `GLOSSARY.md`：项目术语。
- `docs/adr/`：架构决策。
- `archive/v1/`：已归档的 v1 工具和测试，不再使用。
