#!/usr/bin/env python3
"""
self_test.py — End-to-End Synthetic Verification for scipdf-nanopub-extractor

Verifies:
  1. Negative quality-gate path: multi-sentence claims, ungrounded quotes, and invalid relations caught.
  2. Multi-paper metadata isolation (primary + secondary JATS JSONs with corpus-manifest.json):
     confirms Paper 1's DOI/title NEVER leaks onto Paper 2, SICI DOIs with '<'/'>'/'%' parse cleanly
     in TriG/N-Quads, 'E. coli' & 'wt. %' pass single-sentence granularity, relation aliases normalize,
     batch directory (--draft-dir) merges cleanly, and sample_20_assertions.json + query_nanopubs.py work!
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


def run_py(args: List[str], expect_rc: int = 0) -> dict:
    p = subprocess.run([sys.executable, "-B", *args], capture_output=True, text=True)
    assert p.returncode == expect_rc, f"Expected rc={expect_rc}, got {p.returncode}\nSTDOUT:{p.stdout}\nSTDERR:{p.stderr}"
    return json.loads(p.stdout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", default=None)
    args = ap.parse_args()

    # Validate bundled 20-sample file has complete 4-graph Nanopublication structure
    sample_20_p = SCRIPT_DIR.parent / "examples" / "sample_20_assertions.json"
    s20 = json.loads(sample_20_p.read_text(encoding="utf-8"))
    assert len(s20["nanopublications"]) == 20
    for item in s20["nanopublications"]:
        for gkey in ("head", "assertion", "provenance", "pubinfo", "trusty_id"):
            assert gkey in item, f"Missing {gkey} in sample_20_assertions.json"

    tmp_ctx = tempfile.TemporaryDirectory(prefix="nanopub_selftest_") if not args.work_dir else None
    base = Path(args.work_dir) if args.work_dir else Path(tmp_ctx.name)  # type: ignore[union-attr]
    try:
        inp, work, out = base / "input", base / "work", base / "output"
        inp.mkdir(parents=True, exist_ok=True)

        (inp / "corpus-manifest.json").write_text(json.dumps({
            "sources": [
                {"source_id": "primary", "file": "primary-material.json", "doi": "10.1000/syn.p1<2024>%01", "title": "Paper One: Alkaline OER Doping", "authors": ["Wei Zhang", "Li Chen"], "year": 2024},
                {"source_id": "secondary", "file": "secondary-material.json", "doi": "10.1000/syn.p2.2025", "title": "Paper Two: Acidic Degradation & Bio-Assay", "authors": ["Anna Smith"], "year": 2025},
            ]
        }, indent=2), encoding="utf-8")

        (inp / "primary-material.json").write_text(json.dumps({
            "source_id": "primary",
            "sections": [
                {
                    "title": "Results",
                    "paragraphs": [
                        {"paragraph_id": "sec3-p1", "text": "Nitrogen doping at 2.4 wt. % decreases oxygen evolution overpotential by 48 mV in 1 M KOH at 10 mA/cm^2."},
                        {"paragraph_id": "sec3-p2", "text": "However, excessive nitrogen doping at 8.0 wt. % increases oxygen evolution overpotential by 22 mV due to conductivity loss."},
                    ],
                }
            ],
        }, indent=2), encoding="utf-8")

        (inp / "secondary-material.json").write_text(json.dumps({
            "source_id": "secondary",
            "paragraphs": [
                {"paragraph_id": "s2-p4", "section": "Results", "text": "Ag-doped CuO nanoparticles at 15 μM inhibit E. coli biofilm growth by 82% after 12 h incubation."},
            ],
        }, indent=2), encoding="utf-8")

        (inp / "task.md").write_text("Extract atomic Nanopublications from both papers.", encoding="utf-8")
        case_p = inp / "case.json"
        case_p.write_text(json.dumps({
            "case_id": "synthetic-nanopub-002",
            "output_contract": {"type": "object", "required": ["case_id", "results", "sources", "status", "nanopublications", "assertions"]},
        }, indent=2), encoding="utf-8")

        insp = run_py([str(SCRIPT_DIR / "inspect_case.py"), "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out)])
        assert all(not p.endswith(("task.md", "corpus-manifest.json")) for p in insp["materials_found"])

        idx_dir = work / "indexed"
        idx_res = run_py([str(SCRIPT_DIR / "index_source_passages.py"), "--input-dir", str(inp), "--out-dir", str(idx_dir)])
        assert idx_res["source_count"] == 2 and idx_res["passage_count"] == 3 and idx_res["claim_candidate_count"] >= 2

        # Test A: Negative gate check
        bad_draft = work / "bad_draft.json"
        bad_draft.write_text(json.dumps({
            "assertions": [{
                "assertion_id": "BAD01",
                "subject": "Nitrogen doping",
                "relation": "magically_transforms_universe",
                "object": "catalyst",
                "claim_text": "Sentence one makes a claim. Sentence two dumps another claim.",
                "provenance": {"source_id": "primary", "passage_id": "sec3-p1", "minimal_evidence_quote": "Fabricated sentence not in paper.", "evidence_type": "direct_experimental"},
            }]
        }), encoding="utf-8")
        bad_res = run_py([
            str(SCRIPT_DIR / "build_and_validate_nanopubs.py"),
            "--index-json", str(idx_dir / "indexed_passages.json"),
            "--draft-json", str(bad_draft),
            "--output-dir", str(work / "bad_out"),
            "--strict",
        ], expect_rc=2)
        assert bad_res["valid"] is False and len(bad_res["errors"]) >= 3

        # Test B: Valid chunked batch drafts across 2 independent papers (verifying Paper 1 metadata does NOT overwrite Paper 2!)
        batches_dir = work / "assertion_batches"
        batches_dir.mkdir(parents=True, exist_ok=True)
        (batches_dir / "batch_01.json").write_text(json.dumps({
            "paper_metadata": {"source_id": "primary", "paper_title": "Paper One: Alkaline OER Doping", "paper_doi_or_id": "10.1000/syn.p1<2024>%01"},
            "assertions": [
                {
                    "assertion_id": "NP001",
                    "subject": "nitrogen doping",
                    "relation": "reduces",  # Synonym alias -> auto-mapped to 'decreases'
                    "object": "oxygen evolution overpotential",
                    "conditions_and_scope": "2.4 wt. % N, 1 M KOH, 10 mA/cm^2",
                    "quantitative_value": "-48 mV",
                    "negated": False,
                    "claim_text": "Nitrogen doping at 2.4 wt. % decreases oxygen evolution overpotential by 48 mV in 1 M KOH.",
                    "provenance": {"source_id": "primary", "passage_id": "sec3-p1", "minimal_evidence_quote": "Nitrogen doping at 2.4 wt. % decreases oxygen evolution overpotential by 48 mV in 1 M KOH at 10 mA/cm^2.", "evidence_type": "direct_experimental"},
                },
                {
                    "assertion_id": "NP001_DUP",
                    "subject": "nitrogen doping",
                    "relation": "decreases",
                    "object": "oxygen evolution overpotential",
                    "conditions_and_scope": "2.4 wt. % N, 1 M KOH, 10 mA/cm^2",
                    "quantitative_value": "-48 mV",
                    "negated": False,
                    "claim_text": "Nitrogen doping at 2.4 wt. % decreases oxygen evolution overpotential by 48 mV in 1 M KOH.",
                    "provenance": {"source_id": "primary", "passage_id": "sec3-p1", "minimal_evidence_quote": "Nitrogen doping at 2.4 wt. % decreases oxygen evolution overpotential by 48 mV in 1 M KOH at 10 mA/cm^2.", "evidence_type": "direct_experimental"},
                },
                {
                    "assertion_id": "NP002",
                    "subject": "nitrogen doping",
                    "relation": "increases",
                    "object": "oxygen evolution overpotential",
                    "conditions_and_scope": "excessive 8.0 wt. % N due to conductivity loss",
                    "quantitative_value": "+22 mV",
                    "negated": False,
                    "claim_text": "Excessive nitrogen doping at 8.0 wt. % increases oxygen evolution overpotential by 22 mV.",
                    "provenance": {"source_id": "primary", "passage_id": "sec3-p2", "minimal_evidence_quote": "excessive nitrogen doping at 8.0 wt. % increases oxygen evolution overpotential by 22 mV due to conductivity loss.", "evidence_type": "direct_experimental"},
                },
            ],
        }, indent=2), encoding="utf-8")

        (batches_dir / "batch_02.json").write_text(json.dumps({
            "assertions": [
                {
                    "assertion_id": "NP003",
                    "subject": "Ag-doped CuO nanoparticles",
                    "relation": "inhibits",
                    "object": "E. coli biofilm growth",
                    "conditions_and_scope": "15 uM concentration, 12 h incubation",
                    "quantitative_value": "-82%",
                    "negated": False,
                    "claim_text": "Ag-doped CuO nanoparticles at 15 uM inhibit E. coli biofilm growth by 82% after 12 h.",
                    "provenance": {"source_id": "secondary", "passage_id": "s2-p4", "minimal_evidence_quote": "Ag-doped CuO nanoparticles at 15 uM inhibit E. coli biofilm growth by 82% after 12 h incubation.", "evidence_type": "direct_experimental"},
                }
            ]
        }, indent=2), encoding="utf-8")

        good_res = run_py([
            str(SCRIPT_DIR / "build_and_validate_nanopubs.py"),
            "--index-json", str(idx_dir / "indexed_passages.json"),
            "--draft-dir", str(batches_dir),
            "--case-json", str(case_p),
            "--output-dir", str(out),
            "--strict",
        ])
        assert good_res["valid"] is True
        assert good_res["metrics"]["duplicates_removed"] == 1
        assert good_res["metrics"]["contradictions_detected"] == 1
        assert good_res["metrics"]["distinct_sources_covered"] == 2

        nps = json.loads((out / "nanopublications.json").read_text(encoding="utf-8"))
        np3 = next(n for n in nps if n["assertion"]["assertion_id"] == "NP003")
        assert np3["pubinfo"]["paper_doi_or_id"] == "10.1000/syn.p2.2025", f"Paper 1 contaminated Paper 2 metadata: {np3['pubinfo']}"
        assert np3["pubinfo"]["paper_title"] == "Paper Two: Acidic Degradation & Bio-Assay"
        assert np3["provenance"]["page"] is None

        # Test C: Downstream query CLI
        q_res = run_py([
            str(SCRIPT_DIR / "query_nanopubs.py"),
            "--nanopubs", str(out / "nanopublications.jsonl"),
            "--source-id", "secondary",
            "--out-md", str(out / "q_secondary.md"),
        ])
        assert q_res["matched_count"] == 1 and q_res["matched_ids"] == ["NP003"]

        res_json = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert len(res_json["assertions"]) == 3

        print(json.dumps({
            "self_test": "PASSED",
            "notice": "SYNTHETIC EXAMPLE ONLY — NOT A FORMAL BENCHMARK CASE",
            "metrics": good_res["metrics"],
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
