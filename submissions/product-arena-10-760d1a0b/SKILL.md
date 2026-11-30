---
name: scipdf-kg-builder
description: Multi-paper scientific Literature Knowledge Graph builder with manifest-reconciled per-paper metadata isolation, JATS XML formula/subscript cross-checking, anti-false-merge entity alignment (concept vs physical sample/instance separation), ID-preserving incremental updates, >=3 corpus-grounded subgraph queries, and 3-column stratified SVG/PNG + GraphML/Cypher/JSON-LD exports. Do NOT trigger for single-paragraph Q&A or language editing tasks.
---

# Scientific Literature Knowledge Graph Builder (`scipdf-kg-builder`)

## 1. Purpose & Trigger Conditions

Use this Skill whenever a task requires **building, incrementally updating, aligning, auditing, or querying a Literature Knowledge Graph across one or multiple scientific papers** (`corpus-manifest.json`, `material.json`, `primary-material.json`, `secondary-material.json`, `secondary-publisher.xml`, PDFs, or Markdown).
- **Negative Trigger Boundary**: Do **not** invoke for translation, grammar polishing, or plain single-fact lookup without graph construction.

This Skill mechanically enforces the four KG integrity pillars:
1. **抽得准 (Manifest-Reconciled & Formula-Aware Grounding)**: Reconciles `corpus-manifest.json`, `material.json`, `primary/secondary-material.json`, and `secondary-publisher.xml` (`<sub/>`/`<sup/>`/`<tex-math/>` preserved in `xml_formula_text`), keeps JATS `paragraph_id` with `page: null` (never inventing PDF `page: 1`), and emits `/app/work/corpus_digest.md` for fast 1-turn inspection.
2. **连得对 (Typed, Condition-Scoped & Attribution-Tagged Relations)**: Separates `author_direct` vs `cited_prior_work`, binds `conditions` and `quantitative_detail`, and detects **both direct opposing relations AND concept-mediated cross-paper instance divergences** (`Sample_P1 -[INSTANCE_OF]-> Concept_C <-[INSTANCE_OF]- Sample_P2`).
3. **对得齐 (Anti-False-Merge Alignment & ID-Preserving Incremental Updates)**:
   - Isolates each paper's own DOI/title/authors/license/hash (root `case.json` metadata applies ONLY as fallback to Paper 1, NEVER copied to Paper 2).
   - Verifies true cross-paper corroboration requires >= 2 distinct `source_id`s AND >= 2 normalized `content_sha256` hashes (rejecting same-paper JSON+Markdown format duplicates).
   - Honors explicit `kept_separate_do_not_merge` decisions for homonyms, physical samples, catalyst batches, trained model checkpoints, and cohorts (`is_paper_specific_instance: true` linked via `INSTANCE_OF`), preserving existing `E0001..` IDs on `--merge-into`.
4. **查得到、回得去 (Corpus-Specific Subgraph Queries & Stratified Visual Exports)**: Executes >= 4 real domain-specific queries (never injecting fake placeholder strings) and exports `knowledge_graph.json`, `JSON-LD`, `GraphML`, `Cypher`, `Mermaid`, and 3-column stratified `kg_preview.svg` + `kg_preview.png`.

---

## 2. Skill Path Resolution & Bundled Resources

```bash
if [ -d "/skills/weekly-skill/scripts" ]; then
  SKILL_DIR="/skills/weekly-skill"
else
  SKILL_DIR="$(pwd)"
fi
```

- `scripts/inspect_and_index_corpus.py`: Reconciles `corpus-manifest.json` + JSON/XML/PDF sources, writes `corpus_index.json`, `corpus_digest.md`, and an early honest `/app/output/result.json`.
- `scripts/build_and_update_kg.py`: Formula/NFKC-aware grounding validator, anti-false-merge aligner, incremental updater, instance-divergence conflict detector, and 3-column SVG/PNG exporter.
- `scripts/run_kg_queries.py`: Subgraph query engine + contract-safe `/app/output/result.json` finalizer.
- `scripts/self_test.py`: 2-paper JATS + XML subscript + instance-conflict synthetic self-test.
- `resources/kg_schema.json`, `resources/alignment_policy.json`, `templates/kg_draft_schema.json`, `templates/query_templates.json`, `templates/result_template.json`, `examples/minimal_example.md`.

---

## 3. Standard Execution Workflow (Harbor `/input` → `/app/work` → `/app/output`)

> **16K-Token Budget Discipline**: DeepSeek-Reasoner has a 16,384-token response ceiling *including reasoning*. Author **two separate compact per-paper drafts** (`kg_primary_draft.json` and `kg_secondary_draft.json`, ~8–14 high-value entities and 10–20 typed edges each, <2,500 tokens per file) so JSON tool calls NEVER truncate!

### Step 1 — Inspect Corpus Manifest & Read `corpus_digest.md`

```bash
python "${SKILL_DIR}/scripts/inspect_and_index_corpus.py" \
  --input-dir /input \
  --work-dir /app/work \
  --output-dir /app/output
```

Read `/app/work/corpus_digest.md`, `/input/case.json` (`output_contract`), and `/input/task.md`:
- Check each paper's canonical `source_id`, `doi`, `title`, `authors`, `license`, `location_type`, cross-paper shared term candidates, and any `secondary-publisher.xml` inline formula/subscript notes.

### Step 2 — Build Paper 1 KG & Incrementally Merge Paper 2+

Author `/app/work/kg_primary_draft.json` (8–14 nodes, 10–20 edges) and `/app/work/kg_secondary_draft.json` (8–14 nodes, 10–20 edges):
- Set `is_paper_specific_instance: false` on general concepts/methods/metrics (`Concept_Term`, `Metric_or_Property`) and `is_paper_specific_instance: true` on paper-specific samples, model runs, cohorts, and conclusions, connecting instances to concepts via `INSTANCE_OF`.
- Record both `merged_same_concept` and `kept_separate_do_not_merge` rationales in `alignment_decisions`.

```bash
python "${SKILL_DIR}/scripts/build_and_update_kg.py" \
  --corpus-index /app/work/corpus_index.json \
  --draft-json /app/work/kg_primary_draft.json \
  --output-dir /app/work/kg_v1 \
  --strict

python "${SKILL_DIR}/scripts/build_and_update_kg.py" \
  --corpus-index /app/work/corpus_index.json \
  --draft-json /app/work/kg_secondary_draft.json \
  --merge-into /app/work/kg_v1/knowledge_graph.json \
  --output-dir /app/output \
  --strict
```

### Step 3 — Execute >= 4 Real Domain Queries & Finalize Contract Output

Write `/app/work/queries.json` with **4–5 real, corpus-grounded scientific queries** (1. Central entity neighborhood, 2. Cross-paper concept overlap & condition comparison, 3. Conflict / instance-divergence audit, 4. Multi-hop evidence path, 5. Real corpus boundary check on an unlinked or unreported scientific relation—never use fake placeholder strings!):

```bash
python "${SKILL_DIR}/scripts/run_kg_queries.py" \
  --kg-json /app/output/knowledge_graph.json \
  --queries-json /app/work/queries.json \
  --case-json /input/case.json \
  --output-dir /app/output
```

Verify `/app/output/result.json` populates every required `output_contract` key alongside `kg_queries_report.md`, `kg_audit_report.md`, `kg_preview.svg`, and `kg_preview.png`.

---

## 4. Exception & Boundary Handling

- **Missing Image Pixels / Supplementary Files / Raw Clinical Data**: Never infer numbers from absent figures or attachments; log honestly in `uncertainty.unreported_in_source`.
- **Disconnected or Unreported Query Target**: Return `status: "unverifiable_not_connected"` or `"not_found_in_corpus"` with honest boundary explanation.

---

## 5. Self-Check

```bash
python "${SKILL_DIR}/scripts/self_test.py"
```
