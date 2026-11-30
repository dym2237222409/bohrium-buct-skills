---
name: scipdf-nanopub-extractor
description: Atomic scientific assertion decomposition, minimal sufficient evidence binding (with multi-passage table+text support and strict per-paper metadata isolation), 4-graph Nanopublication (Head/Assertion/Provenance/Pubinfo) generation, 6-gate mechanical quality auditing, downstream query CLI, and W3C TriG/JSON-LD/N-Quads/JSONL serialization. Do NOT trigger for general prose summarization or translation without atomic claim-evidence extraction.
---

# Scientific Nanopublication Extractor & Validator (`scipdf-nanopub-extractor`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **converting scientific literature claims into atomic, falsifiable, machine-readable Nanopublications** with verbatim minimal evidence snippets, strict per-paper provenance chains, controlled OBO RO/SIO/SEPIO relation IRIs, and W3C RDF serializations (`TriG`, `JSON-LD`, `N-Quads`, `JSONL`).
- **Negative Trigger Boundary**: Do **not** invoke for free-form narrative literature reviews, translation, or formatting-only citation tasks.

This Skill enforces the four Nanopublication quality pillars mechanically:
1. **拆得细 (Atomic Falsifiable Decomposition)**: Splits multi-clause conclusions, causal chains, and contrasts into single-sentence falsifiable assertions (`<= 300` chars, `1` sentence—safely protecting `E. coli`, `wt. %`, `ca. 250`, `Fig. 1`) with explicit `conditions_and_scope` and `negated` flags.
2. **对得上 (Minimal Sufficient Evidence Binding)**: Indexes JATS/JSON (`jats_paragraph_id`, `page: null`—never inventing PDF page 1), JATS XML (`<sub/>`/`<sup/>`/tables), and PDFs (XY-Cut 2-column + geometric tables `TABxx` + adaptive `tesseract` OCR), emits ranked `claim_candidate_passages.json`, supports cross-text+table `passage_ids`, and enforces 6 `evidence_type` categories.
3. **追得回 (Strict Per-Paper Metadata Isolation & Trusty SHA-256 Hash)**: Isolates each paper's own `source_id`, `paper_title`, `paper_authors`, `paper_year`, `paper_doi_or_id`, and `source_sha256` (Paper 1 metadata NEVER leaks onto Paper 2!), computes deterministic `urn:nanopub:RA...` Trusty IDs, removes duplicates, and flags opposite-polarity regime/cross-paper conflicts.
4. **读得懂 (Standards-Compliant Serializations & Downstream Query CLI)**: Exports URL-safe, `rdflib`-verified W3C `nanopublications.trig`, `nanopublications.jsonld`, `nanopublications.nq`, `nanopublications.jsonl`, `nanopub_audit_report.md`, and provides `scripts/query_nanopubs.py` for programmatic retrieval.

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
- `scripts/inspect_case.py`: Discovers `/input/case.json`, `task.md`, `corpus-manifest.json`, and source papers; initializes early honest `/app/output/result.json`.
- `scripts/index_source_passages.py`: Multi-format & multi-paper passage indexer + `claim_candidate_passages.json` high-signal claim ranker.
- `scripts/build_and_validate_nanopubs.py`: 6-gate validator (supporting `--draft-json` AND chunked `--draft-dir`), deduplicator, conflict detector, and 4-format W3C serializer.
- `scripts/query_nanopubs.py`: Downstream CLI to filter/query exported Nanopublications by `--subject`, `--relation`, `--object`, `--evidence-type`, `--source-id`, or `--doi`.
- `scripts/self_test.py`: Positive & negative end-to-end verification (including 2-paper metadata isolation, `E. coli` / SICI DOI safety, batch merging, and query CLI).
- `resources/controlled_relations.json` (29 OBO-mapped relations + synonym auto-mapper), `resources/field_dictionary.json`, `resources/synthetic_nanopub_benchmark.json`.
- `templates/assertions_draft_schema.json`, `templates/result_template.json`, `examples/minimal_example.md`, and `examples/sample_20_assertions.json` (20 complete 4-graph synthetic examples).

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

> **16K-Token Budget Discipline**: DeepSeek-Reasoner has a 16,384-token response ceiling *including reasoning*. Read `/app/work/indexed/claim_candidate_passages.json` first to locate high-value claims rapidly, and for large or multi-paper corpora write compact batch files (`/app/work/assertion_batches/batch_01.json`, `batch_02.json`, ~10–15 assertions per file) consumed via `--draft-dir` so JSON tool calls never truncate!

### Step 1 — Inspect Case Inputs & Save Early Honest Checkpoint

```bash
python "${SKILL_DIR}/scripts/inspect_case.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/case_manifest.json`, `/input/case.json`, and `/input/task.md` verbatim to confirm `case_id`, all `output_contract` fields/filenames, and target scope.

### Step 2 — Index Source Passages & Rank High-Signal Claim Candidates

```bash
python "${SKILL_DIR}/scripts/index_source_passages.py" \
  --input-dir /input \
  --out-dir /app/work/indexed
```

Inspect `/app/work/indexed/claim_candidate_passages.json` and `/app/work/indexed/indexed_passages.json`:
- Verify each independent paper's `source_id`, `doi`, `title`, `authors`, `year`, and `location_type` (`jats_paragraph_id` keeps `page: null`; `pdf_page_bbox` records physical `page` + `bbox`).

### Step 3 — Decompose Claims into Atomic Assertions (`/app/work/assertion_batches/*.json` or `/app/work/assertions_draft.json`)

Following `templates/assertions_draft_schema.json` and `resources/controlled_relations.json`:
1. **High Recall + Strict Atomicity**: Cover Results, Quantitative Comparisons, Mechanisms, Null/Negative Findings, and Limitations across **all** provided papers (typically 12–28 atomic assertions), splitting any compound clause (*"X increases A while decreasing B"*) into separate assertions.
2. **Controlled Relations & Honest Evidence Types**: Pick `relation` from `controlled_relations.json` (29 OBO relations) and `evidence_type` from the 6 allowed categories (`direct_experimental`, `direct_computational`, `direct_tabular`, `direct_mathematical_proof`, `indirect_inference`, `cited_prior_work`).
3. **Minimal Verbatim Evidence**: Set `minimal_evidence_quote` to the exact substring (`15–520` chars, or `>= 8` CJK chars; `...` allowed to trim parentheticals) from `indexed_passages.json`. Use `passage_ids: ["P0012", "TAB01"]` when a claim combines prose and table cells.
4. **Per-Paper Metadata Isolation**: Cite the exact `source_id` on every assertion (`primary`, `secondary`, etc.)—never copy Paper 1's DOI/title onto Paper 2! Record unsubstantiated questions in `unreported_or_rejected_claims`.

### Step 4 — Run 6-Gate Quality Audit, Serialize & Verify Queries

```bash
python "${SKILL_DIR}/scripts/build_and_validate_nanopubs.py" \
  --index-json /app/work/indexed/indexed_passages.json \
  --draft-dir /app/work/assertion_batches \
  --case-json /input/case.json \
  --output-dir /app/output \
  --strict
```
*(Or pass `--draft-json /app/work/assertions_draft.json` for single-file drafts.)*

- Fix any reported mechanical gate errors and re-run until `valid: true`.
- Optionally run `query_nanopubs.py --nanopubs /app/output/nanopublications.jsonl --out-md /app/output/nanopub_query_views.md` if task instructions request filtered claim views, and verify all `/input/case.json` `output_contract` fields are populated.

---

## 4. Exception & Edge-Case Handling

- **Scanned / Encrypted PDF or Unreachable Source**: Adaptive `tesseract` OCR runs automatically when installed; otherwise exact unreadable pages/files are logged in `uncertainty.unverifiable_items` with `status: "partial"` / `"unverifiable"` and zero fabricated claims.
- **Image-Only Plots**: Cite figure captions honestly; never invent pixel-read numbers not stated in text or tables.
- **Opposing Claims Across Regimes or Papers**: Keep both assertions with their respective `conditions_and_scope` and `source_id`; Gate 6 automatically logs the pair in `uncertainty.material_conflicts`.

---

## 5. Self-Check

```bash
python "${SKILL_DIR}/scripts/self_test.py"
```
