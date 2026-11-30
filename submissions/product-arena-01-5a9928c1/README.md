# `scipdf-faithful-translator` — 双向术语强制锁定与双语段落/句级对齐科研文献翻译 Skill

本项目面向 **“阅读03｜文献翻译”** 赛题设计，针对基础 Agent 在真实科研文献翻译中的四大典型失败模式——**跨章节术语漂移、双栏跨页与长文超长截断漏段、否定/限定/数值/单位/引用失真、译法不可溯源**——提供一套**支持英↔中双向与多格式（PDF / JATS JSON / XML / DOCX / HTML / LaTeX / Markdown）**的“版面感知分段 → 术语表优先级锁定与分批注入 → 16K 安全分批接续翻译 → 程序化回填与极性核验”可复用工具链。

---

## 1. 基础 Agent vs. 本 Skill 价值边界与核心改进

| 维度 | 基础 Agent（仅靠 Prompt 翻译）常见失效 | `scipdf-faithful-translator` 确定性工程机制 |
|---|---|---|
| **术语稳** | 标题译“微通道”、正文变“微反应器”、结论成“微槽”；中译英术语大小写/单复数随意切换 | `build_and_lock_glossary.py` 按“题目术语表 > 论文缩略语与领域词表 > 75 条双向种子词库”锁定唯一译名，并将每段必用术语直接注入 `locked_translation_batches.json`；导出时逐段校验并自动回填已知漂移别名 |
| **段落全** | 双栏串栏、跨页断句；长文一次性输出触发 16K Token 上限导致后半篇漏译或改写大意 | 四级 PDF 引擎 + XY-Cut 双栏重排 + 几何表格提取；非 PDF 源（JATS JSON/XML/DOCX/TEX）严格保留真实 `paragraph_id`/`block_id` 且绝不伪造 `page: 1`；支持 `--translations-dir` 分批增量合并与早停检查点 |
| **关系准** | 漏译 `not` / `independent of` / `only when`；误把 `may` 拔高为“必然”；中译英把“未来/无水/不锈钢”误判为否定词 | 受保护符号（数值、SI 单位、`[1–3]`/`(Author, Year)`/`\cite{}`、`Fig./Table/Eq.`、DOI、LaTeX 公式）全量对齐；内置复合词掩码的双向否定、情态推测、充要条件与让步转折核验 |
| **可核验** | 无原文定位、无句级边界、多义词或模糊扫描件靠猜补全 | 同时导出段落+句级对齐 `bilingual_translation.md`、并排表格 `bilingual_table.md`、纯译文 `translated_only.md`、机器可读 `bilingual_segments.json` 与 `translation_qa_report.md` 人工复核清单 |

---

## 2. 目录结构与可复用生态资源

```text
.
├── SKILL.md                                  # Skill 主入口（YAML frontmatter + 5 步分批核验工作流）
├── README.md                                 # 方法说明、价值边界、双向术语规范与异常处理指南
├── GITHUB_URL.txt                            # 本作品 GitHub 公开仓库目录链接
├── scripts/
│   ├── inspect_case.py                       # 案例边界、翻译方向与自定义词表探针 + 初始诚实 result.json
│   ├── segment_and_extract_terms.py          # PDF(含表格/自适应OCR)/JSON/XML/DOCX/HTML/TEX 分段与术语提取
│   ├── build_and_lock_glossary.py            # 多源双向术语融合、冲突消解与每批次必用词注入
│   ├── verify_and_export_bilingual.py        # 分批合并、术语强制回填、数值/单位/引用/极性核验与契约对齐导出
│   └── self_test.py                          # 覆盖双栏PDF + JATS JSON + 中译英复合词 + 分批合并的端到端自检
├── resources/
│   ├── seed_scientific_glossary.json         # 75+ 条跨学科核心术语（英↔中双向）与学术“假朋友”多义词指南
│   ├── fidelity_rules.json                   # 科学符号保护正则、复合词免误报词表及限定/否定/让步核验规则
│   └── translation_scoring_rubric.json       # 可直接复用于新学科测评的 100 分制文献翻译质量评分表
├── templates/
│   ├── glossary_schema.json                  # 可复用术语表 JSON Schema 模板
│   └── result_template.json                  # Harbor 标准输出结构模板
└── examples/
    └── minimal_example.md                    # 最小调用与示意输出（明确标注为合成示例）
```

---

## 3. 环境依赖与快速验证

- **必需环境**：Python `>= 3.9`（100% 标准库即可运行全部脚本并通过端到端自检）。
- **可选增强库**（容器预装时自动启用）：`pymupdf (fitz)` / `pdfplumber`（高精度双栏与表格提取）、`tesseract`（无文字层扫描页自适应 OCR）。

```bash
python scripts/self_test.py
```

---

## 4. 段号对齐约定、异常处理与跨学科迁移维护

1. **段号与句级对齐约定**：全篇按真实阅读顺序分配连续段号 `S0001..SNNNN`，段内分配源句 `S0001.1..S0001.k` 与目标句 `T0001.1..T0001.k`。参考文献列表默认标记 `translatable: false` 原样保留，防止翻译破坏检索元数据。
2. **诚实边界与异常接管**：遇到加密 PDF、无文字层且无 OCR 的扫描页、`(cid:N)` 乱码或纯位图内嵌公式时，严禁凭常识猜测，统一记录于 `uncertainty.unverifiable_or_untranslated_spans` 与 `translation_qa_report.md`。
3. **跨学科复用**：通过 `--custom-glossary` 传入任意学科 `.json/.csv/.tsv/.md` 词表即可按最高优先级锁定术语，无需修改核心脚本。
