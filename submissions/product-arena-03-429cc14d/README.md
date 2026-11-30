# `scipdf-citation-manager` — 参考文献与引用管理 Skill（写作04）

面向 Bohrium Product Arena（`product-arena-03-429cc14d`）的端到端参考文献与引用管理 Skill。支持多格式文献库（BibTeX / RIS / EndNote `.enw` & `.xml` / CNKI 导出 / PubMed `.nbib` / CSV & TSV / JSON & JSONL / 参考文献全文 PDF / 稿件内嵌文末参考文献）与多格式稿件（Markdown / 纯文本 / LaTeX / DOCX / PDF），围绕**挂得对、编得顺、收得净、对得上**四大目标提供可解释、零幻觉、可独立复核的引用管理流水线。

## 核心能力与基础 Agent 增益对比（Value Boundary）

| 典型痛点 | 不加载 Skill 的基础 Agent | 加载 `scipdf-citation-manager` 后 |
| :--- | :--- | :--- |
| **长稿件改稿丢段与编号错乱** | 手工改写全文易受 16k 输出上限截断，删除或移动一句后全文 `[k]` 连锁漏改，或残留 `[2][1]` 双重标记。 | **预链接草稿（`citation_plan_draft.json`）+ Zero-Copy Patch 模式**：Agent 只需提交修改/新增/删除的句子补丁，未改动段落、Markdown/DOCX 表格、列表、公式与未改动句内引用 100% 自动保留并按首次出现顺序重排，自动清理相邻残留旧标号。 |
| **原稿自带 `## 参考文献` 重复输出** | 直接在稿末再拼一份 References，导致双份文献表冲突。 | Step 1 自动识别并剥离原稿末尾 `## References` / `## 参考文献` / `\begin{thebibliography}`，将其解析入库并记录原序号 `orig_number`，成品绝不出现双份参考文献。 |
| **中英文跨库重复与同作者同年误合并** | 无法识别 CNKI 中文条目（`王明`）与英文库条目（`Wang, Ming`）为同一篇，或把同作者同年两篇不同论文粗暴合并。 | 内置 ~180 个常见中文单姓/复姓→拼音映射表，支持 **Tier 3B 中英跨库归并**、预印本→正式版归并与**传递闭包防误合并护栏（Transitive Anti-False-Merge Guard）**。 |
| **10 种目标规范与原生格式保真** | `GB/T 7714` 著者-出版年漏标 `[J]`/`[C]`/`[EB/OL]`，LaTeX 丢失导言区，DOCX 混入裸 `#` 号。 | 精确支持 `gbt7714_numeric`、`gbt7714_author_year`、`apa7`、`ieee`、`vancouver`、`nature`（`<sup>1–3</sup>` / `\textsuperscript{1--3}`）、`acs`、`chicago_author_year`、**`footnote_numeric`（脚注引用制 `[^1]`）** 与 `latex_bibtex`，原生导出可编译 `.tex` 与带样式标题/表格的 `.docx`。 |

- **适用边界（Value Boundary）**：本 Skill 严格基于本地输入材料（`/input`）完成解析、去重、重排、格式转换与证据对齐核验，**不联网编造**文献库与原文中不存在的 DOI、卷期页码或实验结论；对仅有题名缺乏摘要支撑的定量论断诚实标记 `insufficient_evidence_in_metadata`。

## 目录结构

```text
product-arena-03-429cc14d/
├── SKILL.md                             # Agent 调用入口、正反向触发边界、四步工作流与异常处理规范
├── README.md                            # 使用与方法说明、增益对照与适用边界
├── GITHUB_URL.txt                       # 公开 GitHub 目录与入口声明
├── resources/
│   ├── citation_styles.json             # 10 种引用规范（含 GB/T 7714 顺序编码/著者年、APA7、Nature、ACS、Chicago、脚注制等）
│   └── dedup_rules.json                 # 四级去重判据、中英跨库阈值、传递防误合并护栏与字段溯源规则
├── templates/
│   ├── citation_plan_schema.json        # 支持全量与 Zero-Copy Patch 模式的引用计划 Schema
│   └── result_template.json             # Harbor result.json 输出模板
├── examples/
│   └── minimal_example.md               # 合成最小调用与输出示例（标注 _synthetic_example: true）
└── scripts/
    ├── parse_bib_and_manuscript.py      # 多格式文献库（含 .nbib/.xml/.csv/.jsonl/.pdf/内嵌文献表）与无损结构稿件解析
    ├── deduplicate_refs.py              # 中英姓氏拼音消歧、四级去重、传递护栏与 citation_plan_draft.json 预链接生成
    ├── sync_format_and_verify.py        # Zero-Copy Patch 合并、双向同步重排、多规范/DOCX/LaTeX 导出与 6 道门禁审计
    └── self_test.py                     # 零外部依赖端到端正/反向自检脚本
```

## 运行环境与快速使用流程

- **Python**: `>= 3.9`（纯标准库即可完整运行全部核心功能与 DOCX OOXML 导出；若环境预装 `fitz`/`pypdf`/`soffice` 则自动启用 PDF 全文抽取与 Office PDF/PNG 预览渲染）。

```bash
# 1. 解析稿件（自动剥离并入库内嵌参考文献，无损保留表格/列表/公式）与多源文献库，并写入早期诚实 partial result.json
python scripts/parse_bib_and_manuscript.py \
  --case /input/case.json \
  --task /input/task.md \
  --out /app/work/parsed_case.json \
  --output-dir /app/output

# 2. 执行四级可解释去重（含中英跨库与传递防误合并），并自动生成预链接草稿 citation_plan_draft.json
python scripts/deduplicate_refs.py \
  --parsed /app/work/parsed_case.json \
  --rules resources/dedup_rules.json \
  --out /app/work/deduped_refs.json \
  --draft-plan /app/work/citation_plan_draft.json

# 3. Agent 基于 citation_plan_draft.json 编写精简补丁 /app/work/citation_plan.json（支持 Zero-Copy Patch 模式）

# 4. 合并补丁、同步重排全文编号、导出目标格式并执行 6 道门禁核验
python scripts/sync_format_and_verify.py \
  --parsed /app/work/parsed_case.json \
  --deduped /app/work/deduped_refs.json \
  --plan /app/work/citation_plan.json \
  --styles resources/citation_styles.json \
  --out-dir /app/output
```

## 本地自检

```bash
python scripts/self_test.py
```
