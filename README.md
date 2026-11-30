# Bohrium Product Arena · BUCT Campus Challenge Skills

公开收录北京化工大学分站赛（第一期：AI 文献阅读与学术写作）全部 10 道赛题的可复用 Agent Skills、多后端解析/核验脚本、规则词表与最小可复现自检示例。所有作品均严格遵循 Harbor 技术提交约定（纯 UTF-8 文本、单目录 ≤50 文件、单文件 ≤500 KB、总大小 ≤2 MB、无软链接与二进制缓存、无预制正式测试答案、包含端到端合成自检脚本）。

## 作品目录索引（文献阅读赛道 5/5 + 学术写作赛道 5/5 · 全部 10 题）

| 赛题编号 | 赛道与名称 | 作品目录 | 核心功能 |
|---|---|---|---|
| `product-arena-08-3027d350` | 阅读01｜文献文档解析 | [`submissions/product-arena-08-3027d350`](./submissions/product-arena-08-3027d350) | `scipdf-evidence-parser`：四级多后端容错、XY-Cut 双栏防串栏、页眉页脚与脚注隔离、跨页续表合并、公式符号保真、自适应扫描件 OCR 与原位 `bbox` 反幻觉核验 |
| `product-arena-01-5a9928c1` | 阅读03｜文献翻译 | [`submissions/product-arena-01-5a9928c1`](./submissions/product-arena-01-5a9928c1) | `scipdf-faithful-translator`：PDF/JATS-XML/DOCX/JSON/LaTeX 多源 1:1 段落与句级对齐、双向术语锁表与按段必译词注入、分批增量合并、复合词安全否定与限定极性核验 |
| `product-arena-06-6d8cf72b` | 阅读10｜文献总结与结构化笔记 | [`submissions/product-arena-06-6d8cf72b`](./submissions/product-arena-06-6d8cf72b) | `scipdf-structured-notes`：真实章节骨架对齐、成立前提条件绑定的可比论文卡片、细粒度 `P/TAB/FIG/EQ` 锚点解引用与数值核验、缩略语/同义知识点归并及多文献横向对比导出 |
| `product-arena-09-0e8befd4` | 阅读14｜Nanopublication | [`submissions/product-arena-09-0e8befd4`](./submissions/product-arena-09-0e8befd4) | `scipdf-nanopub-extractor`：多篇文献元数据严格隔离、候选证据段落检索、29 项 OBO 受控关系映射、6 项四图谱质量门控、分批隔离导出与标准 TriG/JSON-LD/N-Quads/JSONL 交付 |
| `product-arena-10-760d1a0b` | 阅读15｜文献知识图谱构建 | [`submissions/product-arena-10-760d1a0b`](./submissions/product-arena-10-760d1a0b) | `scipdf-kg-builder`：多文献单篇分治抽取、化学式上下标保真规范化、概念跨文献对齐与物理样品防误并、跨文献定量矛盾自动检出、分层架构 SVG 与 ≥3 项真实子图查询验证 |
| `product-arena-02-7051d92d` | 写作02｜学术语言润色 | [`submissions/product-arena-02-7051d92d`](./submissions/product-arena-02-7051d92d) | `scipdf-academic-polisher`：列表/公式安全分句与预审诊断、零拷贝分批补丁模式、7 项保真门禁（抗限定词丢失、复合词安全否定、经费货币与引用标准化识别）及前后质量增益计分卡 |
| `product-arena-03-429cc14d` | 写作04｜参考文献与引用管理 | [`submissions/product-arena-03-429cc14d`](./submissions/product-arena-03-429cc14d) | `scipdf-citation-manager`：BibTeX/RIS/CNKI/PubMed/EndNote/CSV 多源解析、中英拼音跨库去重与传递性防误并护栏、零拷贝未改句引用预链接、10 种引文样式同步重排与 DOCX/TeX 导出 |
| `product-arena-04-4b82ad21` | 写作08｜引言与相关工作写作 | [`submissions/product-arena-04-4b82ad21`](./submissions/product-arena-04-4b82ad21) | `scipdf-intro-related-writer`：作者实验证据与参考文献严格分离、结构化计划与长正文解耦、相关工作多维分组横向比较、空白推导链、贡献 1:1 核验及正文-文末引用自动同步渲染 |
| `product-arena-05-64faa4a2` | 写作09｜方法与实验章节写作 | [`submissions/product-arena-05-64faa4a2`](./submissions/product-arena-05-64faa4a2) | `scipdf-methods-experiments-writer`：自适应支持机器学习/湿实验催化材料/分子模拟三范式、行级参数溯源与跨文件冲突检出、计划与正文解耦、正文-参数表防漂移及 LaTeX 安全转义编译 |
| `product-arena-07-865de7e4` | 写作13｜LaTeX 写作与编译 | [`submissions/product-arena-07-865de7e4`](./submissions/product-arena-07-865de7e4) | `scipdf-latex-builder-auditor`：可达 `\input` 工程树隔离、`siunitx`/自定义列宽安全静态预检、`pdflatex→xelatex` 自适应回退、79 列折行日志展开根因去噪、PNG 预览与可复现构建清单 |

## 快速验证任意 Skill

每个赛题目录均内置零外部私有数据依赖的端到端自检脚本：

```bash
python -B submissions/product-arena-08-3027d350/scripts/self_test.py
python -B submissions/product-arena-01-5a9928c1/scripts/self_test.py
python -B submissions/product-arena-06-6d8cf72b/scripts/self_test.py
python -B submissions/product-arena-09-0e8befd4/scripts/self_test.py
python -B submissions/product-arena-10-760d1a0b/scripts/self_test.py
python -B submissions/product-arena-02-7051d92d/scripts/self_test.py
python -B submissions/product-arena-03-429cc14d/scripts/self_test.py
python -B submissions/product-arena-04-4b82ad21/scripts/self_test.py
python -B submissions/product-arena-05-64faa4a2/scripts/self_test.py
python -B submissions/product-arena-07-865de7e4/scripts/self_test.py
```
