---
name: scipdf-citation-manager
description: >
  End-to-end academic reference and citation management Skill for scientific manuscripts
  (Markdown, plain text, LaTeX, DOCX, PDF, and embedded-bibliography drafts) and multi-format
  libraries (BibTeX, RIS, EndNote .enw/.xml, CNKI exports, PubMed .nbib/MEDLINE, CSV/TSV,
  JSON/JSONL, reference PDFs). Trigger when inserting/relocating citations, synchronizing and
  renumbering in-text markers and reference lists, deduplicating bilingual/preprint/multi-DB
  references, converting styles (GB/T 7714-2015 numeric & author-year, APA 7th, IEEE, Vancouver,
  Nature, ACS, Chicago, Footnote numeric, LaTeX BibTeX), or auditing citation authenticity and
  claim-to-reference alignment. Do NOT trigger for open-ended literature search without local
  materials, standalone prose drafting of full paper sections without citation management, or
  non-academic copyediting unrelated to references/attributions.
---

# Academic Reference & Citation Management Skill (`scipdf-citation-manager`)

## 1. Purpose, Core Guarantees & Triggering Boundary

- **Positive Trigger Conditions**: Inserting or relocating claim-level citations; synchronizing/renumbering in-text markers, tables/captions, footnotes, and reference lists after edits; deduplicating multi-source libraries (BibTeX, RIS, EndNote `.enw`/`.xml`, CNKI, PubMed `.nbib`, CSV/TSV, JSON/JSONL, reference PDFs, or embedded `References`/`参考文献` sections); converting citation styles; auditing fabricated/orphan citations and claim-to-reference alignment.
- **Negative Trigger Conditions (Value Boundary)**: Do not use as an internet search crawler (operates deterministically on local `/input` files without fabricating external metadata), nor for standalone full-paper drafting where no reference/citation task is requested.

This Skill enforces four non-negotiable guarantees:
1. **挂得对 (Claim-Level Placement)**: Place citations directly at the specific claim clause or sentence requiring attribution—never blindly dump all citations at paragraph end or attach them to figure/table captions unless attributing the figure source. Supports sequential numeric (`[1-3]` / `<sup>1–3</sup>`), author-year (`(Zhang et al., 2023a)`), LaTeX (`\cite{...}`), and **footnote numeric (`[^1]`)** styles.
2. **编得顺 (Lossless Synchronized Renumbering & Zero-Copy Patching)**: Preserves Markdown tables, bullet/numbered lists, code/math blocks, DOCX tables/footnotes, and LaTeX environments verbatim. Pre-links existing `[k]`, `\cite{key}`, and `(Author, Year)` markers across **untouched** sentences so Zero-Copy Patch edits renumber the entire manuscript and strip old embedded `## References` / `## 参考文献` sections without ever duplicating bibliography blocks.
3. **收得净 (Explainable Bilingual & Preprint Deduplication + Transitive Guard)**: Merges duplicate records across BibTeX/RIS/EndNote/CNKI/PubMed/PDFs, preprint (`arXiv`/`bioRxiv`) vs. peer-reviewed versions, and **bilingual CNKI Chinese (`王明`) ↔ English (`Wang, Ming`) records** via a built-in CJK-surname-to-Pinyin matcher—while enforcing a **Transitive Anti-False-Merge Guard** so distinct DOIs or same-author-same-year distinct works are never merged directly or transitively.
4. **对得上 (Source Verification & Claim-to-Reference Honesty)**: Never fabricates DOIs, page numbers, venues, or bibliographic records. Extracts abstracts and full-text snippets from reference PDFs when provided; flags orphan citations, missing fields, field conflicts, and `insufficient_evidence_in_metadata` or `mismatch` claims transparently.

---

## 2. Runtime Contract & Output Layout (Harbor / Local)

- **Skill root**: `/skills/weekly-skill` (or local `submissions/product-arena-03-429cc14d`).
- **Inputs**: `/input/case.json`, `/input/task.md`, manuscript files (`.md`, `.txt`, `.tex`, `.docx`, `.pdf`, or inline `case.json` fields), and bibliography files (`.bib`, `.ris`, `.enw`, `.xml`, `.nbib`, `.csv`, `.tsv`, `.json`, `.jsonl`, `.txt`, `papers/*.pdf`, or embedded manuscript bibliographies).
- **Working directory**: `/app/work` (`parsed_case.json`, `deduped_refs.json`, `citation_plan_draft.json`, `citation_plan.json`).
- **Final deliverables**: `/app/output/`:
  - `manuscript_updated.md` (plus `manuscript_updated.tex` for LaTeX and styled `manuscript_updated.docx` + PDF/PNG previews when Office tools exist)
  - `references_formatted.md`, `references_clean.bib`, and `references_clean.ris`
  - `dedup_and_merge_report.json` & `dedup_and_merge_report.md` (merge rationale + `kept_separate_audit` + `field_conflicts`)
  - `citation_audit_report.json` & `citation_audit_report.md` (6-gate audit, `old_to_new_map`, claim-to-reference matrix, `human_review_items`)
  - `result.json` (contract-safe: preserves `case_id` and binds all `output_contract` properties/required fields without dumping raw JSON-Schema definitions)

---

## 3. Standard Execution Pipeline (4 Steps)

### Step 1: Parse Manuscript, Embedded Bibliographies & Multi-Format Libraries (Early Partial `result.json`)
Run `scripts/parse_bib_and_manuscript.py` (passing `--output-dir /app/output` writes an immediate honest partial `result.json` early):

```bash
python /skills/weekly-skill/scripts/parse_bib_and_manuscript.py \
  --case /input/case.json \
  --task /input/task.md \
  --out /app/work/parsed_case.json \
  --output-dir /app/output
```

- Safely separates manuscript vs. bibliography roles in `case.json` (supporting inline manuscript text and inline reference arrays without path-length errors).
- Automatically splits and parses embedded `## References` / `## 参考文献` / `\begin{thebibliography}` sections at the bottom of manuscripts (`orig_number` preserved, duplicate reference headings prevented).
- Losslessly preserves Markdown tables, lists, code/math blocks, DOCX tables/footnotes, and LaTeX preamble/environments.

### Step 2: Explainable Deduplication, Bilingual Merging & Pre-Linked Draft Generation
Run `scripts/deduplicate_refs.py`:

```bash
python /skills/weekly-skill/scripts/deduplicate_refs.py \
  --parsed /app/work/parsed_case.json \
  --rules /skills/weekly-skill/resources/dedup_rules.json \
  --out /app/work/deduped_refs.json \
  --draft-plan /app/work/citation_plan_draft.json
```

- Executes 4 deterministic tiers (`Tier1` DOI/arXiv/PMID, `Tier2` Preprint↔Published & PDF Full-Text↔Metadata, `Tier3` Cross-DB, `Tier3B` Bilingual CNKI Chinese↔English via CJK-Pinyin surname & English-title / year-volume-page matching) with **Transitive Anti-False-Merge Guard**.
- Automatically resolves existing citations (`[k]`, `^[k]`, `<sup>k</sup>`, `[^k]`, `\cite{key}`, `(Author, Year)`) across all manuscript sentences into canonical `{{CITE:REFxxx}}` placeholders and emits **`/app/work/citation_plan_draft.json`**.

### Step 3: Build Claim-Level Citation Plan (`citation_plan.json` — Pre-Linked Draft or Zero-Copy Patch Mode)
Inspect `/app/work/citation_plan_draft.json`, `/app/work/deduped_refs.json`, `/input/case.json`, and `/input/task.md`, then write `/app/work/citation_plan.json` (schema: `templates/citation_plan_schema.json`):
1. **Target Style**: Choose `gbt7714_numeric`, `gbt7714_author_year`, `apa7`, `ieee`, `vancouver`, `nature`, `acs`, `chicago_author_year`, `footnote_numeric`, or `latex_bibtex`.
2. **Two Token-Efficient Authoring Modes**:
   - **Zero-Copy Patch Mode (Recommended for long manuscripts)**: Set `"patch_mode": true` and list **only** sentences being modified, inserted (`"insert_after_sentence_id": "S003"`), relocated, or deleted (`"action": "delete"`) in `"sentence_patches"` (or `"sentences"`). Untouched sentences keep their full text/tables AND their pre-linked existing citations are automatically preserved and renumbered in sequence!
   - **Full Draft Edit Mode**: Copy `/app/work/citation_plan_draft.json` to `/app/work/citation_plan.json` and refine `{{CITE:REFxxx}}` positions directly.
   - Note: Avoid leaving old markers next to placeholders (`[2]{{CITE:REF001}}`); `sync_format_and_verify.py` also auto-strips residual adjacent markers as a safety net.
3. **Claim-to-Reference Alignment (`claim_alignments`)**: Record `(sentence_id, ref_id)` verification (`supported` | `partial_support` | `mismatch` | `insufficient_evidence_in_metadata` | `fabricated_or_unverified`) grounded in actual title/abstract/PDF full-text snippets.

### Step 4: Synchronize Numbering, Convert Formats & Run 6-Gate Audit
Run `scripts/sync_format_and_verify.py`:

```bash
python /skills/weekly-skill/scripts/sync_format_and_verify.py \
  --parsed /app/work/parsed_case.json \
  --deduped /app/work/deduped_refs.json \
  --plan /app/work/citation_plan.json \
  --styles /skills/weekly-skill/resources/citation_styles.json \
  --out-dir /app/output
```

Runs 6 deterministic quality gates (`Gate1_NoOrphanCitations`, `Gate2_BibliographySync`, `Gate3_ContiguousNumbering` including duplicate/adjacent bracket detection `[2][1]`, `Gate4_MetadataCompleteness`, `Gate5_ClaimAlignmentCoverage`, `Gate6_PlacementHygiene`). Fix any `ERROR` in `citation_audit_report.json` and re-run Step 4.

---

## 4. Base-Agent vs. Skill-Agent Comparison & Value Boundary

| Failure Mode on Real Manuscripts | Base Agent (Prompt-Only) | Skill-Equipped Agent (`scipdf-citation-manager`) |
| :--- | :--- | :--- |
| **Long-manuscript renumbering drift** | Misses mid-paragraph `[k]` updates after inserting/deleting a citation; truncates tables or untouched sections under 16k token limits. | **Zero-Copy Patch Mode + Pre-Linked Backbone**: 100% lossless preservation of untouched prose/tables/LaTeX; deterministic `1..N` order-of-first-appearance renumbering. |
| **Embedded `## References` duplication** | Appends a second `## References` block while leaving stale `[1]..[N]` list above. | Auto-splits and parses embedded `References` / `参考文献` / `thebibliography` in Step 1, emitting a single synchronized bibliography. |
| **Bilingual CNKI + SCI & Preprint duplicates** | Either leaves `arXiv` + journal or CNKI Chinese (`王明`) + BibTeX (`Wang, Ming`) duplicated, or false-merges two 2023 papers by `Zhang, W.`. | 4-tier explainable union-find with 180-surname CJK↔Pinyin matcher + **Transitive Anti-False-Merge Guard** (`kept_separate_audit`). |
| **Hallucinated metadata & silent mismatch** | Invents missing DOIs/pages or outputs `[Venue Missing]` on arXiv preprints. | Zero fabrication; formats `[EB/OL]`/`[C]`/`[M]`/`[D]` accurately and logs `missing_fields` + `claim_alignments` for audit. |

---

## 5. Self-Test & Offline Verification

```bash
python /skills/weekly-skill/scripts/self_test.py
```
