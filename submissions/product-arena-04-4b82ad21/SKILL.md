---
name: scipdf-intro-related-writer
description: >
  Evidence-grounded Introduction and Related Work writing and verification skill. Separates author experimental
  evidence from reference literature, organizes background without empty clichés, groups related work by
  problem/method/evaluation dimensions rather than chronological paper dumps, derives research gaps directly
  from cited limitations/conflicts, aligns every contribution 1:1 with the author's actual methods/figures/tables/results,
  synchronizes publication-ready citations ([1..N], Author-Year, \cite{...}), and audits 100% provenance traceability.
---

# `scipdf-intro-related-writer` — Evidence-Grounded Introduction & Related Work Skill

## 1. Mission & Triggers

Invoke this skill whenever the user or evaluation harness asks to:
- Draft, revise, restructure, or audit a paper's **Introduction** and/or **Related Work** section (`写引言`, `整理相关工作`, `推导研究空白`, `提炼贡献`, `补引用`, `核对引用覆盖`).
- Turn raw research materials (author draft/outline, experiment tables/figures, literature notes, BibTeX/RIS/CNKI/CSV/JSON bibliographies, reference PDFs, or case instructions) into publication-ready prose with full claim-to-source traceability.

### Four Core Quality Pillars
1. **立得住 (Grounded Research Background)**: Anchor motivation in concrete research lineage, practical/scientific bottlenecks, and technical constraints—never empty openers (`近年来受到广泛关注`, `With the rapid development of...`).
2. **分得清 (Thematic Related Work Comparison)**: Group prior works by **problem setting, methodological route, or evaluation paradigm** (`>= 2` explicit thematic groups with `### 2.x` subsections) and compare conclusions, applicable conditions, and tradeoffs on unified axes—never sequential abstract concatenation.
3. **说得实 (Derived Research Gaps)**: Derive every research gap from explicit limitations, uncovered regimes, or conflicting findings of *cited* works (`cited_ids -> shared_limitation_or_conflict -> gap -> how_this_work_fills`). Distinguish evidence-backed statements from explicit `[AUTHOR_JUDGMENT]` or `[NEEDS_EVIDENCE]`.
4. **对得上 (1:1 Contribution Alignment & Synchronized Citations)**: Map every contribution bullet directly to concrete methods, tables, figures, or quantitative results present in the author's materials; render in-text citations cleanly (`[1]`, `[1–3]`, `(Author, Year)`, or `\cite{...}`) with a 100% synchronized `参考文献 / References` section.

---

## 2. Harbor Runtime & I/O Contract

1. **Read real inputs first**: Always inspect `/input/case.json`, `/input/task.md`, and every attached file under `/input/`. Never assume paper content from folder/case labels.
2. **Work directory (`/app/work/`)**: Store `material_manifest.json`, compact `writing_plan.json`, and decoupled `prose_draft.md`.
3. **Deliverables under `/app/output/`**:
   - `introduction_and_related_work.md` (publication-ready Section 1 Introduction [`1.1 Background`, `1.2 Research Gap`, `1.3 Contributions`] + Section 2 Related Work [thematic subsections] + synchronized `References / 参考文献`; plus `.tex` when requested).
   - `comparison_matrix.md` (localized Related Work comparison matrix + Gap Derivation table + Contribution 1:1 Alignment table).
   - `references_cited.md` and `references_cited.bib` (verified bibliography in exact citation appearance order).
   - `evidence_traceability.json` and `review_checklist.md`.
   - `result.json` (preserves `case_id` and **every original field** required by `output_contract`, plus honest `status`, `sources`, `uncertainty`, and `change_records`).
4. **Token Budget Discipline (16,384-Token Ceiling)**: Decouple structured JSON (`writing_plan.json`) from rich full-length academic prose (`prose_draft.md`) so neither file risks output truncation or JSON escaping errors!

---

## 3. End-to-End Execution Workflow

### Step 1 — Inspect & Index All Input Materials (+ Save Early Checkpoint)
Run `scripts/inspect_materials.py` before drafting:
```bash
python3 /skills/weekly-skill/scripts/inspect_materials.py \
  --input-dir /input \
  --out /app/work/material_manifest.json \
  --early-output-dir /app/output
```
What this script produces:
- Strictly separates **author materials** (including inline experimental facts in `case.json` / `task.md`, with **zero truncation** of numeric tokens) from **reference literature** (`.bib` with deep nested braces, `.ris`, `.enw`, CNKI `.txt`, `.nbib`, `.csv`, JSON/JSONL, and full-text reference PDFs).
- Detects target `language` (`zh` / `en`) and `citation_style` (defaults to clean sequential `numeric` `[1]`, `[2]` unless `author-year`, `latex-cite`, or `pandoc-key` is requested).

### Step 2A — Author Compact Structured Plan (`/app/work/writing_plan.json`)
Following `templates/writing_plan_schema.json` and `resources/comparison_taxonomy.json`, write `/app/work/writing_plan.json` (omit `prose_sections` here so the JSON stays compact and fast):
1. **`background_claims`**: Context -> specific technical bottleneck -> why now, with `evidence_type` and `source_ids`.
2. **`related_work_groups`**: `>= 2` thematic groups (`group_title`, `grouping_axis`, `>= 2` `comparison_dimensions`, `works[]` with `ref_id`, `core_method`, `key_finding`, `applicable_condition`, `limitation`, `source_locator`, and comparative `group_synthesis`).
3. **`gap_derivations`**: Links `derived_from_refs` -> `limitation_or_conflict` -> `gap_statement` -> `how_this_work_addresses`.
4. **`contributions`**: Links `statement`, `supporting_evidence` (exact Table/Figure/Section in `author_evidence_index`), `numeric_claims[]`, and `scope_boundary`.
5. **`uncertainties` & `change_records`**: Honest log of material gaps, unverified refs, and scope limits.

### Step 2B — Draft Rich Academic Prose (`/app/work/prose_draft.md`)
Write `/app/work/prose_draft.md` using four clear Markdown headings:
```markdown
## Research Background
(Substantive domain context, concrete technical bottleneck, and motivation — NO empty clichés. Cite verified ref_ids as [@ref_id1; @ref_id2].)

## Research Gap
(Synthesize how the limitations/conflicts of cited routes create the exact gap addressed in this study [@ref_id1; @ref_id3].)

## Contributions
(Crisp, verifiable summary of method + experimental findings anchored to Table X / Figure Y and exact author numbers.)

## Related Work
### 2.1 <Thematic Group 1 Title>
(Comparative synthesis across works in Group 1 on shared dimensions [@ref_id1; @ref_id2]...)

### 2.2 <Thematic Group 2 Title>
(Comparative synthesis contrasting Group 2 against Group 1 [@ref_id3; @ref_id4]...)
```
- **Citation Convenience**: Write `[@ref_id]` (e.g. `[@zhang2022mem; @wang2024hybrid]`) in `prose_draft.md`! `audit_and_compile_intro.py` automatically verifies every `ref_id` against `literature_inventory` and renders them into synchronized `[1, 2]` (for `numeric`), `(Zhang et al., 2022; Wang & Kim, 2024)` (for `author-year`), `\cite{...}` (for `latex-cite`), or `[@...]` (for `pandoc-key`)!

### Step 3 — Run 7-Gate Audit & Compile Final Deliverables
```bash
python3 /skills/weekly-skill/scripts/audit_and_compile_intro.py \
  --manifest /app/work/material_manifest.json \
  --plan /app/work/writing_plan.json \
  --prose /app/work/prose_draft.md \
  --output-dir /app/output
```
The auditor enforces **7 deterministic gates**:
1. **Four-Part Structural Completeness**: Background, Research Gap, Contributions, and Related Work all substantive and linked.
2. **Cliché & Empty-Opener Lint**: Rejects generic filler openers (`近年来受到广泛关注`, `With the rapid development of...`).
3. **Thematic Grouping & Anti-Listing Check**: Requires `>= 2` thematic groups with `>= 2` comparison dimensions and cross-work synthesis; blocks chronological abstract dumps.
4. **Gap Derivation Chain Verification**: Every gap cites `>= 1` verified `ref_id` and states both limitation/conflict and how this work addresses it.
5. **Contribution ↔ Evidence 1:1 Alignment**: Verifies supporting Table/Figure/Section locators and grounds all factual numbers against `author_evidence_index`.
6. **Citation Integrity & Coverage**: 100% of in-text citations resolve to `literature_inventory` (zero fabricated refs), with synchronized bibliography numbering.
7. **Traceability & Uncertainty Honesty**: Rejects unsupported overclaims (`首次彻底解决`, `completely solves all`) and preserves all `output_contract` fields in `result.json`.

### Step 4 — Iterative Repair Loop
If `overall_pass` is `false`, inspect `/app/output/review_checklist.md`, fix the offending section in `writing_plan.json` or `prose_draft.md`, and re-run Step 3 until `error_count == 0`.

---

## 4. Edge Cases & Exception Handling

| Scenario | Required Action |
|---|---|
| **Empty or missing bibliography** | Do NOT fabricate citations. Mark `status: "partial"`, insert `[CITATION_NEEDED: <topic>]`, and list needed literature slots in `uncertainties`. |
| **Author results/tables incomplete** | Keep contribution claims strictly within available facts; set `verification_status: "needs_author_confirmation"` and tag `[NEEDS_AUTHOR_CONFIRMATION]`. |
| **Conflicting findings across cited papers** | Highlight as a primary basis for the **Research Gap**, citing both sides and their differing experimental conditions. |
| **LaTeX output requested** | Set `"target_format": "both"` in `writing_plan.json`; compiler emits localized, LaTeX-escaped `introduction_and_related_work.tex` + `references_cited.bib`. |

---

## 5. Self-Test & Verification

```bash
python3 /skills/weekly-skill/scripts/self_test.py
```
