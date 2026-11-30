# `scipdf-intro-related-writer` — 引言与相关工作循证写作与核验 Skill

面向学术论文**引言（Introduction）与相关工作（Related Work）**起草、重构与审校任务的可复用 Agent Skill，聚焦四项核心指标：**立得住（背景去空话）**、**分得清（相关工作按维度分组比较）**、**说得实（研究空白由已引文献缺口推导）**、**对得上（贡献与正文证据一一对应、引用编号与文末参考文献 100% 同步）**。

## 1. 目录结构

```text
product-arena-04-4b82ad21/
├── SKILL.md                                   # Agent 执行主规范（YAML frontmatter + 计划/正文解耦工作流）
├── README.md                                  # 本说明文档
├── GITHUB_URL.txt                             # 公开仓库地址声明
├── resources/
│   ├── cliche_and_overclaim_lexicon.json      # 中英文空泛开场套话、流水账特征与过度断言词表
│   └── comparison_taxonomy.json               # 相关工作分组维度、比较矩阵规范与引用格式配置
├── templates/
│   ├── writing_plan_schema.json               # 结构化写作计划契约（支持外部 --prose Markdown 正文解耦）
│   └── result_template.json                   # Harbor 评测 result.json 输出模板
├── examples/
│   └── minimal_example.md                     # 显式标注的合成最小调用与输出示例
└── scripts/
    ├── inspect_materials.py                   # 作者材料与参考文献分离索引器（深层花括号 BibTeX/RIS/CNKI/CSV/PDF）
    ├── audit_and_compile_intro.py             # 7 道确定性核验门禁、引用同步渲染与中英双语多产物编译器
    └── self_test.py                           # 正向 + 负向端到端合成自检脚本
```

## 2. 快速调用步骤

```bash
# 1. 分离索引作者实验证据与参考文献库，并保存早期部分结果检查点
python3 scripts/inspect_materials.py \
  --input-dir /input \
  --out /app/work/material_manifest.json \
  --early-output-dir /app/output

# 2. Agent 生成紧凑结构化计划 /app/work/writing_plan.json 与高质量正文 /app/work/prose_draft.md

# 3. 执行 7 道确定性审计门禁，自动同步正文引用编号与文末参考文献，编译全套产物
python3 scripts/audit_and_compile_intro.py \
  --manifest /app/work/material_manifest.json \
  --plan /app/work/writing_plan.json \
  --prose /app/work/prose_draft.md \
  --output-dir /app/output
```

## 3. 端到端自检

```bash
python3 scripts/self_test.py
```
