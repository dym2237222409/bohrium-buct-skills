---
name: scipdf-academic-polisher
description: >
  Evidence-grounded academic language polishing Skill for Chinese, English, and bilingual scientific manuscripts
  (journal articles, theses, grant proposals, rebuttals, abstracts; Markdown, plain text, LaTeX, DOCX, PDF).
  Performs minimal-edit sentence-level polishing with glossary-driven cross-section terminology consistency,
  automated 7-gate semantic/fact preservation (numbers, units, citations, cross-refs, LaTeX math,
  claim-strength/hedge conservation including anti-hedge-erasure, causality vs correlation, compound-safe negation scope),
  before/after quality gain scorecards, and auditable original-to-revised change logs. Do NOT trigger on pure Q&A,
  literature summarization, or tasks that do not request polishing, proofreading, or linguistic revision.
---

# Academic Language Polishing Skill (`scipdf-academic-polisher`)

## 1. Purpose, Triggering & Non-Triggering Boundary

Use this Skill **only** when the task asks to polish, proofread, copy-edit, tighten academic register, fix grammar/Chinglish/translationese, or unify terminology/abbreviations in an academic text or manuscript draft.
**Do NOT modify source text** when the user only asks factual questions, literature summaries, or conceptual explanations without requesting text editing.

This Skill enforces four non-negotiable academic polishing guarantees:
1. **改得对 (Accurate Correction)**: Fix genuine grammar, syntax, agreement, article/preposition, tense/voice, collocation, redundant nominalization, punctuation, and Chinglish/literal-translation errors rather than masking them with vague paraphrasing.
2. **说得像 (Register & Terminology Consistency)**: Match the target academic genre (`journal_article`, `thesis`, `grant_proposal`, `rebuttal`, `abstract`), eliminate colloquial/promotional/absolutist tone, enforce a unified glossary across all sections, and standardize first-mention abbreviations (`Full Term (ABBR)`).
3. **没改坏 (Zero Semantic/Fact Drift — Minimal Edit)**: Preserve **100%** of numerical values, uncertainties (`±`), units, p-values, currency budgets (`$50,000`), citations (`[1]`, `[1–3]`, `(Author, 2020)`, `\cite{...}`), cross-references (`Fig. 1`, `Table 2`, `Eq. (3)`, `\ref{...}`), LaTeX math (`$...$`, `\[...\]`), negation scope, causality vs. correlation, and **claim/hedge strength** (`may/suggests/indicates/可能` must NEVER disappear into bare unhedged assertions OR be inflated to `proves/directly causes`).
4. **讲得清 (Auditable Sentence-Level Traceability)**: Deliver BOTH the complete ready-to-use polished manuscript AND itemized sentence-level revision tables (`revision_log.md`, `bilingual_comparison.md`, `changes.diff`) backed by automated 7-gate verification and a before/after quality gain scorecard.

---

## 2. Runtime Contract & Workspace Layout (Harbor / Local)

- **Skill root**: `/skills/weekly-skill` (or local `submissions/product-arena-02-7051d92d`).
- **Inputs**: `/input/case.json`, `/input/task.md`, and actual manuscript/glossary/style files referenced therein. **Always read the actual files**—never assume content from folder names or domain labels.
- **Working directory**: `/app/work` (intermediate `segmented_case.json`, compact `edits_draft.json` or chunked `/app/work/edits_batches/batch_*.json`).
- **Final deliverables**: `/app/output/`:
  - `polished_manuscript.<ext>` (`.md` / `.tex` / `.txt` matching source; plus `.docx` when applicable)
  - `bilingual_comparison.md` (side-by-side original vs. revised + inline word diff `[ -old- ][ +new+ ]`)
  - `revision_log.md`, `revision_log.jsonl`, and `changes.diff`
  - `glossary_and_abbreviations.json` and `glossary_and_abbreviations.md`
  - `qa_audit_report.json` and `qa_audit_report.md` (7-gate audit + before/after quality gain scorecard + human confirmation list)
  - `result.json` (preserves `case_id` and **ALL** original `output_contract` fields from `/input/case.json`, plus honest `status`, `sources`, `uncertainty`, and `change_records`)

---

## 3. Standard Execution Pipeline (4 Steps)

### Step 1: Inspect Case, Save Early Checkpoint & Segment Manuscript
Run `scripts/inspect_and_segment.py` against `/input/case.json` and `/input/task.md` (passing `--early-output-dir /app/output` writes an immediate safe partial `result.json` checkpoint):

```bash
python3 /skills/weekly-skill/scripts/inspect_and_segment.py \
  --case /input/case.json \
  --task /input/task.md \
  --out /app/work/segmented_case.json \
  --early-output-dir /app/output
```

What this script produces deterministically:
- Detected target register (`journal_article` / `thesis` / `grant_proposal` / `rebuttal` / `abstract`), target language (`en` / `zh` / `bilingual`), and normalized `output_contract` requirements.
- Stable sentence units (`S001`, `S002`, ...) with `section`, `paragraph_id`, `source_file`, `line_range`, and preserved Markdown lists / LaTeX environments.
- Pre-extracted **protected anchors** per sentence (numbers/units/currencies, citations, cross-refs, LaTeX math, URLs) and **pre-audit flags** (`pre_audit_summary.flagged_sentence_ids`) highlighting Chinglish, promotional hyperbole, tentative hedges, and negations.
- Parsed glossary entries + **automatic glossary conflict detection** (`glossary_conflicts`).

### Step 2: Plan Glossary, Abbreviation Table & Token-Safe Minimal Edits
Read `/app/work/segmented_case.json` plus `resources/style_profiles.json`, `resources/hedge_causality_lexicon.json`, and `resources/edit_taxonomy.json`.

Construct `/app/work/edits_draft.json` (or chunked `/app/work/edits_batches/batch_01.json`, `batch_02.json`, ... for manuscripts >80 sentences so no single LLM response approaches the **16,384-token** ceiling):
1. **Glossary & Abbreviation Locking**:
   - Honor any user-supplied glossary first. If the supplied glossary has internal conflicts (`glossary_conflicts`), **do NOT silently pick one**—keep the conflict surfaced, choose the domain-standard form provisionally, and mark affected sentences `needs_human_confirmation: true` with an explicit `confirmation_note`.
   - Build a unified terminology table (`glossary`) for all recurring technical terms and variants across sections.
   - Standardize abbreviations at their **first occurrence** (`Full Name (ABBR)`) and use `ABBR` consistently thereafter (Abstract + Main Text independent definitions are automatically recognized).
2. **Compact Zero-Copy Patch Mode (Token Budget Discipline)**:
   - Include **only** sentences that you actually modify (or flag with `needs_human_confirmation: true`), and **omit `"original"`** in each patch object—`audit_and_compile_polish.py` restores `"original"` and every untouched sentence/heading/table verbatim from `segmented_case.json`!
   - Prefer surgical minimal edits over wholesale paragraph rewrites. Use `"chinglish_restructure"` or `"syntax_clarity"` only when fixing severe literal translation, redundant nominalization, or broken clause structure.
   - **Conserve Epistemic Hedges**: Never let tentative hedges (`may`, `might`, `suggests`, `indicates`, `可能`, `初步表明`) vanish during rewriting, and never inflate correlational statements (`associated with`) into causal ones (`causes`, `leads to`).
   - **Standard Formatting Repairs Permitted**: Standardizing `Figure 2` -> `Fig. 2`, `[1, 2, 3]` -> `[1–3]`, `350℃` -> `350 °C`, `1000 h` -> `1,000 h`, or `cm-2` -> `cm⁻²` is natively recognized as equivalent by Gates 1 & 2.
   - Provide specific `edit_types` (from `resources/edit_taxonomy.json`) and a concrete, third-party-verifiable `reason` for every modified sentence.

### Step 3: Run Automated 7-Gate Audit & Compile All Deliverables
Run `scripts/audit_and_compile_polish.py` (supports `--edits` or `--edits-dir`):

```bash
python3 /skills/weekly-skill/scripts/audit_and_compile_polish.py \
  --segmented /app/work/segmented_case.json \
  --edits /app/work/edits_draft.json \
  --resources /skills/weekly-skill/resources \
  --out-dir /app/output
```

*(Or `--edits-dir /app/work/edits_batches` when writing batched JSON files.)*

The compiler executes **7 verification gates** on every sentence:
1. **Gate 1 — Number / Unit / Stat Invariance**: Catches dropped, altered, or newly invented numbers, tolerances (`±`), units, currencies, or `p`-values while allowing standard formatting cleanup (`1,000` vs `1000`, `℃` vs `°C`, `cm-2` vs `cm⁻²`).
2. **Gate 2 — Citation & Cross-Ref Integrity**: Catches dropped, renumbered, or corrupted citations and figure/table/equation pointers while allowing house-style compression (`[1, 2, 3]` -> `[1–3]`, `Figure 2` -> `Fig. 2`).
3. **Gate 3 — LaTeX / Math / Markup Preservation**: Verifies `$...$`, `\(...\)`, `\[...\]`, `\begin{...}` blocks (with currency `$50,000` safely masked) and Markdown/LaTeX heading hierarchy.
4. **Gate 4 — Claim-Strength, Anti-Hedge-Erasure, Causality & Compound-Safe Negation**: Blocks claim inflation (`suggests` -> `proves`), **hedge erasure** (`may increase` -> `increases`), correlation-to-causation jumps, and propositional negation flips (safely ignoring Chinese non-negation compounds like `非常`, `不同`, `无机`, `非线性`, `未来` and English `not only`).
5. **Gate 5 — Glossary & Cross-Section Abbreviation Consistency**: Verifies zero deprecated term variants survive anywhere in the text and checks first-mention abbreviation order.
6. **Gate 6 — Target Register & Anti-Promotional / Chinglish Lint**: Warns if Chinglish clichés or colloquialisms remain in the polished output.
7. **Gate 7 — Minimal-Edit Ratio & Explainability Check**: Verifies reasonable edit ratios and ensures every changed sentence includes valid `edit_types` and `reason`.

### Step 4: Inspect Gate Failures, Repair & Finalize
- Inspect `/app/output/qa_audit_report.json`.
- If ANY **hard failure** (`ERROR`) occurs (`hard_error_count > 0`), fix the offending sentence in `/app/work/edits_draft.json` (or its batch file) and re-run `audit_and_compile_polish.py --strict` until `hard_error_count == 0`.
- Verify `/app/output/result.json` contains `case_id`, all original `output_contract` fields, `status: "completed"`, `sources`, `uncertainty`, and `change_records`.

---

## 4. Handling Edge Cases & Anomalies

| Anomaly / Edge Case | Required Action |
| :--- | :--- |
| **Pure Q&A / non-editing prompt** | Do NOT polish or rewrite the text; answer the question directly and log `status: "not_triggered_non_polishing_request"`. |
| **Ambiguous or missing target register** | Default to `journal_article`, record assumption in `uncertainty`, and flag for human confirmation. |
| **Glossary internal conflict** | Keep conflicting targets in `glossary_conflicts`, apply the domain-standard form provisionally, mark affected sentences `needs_human_confirmation: true`. |
| **Long manuscript (>80 sentences)** | Write chunked batch files under `/app/work/edits_batches/batch_01.json`, `batch_02.json`, ... (Patch Mode, omitting unchanged sentences and `"original"`), and compile incrementally via `--edits-dir`. |
| **Mixed LaTeX / Markdown / CJK-EN-JP text** | Protect math/commands/code/list spans strictly; preserve original markup syntax; flag unexpected third-language tokens rather than deleting them. |
| **Source factual error or contradiction** | Do NOT silently alter numbers or scientific claims during language polishing; preserve the original claim and add an explicit `human_review_items` warning. |

---

## 5. Self-Test & Offline Verification

```bash
python3 /skills/weekly-skill/scripts/self_test.py
```

Validates negative 7-gate rejection (claim inflation, **hedge erasure**, dropped numbers/citations, negation flip, glossary drift, glossary conflict) and positive end-to-end compilation (including Chinese compound negation safety, grant currency `$50,000`, formatting normalization, Patch Mode + `--edits-dir` batching, and JSON-Schema `output_contract` preservation).
