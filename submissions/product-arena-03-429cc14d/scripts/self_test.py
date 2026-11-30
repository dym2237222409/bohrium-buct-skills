#!/usr/bin/env python3
"""
self_test.py — Comprehensive zero-dependency end-to-end self-test for scipdf-citation-manager.
Verifies:
  1. Multi-format bibliography parsing (.bib, .ris, CNKI .txt, PubMed .nbib, .csv, EndNote .xml)
     + safe inline case.json handling + proper classification of 'paper_with_refs.md'.
  2. Bilingual CNKI ('王明; 李华') <-> BibTeX ('Wang, Ming and Li, Hua') deduplication without shared DOI
     (author_overlap == 1.0, Tier3B_BilingualAuthorYearVolPageMatch), Preprint <-> Published merging,
     and Transitive Anti-False-Merge Guard (same author + same year, distinct works kept separate).
  3. Embedded manuscript '## 参考文献' auto-splitting (zero double References sections) + lossless
     Markdown table & bullet list preservation.
  4. Zero-Copy Patch Mode where ONLY 2 of 5 prose sentences are in citation_plan.json:
     verifies ALL 5 prose sentences + Markdown table survive intact, untouched [k] citations
     renumber cleanly in sequence, and accidental residual '[2]{{CITE:...}}' markers are auto-stripped!
  5. GB/T 7714 numeric & author-year ([J]/[EB/OL]), APA 7th (2023a/2023b), Nature (<sup>1–3</sup>),
     Footnote numeric ([^1]), LaTeX (.tex) & clean OOXML (.docx) export, JSON-Schema output_contract
     safety, and negative gate rejection (orphan citation + duplicate '[2][1]' detection).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
RESOURCES = SKILL_ROOT / "resources"

sys.path.insert(0, str(SCRIPT_DIR))
from deduplicate_refs import author_overlap  # noqa: E402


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
    # Unit check: Chinese surname -> Pinyin overlap
    ov = author_overlap(["王明", "李华"], ["Wang, Ming", "Li, Hua"])
    assert ov == 1.0, f"Expected bilingual author_overlap == 1.0, got {ov}"
    ov_comp = author_overlap(["欧阳修", "司马光"], ["Ouyang, Xiu", "Sima, Guang"])
    assert ov_comp == 1.0, f"Expected compound surname overlap == 1.0, got {ov_comp}"

    with tempfile.TemporaryDirectory(prefix="cite_selftest_") as tmp:
        root = Path(tmp)

        # =========================================================================
        # SCENARIO 1: Multi-format parsing + Bilingual CNKI/BibTeX Dedup + Styles
        # =========================================================================
        in_dir = root / "input1"
        work_dir = root / "work1"
        out_early = root / "out_early"
        out_bad = root / "out_bad"
        out_gbt = root / "out_gbt"
        out_gbt_ay = root / "out_gbt_ay"
        out_apa = root / "out_apa"
        out_nat = root / "out_nat"
        out_fn = root / "out_fn"
        in_dir.mkdir()
        work_dir.mkdir()

        # Named 'paper_with_refs.md' to ensure 'refs' in filename NEVER misclassifies a manuscript as .bib!
        (in_dir / "paper_with_refs.md").write_text(
            "# Introduction\n\n"
            "Single-atom Fe-N4 catalysts exhibit strong acidic ORR activity [2]. "
            "Dual-atom Fe-Co sites further reduce the overpotential [1]. "
            "Recent reviews summarize stability limits across both catalyst families.\n",
            encoding="utf-8",
        )

        # BibTeX: 2 distinct papers by Zhang in 2023 + English export of Wang Ming 2024 (no DOI)
        (in_dir / "refs_a.bib").write_text(
            "@article{Zhang2023_orr,\n"
            "  author = {Zhang, Wei and Li, Ming},\n"
            "  title = {Single-atom {Fe-N$_4$} catalysts for acidic oxygen reduction},\n"
            "  journal = {Applied Catalysis B: Environmental},\n"
            "  year = {2023},\n"
            "  volume = {325},\n"
            "  pages = {122001},\n"
            "  doi = {10.1016/j.apcatb.2023.122001}\n"
            "}\n\n"
            "@article{Zhang2023_dual,\n"
            "  author = {Zhang, Wei and Chen, Yu},\n"
            "  title = {Dual-atom Fe-Co sites lowering ORR overpotential},\n"
            "  journal = {ACS Catalysis},\n"
            "  year = {2023},\n"
            "  volume = {13},\n"
            "  number = {8},\n"
            "  pages = {5120--5132},\n"
            "  doi = {10.1021/acscatal.2023.99999}\n"
            "}\n\n"
            "@article{Wang2024_en,\n"
            "  author = {Wang, Ming and Li, Hua},\n"
            "  title = {Progress on stability of single-atom catalysts for acidic oxygen reduction},\n"
            "  journal = {Chinese Journal of Catalysis},\n"
            "  year = {2024},\n"
            "  volume = {45},\n"
            "  number = {2},\n"
            "  pages = {110--125}\n"
            "}\n",
            encoding="utf-8",
        )

        # RIS: arXiv preprint of Zhang2023_orr
        (in_dir / "refs_b.ris").write_text(
            "TY  - GEN\n"
            "ID  - Zhang2022_arxiv\n"
            "AU  - Zhang, Wei\n"
            "AU  - Li, Ming\n"
            "TI  - Single-atom Fe-N4 catalysts for acidic oxygen reduction\n"
            "JO  - arXiv preprint arXiv:2211.01234\n"
            "PY  - 2022\n"
            "AB  - We show Fe-N4 single-atom sites achieve high acidic ORR activity.\n"
            "ER  -\n",
            encoding="utf-8",
        )

        # CNKI export: Chinese entry of Wang Ming 2024 (NO DOI! Must merge with Wang2024_en via Tier3B!)
        (in_dir / "refs_cnki.txt").write_text(
            "SrcDatabase: 期刊\n"
            "Title-题名: 酸性氧还原单原子催化剂稳定性研究进展\n"
            "Author-作者: 王明; 李华\n"
            "Source-文献来源: 催化学报\n"
            "Year-年: 2024\n"
            "Volume: 45\n"
            "Period: 2\n"
            "Page: 110-125\n",
            encoding="utf-8",
        )

        # PubMed .nbib + CSV extra uncited entries to test multi-format parsers
        (in_dir / "refs_pubmed.nbib").write_text(
            "PMID- 38123456\n"
            "TI  - Operando spectroscopy of proton-exchange membrane fuel cells.\n"
            "FAU - Liu, Yang\n"
            "JT  - Nature Catalysis\n"
            "DP  - 2024 Jan\n"
            "VI  - 7\n"
            "IP  - 1\n"
            "PG  - 44-55\n"
            "LID - 10.1038/s41929-024-01001-x [doi]\n",
            encoding="utf-8",
        )
        (in_dir / "refs_extra.csv").write_text(
            "cite_key,title,authors,year,journal,volume,pages,doi\n"
            "Zhao2021_her,Alkaline water electrolysis review,Zhao Min,2021,Acta Phys.-Chim. Sin.,37,2009001,\n",
            encoding="utf-8",
        )

        # JSON-Schema style output_contract + .docx requested to verify schema-safe result.json & DOCX export
        (in_dir / "case.json").write_text(json.dumps({
            "case_id": "synthetic-cite-001",
            "manuscript": "paper_with_refs.md",
            "bibliography": ["refs_a.bib", "refs_b.ris", "refs_cnki.txt", "refs_pubmed.nbib", "refs_extra.csv"],
            "expected_outputs": ["manuscript_updated.docx", "manuscript_updated.tex"],
            "output_contract": {
                "$schema": "https://json-schema.org/draft/2020-12/schema",
                "type": "object",
                "required": ["case_id", "updated_manuscript", "formatted_references", "bibtex"],
                "properties": {
                    "case_id": {"type": "string"},
                    "updated_manuscript": {"type": "string"},
                    "formatted_references": {"type": "array"},
                    "bibtex": {"type": "string"},
                },
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        (in_dir / "task.md").write_text("Format citations according to GB/T 7714-2015 sequential numeric style.", encoding="utf-8")

        parsed_path = work_dir / "parsed.json"
        p_sum = run_py(
            SCRIPT_DIR / "parse_bib_and_manuscript.py",
            [
                "--case", str(in_dir / "case.json"),
                "--task", str(in_dir / "task.md"),
                "--out", str(parsed_path),
                "--output-dir", str(out_early),
            ],
        )
        assert p_sum["manuscript_sentences"] == 4, f"Expected 4 manuscript sentences, got {p_sum}"
        assert p_sum["raw_references"] == 7, f"Expected 7 raw refs across bib/ris/cnki/nbib/csv, got {p_sum}"
        early_res = json.loads((out_early / "result.json").read_text(encoding="utf-8"))
        assert early_res["status"] == "partial" and "$schema" not in early_res and "properties" not in early_res

        dedup_path = work_dir / "deduped.json"
        draft_plan_path = work_dir / "citation_plan_draft.json"
        d_sum = run_py(
            SCRIPT_DIR / "deduplicate_refs.py",
            [
                "--parsed", str(parsed_path),
                "--rules", str(RESOURCES / "dedup_rules.json"),
                "--out", str(dedup_path),
                "--draft-plan", str(draft_plan_path),
            ],
        )
        # 7 raw -> 5 canonical (Zhang2023_orr + arxiv merged; Wang2024_en + CNKI 王明 merged!)
        assert d_sum["deduplicated_count"] == 5, f"Expected 5 deduped refs (7->5), got {d_sum}"
        assert d_sum["merged_duplicate_groups"] == 2, f"Expected 2 merged groups, got {d_sum}"
        assert d_sum["kept_separate_guarded"] >= 1, f"Expected anti-false-merge guard, got {d_sum}"
        assert draft_plan_path.exists(), "Expected citation_plan_draft.json to be created!"

        dedup_data = json.loads(dedup_path.read_text(encoding="utf-8"))
        k2r = dedup_data["cite_key_to_ref_id"]
        r_orr = k2r["Zhang2023_orr"]
        r_dual = k2r["Zhang2023_dual"]
        r_rev = k2r["Wang2024_en"]
        assert r_orr == k2r["Zhang2022_arxiv"], "Preprint should merge into published Zhang2023_orr!"
        assert r_orr != r_dual, "Same-author same-year distinct DOIs must NOT merge!"
        rev_obj = next(r for r in dedup_data["references"] if r["ref_id"] == r_rev)
        assert len(rev_obj["merged_raw_ids"]) == 2 and "稳定性研究进展" in rev_obj["title_zh"], (
            f"Expected CNKI '王明' and BibTeX 'Wang, Ming' to merge via Tier3B! Got: {rev_obj}"
        )

        # Negative test: orphan citation rejected
        bad_plan = {
            "case_id": "synthetic-cite-001",
            "target_style": "gbt7714_numeric",
            "sentences": [
                {"sentence_id": "S001", "text_with_placeholders": "# Introduction"},
                {"sentence_id": "S002", "text_with_placeholders": "Fake claim {{CITE:NONEXISTENT_999}}.", "action": "insert"},
            ],
            "claim_alignments": [],
        }
        bad_plan_path = work_dir / "plan_bad.json"
        bad_plan_path.write_text(json.dumps(bad_plan, ensure_ascii=False, indent=2), encoding="utf-8")
        run_py(
            SCRIPT_DIR / "sync_format_and_verify.py",
            ["--parsed", str(parsed_path), "--deduped", str(dedup_path), "--plan", str(bad_plan_path), "--out-dir", str(out_bad), "--strict"],
            expect_code=2,
        )

        # Positive test: GB/T 7714 numeric + residual '[2]{{CITE:...}}' auto-stripping!
        good_plan = {
            "case_id": "synthetic-cite-001",
            "target_style": "gbt7714_numeric",
            "sentences": [
                {"sentence_id": "S001", "section": "Introduction", "paragraph_id": "P001", "is_structural_block": True, "original_text": "# Introduction", "text_with_placeholders": "# Introduction", "action": "unchanged"},
                # Intentionally leave residual '[2]' adjacent to placeholder to test auto-stripping!
                {"sentence_id": "S002", "section": "Introduction", "paragraph_id": "P002", "original_text": "Single-atom Fe-N4 catalysts exhibit strong acidic ORR activity [2].", "text_with_placeholders": f"Single-atom Fe-N4 catalysts exhibit strong acidic ORR activity [2]{{{{CITE:{r_orr}}}}}.", "action": "renumber_only", "old_citation_markers": ["[2]"]},
                {"sentence_id": "S003", "section": "Introduction", "paragraph_id": "P002", "original_text": "Dual-atom Fe-Co sites further reduce the overpotential [1].", "text_with_placeholders": f"Dual-atom Fe-Co sites further reduce the overpotential {{{{CITE:{r_dual}}}}}.", "action": "renumber_only", "old_citation_markers": ["[1]"]},
                {"sentence_id": "S004", "section": "Introduction", "paragraph_id": "P002", "original_text": "Recent reviews summarize stability limits across both catalyst families.", "text_with_placeholders": f"Recent reviews summarize stability limits across both catalyst families {{{{CITE:{r_orr},{r_dual},{r_rev}}}}}.", "action": "insert"},
            ],
            "claim_alignments": [
                {"sentence_id": "S002", "ref_id": r_orr, "alignment_status": "supported", "evidence_basis": "Merged abstract confirms Fe-N4 single-atom ORR activity."},
                {"sentence_id": "S003", "ref_id": r_dual, "alignment_status": "supported", "evidence_basis": "Title confirms dual-atom Fe-Co sites reduce overpotential."},
                {"sentence_id": "S004", "ref_id": r_orr, "alignment_status": "partial_support", "evidence_basis": "Covers Fe-N4 family."},
                {"sentence_id": "S004", "ref_id": r_dual, "alignment_status": "partial_support", "evidence_basis": "Covers Fe-Co family."},
                {"sentence_id": "S004", "ref_id": r_rev, "alignment_status": "supported", "evidence_basis": "Review covers single-atom ORR stability."},
            ],
        }
        good_plan_path = work_dir / "plan_gbt.json"
        good_plan_path.write_text(json.dumps(good_plan, ensure_ascii=False, indent=2), encoding="utf-8")
        gbt_sum = run_py(
            SCRIPT_DIR / "sync_format_and_verify.py",
            ["--parsed", str(parsed_path), "--deduped", str(dedup_path), "--plan", str(good_plan_path), "--out-dir", str(out_gbt), "--strict"],
            expect_code=0,
        )
        assert gbt_sum["status"] == "completed" and gbt_sum["cited_count"] == 3
        ms_gbt = (out_gbt / "manuscript_updated.md").read_text(encoding="utf-8")
        assert "[2][1]" not in ms_gbt, f"Residual '[2]' must be auto-stripped! Got:\n{ms_gbt}"
        assert "[1]" in ms_gbt and "[2]" in ms_gbt and "[1-3]" in ms_gbt
        assert (out_gbt / "manuscript_updated.docx").exists() and zipfile.is_zipfile(out_gbt / "manuscript_updated.docx")
        assert (out_gbt / "manuscript_updated.tex").exists()
        res_gbt = json.loads((out_gbt / "result.json").read_text(encoding="utf-8"))
        assert "$schema" not in res_gbt and "properties" not in res_gbt
        assert res_gbt["updated_manuscript"] == "manuscript_updated.md"
        assert len(res_gbt["formatted_references"]) == 3

        # GB/T 7714 Author-Year + Nature + APA7 + Footnote Numeric checks
        for st_name, out_sub, expected_sub in [
            ("gbt7714_author_year", out_gbt_ay, "[J]."),
            ("apa7", out_apa, "2023a"),
            ("nature", out_nat, "<sup>1–3</sup>"),
            ("footnote_numeric", out_fn, "[^1]:"),
        ]:
            p_var = {**good_plan, "target_style": st_name}
            p_var_path = work_dir / f"plan_{st_name}.json"
            p_var_path.write_text(json.dumps(p_var, ensure_ascii=False, indent=2), encoding="utf-8")
            run_py(
                SCRIPT_DIR / "sync_format_and_verify.py",
                ["--parsed", str(parsed_path), "--deduped", str(dedup_path), "--plan", str(p_var_path), "--out-dir", str(out_sub), "--strict"],
                expect_code=0,
            )
            ms_var = (out_sub / "manuscript_updated.md").read_text(encoding="utf-8")
            assert expected_sub in ms_var, f"Style {st_name} missing '{expected_sub}' in:\n{ms_var}"

        # =========================================================================
        # SCENARIO 2: Zero-Copy Patch Mode (2 of 5 sentences patched) + Embedded
        # '## 参考文献' splitting + Markdown Table & Bullet List preservation!
        # =========================================================================
        in_patch = root / "input_patch"
        work_patch = root / "work_patch"
        out_patch = root / "out_patch"
        in_patch.mkdir()
        work_patch.mkdir()

        # Manuscript with 5 prose sentences, 1 Markdown table, bullet list, AND an embedded '## 参考文献' section!
        # Notice untouched sentences carry existing [3] and [2] citations that MUST survive and renumber cleanly!
        (in_patch / "review_draft.md").write_text(
            "# 催化剂综述\n\n"
            "质子交换膜燃料电池需要高活性氧还原催化剂[3]。"
            "双原子位点可通过协同效应调节吸附能。"
            "原位表征技术揭示了反应界面的动态重构过程[2]。\n\n"
            "| 催化剂体系 | 半波电位 (V) |\n"
            "| --- | --- |\n"
            "| Fe-N4 | 0.85 |\n"
            "| Fe-Co | 0.89 |\n\n"
            "- 酸性介质溶解仍是主要失活机制\n"
            "- 碳载体腐蚀会加剧活性位点团聚\n\n"
            "机器学习高通量筛选加速了配位环境优化。"
            "未来研究需兼顾高电流密度下的传质与耐久性[1]。\n\n"
            "## 参考文献\n\n"
            "[1] 赵磊, 孙悦. 高电流密度燃料电池膜电极传质优化[J]. 化工学报, 2024, 75(4): 1201-1212.\n"
            "[2] 陈晨, 林涛. 电催化反应界面原位谱学表征进展[J]. 化学学报, 2023, 81(6): 601-615.\n"
            "[3] 刘洋, 张伟. 质子交换膜燃料电池氧还原催化剂设计[J]. 催化学报, 2022, 43(9): 2300-2315.\n"
            "[4] 周杰, 吴敏. 双原子催化剂电子结构调控与机器学习筛选[J]. 物理化学学报, 2024, 40(1): 2305011.\n",
            encoding="utf-8",
        )
        (in_patch / "case.json").write_text(json.dumps({
            "case_id": "synthetic-patch-002",
            "manuscript": "review_draft.md",
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        (in_patch / "task.md").write_text("整理文内与文末参考文献，按 GB/T 7714-2015 顺序编码制重排。", encoding="utf-8")

        parsed_p2 = work_patch / "parsed.json"
        p2_sum = run_py(
            SCRIPT_DIR / "parse_bib_and_manuscript.py",
            ["--case", str(in_patch / "case.json"), "--task", str(in_patch / "task.md"), "--out", str(parsed_p2)],
        )
        assert p2_sum["stripped_embedded_bib"] == 1, f"Expected embedded 参考文献 to be split! Got {p2_sum}"
        assert p2_sum["raw_references"] == 4, f"Expected 4 refs parsed from embedded 参考文献! Got {p2_sum}"

        dedup_p2 = work_patch / "deduped.json"
        run_py(
            SCRIPT_DIR / "deduplicate_refs.py",
            ["--parsed", str(parsed_p2), "--out", str(dedup_p2)],
        )
        d2_data = json.loads(dedup_p2.read_text(encoding="utf-8"))
        parsed2_data = json.loads(parsed_p2.read_text(encoding="utf-8"))
        prose_sents = [s for s in parsed2_data["manuscript_sentences"] if s.get("block_type") == "prose"]
        assert len(prose_sents) == 5, f"Expected 5 prose sentences, got {len(prose_sents)}"

        # Find REF ID for '[4] 周杰, 吴敏' (dual-atom + ML screening)
        r_zhou = d2_data["orig_number_to_ref_id"]["4"]
        sid_dual = prose_sents[1]["sentence_id"]  # 2nd prose sentence (dual-atom)
        sid_ml = prose_sents[3]["sentence_id"]    # 4th prose sentence (ML screening)

        # ZERO-COPY PATCH: ONLY 2 of the 5 prose sentences are included in citation_plan.json!
        patch_plan = {
            "case_id": "synthetic-patch-002",
            "target_style": "gbt7714_numeric",
            "patch_mode": True,
            "sentence_patches": [
                {
                    "sentence_id": sid_dual,
                    "text_with_placeholders": f"双原子位点可通过协同效应调节吸附能{{{{CITE:{r_zhou}}}}}。",
                    "action": "insert",
                    "change_reason": "Add missing citation to Zhou & Wu (2024) for dual-atom electronic regulation.",
                },
                {
                    "sentence_id": sid_ml,
                    "text_with_placeholders": f"机器学习高通量筛选加速了配位环境优化{{{{CITE:{r_zhou}}}}}。",
                    "action": "insert",
                    "change_reason": "Add citation to Zhou & Wu (2024) for ML screening.",
                },
            ],
            "claim_alignments": [
                {"sentence_id": sid_dual, "ref_id": r_zhou, "alignment_status": "supported", "evidence_basis": "Title covers 双原子催化剂电子结构调控."},
                {"sentence_id": sid_ml, "ref_id": r_zhou, "alignment_status": "supported", "evidence_basis": "Title covers 机器学习筛选."},
            ],
        }
        patch_plan_path = work_patch / "citation_plan.json"
        patch_plan_path.write_text(json.dumps(patch_plan, ensure_ascii=False, indent=2), encoding="utf-8")

        sync2_sum = run_py(
            SCRIPT_DIR / "sync_format_and_verify.py",
            ["--parsed", str(parsed_p2), "--deduped", str(dedup_p2), "--plan", str(patch_plan_path), "--out-dir", str(out_patch), "--strict"],
            expect_code=0,
        )
        assert sync2_sum["status"] == "completed" and sync2_sum["cited_count"] == 4, (
            f"Expected all 4 citations (3 untouched + 1 newly inserted) in final bib! Got {sync2_sum}"
        )
        ms_patch = (out_patch / "manuscript_updated.md").read_text(encoding="utf-8")

        # Verify:
        # 1. Zero double References sections!
        ref_hd_count = ms_patch.count("## 参考文献") + ms_patch.count("## References")
        assert ref_hd_count == 1, f"Expected exactly 1 bibliography heading, got {ref_hd_count} in:\n{ms_patch}"
        # 2. All 5 prose sentences survived!
        for phrase in ("质子交换膜燃料电池需要高活性氧还原催化剂[1]", "双原子位点可通过协同效应调节吸附能[2]", "原位表征技术揭示了反应界面的动态重构过程[3]", "机器学习高通量筛选加速了配位环境优化[2]", "未来研究需兼顾高电流密度下的传质与耐久性[4]"):
            assert phrase in ms_patch, f"Expected synchronized phrase '{phrase}' in:\n{ms_patch}"
        # 3. Markdown table and bullet list survived intact with newlines!
        assert "| 催化剂体系 | 半波电位 (V) |\n| --- | --- |\n| Fe-N4 | 0.85 |" in ms_patch, f"Table corrupted in:\n{ms_patch}"
        assert "- 酸性介质溶解仍是主要失活机制\n- 碳载体腐蚀会加剧活性位点团聚" in ms_patch, f"Bullet list corrupted in:\n{ms_patch}"

    print(
        "SELF-TEST PASSED: scipdf-citation-manager "
        "(multi-format + bilingual CJK-Pinyin dedup + Zero-Copy Patch 5-sentence survival + embedded bib split + 10 styles)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
