#!/usr/bin/env python3
"""
self_test.py — End-to-End 2-Paper JATS + XML Formula Synthetic Self-Test for scipdf-kg-builder

Tests:
1. Custom manifest source_ids ('doc_alpha', 'doc_beta') + nested 'sections' in primary-material.json
   + combined material.json + secondary-publisher.xml with <sub>2</sub> formula cross-check!
2. Incremental Update (--merge-into) preserving Paper-1 E0001.. node IDs and resolving 'primary'/'secondary' aliases.
3. Anti-False-Merge + Concept-Mediated Instance Divergence Detection: Paper-1 sample (s_p1) and Paper-2
   sample (s_p2) stay strictly separate via INSTANCE_OF 'HZSM-5 zeolite', while their opposing INCREASES
   vs DECREASES edges on 'olefin selectivity' are automatically caught as a cross-paper regime conflict!
4. 4 Real Corpus Queries (zero dummy strings) + custom output_contract top-level binding + 3-column SVG/GraphML/Cypher.
NOTE: Strictly synthetic self-test data, NOT a formal benchmark case.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List


SCRIPT_DIR = Path(__file__).resolve().parent


def run_py(args: List[str]) -> dict:
    p = subprocess.run([sys.executable, "-B", *args], capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", default=None)
    args = ap.parse_args()

    tmp_ctx = tempfile.TemporaryDirectory(prefix="kg_selftest_") if not args.work_dir else None
    base = Path(args.work_dir) if args.work_dir else Path(tmp_ctx.name)  # type: ignore[union-attr]
    try:
        inp, work, out = base / "input", base / "work", base / "output"
        inp.mkdir(parents=True, exist_ok=True)

        (inp / "corpus-manifest.json").write_text(json.dumps({
            "sources": [
                {"source_id": "doc_alpha", "role": "primary", "file": "primary-material.json", "doi": "10.1000/syn.p1.2024", "title": "Microchannel HZSM-5 Catalysis", "authors": ["Lin Chen"], "year": 2024, "license": "CC-BY-4.0"},
                {"source_id": "doc_beta", "role": "secondary", "file": "secondary-material.json", "doi": "10.1000/syn.p2.2025", "title": "High-Temperature Pellet HZSM-5 Study", "authors": ["Tao Wang"], "year": 2025, "license": "CC-BY-4.0"},
            ]
        }, indent=2), encoding="utf-8")

        (inp / "primary-material.json").write_text(json.dumps({
            "sections": [
                {
                    "title": "Methods and Results",
                    "paragraphs": [
                        {"paragraph_id": "p1_sec2_p1", "text": "HZSM-5 zeolite (Si/Al = 40) microchannel coating was tested at 260 C and 12.5 mL/min."},
                        {"paragraph_id": "p1_sec3_p1", "text": "At 260 C, the microchannel HZSM-5 sample increases olefin selectivity to 96.1%."},
                    ],
                }
            ]
        }, indent=2), encoding="utf-8")

        (inp / "secondary-material.json").write_text(json.dumps({
            "paragraphs": [
                {"paragraph_id": "p2_sec2_p1", "section": "Methods", "text": "Pelletized HZSM-5 zeolite (Si/Al = 80) under CO₂ co-feed was evaluated in a packed bed at 380 C."},
                {"paragraph_id": "p2_sec3_p1", "section": "Results", "text": "At 380 C, high-silica HZSM-5 pellets decrease olefin selectivity to 64.0% due to cracking."},
            ],
        }, indent=2), encoding="utf-8")

        (inp / "secondary-publisher.xml").write_text(
            '<article><front><article-meta><article-id pub-id-type="doi">10.1000/syn.p2.2025</article-id></article-meta></front>'
            '<body><sec><title>Methods</title><p id="p2_sec2_p1">Pelletized HZSM-5 zeolite (Si/Al = 80) under CO<sub>2</sub> co-feed was evaluated in a packed bed at 380 C.</p></sec></body></article>',
            encoding="utf-8",
        )

        case_p = inp / "case.json"
        case_p.write_text(json.dumps({
            "case_id": "synthetic-kg-002",
            "doi": "10.1000/syn.p1.2024",
            "output_contract": {"type": "object", "required": ["case_id", "results", "sources", "status", "nodes", "edges", "queries"]},
        }, indent=2), encoding="utf-8")

        idx_res = run_py([str(SCRIPT_DIR / "inspect_and_index_corpus.py"), "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out)])
        assert idx_res["distinct_content_hashes"] == 2 and (work / "corpus_digest.md").is_file()

        # Draft 1 uses alias 'primary' — must resolve cleanly to 'doc_alpha'!
        d1 = work / "draft_p1.json"
        d1.write_text(json.dumps({
            "entities": [
                {"temp_id": "c_hzsm5", "canonical_name": "HZSM-5 zeolite", "entity_type": "Concept_Term", "aliases": ["HZSM-5"], "is_paper_specific_instance": False,
                 "provenance": [{"source_id": "primary", "paragraph_id": "p1_sec2_p1", "verbatim_quote": "HZSM-5 zeolite (Si/Al = 40) microchannel coating was tested at 260 C", "attribution": "author_direct"}]},
                {"temp_id": "s_p1", "canonical_name": "HZSM-5 microchannel sample (Si/Al=40)", "entity_type": "Material_or_Sample", "is_paper_specific_instance": True, "conditions_summary": "Si/Al=40, 260 C",
                 "provenance": [{"source_id": "primary", "paragraph_id": "p1_sec2_p1", "verbatim_quote": "HZSM-5 zeolite (Si/Al = 40) microchannel coating was tested at 260 C", "attribution": "author_direct"}]},
                {"temp_id": "m_sel", "canonical_name": "olefin selectivity", "entity_type": "Metric_or_Property", "is_paper_specific_instance": False,
                 "provenance": [{"source_id": "primary", "paragraph_id": "p1_sec3_p1", "verbatim_quote": "increases olefin selectivity to 96.1%.", "attribution": "author_direct"}]},
            ],
            "relations": [
                {"source_temp_id": "s_p1", "relation_type": "INSTANCE_OF", "target_temp_id": "c_hzsm5", "conditions": "General catalyst family", "evidence_strength": "strong_direct",
                 "provenance": [{"source_id": "primary", "paragraph_id": "p1_sec2_p1", "verbatim_quote": "HZSM-5 zeolite (Si/Al = 40) microchannel coating", "attribution": "author_direct"}]},
                {"source_temp_id": "s_p1", "relation_type": "INCREASES", "target_temp_id": "m_sel", "conditions": "Si/Al=40 microchannel at 260 C", "quantitative_detail": "96.1%", "evidence_strength": "strong_direct",
                 "provenance": [{"source_id": "primary", "paragraph_id": "p1_sec3_p1", "verbatim_quote": "At 260 C, the microchannel HZSM-5 sample increases olefin selectivity to 96.1%.", "attribution": "author_direct"}]},
            ],
        }, indent=2), encoding="utf-8")

        kg_v1_dir = work / "kg_v1"
        run_py([str(SCRIPT_DIR / "build_and_update_kg.py"), "--corpus-index", str(work / "corpus_index.json"), "--draft-json", str(d1), "--output-dir", str(kg_v1_dir), "--strict"])
        v1_ids = {n["node_id"] for n in json.loads((kg_v1_dir / "knowledge_graph.json").read_text(encoding="utf-8"))["nodes"]}

        # Draft 2 uses ASCII 'CO2' against Unicode 'CO₂' / XML 'CO<sub>2</sub>', and attaches DECREASES to separate instance s_p2!
        d2 = work / "draft_p2.json"
        d2.write_text(json.dumps({
            "entities": [
                {"temp_id": "c_hzsm5_2", "canonical_name": "HZSM-5", "entity_type": "Concept_Term", "aliases": ["HZSM-5 zeolite"], "is_paper_specific_instance": False,
                 "provenance": [{"source_id": "secondary", "paragraph_id": "p2_sec2_p1", "verbatim_quote": "Pelletized HZSM-5 zeolite (Si/Al = 80) under CO2 co-feed was evaluated in a packed bed at 380 C.", "attribution": "author_direct"}]},
                {"temp_id": "s_p2", "canonical_name": "HZSM-5 pellet sample (Si/Al=80)", "entity_type": "Material_or_Sample", "is_paper_specific_instance": True, "conditions_summary": "Si/Al=80, 380 C",
                 "provenance": [{"source_id": "secondary", "paragraph_id": "p2_sec2_p1", "verbatim_quote": "Pelletized HZSM-5 zeolite (Si/Al = 80) under CO2 co-feed", "attribution": "author_direct"}]},
                {"temp_id": "m_sel_2", "canonical_name": "olefin selectivity", "entity_type": "Metric_or_Property", "is_paper_specific_instance": False,
                 "provenance": [{"source_id": "secondary", "paragraph_id": "p2_sec3_p1", "verbatim_quote": "decrease olefin selectivity to 64.0% due to cracking.", "attribution": "author_direct"}]},
            ],
            "relations": [
                {"source_temp_id": "s_p2", "relation_type": "INSTANCE_OF", "target_temp_id": "c_hzsm5_2", "conditions": "General catalyst family", "evidence_strength": "strong_direct",
                 "provenance": [{"source_id": "secondary", "paragraph_id": "p2_sec2_p1", "verbatim_quote": "Pelletized HZSM-5 zeolite (Si/Al = 80)", "attribution": "author_direct"}]},
                {"source_temp_id": "s_p2", "relation_type": "REDUCES", "target_temp_id": "m_sel_2", "conditions": "Si/Al=80 pellets at 380 C (cracking)", "quantitative_detail": "64.0%", "evidence_strength": "strong_direct",
                 "provenance": [{"source_id": "secondary", "paragraph_id": "p2_sec3_p1", "verbatim_quote": "At 380 C, high-silica HZSM-5 pellets decrease olefin selectivity to 64.0% due to cracking.", "attribution": "author_direct"}]},
            ],
            "alignment_decisions": [
                {"candidate_names": ["HZSM-5 microchannel sample (Si/Al=40)", "HZSM-5 pellet sample (Si/Al=80)"], "decision": "kept_separate_do_not_merge",
                 "rationale": "Distinct physical samples, Si/Al ratios (40 vs 80), reactor geometries, and temperatures (260 C vs 380 C)."}
            ],
        }, indent=2), encoding="utf-8")

        run_py([
            str(SCRIPT_DIR / "build_and_update_kg.py"),
            "--corpus-index", str(work / "corpus_index.json"),
            "--draft-json", str(d2),
            "--merge-into", str(kg_v1_dir / "knowledge_graph.json"),
            "--output-dir", str(out),
            "--strict",
        ])
        kg_final = json.loads((out / "knowledge_graph.json").read_text(encoding="utf-8"))
        v2_ids = {n["node_id"] for n in kg_final["nodes"]}
        assert v1_ids.issubset(v2_ids)
        assert kg_final["summary"]["true_cross_paper_concept_nodes"] == 2
        assert kg_final["summary"]["paper_specific_instance_nodes"] == 2
        assert kg_final["summary"]["conflicts_detected"] == 1, f"Instance-mediated conflict not detected: {kg_final}"

        q_p = work / "queries.json"
        q_p.write_text((SCRIPT_DIR.parent / "templates" / "query_templates.json").read_text(encoding="utf-8"), encoding="utf-8")
        q_res = run_py([
            str(SCRIPT_DIR / "run_kg_queries.py"),
            "--kg-json", str(out / "knowledge_graph.json"),
            "--queries-json", str(q_p),
            "--case-json", str(case_p),
            "--output-dir", str(out),
        ])
        assert q_res["queries_executed"] == 4
        assert q_res["query_statuses"]["Q4"] == "unverifiable_not_connected"
        q_md = (out / "kg_queries_report.md").read_text(encoding="utf-8")
        assert "__NON_EXISTENT" not in q_md
        res_json = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert len(res_json["nodes"]) == 4 and len(res_json["edges"]) == 4

        print(json.dumps({
            "self_test": "PASSED",
            "notice": "SYNTHETIC EXAMPLE ONLY — NOT A FORMAL BENCHMARK CASE",
            "graph_summary": kg_final["summary"],
            "query_statuses": q_res["query_statuses"],
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
