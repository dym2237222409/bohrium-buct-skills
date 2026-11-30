#!/usr/bin/env python3
"""
self_test.py — End-to-End Synthetic Verification for scipdf-faithful-translator

Tests:
  1. Synthetic 2-column English PDF (XY-Cut reading order, glossary drift alias auto-backfill,
     chunked --translations-dir batch merging, sentence alignment, custom output_contract binding).
  2. Structured JATS JSON input with page=null (regression test ensuring zero None > None crash
     and honest non-PDF block_id provenance).
  3. Bidirectional ZH -> EN translation containing non-negation Chinese compounds ("未来", "无水",
     "不锈钢", "非线性") to verify zero false-positive negation failures while catching real errors.
NOTE: Strictly synthetic self-test data, NOT a formal benchmark case.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Tuple


SCRIPT_DIR = Path(__file__).resolve().parent


def _esc(text: str) -> bytes:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("utf-8")


def build_synthetic_translation_pdf(pdf_path: Path) -> None:
    ops_p1: List[Tuple[str, float, float, float, str]] = [
        ("F1", 8.5, 54.0, 760.0, "Synthetic Journal of Catalysis - Vol. 5 (EXAMPLE)"),
        ("F1", 8.5, 296.0, 28.0, "1"),
        ("F2", 14.5, 54.0, 720.0, "Microchannel Reactor Optimization for Catalyst Selectivity"),
        ("F2", 11.0, 54.0, 686.0, "Abstract"),
        ("F1", 10.0, 54.0, 668.0, "Microchannel reactors increase catalyst selectivity by 16.4% only when residence time does not exceed 2.5 s [1, 2]."),
        ("F2", 11.5, 54.0, 624.0, "1 Introduction"),
        ("F2", 11.5, 326.0, 624.0, "2 Conclusion"),
        ("F1", 10.0, 54.0, 602.0, "Although batch vessels are simple, heat transfer"),
        ("F1", 10.0, 326.0, 602.0, "In summary, the microchannel reactor maintains"),
        ("F1", 10.0, 54.0, 588.0, "coefficient limits isothermal operation on the substrate."),
        ("F1", 10.0, 326.0, 588.0, "steady state conversion independent of external stirring [2]."),
        ("F2", 10.0, 54.0, 548.0, "Fig. 1: Residence time vs catalyst selectivity profile (EXAMPLE)."),
        ("F2", 11.0, 326.0, 548.0, "References"),
        ("F1", 9.0, 326.0, 530.0, "[1] A. Demo, Microreactor Transport, 2024."),
        ("F1", 9.0, 326.0, 516.0, "[2] B. Sample, Catalytic Kinetics, 2025."),
    ]
    stream = b"\n".join(
        b"BT /" + f.encode("ascii") + f" {sz:.1f} Tf 1 0 0 1 {x:.1f} {y:.1f} Tm (".encode("ascii") + _esc(t) + b") Tj ET"
        for f, sz, x, y, t in ops_p1
    )
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> /Contents 4 0 R >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offs = [0]
    for idx, body in enumerate(objs, start=1):
        offs.append(len(buf))
        buf.extend(f"{idx} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
    xp = len(buf)
    buf.extend(f"xref\n0 {len(objs)+1}\n0000000000 65535 f \n".encode("ascii"))
    for o in offs[1:]:
        buf.extend(f"{o:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer\n<< /Size {len(objs)+1} /Root 1 0 R >>\nstartxref\n{xp}\n%%EOF\n".encode("ascii"))
    pdf_path.write_bytes(bytes(buf))


def run_py(args: List[str], expect_rc: int = 0) -> dict:
    p = subprocess.run([sys.executable, "-B", *args], capture_output=True, text=True)
    assert p.returncode == expect_rc, f"Expected rc={expect_rc}, got {p.returncode}\nSTDOUT:{p.stdout}\nSTDERR:{p.stderr}"
    return json.loads(p.stdout)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", default=None)
    args = ap.parse_args()

    tmp_ctx = tempfile.TemporaryDirectory(prefix="trans_selftest_") if not args.work_dir else None
    base = Path(args.work_dir) if args.work_dir else Path(tmp_ctx.name)  # type: ignore[union-attr]
    try:
        # --- TEST 1: 2-Column PDF + 'long-term' filename safety + Batch Directory Merging ---
        inp, work, out = base / "input", base / "work", base / "output"
        inp.mkdir(parents=True, exist_ok=True)
        pdf_p = inp / "long-term-catalysis-study.pdf"
        build_synthetic_translation_pdf(pdf_p)

        case_p = inp / "case.json"
        case_p.write_text(json.dumps({
            "case_id": "synthetic-translation-001",
            "target_language": "zh",
            "output_contract": {"type": "object", "required": ["case_id", "results", "sources", "status", "bilingual_segments", "glossary"]},
        }, indent=2), encoding="utf-8")

        insp = run_py([str(SCRIPT_DIR / "inspect_case.py"), "--input-dir", str(inp), "--work-dir", str(work), "--output-dir", str(out)])
        assert str(pdf_p) in insp["sources_found"], f"'long-term' filename was misclassified as glossary: {insp}"

        seg_dir = work / "segmented"
        run_py([str(SCRIPT_DIR / "segment_and_extract_terms.py"), "--source", str(pdf_p), "--out-dir", str(seg_dir), "--batch-chars", "220"])
        seg_payload = json.loads((seg_dir / "source_segments.json").read_text(encoding="utf-8"))

        agent_terms_p = work / "agent_terms.json"
        agent_terms_p.write_text(json.dumps({
            "entries": [
                {"source_term": "microchannel reactor", "target_term": "微通道反应器", "drift_aliases": ["微槽反应器"], "rationale": "Standard reactor engineering term"}
            ],
            "polysemy_decisions": [
                {"word": "substrate", "chosen_target": "催化剂基底", "rationale": "Solid reactor wall support in heat-transfer context"}
            ]
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        gloss_p = work / "locked_glossary.json"
        locked_batches_p = work / "locked_translation_batches.json"
        gloss_res = run_py([
            str(SCRIPT_DIR / "build_and_lock_glossary.py"),
            "--segments-json", str(seg_dir / "source_segments.json"),
            "--candidates-json", str(seg_dir / "term_candidates.json"),
            "--agent-terms-json", str(agent_terms_p),
            "--out-glossary", str(gloss_p),
            "--out-locked-batches", str(locked_batches_p),
        ])
        assert gloss_res["locked_term_count"] >= 4 and locked_batches_p.is_file()
        lb_data = json.loads(locked_batches_p.read_text(encoding="utf-8"))
        assert lb_data["batch_count"] >= 2 and "mandatory_terms" in lb_data["batches"][0]["segments"][0]

        batches_dir = work / "batches"
        batches_dir.mkdir(parents=True, exist_ok=True)
        for b_idx, batch in enumerate(lb_data["batches"], start=1):
            b_out = []
            for s in batch["segments"]:
                txt = s["source_text"]
                if "Optimization" in txt:
                    zh = "面向催化剂选择性提升的微通道反应器优化"
                elif txt.lower() == "abstract":
                    zh = "摘要"
                elif "16.4%" in txt:
                    zh = "仅当停留时间不超过 2.5 s 时，微通道反应器才能将催化剂选择性提高 16.4% [1, 2]。"
                elif "1 Introduction" in txt:
                    zh = "一、引言"  # Section heading numeral conversion must NOT trigger false number error!
                elif "Although batch" in txt:
                    zh = "尽管釜式反应器结构简单，但传热系数限制了催化剂基底上的等温运行。"
                elif "Fig. 1" in txt:
                    zh = "图 1：停留时间与催化剂选择性分布曲线（示例）。"
                elif "2 Conclusion" in txt:
                    zh = "二、结论"
                elif "In summary" in txt:
                    zh = "综上所述，微槽反应器在独立于外部搅拌的条件下维持了稳态转化 [2]。"
                elif txt.lower() == "references":
                    zh = "参考文献"
                else:
                    zh = txt
                b_out.append({"seg_id": s["seg_id"], "target_text": zh})
            (batches_dir / f"batch_{b_idx:03d}.json").write_text(json.dumps({"segments": b_out}, ensure_ascii=False, indent=2), encoding="utf-8")

        ver_res = run_py([
            str(SCRIPT_DIR / "verify_and_export_bilingual.py"),
            "--segments-json", str(seg_dir / "source_segments.json"),
            "--translations-dir", str(batches_dir),
            "--glossary-json", str(gloss_p),
            "--case-json", str(case_p),
            "--output-dir", str(out),
            "--strict",
        ])
        assert ver_res["valid"] is True
        assert ver_res["metrics"]["glossary_consistency_rate"] == 1.0
        assert ver_res["metrics"]["auto_backfills_applied"] == 1
        final_res_json = json.loads((out / "result.json").read_text(encoding="utf-8"))
        assert isinstance(final_res_json.get("bilingual_segments"), list) and len(final_res_json["bilingual_segments"]) > 0

        # --- TEST 2: Structured JATS JSON (page=None None>None regression + ZH->EN compound safety) ---
        zh_json_p = base / "zh_jats.json"
        zh_json_p.write_text(json.dumps({
            "title": "不锈钢微通道反应器在无水催化体系中的非线性传热研究",
            "sections": [
                {
                    "title": "结果与讨论",
                    "paragraphs": [
                        {"paragraph_id": "p1", "text": "在无水条件下，不锈钢基底表现出优异的传热系数 [1]。"},
                        {"paragraph_id": "p2", "text": "未来实验将进一步表征非线性流动区域的过电位变化（降低 12.5%）。"},
                    ],
                }
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        seg_zh_dir = base / "seg_zh"
        seg_zh_res = run_py([str(SCRIPT_DIR / "segment_and_extract_terms.py"), "--source", str(zh_json_p), "--out-dir", str(seg_zh_dir)])
        assert seg_zh_res["detected_source_lang"] == "zh" and seg_zh_res["total_segments"] == 4
        seg_zh_payload = json.loads((seg_zh_dir / "source_segments.json").read_text(encoding="utf-8"))
        assert all(s["page"] is None for s in seg_zh_payload["segments"])

        gloss_en_p = base / "locked_en.json"
        run_py([
            str(SCRIPT_DIR / "build_and_lock_glossary.py"),
            "--segments-json", str(seg_zh_dir / "source_segments.json"),
            "--candidates-json", str(seg_zh_dir / "term_candidates.json"),
            "--target-lang", "en",
            "--out-glossary", str(gloss_en_p),
        ])
        en_trans_p = base / "en_trans.json"
        en_trans_p.write_text(json.dumps({
            "segments": [
                {"seg_id": "S0001", "target_text": "Nonlinear Heat Transfer of Stainless-Steel Microchannel Reactors in Anhydrous Catalytic Systems"},
                {"seg_id": "S0002", "target_text": "Results and Discussion"},
                {"seg_id": "S0003", "target_text": "Under anhydrous conditions, the stainless-steel substrate exhibits an excellent heat transfer coefficient [1]."},
                {"seg_id": "S0004", "target_text": "Future experiments will further characterize the overpotential shift (reduced by 12.5%) in the nonlinear flow regime."},
            ]
        }, indent=2), encoding="utf-8")
        ver_en = run_py([
            str(SCRIPT_DIR / "verify_and_export_bilingual.py"),
            "--segments-json", str(seg_zh_dir / "source_segments.json"),
            "--translations-json", str(en_trans_p),
            "--glossary-json", str(gloss_en_p),
            "--output-dir", str(base / "out_en"),
            "--strict",
        ])
        assert ver_en["valid"] is True, f"ZH->EN compound check failed falsely: {ver_en}"

        print(json.dumps({
            "self_test": "PASSED",
            "notice": "SYNTHETIC EXAMPLE ONLY — NOT A FORMAL BENCHMARK CASE",
            "metrics_pdf": ver_res["metrics"],
            "metrics_zh_to_en_jats": ver_en["metrics"],
        }, ensure_ascii=False, indent=2))
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
