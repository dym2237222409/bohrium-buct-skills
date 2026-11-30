---
name: scipdf-methods-experiments-writer
description: >
  Domain-adaptive, fact-grounded Methods and Experiments section writing and verification skill
  for computational/ML, wet-lab chemistry/catalysis/materials, and DFT/MD simulation research.
  Extracts parameters, reagents/datasets, environments/instruments, seeds/repeats, CLI commands,
  and baseline/control conditions with file:line provenance; detects true cross-file conflicts;
  supports decoupled full-prose Markdown/LaTeX drafting; enforces prose-to-table numeric consistency
  and zero fabricated values; and emits reproducibility checklists and author-confirmation queries.
---

# `scipdf-methods-experiments-writer` — Fact-Grounded Methods & Experiments Skill

## 1. Mission & Triggers

Invoke this skill whenever the user or evaluation harness asks to:
- Draft, complete, align, or audit a paper's **Methods / Experimental Section / Computational Details** (`写方法与实验章节`, `撰写催化剂制备与表征实验部分`, `整理实验设置与参数表`, `补全复现清单`, `核对数据集或对照实验`).
- Synthesize scattered research materials—YAML/JSON/TOML/INI configs, Python/Shell/Notebook scripts, training or reaction logs, CSV/Markdown/LaTeX tables, DOCX/PDF lab notes—into an executable, publication-ready scientific narrative with line-level provenance.

### Four Core Quality Pillars
1. **写得全 (Domain-Adaptive Six-Element Completeness)**: Automatically adapts to **`computational_ml`**, **`wetlab_chemistry_materials`**, or **`simulation_dft_md`**:
   - (a) Ordered executable method/synthesis steps (`inputs -> operation -> outputs -> decision_or_stop_rule`);
   - (b) Stage-isolated setup (`training / validation / testing` for ML, OR `preparation_or_synthesis / execution_or_reaction / characterization_or_evaluation` for wet-lab/simulation);
   - (c) Parameter table with values, units, target components, and exact `file:line` provenance;
   - (d) Datasets & splits (`datasets`) OR Reagents, precursors, purities & sample groups (`datasets_or_materials`);
   - (e) Controlled baselines/blank/reference catalysts (`same_budget_verified` / `control_condition_verified`, metrics, statistical/error-bar protocol);
   - (f) Reproducibility checklist & concrete failure-regime limitations.
2. **写得准 (Exact Config/Log/Lab-Note Fidelity)**: Every parameter, split/dosage, temperature, flow rate, seed, hardware/instrument model, and metric must match actual files in `/input/`—**ZERO fabricated values**. True cross-file conflicts (e.g., `config.yaml` default vs. `run_train.log` CLI override) are automatically surfaced and reconciled.
3. **做得着 (Executable Reproducibility)**: Provides step-by-step operations, software/instrument models, seeds/repeat counts, and exact CLI commands or key reaction conditions.
4. **说得住 (Explicit Gaps & Concrete Limitations)**: Marks every missing detail with `[MISSING_FROM_MATERIALS: ...]` and generates actionable `author_questions`; states limitations via concrete `failure_regime`, `trigger_condition`, and `applicable_scope` (never generic "future work" boilerplate).

---

## 2. Harbor Runtime & Token-Safe Architecture

1. **Inspect actual files first**: Always read `/input/case.json`, `/input/task.md`, and all files under `/input/`.
2. **Save early checkpoint**: Pass `--output-dir /app/output` in Step 1 so an immediate valid `status: "partial"` `result.json` exists before drafting.
3. **Decouple Prose from Structured JSON (16,384-Token Ceiling Discipline)**:
   - Write structured metadata/tables/provenance in `/app/work/methods_plan.json` (omitting `prose_sections`) and write rich, full-length academic prose in `/app/work/manuscript_draft.md` (using `{{PARAMETER_TABLE}}` where the Markdown parameter table should be injected), then pass `--manuscript /app/work/manuscript_draft.md` in Step 3.
4. **Deliverables under `/app/output/`**:
   - `methods_and_experiments.md` (and LaTeX-escaped `methods_and_experiments.tex` + booktabs `parameter_table.tex` when requested).
   - `parameter_table.md`, `reproducibility_and_questions.md`, `fact_provenance.json`.
   - `result.json` preserving `case_id` and **every** `output_contract` field.

---

## 3. End-to-End Execution Workflow

### Step 1 — Extract Line-Anchored Experimental Facts, Domain Profile & Conflicts
```bash
python3 /skills/weekly-skill/scripts/extract_experiment_facts.py \
  --input-dir /input \
  --out /app/work/experiment_facts.json \
  --output-dir /app/output
```
Inspect `experiment_facts.json`:
- `detected_domain_profile`: `computational_ml` | `wetlab_chemistry_materials` | `simulation_dft_md` | `general_scientific`.
- `parameter_facts`: Line-anchored parameters across configs, Python `argparse`/dataclasses, CLI scripts, logs, CSV/MD/LaTeX tables, notebooks, DOCX, and PDFs.
- `cross_file_conflicts`: High-precision conflicts across primary config/code/log files (filtering out multi-row ablation tables and per-epoch training curves).
- `missing_element_hints`: Domain-appropriate checklist of missing reproducibility fields.

### Step 2A — Author Compact Structured Plan (`/app/work/methods_plan.json`)
Follow `templates/methods_plan_schema.json` to populate `method_steps`, `experimental_setup`, `parameter_table`, `datasets_or_materials` (or `datasets`), `baselines_or_controls` (or `baselines`), `reproducibility_checklist`, `limitations`, `conflict_resolutions`, and `author_questions`.

### Step 2B — Draft Publication-Ready Manuscript (`/app/work/manuscript_draft.md`)
Write thorough, domain-authentic prose in `/app/work/manuscript_draft.md` (including `{{PARAMETER_TABLE}}` to embed the verified parameter table automatically). Ensure every parameter number written in prose matches `parameter_table` (or is explicitly contrasted as a default/baseline override).

### Step 3 — Run 7-Gate Audit & Compile Final Deliverables
```bash
python3 /skills/weekly-skill/scripts/audit_and_compile_methods.py \
  --facts /app/work/experiment_facts.json \
  --plan /app/work/methods_plan.json \
  --manuscript /app/work/manuscript_draft.md \
  --output-dir /app/output
```
*(Inline `prose_sections` inside `methods_plan.json` is also supported for short cases.)*

The auditor enforces **7 deterministic gates**:
1. **Six-Element Coverage Gate**: Verifies all 6 elements and substantive manuscript prose.
2. **Parameter ↔ Source Grounding Gate**: Verifies every `verified` parameter value against `experiment_facts.json` and the raw input corpus (catching any fabricated value).
3. **Prose ↔ Table Numeric Consistency Gate**: Detects silent parameter drift between prose sentences and `parameter_table`.
4. **Cross-File Conflict Disclosure Gate**: Requires every detected `cross_file_conflicts` key to be resolved in `conflict_resolutions` or queried in `author_questions`.
5. **Stage Isolation & Control Fairness Gate**: Checks `training/validation/testing` (ML) OR `preparation_or_synthesis/execution_or_reaction/characterization_or_evaluation` (wet-lab/simulation), plus baseline/control condition verification.
6. **Step Executability & Reproducibility Gate**: Checks `inputs/operation/outputs` per step and complete reproducibility checklist (using `[MISSING_FROM_MATERIALS: ...]` where absent).
7. **Concrete Limitation Lint**: Rejects generic "future work" boilerplate and enforces concrete `failure_regime` + `trigger_condition` + `applicable_scope`.

### Step 4 — Iterative Repair Loop
If `overall_pass` is `false`, inspect `/app/output/reproducibility_and_questions.md`, fix any ungrounded value, prose-table mismatch, or undisclosed conflict (never inventing missing data), and re-run Step 3 until `error_count == 0`.

---

## 4. Self-Test & Verification

```bash
python3 /skills/weekly-skill/scripts/self_test.py
```
