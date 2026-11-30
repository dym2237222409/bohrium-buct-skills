# `scipdf-latex-builder-auditor` — LaTeX 写作、模板迁移、查错修复与可复现编译 Skill

面向学术论文 **LaTeX 源码编写、模板迁移适配、可达子文件图静态预检、多遍编译排错、公式/三线表/引用审计与可复现构建**的可复用 Agent Skill，围绕**编译得通、改得对、交得可用、复现得了**四项核心标准设计。

## 1. 目录结构

```text
product-arena-07-865de7e4/
├── SKILL.md                                    # Agent 执行主规范（YAML frontmatter + 编译-修复闭环）
├── README.md                                   # 本说明文档
├── GITHUB_URL.txt                              # 公开仓库地址声明
├── resources/
│   ├── latex_error_taxonomy.json               # LaTeX/BibTeX/Biber 报错分类、根因定位与级联识别规则
│   └── template_and_package_rules.json         # 宏包加载顺序、引擎选择与模板/公式/三线表规范
├── templates/
│   ├── build_report_schema.json                # 可复现构建清单契约
│   └── result_template.json                    # Harbor 评测 result.json 输出模板
├── examples/
│   └── minimal_example.md                      # 显式标注的合成最小调用与输出示例
└── scripts/
    ├── inspect_latex_project.py                # 可达子文件图发现、siunitx 列宽安全审计与环境探测器
    ├── compile_and_audit_latex.py              # 多遍编译收敛、79列折行日志展开解析、PNG 预览与 Diff 编译器
    └── self_test.py                            # 正向 + 负向端到端合成自检脚本
```

## 2. 快速调用步骤

```bash
# 1. 探测可达 TeX 工程树、可用工具链与静态语法/表格/引用隐患，并写入早期检查点
python3 scripts/inspect_latex_project.py \
  --input-dir /input \
  --out /app/work/project_inspection.json \
  --early-output-dir /app/output

# 2. 在 /app/work/project 中完成模板迁移或根因修复后，执行多遍编译、折行日志诊断、PNG 预览与产物归档
python3 scripts/compile_and_audit_latex.py \
  --input-dir /input \
  --work-project /app/work/project \
  --inspection /app/work/project_inspection.json \
  --output-dir /app/output \
  --engine auto
```

## 3. 端到端自检

```bash
python3 scripts/self_test.py
```
