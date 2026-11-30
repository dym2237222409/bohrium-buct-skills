# `scipdf-methods-experiments-writer` — 方法与实验章节循证写作与参数对齐 Skill

面向学术论文**方法（Methods）与实验（Experiments / Experimental Section）章节**起草、补全与复现核验的可复用 Agent Skill，自适应支持**计算/机器学习（`computational_ml`）**、**化学化工/催化材料湿实验（`wetlab_chemistry_materials`）**与**第一性原理/分子模拟（`simulation_dft_md`）**三大科研范式，聚焦**写得全、写得准、做得着、说得住**四项核心标准。

## 1. 目录结构

```text
product-arena-05-64faa4a2/
├── SKILL.md                                    # Agent 执行主规范（YAML frontmatter + 计划/正文解耦闭环）
├── README.md                                   # 本说明文档
├── GITHUB_URL.txt                              # 公开仓库地址声明
├── resources/
│   ├── six_elements_checklist.json             # 跨学科六大要素核对规范与套话限制拦截模式
│   └── config_extraction_patterns.json         # 多学科配置/代码/日志/实验记录参数与仪器抽取规则
├── templates/
│   ├── methods_plan_schema.json                # 结构化写作计划契约（支持外部 --manuscript 正文解耦）
│   └── result_template.json                    # Harbor 评测 result.json 输出模板
├── examples/
│   └── minimal_example.md                      # 显式标注的合成最小调用与输出示例
└── scripts/
    ├── extract_experiment_facts.py             # 多格式配置/代码/日志/湿实验表格事实抽取与跨文件冲突检测器
    ├── audit_and_compile_methods.py            # 7 道自适应核验门禁、LaTeX 安全转义与多产物编译器
    └── self_test.py                            # 机器学习 + 催化湿实验双场景正/负向端到端自检脚本
```

## 2. 快速调用步骤

```bash
# 1. 抽取带 file:line 溯源的实验事实、自动识别学科范式并写入早期检查点
python3 scripts/extract_experiment_facts.py \
  --input-dir /input \
  --out /app/work/experiment_facts.json \
  --output-dir /app/output

# 2. Agent 生成结构化计划 /app/work/methods_plan.json 与完整正文 /app/work/manuscript_draft.md

# 3. 执行 7 道确定性核验门禁并编译最终 Markdown / LaTeX / 参数表与复现问题单
python3 scripts/audit_and_compile_methods.py \
  --facts /app/work/experiment_facts.json \
  --plan /app/work/methods_plan.json \
  --manuscript /app/work/manuscript_draft.md \
  --output-dir /app/output
```

## 3. 端到端自检

```bash
python3 scripts/self_test.py
```
