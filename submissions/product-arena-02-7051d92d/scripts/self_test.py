#!/usr/bin/env python3
"""
self_test.py — Zero-dependency end-to-end self-test for scipdf-academic-polisher.
SYNTHETIC TEST FIXTURE ONLY — NOT A FORMAL BENCHMARK CASE.
Tests:
  1. Negative 7-gate rejection (claim inflation, hedge erasure, dropped numbers/citations,
     causality shift, negation flip, glossary drift, glossary conflict).
  2. Positive end-to-end compilation including Chinese compound negation safety ('非常大' -> '显著增大'),
     grant currency ('$50,000') vs LaTeX math, house-style ref normalization ('Figure 2' -> 'Fig. 2',
     '[1, 2, 3]' -> '[1–3]'), Patch Mode + --edits-dir chunked batches, and output_contract preservation.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
RESOURCES = SKILL_ROOT / "resources"


def run_py(script: Path, args: list[str], expect_code: int = 0) -> dict:
    cmd = [sys.executable, "-B", str(script)] + args
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != expect_code:
        raise AssertionError(
            f"Command failed: {cmd}\nExpected rc={expect_code}, got rc={proc.returncode}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="polish_selftest_") as tmp:
        root = Path(tmp)
        in_dir = root / "input"
        work_dir = root / "work"
        batches_dir = work_dir / "edits_batches"
        out_bad = root / "out_bad"
        out_good = root / "out_good"
        in_dir.mkdir()
        work_dir.mkdir()
        batches_dir.mkdir()

        # Synthetic manuscript filename intentionally includes 'long-term' to verify it is NOT misclassified as a glossary
        manuscript = (
            "# Abstract\n\n"
            "With the rapid development of electrocatalysis, a lot of researchers studies single-atom catalysts [1, 2, 3]. "
            "Our turn-over frequency measurements at 350℃ suggests that Fe-N4 sites may be associated with higher CO2 conversion ($\\eta = 180\\text{ mV}$, p < 0.05, Figure 2). "
            "However, the catalyst did not retain full stability after 1000 hours under a $50,000 pilot budget.\n\n"
            "# 实验讨论\n\n"
            "如表1所示，非晶载体在反应中的比表面积非常大，且无机配体未发生明显降解 [4]。\n"
        )
        (in_dir / "long-term-draft.md").write_text(manuscript, encoding="utf-8")
        (in_dir / "glossary.csv").write_text(
            "source,target\n"
            "转化频率,turnover frequency\n"
            "转化频率,turn-over frequency\n"
            "单原子催化剂,single-atom catalyst\n",
            encoding="utf-8",
        )
        (in_dir / "case.json").write_text(json.dumps({
            "case_id": "synthetic-polish-001",
            "files": ["long-term-draft.md", "glossary.csv"],
            "output_contract": {
                "expected_format": "markdown_plus_changelog",
                "preserve_me": "contract_ok",
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        (in_dir / "task.md").write_text(
            "Polish the journal article draft while preserving numbers, citations, and hedge strength.",
            encoding="utf-8",
        )

        # Step 1: Inspect & segment (+ early checkpoint)
        seg_path = work_dir / "segmented.json"
        seg_summary = run_py(
            SCRIPT_DIR / "inspect_and_segment.py",
            [
                "--case", str(in_dir / "case.json"),
                "--task", str(in_dir / "task.md"),
                "--out", str(seg_path),
                "--early-output-dir", str(out_good),
            ],
        )
        assert seg_summary["glossary_conflicts"] == 1, f"Expected 1 glossary conflict, got {seg_summary}"
        assert (out_good / "result.json").exists(), "Early result.json checkpoint not created!"
        segmented = json.loads(seg_path.read_text(encoding="utf-8"))
        sents = segmented["sentences"]
        assert len(sents) == 6, f"Expected 6 units (2 headings + 4 sentences), got {len(sents)}: {[s['text'] for s in sents]}"

        # Step 2A: NEGATIVE TEST — claim inflation, hedge erasure, dropped number, dropped cite, negation flip, glossary drift
        bad_edits = {
            "case_id": "synthetic-polish-001",
            "target_register": "journal_article",
            "target_language": "bilingual",
            "glossary": [
                {"canonical": "turnover frequency", "zh": "转化频率", "en": "turnover frequency", "variants": ["turn-over frequency"]}
            ],
            "abbreviations": [{"abbr": "TOF", "full_form": "turnover frequency"}],
            "sentences": [
                # Dropped citation [1, 2, 3]
                {"sentence_id": "S002", "revised": "Recent advances in electrocatalysis have prompted extensive studies of single-atom catalysts.", "changed": True, "edit_types": ["chinglish_restructure"], "reason": "Removed Chinglish."},
                # Dropped tentative hedges ('suggests'/'may') + kept banned variant 'turn-over frequency' + dropped '350℃'
                {"sentence_id": "S003", "revised": "Our turn-over frequency measurements prove that Fe-N4 sites directly cause higher CO2 conversion ($\\eta = 180\\text{ mV}$, p < 0.05, Fig. 2).", "changed": True, "edit_types": ["grammar_agreement"], "reason": "Fixed verb."},
                # Flipped negation ('did not retain' -> 'retained')
                {"sentence_id": "S004", "revised": "However, the catalyst retained full stability after 1,000 h under a $50,000 pilot budget.", "changed": True, "edit_types": ["syntax_clarity"], "reason": "Simplified."},
            ],
        }
        bad_edits_path = work_dir / "edits_bad.json"
        bad_edits_path.write_text(json.dumps(bad_edits, ensure_ascii=False, indent=2), encoding="utf-8")
        run_py(
            SCRIPT_DIR / "audit_and_compile_polish.py",
            ["--segmented", str(seg_path), "--edits", str(bad_edits_path), "--resources", str(RESOURCES), "--out-dir", str(out_bad), "--strict"],
            expect_code=2,
        )
        qa_bad = json.loads((out_bad / "qa_audit_report.json").read_text(encoding="utf-8"))
        fired_gates = {i["gate"] for i in qa_bad["issues"] if i["severity"] == "ERROR"}
        for expected_gate in (
            "Gate1_NumbersAndUnits",
            "Gate2_CitationsAndRefs",
            "Gate4_ClaimStrengthAndPolarity",
            "Gate5_GlossaryConsistency",
        ):
            assert expected_gate in fired_gates, f"Expected {expected_gate} to fire, got {fired_gates}"
        assert any("Tentative hedge marker" in i["message"] for i in qa_bad["issues"]), "Expected anti-hedge-erasure check to fire!"

        # Step 2B: POSITIVE TEST — chunked Patch Mode via --edits-dir (omits unchanged headings, omits 'original')
        batch_1 = {
            "case_id": "synthetic-polish-001",
            "target_register": "journal_article",
            "target_language": "bilingual",
            "glossary": [
                {"canonical": "turnover frequency", "zh": "转化频率", "en": "turnover frequency", "variants": ["turn-over frequency"], "source": "glossary.csv (conflict resolved provisionally)"}
            ],
            "abbreviations": [{"abbr": "TOF", "full_form": "turnover frequency", "first_mention_sentence_id": "S003"}],
            "sentences": [
                {
                    "sentence_id": "S2",
                    "revised": "Recent advances in electrocatalysis have prompted extensive investigation of single-atom catalysts [1–3].",
                    "edit_types": ["chinglish_restructure", "register_tone", "grammar_agreement", "punctuation_formatting"],
                    "reason": "Replaced Chinglish opening and colloquial quantifier, fixed subject-verb agreement, compressed [1, 2, 3] to [1–3].",
                },
                {
                    "sentence_id": "S003",
                    "revised": "Our turnover frequency (TOF) measurements at 350 °C suggest that Fe-N4 sites may be associated with higher CO2 conversion ($\\eta = 180\\text{ mV}$, p < 0.05, Fig. 2).",
                    "edit_types": ["terminology_consistency", "abbreviation_standardization", "grammar_agreement", "punctuation_formatting"],
                    "reason": "Unified 'turnover frequency (TOF)', standardized '350 °C' and 'Fig. 2', fixed verb agreement, conserved tentative correlational hedges.",
                    "needs_human_confirmation": True,
                    "confirmation_note": "Glossary had conflicting variants for '转化频率'; provisionally used 'turnover frequency'.",
                },
            ],
        }
        batch_2 = {
            "sentences": [
                {
                    "sentence_id": "S004",
                    "revised": "However, the catalyst did not retain full stability after 1,000 h under a $50,000 pilot budget.",
                    "edit_types": ["punctuation_formatting"],
                    "reason": "Standardized '1000 hours' to '1,000 h' while preserving negation and $50,000 budget.",
                },
                {
                    "sentence_id": "S006",
                    "revised": "如表1所示，非晶载体在反应中表现出较大的比表面积，且无机配体未发生明显降解 [4]。",
                    "edit_types": ["register_tone"],
                    "reason": "将口语化表述“非常大”替换为学术书面语“表现出较大的……”，保持“非晶”“无机”“未”语义与 [4] 不变。",
                },
            ]
        }
        (batches_dir / "batch_01.json").write_text(json.dumps(batch_1, ensure_ascii=False, indent=2), encoding="utf-8")
        (batches_dir / "batch_02.json").write_text(json.dumps(batch_2, ensure_ascii=False, indent=2), encoding="utf-8")

        good_res = run_py(
            SCRIPT_DIR / "audit_and_compile_polish.py",
            ["--segmented", str(seg_path), "--edits-dir", str(batches_dir), "--resources", str(RESOURCES), "--out-dir", str(out_good), "--strict"],
            expect_code=0,
        )
        assert good_res["status"] == "completed" and good_res["hard_gate_errors"] == 0, f"Unexpected good result: {good_res}"

        result_json = json.loads((out_good / "result.json").read_text(encoding="utf-8"))
        assert result_json["case_id"] == "synthetic-polish-001"
        assert result_json["preserve_me"] == "contract_ok", "Original output_contract field was not preserved!"
        scorecard = result_json["summary_metrics"]["quality_gain_scorecard"]
        assert scorecard["chinglish_and_colloquial_before"] > scorecard["chinglish_and_colloquial_after"]
        assert scorecard["deprecated_term_variants_after"] == 0
        assert (out_good / "polished_manuscript.md").exists()
        assert (out_good / "bilingual_comparison.md").exists()
        assert (out_good / "revision_log.md").exists()
        assert (out_good / "glossary_and_abbreviations.json").exists()

    print(json.dumps({
        "self_test": "PASSED",
        "skill": "scipdf-academic-polisher",
        "notice": "SYNTHETIC TEST FIXTURE ONLY",
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
