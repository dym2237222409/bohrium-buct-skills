---
name: scipdf-faithful-translator
description: Bidirectional (EN<->ZH) terminology-locked, paragraph- and sentence-aligned scientific literature translation workflow with XY-Cut multi-column segmentation, 16K-safe batch translation (`locked_translation_batches.json` + `--translations-dir`), protected number/unit/formula/citation/DOI verification, compound-safe negation & scope polarity auditing, and bilingual provenance reporting. Do NOT trigger for pure Q&A or monolingual grammar polishing without translation.
---

# Scientific Literature Faithful Translator (`scipdf-faithful-translator`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task involves **translating scientific papers, technical sections, figure/table captions, tables, or structured JATS/JSON/XML/DOCX/LaTeX excerpts (EN→ZH or ZH→EN)** where **terminology consistency, 1-to-1 paragraph & sentence alignment, numerical/unit/formula/citation preservation, logical polarity (negation/hedging/conditions), and verbatim source traceability** are evaluated.
- **Negative Trigger Boundary**: Do **not** invoke for monolingual grammar polishing (use academic polisher) or pure factual Q&A without translation deliverables.

This Skill enforces quality mechanically across four pillars:
1. **术语稳 (Bidirectional Programmatic Terminology Locking)**: Extracts domain terms and paper-defined abbreviations, merges case-supplied glossaries (`Priority 1`), locks canonical translations in `locked_glossary.json`, **embeds `mandatory_terms` directly into every segment of `/app/work/locked_translation_batches.json`**, and programmatically audits/backfills every occurrence across Title, Abstract, Headings, Body, Tables, Captions, and Conclusion.
2. **段落全 (1:1 Paragraph & Sentence Completeness)**: Reconstructs 1/2-column reading order via XY-Cut + paragraph stitching for `.pdf`, and preserves true structural IDs with honest `page: null` for `.json`/JATS, `.xml`, `.docx`, `.html`, `.tex`, `.md`, `.txt`—assigning deterministic segment IDs (`S0001..SNNNN`) and sentence pairs (`S0001.1 ↔ T0001.1`).
3. **关系准 (Relational, Numerical & Symbol Fidelity)**: Verifies numbers, SI units, `[N]` / `(Author et al., Year)` / `\cite{}` citations, `Fig./Table/Eq.` ↔ `图/表/式` cross-references, inline LaTeX math, DOIs, and compound-safe bidirectional negation/hedging/conditional/concessive polarity.
4. **可核验 (Source Provenance & Honest Review Checklist)**: Exports `bilingual_translation.md`, `bilingual_table.md`, `translated_only.md`, `bilingual_segments.json`, `locked_glossary.json`, `translation_qa_report.md`, and contract-verified `/app/output/result.json`.

---

## 2. Skill Path Resolution & Bundled Resources

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

Bundled UTF-8 text resources:
- `scripts/inspect_case.py`: Discovers `/input/case.json`, `task.md`, source documents, and case glossaries; saves an early honest partial `/app/output/result.json`.
- `scripts/segment_and_extract_terms.py`: Multi-backend PDF (with geometric tables + adaptive `tesseract` OCR) and structured JSON/JATS/XML/DOCX/HTML/TEX/MD segmenter.
- `scripts/build_and_lock_glossary.py`: Priority-ordered bidirectional (EN↔ZH) glossary locker + `locked_translation_batches.json` injector.
- `scripts/verify_and_export_bilingual.py`: Batch-merging verifier (`--translations-dir` / `--translations-json`), alias backfiller, polarity/token auditor, and contract-safe exporter.
- `scripts/self_test.py`: End-to-end synthetic verification (2-column PDF + JATS JSON `page: null` + ZH→EN compound safety + batch directory merging).
- `resources/seed_scientific_glossary.json`, `resources/fidelity_rules.json`, `resources/translation_scoring_rubric.json`.
- `templates/glossary_schema.json`, `templates/result_template.json` & `examples/minimal_example.md`.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

> **16K-Token Budget Discipline**: DeepSeek-Reasoner has a 16,384-token response ceiling *including reasoning*. **Never** try to write 50–150 translated segments in a single monolithic JSON tool call! Always write compact per-batch files (`/app/work/batches/batch_001.json`, `batch_002.json`, ...) from `locked_translation_batches.json` and save incremental checkpoints via `--translations-dir /app/work/batches`.

### Step 1 — Inspect Case Inputs, Scope & Glossary Constraints

```bash
python "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json`, `/input/case.json`, and `/input/task.md` verbatim to confirm `case_id`, all `output_contract` fields/filenames, source path(s), translation direction (`en->zh` or `zh->en`), page/section scope, and any case-provided glossary (`glossaries_found`).

### Step 2 — Layout-Aware Segmentation & Candidate Term Extraction

```bash
python "${SKILL_DIR}/scripts/segment_and_extract_terms.py" \
  --source "<ACTUAL_SOURCE_PATH>" \
  --out-dir /app/work/segmented \
  --batch-chars 1800
```

- For non-PDF sources (`.json`, `.xml`, `.docx`, `.html`, `.tex`, `.md`), `page` stays `null` and true `block_id`/`paragraph_id` anchors are preserved—never fabricate `page: 1`.
- Review `/app/work/segmented/term_candidates.json` and write `/app/work/agent_terms.json` assigning accurate domain-specific translations for `frequent_technical_phrases`, `paper_abbreviation_definitions`, and `polysemy_decisions`.

### Step 3 — Lock Canonical Glossary & Generate Term-Enriched Batches

```bash
python "${SKILL_DIR}/scripts/build_and_lock_glossary.py" \
  --segments-json /app/work/segmented/source_segments.json \
  --candidates-json /app/work/segmented/term_candidates.json \
  --agent-terms-json /app/work/agent_terms.json \
  --out-glossary /app/work/locked_glossary.json \
  --out-locked-batches /app/work/locked_translation_batches.json
```
*(Add `--custom-glossary <PATH>` for every glossary discovered in Step 1 so case glossaries take Priority 1.)*

### Step 4 — Chunked Context-Carrying Batch Translation (`/app/work/batches/batch_XXX.json`)

Read `/app/work/locked_translation_batches.json`. For each batch `B001..BNNN`, write `/app/work/batches/batch_001.json` (`{"segments": [{"seg_id": "S0001", "target_text": "...", "rationale": "...", "uncertain_spans": []}]}`):
1. **100% Mandatory Term Compliance**: Use every segment's embedded `mandatory_terms` (`target_term`) verbatim across Title, Abstract, Headings, Body, Tables, Captions, and Conclusion.
2. **Protected Token Parity**: Preserve all numbers, precisions, SI units, `≤/≥/±`, inline math `$...$`, `Fig./Table/Eq.` numbers, DOIs, and `[N]` / `(Author et al., Year)` / `\cite{}` citations.
3. **Logical & Syntactic Fidelity**: Use `prev_context_tail` to disambiguate pronouns (`it`, `this`, `the latter`); preserve negation, epistemic hedging (`may/might`), conditions (`only when/unless`), bounds (`at least/no more than`), and concessions (`although/whereas`).
4. **Early Checkpoint**: After writing `batch_001.json` (on multi-batch papers), run Step 5 once with `--allow-partial` so an honest partial deliverable is saved early in `/app/output/`.

### Step 5 — Programmatic Verification, Repair & Contract-Compliant Export

```bash
python "${SKILL_DIR}/scripts/verify_and_export_bilingual.py" \
  --segments-json /app/work/segmented/source_segments.json \
  --translations-dir /app/work/batches \
  --glossary-json /app/work/locked_glossary.json \
  --case-json /input/case.json \
  --output-dir /app/output \
  --strict
```

- Fix any reported `glossary_violations`, `missing_segments`, or `fidelity_issues` in the corresponding batch file and re-run until `valid: true`.
- Verify `/app/output/result.json` populates every required `output_contract` key and copy deliverables to any custom filename specified in `case.json` / `task.md`.

---

## 4. Exception Handling Rules

- **Scanned / Missing Text Layer PDF**: `segment_and_extract_terms.py` invokes `tesseract` OCR automatically when installed and logs OCR caveats; if unavailable, sets `status: "partial"` / `"unverifiable"` and records exact pages in `uncertainty.human_takeover_locations`.
- **Image-Based Formulas or Tables**: Keep identifiers (`Eq. (1)`, `Fig. 2`) intact and disclose image-embedded content in `uncertainty.unverifiable_or_untranslated_spans`—never guess unreadable symbols.
- **Encrypted / Corrupted Source**: Report `is_encrypted: true` (`status: "unverifiable"`) without fabricating translations.

---

## 5. Self-Check

```bash
python "${SKILL_DIR}/scripts/self_test.py"
```
