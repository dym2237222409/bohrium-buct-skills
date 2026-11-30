---
name: scipdf-latex-builder-auditor
description: >
  End-to-end LaTeX authoring, template migration/adaptation, active include-graph discovery,
  siunitx/custom-column-safe static auditing, multi-pass compilation with automatic pdflatex->xelatex
  Unicode fallback, 79-char unwrapped log root-cause diagnostics, real PDF/PNG preview rendering,
  and reproducible build manifest generation skill.
---

# `scipdf-latex-builder-auditor` — LaTeX Authoring, Repair & Reproducible Build Skill

## 1. Mission & Triggers

Invoke this skill whenever the user or evaluation harness asks to:
- Author, repair, debug, migrate a draft into a journal/conference/thesis template, or compile a **LaTeX project** (`LaTeX 写作`, `修复编译报错`, `适配期刊/学位论文模板`, `整理公式与三线表`, `修交叉引用与 BibTeX/Biber`, `生成可复现构建记录`).
- Turn raw manuscripts (`.md`/`.docx`/`.txt`/`.csv`) or broken `.tex` trees, `.bib` files, and template `.cls`/`.sty` assets into clean, editable, compilable `.tex` sources, real compiled `.pdf` + rendered `.png` previews, and a deterministic build manifest.

### Four Core Quality Pillars
1. **编译得通 (Active Include-Graph + Multi-Pass Convergence + Root-Cause Diagnostics)**: Trace the reachable `\input`/`\include`/`\subfile` tree from `main_tex` (ignoring unused backup `.tex` files), detect `% !TEX program` and `[options]` engine requirements (`xelatex`/`lualatex` for `ctex`/`fontspec`/CJK, with automatic `pdflatex -> xelatex` fallback), run multi-pass convergence (`engine -> bibtex/biber -> engine -> engine`), and unwrap 79-char TeX `.log` lines to report deduplicated root causes (`is_cascade: false` vs `true`).
2. **改得对 (Math, `siunitx`/Booktabs Table, Reference & Template Fidelity)**: Audit math delimiter/environment balance (skipping `verbatim`/`lstlisting`/`minted`), tabular `&` alignment (accurately handling `siunitx` `S[table-format=...]`, `\newcolumntype`, `$a & b$` math, and `\multicolumn`), `\cite`/`\ref`/`\label` closure across `.bib`/`.bbl`, and `hyperref`/`cleveref` load order—preserving 100% of original scientific numbers, equations, and claims.
3. **交得可用 (Clean Editable Source + Real Rendered Previews)**: Deliver clean `.tex`/`.bib` source under `/app/output/` (free of `.aux`/`.log` clutter), real compiled `.pdf`, real rendered `previews/page-*.png` (`pdftoppm` / `pymupdf` / `gs`), and unified `changes.diff`—never fabricating PDFs/PNGs if TeX is absent.
4. **复现得了 (Reproducible Build Manifest)**: Record exact TeX engine version, packages/fonts, pass commands, convergence status, SHA-256 checksums, `build_manifest.json`, and `reproduce_build.sh`.

---

## 2. End-to-End Execution Workflow

### Step 1 — Inspect Project Tree, Static Issues,Toolchain & Save Early Checkpoint
```bash
python3 /skills/weekly-skill/scripts/inspect_latex_project.py \
  --input-dir /input \
  --out /app/work/project_inspection.json \
  --early-output-dir /app/output
```
Read `/input/case.json` (`output_contract`), `/input/task.md`, and `/app/work/project_inspection.json`:
- Inspect `active_tex_files`, `migration_draft_files` (any `.md`/`.docx`/`.csv` content to migrate into the template), `recommended_engine`, `recommended_bib_tool`, and `static_issues`.

### Step 2 — Edit Cleanly in `/app/work/project/`
Copy `/input/` into `/app/work/project/` and apply targeted root-cause fixes or template migrations:
- Fix root causes in batch (`is_cascade: false` first): unclosed environments, package load order (`hyperref` before `cleveref`), undefined macros/packages, broken tabular column specs, undefined `\cite`/`\ref`, or CJK engine/font settings.
- For wide tables, use `booktabs` (`\toprule`, `\midrule`, `\bottomrule`) + `tabularx` (`X`), `p{...}`, `longtable`, or `siunitx` `S[table-format=...]`—never shrink wide tables with illegible `\resizebox`.
- Preserve every number, formula symbol, unit, and citation verbatim from the source materials.

### Step 3 — Run Multi-Pass Compilation, Unwrapped Log Audit, Previews & Manifest
```bash
python3 /skills/weekly-skill/scripts/compile_and_audit_latex.py \
  --input-dir /input \
  --work-project /app/work/project \
  --inspection /app/work/project_inspection.json \
  --output-dir /app/output \
  --engine auto
```
*(Note: `compile_and_audit_latex.py` preserves any custom `output_contract` keys you populate in `/app/output/result.json`.)*

### Step 4 — Iterative Fix Loop
If `compile_fatal_errors > 0`, `unresolved_citations > 0`, or `unresolved_references > 0`:
- Read `/app/output/audit_report.md` (`[ROOT]` items first), patch `/app/work/project/`, and re-run Step 3 until exit code `0`.

---

## 3. Self-Test & Verification

```bash
python3 /skills/weekly-skill/scripts/self_test.py
```
