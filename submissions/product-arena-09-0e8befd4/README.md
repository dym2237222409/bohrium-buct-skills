# `scipdf-nanopub-extractor` — 科研原子断言拆解、最小证据绑定与 Nanopublication 四图校验 Skill

本项目面向 **“阅读14｜Nanopublication”** 赛题设计，针对基础 Agent 在知识单元抽取中常见的四大痛点——**把整段摘要塞进单条断言、证据定位缺失或伪造页码、多文献元数据串味污染、导出格式无法被下游 RDF/程序直接解析**——提供一套覆盖 **JATS/JSON、XML、PDF（含双栏重排、表格提取与自适应 OCR）、DOCX、Markdown** 的“高信号段落初筛 → 原子可判真假拆解 → 6 道机械质量门控 → 四图 W3C 标准导出与检索 CLI”完整工作流。

---

## 1. 基础 Agent vs. 本 Skill 价值边界与核心改进

| 维度 | 基础 Agent（整段抽取/自由 JSON）常见失效 | `scipdf-nanopub-extractor` 确定性工程机制 |
|---|---|---|
| **拆得细** | 把复合句/多结论塞进一个 `claim` 字段；或被 `E. coli`、`wt. %`、`ca. 250` 缩略点号误切分 | 保护拉丁双名法与科学缩略词的句数检查器（强制单句 `<= 300` 字符）+ 复合连接词告警，强制独立声明 `(subject, relation, object, conditions_and_scope, quantitative_value, negated)` |
| **对得上** | 引用改写句子而非原文最小片段；在无页码 JATS JSON 上编造 `page: 1`；把背景转述当实验直接证据 | 自动生成 `claim_candidate_passages.json` 高信号候选段落；支持 NFKC/连字(`ﬁ/ﬂ`)/希腊符号规范化核验与跨正文+表格 `passage_ids` 联合绑定；强制区分 6 类 `evidence_type` |
| **追得回** | 多文献输入时将第一篇 DOI/标题套到第二篇；重复断言无稳定唯一 ID | 严格按 `source_id` 隔离每篇论文 `title/authors/year/doi/sha256`；基于规范化四元组计算确定性 **Trusty SHA-256 URI (`urn:nanopub:RA...`)** 去重，并自动检出相反极性条件冲突 |
| **读得懂** | 特殊字符 DOI（含 `<`/`>`/`%`）导致 `rdflib` 解析崩溃；TriG/N-Quads 漏掉作者或哈希字段 | IRI 安全编码 + 四命名图（`Head`/`Assertion`/`Provenance`/`Pubinfo`）全字段导出至 `nanopublications.trig`、`nanopublications.jsonld`、`nanopublications.nq`、`nanopublications.jsonl`，并附带 `query_nanopubs.py` 下游查询工具 |

---

## 2. 目录结构与生态复用资源

```text
.
├── SKILL.md                                    # Skill 主入口（YAML frontmatter + 分批 16K 安全执行协议）
├── README.md                                   # 完整说明文档、价值边界、四图规范与异常处理矩阵
├── GITHUB_URL.txt                              # 本作品公开 GitHub 子目录链接
├── resources/
│   ├── controlled_relations.json               # 29 个科研受控关系词表（映射 RO/SIO/SEPIO IRI + 同义词自动归一）
│   ├── field_dictionary.json                   # Nanopublication 四图字段字典与门控阈值规范
│   └── synthetic_nanopub_benchmark.json        # 可复用的跨领域合成评测题集与 100 分制评分细则对照
├── templates/
│   ├── assertions_draft_schema.json            # 原子断言草稿输入 Schema
│   └── result_template.json                    # Harbor 标准结果输出模板
├── examples/
│   ├── minimal_example.md                      # 最小可复现调用与 TriG 示意（明确标注为合成示例）
│   └── sample_20_assertions.json               # 20 条完整四图结构跨学科合成 Nanopublication 样例
└── scripts/
    ├── inspect_case.py                         # 案例与语料探针 + 初始诚实检查点生成
    ├── index_source_passages.py                # 多格式/多文献原文索引器 + 高信号候选段落排序器
    ├── build_and_validate_nanopubs.py          # 6 道质量门控、分批合并、去重、冲突检测与四格式序列化器
    ├── query_nanopubs.py                       # 下游按主体/关系/客体/DOI/证据类型检索导出 CLI
    └── self_test.py                            # 覆盖双文献隔离、双名法分句、特殊 DOI、分批合并与查询的端到端自检
```

---

## 3. 环境依赖与一键自检

- **必需依赖**：Python `>= 3.9`（100% 标准库即可完成索引、6 道门控核验、四格式 RDF 序列化与下游检索）。
- **可选增强**：`pymupdf` / `pdfplumber`（双栏 PDF 与表格提取）、`tesseract`（扫描件自适应 OCR）、`rdflib`（第三方 W3C TriG 语法二次验真）。

```bash
python scripts/self_test.py
```

---

## 4. 下游查询与跨领域复用示例

导出后可直接通过 `query_nanopubs.py` 对 `.jsonl` 或 `.json` 进行零清洗结构化检索：

```bash
python scripts/query_nanopubs.py \
  --nanopubs /app/output/nanopublications.jsonl \
  --evidence-type direct_experimental \
  --out-md /app/output/experimental_claims.md
```
