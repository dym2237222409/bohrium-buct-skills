# `scipdf-academic-polisher` — 学术语言润色 Skill（写作02）

面向 Bohrium Product Arena（`product-arena-02-7051d92d`）的科研论文与学术文本语言润色 Skill。支持中/英/双语稿件（Markdown、纯文本、LaTeX、DOCX、PDF），围绕**改得对、说得像、没改坏、讲得清**四项核心标准，采用「结构分句与预审诊断 → 紧凑补丁式最小编辑与术语锁表 → 7 道自动化保真门禁核验 → 可编辑成品、双栏行内差异视图与质量增益计分卡编译」双通道流程。

## 目录结构

```text
product-arena-02-7051d92d/
├── SKILL.md                              # Agent 调用入口、工作流与异常处理规范
├── README.md                             # 本说明文档
├── GITHUB_URL.txt                        # 公开 GitHub 目录与入口声明
├── resources/
│   ├── hedge_causality_lexicon.json      # 中英限定强度/抗限定词丢失/因果-相关/复合词安全否定词表
│   ├── style_profiles.json               # 5 类学术体裁语域规则与标点规范
│   └── edit_taxonomy.json                # 标准化修改类型与风险等级定义
├── templates/
│   ├── edits_draft_schema.json           # 逐句润色草稿 JSON Schema（支持零拷贝补丁模式）
│   └── result_template.json              # Harbor result.json 输出模板
├── examples/
│   └── minimal_example.md                # 合成最小调用与输出示例（非正式测试答案）
└── scripts/
    ├── inspect_and_segment.py            # 案例解析、列表/公式安全分句、预审诊断与术语冲突检测
    ├── audit_and_compile_polish.py       # 7 项保真门禁核验 + 批次合并 + 全套对照与审计产物编译
    └── self_test.py                      # 零外部依赖端到端正/反向自检脚本
```

## 运行环境与依赖

- **Python**: `>= 3.9`（纯 Python 标准库，零强制第三方依赖）。
- **可选依赖**: `.docx` 优先通过标准库 `zipfile + xml.etree.ElementTree` 解析标题、段落与表格（若已安装 `python-docx` 则同步导出 `.docx`）；`.pdf` 可选使用 `PyMuPDF` / `pypdf`。

## 快速使用流程

```bash
# 1. 解析案例/稿件，提取稳定句号、受保护锚点、预审提示并写入早期部分结果检查点
python3 scripts/inspect_and_segment.py \
  --case /input/case.json \
  --task /input/task.md \
  --out /app/work/segmented_case.json \
  --early-output-dir /app/output

# 2. Agent 按 templates/edits_draft_schema.json 生成紧凑补丁草稿 edits_draft.json
#    （长文可分批写入 /app/work/edits_batches/batch_01.json ... 避免单次响应超长）

# 3. 执行 7 道自动化核验门禁并编译全部可编辑产物、双语对照与 result.json
python3 scripts/audit_and_compile_polish.py \
  --segmented /app/work/segmented_case.json \
  --edits /app/work/edits_draft.json \
  --resources resources \
  --out-dir /app/output
```

## 本地自检

```bash
python3 scripts/self_test.py
```

自检同时验证：
1. **反向门禁拦截**：精准拦截结论夸大（`suggests` → `proves`）、**限定词静默丢失**（`may increase` → `increases`）、相关改因果、否定极性反转、数值/单位丢失、引用丢失、LaTeX 公式损坏、术语表漂移与术语表内部冲突；
2. **正向全流程编译**：验证中英复合词安全否定识别（`非常大` → `显著增大` 不误报否定翻转）、基金经费 `$50,000` 安全放行、图表/文献引用格式标准化（`Figure 2` → `Fig. 2`、`[1, 2, 3]` → `[1–3]`）、分批补丁合并（`--edits-dir`）及 `result.json` 契约完整性。
