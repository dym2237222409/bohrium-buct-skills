# `scipdf-kg-builder` — 多文献元数据隔离、防误合并对齐与增量知识图谱构建 Skill

本项目面向 **“阅读15｜文献知识图谱构建”**（含双文献 JATS 段落索引与 `secondary-publisher.xml` 公式修订规范）设计，提供一套围绕 **抽得准、连得对、对得齐、查得到/回得去** 四大核心指标构建的可运行、可复核文献知识图谱工具链。

---

## 1. 基础 Agent vs. 本 Skill 价值边界与核心改进

| 维度 | 基础 Agent（单轮自由图谱抽取）常见失效 | `scipdf-kg-builder` 确定性工程机制 |
|---|---|---|
| **抽得准** | 把根 `case.json` 第一篇 DOI/作者套到第二篇；在无页码 JATS 语料上编造 `page: 1`；线性化公式下标（`CO₂` vs `CO2`）核验失败 | `inspect_and_index_corpus.py` 交叉对齐 `corpus-manifest.json` + `material.json` + `primary/secondary-material.json` + `secondary-publisher.xml`（提取 `<sub/>`/`<sup/>`/`<tex-math/>`），严格保持 `page: null` 并输出 `corpus_digest.md` |
| **对得齐** | 把两篇论文同名的催化剂样品、模型实例或实验条件强行合并成一个节点；或把同篇 `.json+.md` 双格式当跨篇证据 | 强制分离通用概念（`is_paper_specific_instance: false`）与单篇物理样品/模型运行实例（`true`，经 `INSTANCE_OF` 关联），显式执行 `kept_separate_do_not_merge` 护栏，并用 NFKC 内容哈希拦截同篇多格式伪跨篇 |
| **连得对** | 跨篇相反结论因样品节点分离而漏检冲突；或单轮生成大 JSON 触发 16K Token 截断 | 分篇紧凑增量构建（`--merge-into` 100% 保留既有 `E0001..` 编号），同时检测**同节点直接冲突**与**经 `INSTANCE_OF` 概念中介的跨篇样品条件分歧** |
| **查得到、回得去** | 图谱不可执行查询；单圆环布局在 20+ 节点时连线堆叠成乱麻 | `run_kg_queries.py` 执行 >=4 项真实语料子图查询（邻域、跨篇对比、条件冲突审计、最短证据链与未报告边界），并渲染**三栏溯源分层图（Paper 1 | 跨篇共享概念 | Paper 2）** `kg_preview.svg` + `kg_preview.png` |

---

## 2. 目录结构

```text
.
├── SKILL.md                                  # Skill 主入口（YAML frontmatter + 三步增量分篇构建协议）
├── README.md                                 # 完整说明文档、价值边界、JATS/XML 隔离规范与复用指南
├── GITHUB_URL.txt                            # 本作品公开 GitHub 子目录链接
├── resources/
│   ├── kg_schema.json                        # 9 类实体、19 类有向关系及 50+ 关系/实体同义词自动归一词表
│   └── alignment_policy.json                 # 跨篇概念合并与样品/同名异义防误合并策略规范
├── templates/
│   ├── kg_draft_schema.json                  # 单篇/增量图谱抽取草稿 JSON Schema
│   ├── query_templates.json                  # 真实子图查询模板
│   └── result_template.json                  # Harbor 标准输出结构模板
├── examples/
│   └── minimal_example.md                    # 最小可复现调用与输出示意（明确标注为合成示例）
└── scripts/
    ├── inspect_and_index_corpus.py           # 多文献清单对齐、JATS XML 公式提取与 corpus_digest.md 生成器
    ├── build_and_update_kg.py                # 保号增量图谱构建、概念中介冲突检测与三栏分层可视化导出器
    ├── run_kg_queries.py                     # 可执行多类子图查询引擎与 output_contract 全字段对齐器
    └── self_test.py                          # 覆盖双文献自定义ID、XML下标、样品分离冲突与4项查询的端到端自检
```

---

## 3. 环境依赖与一键自检

- **必需依赖**：Python `>= 3.9`（纯标准库即可完成多文献索引、增量对齐、子图查询及 JSON/JSON-LD/GraphML/Cypher/Mermaid/SVG 导出）。
- **可选增强**：`matplotlib` / `Pillow`（自动渲染高分辨率 `kg_preview.png` 位图预览）。

```bash
python scripts/self_test.py
```
