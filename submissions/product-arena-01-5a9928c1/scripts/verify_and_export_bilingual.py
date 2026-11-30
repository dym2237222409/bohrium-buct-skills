#!/usr/bin/env python3
"""
verify_and_export_bilingual.py — Batch-Merging Glossary Enforcer, Semantic Fidelity Auditor & Bilingual Exporter

Executes deterministic verification over translated segments (supporting single JSON OR incremental batch directory):
1. 段落全 (1:1 Segment & Sentence Alignment): Merges batch_*.json / translated_segments.json, verifies every
   translatable S0001..SNNNN exists without omission/duplication, and computes sentence-level S0001.1 <-> T0001.1 alignment.
2. 术语稳 (Bidirectional Programmatic Glossary Enforcement): Verifies locked terms across Title, Abstract, Body,
   Tables, Captions, and Conclusion (case-insensitive for English targets, exact for CJK targets, with alias backfill).
3. 关系准 (Numbers, Units, Citations, Cross-Refs, Equations, DOIs & Compound-Safe Negation/Modality Audit):
   Eliminates false positives on section numbers ("1 Introduction"), ordinals ("1st"/"3D"), Unicode exponents,
   and non-negation Chinese compounds ("未来", "无水", "不锈钢", "非线性", "非常").
4. 可核验 (Evidence Provenance & Contract-Safe Exporter): Writes bilingual Markdown/Table/Target-only/JSON/QA
   deliverables and auto-populates custom /input/case.json output_contract keys without clobbering.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

from segment_and_extract_terms import split_academic_sentences


SCRIPT_DIR = Path(__file__).resolve().parent
RESOURCES_DIR = SCRIPT_DIR.parent / "resources"
FIDELITY_RULES = json.loads((RESOURCES_DIR / "fidelity_rules.json").read_text(encoding="utf-8"))

ZH_NUMERAL_EQUIV = {
    "1": ("一", "第一", "单"),
    "2": ("二", "两", "双", "第二", "二维"),
    "3": ("三", "第三", "三维"),
    "4": ("四", "第四"),
    "5": ("五", "第五"),
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def normalize_super_sub(text: str) -> str:
    s = unicodedata.normalize("NFKC", text)
    return s.replace("−", "-").replace("–", "-")


def normalize_num_token(tok: str) -> str:
    s = normalize_super_sub(tok)
    s = re.sub(r"\s+", "", s).replace(",", "")
    if s.lower().endswith("percent"):
        s = s[:-7] + "%"
    return s


def extract_numbers(text: str, is_heading: bool = False) -> List[str]:
    cleaned = normalize_super_sub(text)
    if is_heading:
        cleaned = re.sub(r"^\s*\d+(?:\.\d+)*\.?\s+", "", cleaned)
    # Strip citations [1, 2], LaTeX commands, and DOIs before bare number extraction
    cleaned = re.sub(r"\[\d+(?:\s*[,\-–]\s*\d+)*\]", " ", cleaned)
    cleaned = re.sub(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", " ", cleaned)
    cleaned = re.sub(r"\b\d+(?:st|nd|rd|th|[Dd])\b", " ", cleaned)
    hits = re.findall(r"(?<![A-Za-z_])\d+(?:,\d{3})*(?:\.\d+)?(?:\s*%)?(?![A-Za-z_])", cleaned)
    return [normalize_num_token(h) for h in hits]


def extract_bracket_citations(text: str) -> List[str]:
    return [re.sub(r"\s+", "", m.group(0)).replace("–", "-") for m in re.finditer(r"\[\d+(?:\s*[,\-–]\s*\d+)*\]", text)]


def extract_crossref_numbers(text: str) -> List[str]:
    refs: List[str] = []
    for m in re.finditer(r"(?:\b(?:Fig\.?|Figs\.?|Figure|Table|Tab\.?|Eq\.?|Eqs\.?|Equation|Scheme)\s*\(?([S]?\d+[a-z]?)\)?|(?:图|表|公式|式)\s*\(?([S]?\d+[a-z]?)\)?)", text, re.I):
        num = (m.group(1) or m.group(2) or "").lower()
        if num:
            refs.append(num)
    return refs


def mask_zh_non_negation_compounds(text: str) -> str:
    out = text
    for comp in sorted(FIDELITY_RULES.get("zh_non_negation_compounds", []), key=len, reverse=True):
        if comp in out:
            out = out.replace(comp, " ")
    return out


def term_present_in_target(locked_target: str, tgt_txt: str) -> bool:
    if has_cjk(locked_target):
        return locked_target in tgt_txt
    rx = re.compile(rf"(?<![A-Za-z0-9]){re.escape(locked_target)}(?:s|es|ed|ing)?(?![A-Za-z0-9])", re.I)
    return bool(rx.search(tgt_txt))


def load_merged_translations(translations_json: Optional[Path], translations_dir: Optional[Path]) -> List[Dict[str, Any]]:
    merged: List[Dict[str, Any]] = []

    def _extend_from_obj(data: Any) -> None:
        if isinstance(data, dict):
            if isinstance(data.get("segments"), list):
                merged.extend(x for x in data["segments"] if isinstance(x, dict))
            elif isinstance(data.get("translations"), list):
                merged.extend(x for x in data["translations"] if isinstance(x, dict))
            else:
                for k, v in data.items():
                    if k.startswith("S") and k[1:].isdigit():
                        if isinstance(v, str):
                            merged.append({"seg_id": k, "target_text": v})
                        elif isinstance(v, dict):
                            it = dict(v)
                            it.setdefault("seg_id", k)
                            merged.append(it)
        elif isinstance(data, list):
            merged.extend(x for x in data if isinstance(x, dict))

    if translations_dir and translations_dir.is_dir():
        for fp in sorted(translations_dir.glob("*.json")):
            _extend_from_obj(json.loads(fp.read_text(encoding="utf-8", errors="replace")))
    if translations_json and translations_json.is_file():
        _extend_from_obj(json.loads(translations_json.read_text(encoding="utf-8", errors="replace")))
    return merged


def audit_and_align(
    segments_payload: Dict[str, Any],
    raw_list: List[Dict[str, Any]],
    glossary_payload: Dict[str, Any],
    auto_backfill_aliases: bool = True,
    allow_partial: bool = False,
) -> Dict[str, Any]:
    source_segments = segments_payload.get("segments", [])
    locked_entries = glossary_payload.get("entries", [])

    trans_map: Dict[str, Dict[str, Any]] = {}
    duplicate_seg_ids: List[str] = []
    for item in raw_list:
        sid = str(item.get("seg_id", "")).strip()
        if not sid:
            continue
        if sid in trans_map and trans_map[sid].get("target_text") != item.get("target_text"):
            duplicate_seg_ids.append(sid)
        trans_map[sid] = item

    neg_en_res = [re.compile(p, re.I) for p in FIDELITY_RULES.get("negation_triggers_en", [])]
    neg_zh_markers = FIDELITY_RULES.get("negation_markers_zh", [])
    hedge_rules = FIDELITY_RULES.get("hedging_and_condition_rules", [])

    aligned_segments: List[Dict[str, Any]] = []
    missing_segments: List[str] = []
    glossary_checks_total = 0
    glossary_checks_passed = 0
    glossary_violations: List[Dict[str, Any]] = []
    auto_backfills: List[Dict[str, Any]] = []

    num_cit_total = 0
    num_cit_passed = 0
    fidelity_issues: List[Dict[str, Any]] = []
    human_review_checklist: List[Dict[str, Any]] = []

    for seg in source_segments:
        sid = seg["seg_id"]
        src_txt = seg["source_text"]
        is_heading = seg["role"] in {"title", "heading"}
        translatable = seg.get("translatable", True)
        t_obj = trans_map.get(sid, {})
        tgt_txt = str(t_obj.get("target_text") or t_obj.get("translation") or "").strip()
        rationale = str(t_obj.get("rationale") or t_obj.get("translation_notes") or "").strip()
        seg_uncertain = t_obj.get("uncertain_spans", [])

        if not translatable and not tgt_txt:
            tgt_txt = src_txt if seg["role"] == "reference" else f"[UNTRANSLATED_SOURCE: {seg.get('untranslatable_reason')}]"

        if translatable and not tgt_txt:
            missing_segments.append(sid)
            human_review_checklist.append({
                "seg_id": sid,
                "page": seg["page"],
                "issue_type": "missing_translation",
                "detail": "Segment is marked translatable but has no target_text yet.",
            })

        matched_terms_in_seg: List[Dict[str, str]] = []
        verified_tokens_note: List[str] = []
        if translatable and tgt_txt:
            # 1. Programmatic Glossary Enforcement
            for ent in locked_entries:
                if sid not in ent.get("occurrence_segments", []):
                    continue
                glossary_checks_total += 1
                locked_tgt = ent["target_term"]
                if term_present_in_target(locked_tgt, tgt_txt):
                    glossary_checks_passed += 1
                    matched_terms_in_seg.append({
                        "term_id": ent["term_id"],
                        "source_term": ent["source_term"],
                        "target_term": locked_tgt,
                        "status": "verified",
                    })
                else:
                    repaired = False
                    if auto_backfill_aliases and ent.get("drift_aliases"):
                        for bad_alias in ent["drift_aliases"]:
                            if bad_alias and bad_alias in tgt_txt:
                                tgt_txt = tgt_txt.replace(bad_alias, locked_tgt)
                                repaired = True
                                auto_backfills.append({
                                    "seg_id": sid,
                                    "term_id": ent["term_id"],
                                    "replaced_alias": bad_alias,
                                    "locked_target": locked_tgt,
                                })
                                break
                    if repaired and term_present_in_target(locked_tgt, tgt_txt):
                        glossary_checks_passed += 1
                        matched_terms_in_seg.append({
                            "term_id": ent["term_id"],
                            "source_term": ent["source_term"],
                            "target_term": locked_tgt,
                            "status": "auto_backfilled",
                        })
                    else:
                        glossary_violations.append({
                            "seg_id": sid,
                            "page": seg["page"],
                            "section_path": seg["section_path"],
                            "term_id": ent["term_id"],
                            "source_term": ent["source_term"],
                            "expected_target_term": locked_tgt,
                            "actual_target_excerpt": tgt_txt[:160],
                        })
                        human_review_checklist.append({
                            "seg_id": sid,
                            "page": seg["page"],
                            "issue_type": "terminology_drift",
                            "detail": f"Expected locked term '{locked_tgt}' for '{ent['source_term']}'.",
                        })

            # 2. Number, Citation, Cross-Ref, DOI & Inline Math Parity
            src_nums = extract_numbers(src_txt, is_heading=is_heading)
            tgt_nums = extract_numbers(tgt_txt, is_heading=is_heading)
            tgt_compact = normalize_num_token(tgt_txt)
            for num in src_nums:
                num_cit_total += 1
                zh_eq_ok = num in ZH_NUMERAL_EQUIV and any(z in tgt_txt for z in ZH_NUMERAL_EQUIV[num])
                en_eq_ok = num.endswith("%") and (num[:-1] + "percent" in tgt_compact.lower())
                if num in tgt_nums or num in tgt_compact or zh_eq_ok or en_eq_ok:
                    num_cit_passed += 1
                    verified_tokens_note.append(num)
                else:
                    fidelity_issues.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "check": "number_parity",
                        "missing_token": num,
                        "source_excerpt": src_txt[:140],
                    })
                    human_review_checklist.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "issue_type": "number_mismatch",
                        "detail": f"Source numeric token '{num}' not preserved in target_text.",
                    })

            src_cits = extract_bracket_citations(src_txt)
            tgt_cits = extract_bracket_citations(tgt_txt)
            for cit in src_cits:
                num_cit_total += 1
                if cit in tgt_cits:
                    num_cit_passed += 1
                    verified_tokens_note.append(cit)
                else:
                    fidelity_issues.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "check": "citation_parity",
                        "missing_token": cit,
                        "source_excerpt": src_txt[:140],
                    })

            # Protected LaTeX citations/refs, DOIs, and cross-ref numbers
            ptoks = seg.get("protected_tokens") or {}
            for k_tok in ("latex_citations_and_refs", "dois"):
                for tok in ptoks.get(k_tok, []):
                    num_cit_total += 1
                    if tok in tgt_txt:
                        num_cit_passed += 1
                    else:
                        fidelity_issues.append({
                            "seg_id": sid,
                            "page": seg["page"],
                            "check": k_tok,
                            "missing_token": tok,
                            "source_excerpt": src_txt[:140],
                        })

            src_xrefs = extract_crossref_numbers(src_txt)
            tgt_xrefs = extract_crossref_numbers(tgt_txt)
            for xr in src_xrefs:
                num_cit_total += 1
                if xr in tgt_xrefs or xr in tgt_txt.lower():
                    num_cit_passed += 1
                else:
                    human_review_checklist.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "issue_type": "crossref_warning",
                        "detail": f"Verify cross-reference number '{xr}' in target_text.",
                    })

            # 3. Compound-Safe Bidirectional Negation Polarity Check (EN<->ZH)
            src_is_zh = len(re.findall(r"[\u4e00-\u9fff]", src_txt)) > len(re.findall(r"[A-Za-z]", src_txt))
            if not src_is_zh:
                src_no_not_only = re.sub(r"\bnot\s+only\b", " ", src_txt, flags=re.I)
                has_en_neg = any(rx.search(src_no_not_only) for rx in neg_en_res)
                has_zh_neg = any(mk in tgt_txt for mk in neg_zh_markers)
                if has_en_neg and not has_zh_neg:
                    fidelity_issues.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "check": "negation_polarity",
                        "detail": "Source contains English negation trigger, but no Chinese negation marker was detected in target_text.",
                    })
                    human_review_checklist.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "issue_type": "negation_polarity_warning",
                        "detail": "Verify negation scope preservation against source sentence.",
                    })
            else:
                masked_zh_src = mask_zh_non_negation_compounds(src_txt)
                has_zh_neg = any(mk in masked_zh_src for mk in neg_zh_markers)
                has_en_neg = any(rx.search(tgt_txt) for rx in neg_en_res)
                if has_zh_neg and not has_en_neg:
                    fidelity_issues.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "check": "negation_polarity",
                        "detail": "Source contains Chinese negation marker, but no English negation trigger was detected in target_text.",
                    })
                    human_review_checklist.append({
                        "seg_id": sid,
                        "page": seg["page"],
                        "issue_type": "negation_polarity_warning",
                        "detail": "Verify ZH->EN negation scope preservation against source sentence.",
                    })

            # 4. Hedging, conditional & bound rules
            for rl in hedge_rules:
                if re.search(rl["en_regex"], src_txt, re.I):
                    exp_any = rl.get("zh_expected_any", [])
                    forb = rl.get("zh_forbidden_overclaim", [])
                    if forb and any(fb in tgt_txt for fb in forb):
                        fidelity_issues.append({
                            "seg_id": sid,
                            "page": seg["page"],
                            "check": rl["id"],
                            "detail": f"Forbidden certainty escalation detected ({rl['description']}).",
                        })
                    elif exp_any and has_cjk(tgt_txt) and not any(ex in tgt_txt for ex in exp_any):
                        human_review_checklist.append({
                            "seg_id": sid,
                            "page": seg["page"],
                            "issue_type": rl["id"],
                            "detail": rl["description"],
                        })

        for us in seg_uncertain:
            human_review_checklist.append({
                "seg_id": sid,
                "page": seg["page"],
                "issue_type": "agent_flagged_uncertainty",
                "detail": us if isinstance(us, str) else json.dumps(us, ensure_ascii=False),
            })

        # Sentence-level alignment (S0001.1 <-> T0001.1)
        src_sents = seg.get("source_sentences", [])
        tgt_sents_raw = split_academic_sentences(tgt_txt) if tgt_txt else []
        tgt_sents = [{"sent_id": f"T{sid[1:]}.{k}", "text": st} for k, st in enumerate(tgt_sents_raw, start=1)]
        sent_pairs = []
        max_k = max(len(src_sents), len(tgt_sents))
        for k in range(max_k):
            sent_pairs.append({
                "source_sent_id": src_sents[k]["sent_id"] if k < len(src_sents) else None,
                "source_sentence": src_sents[k]["text"] if k < len(src_sents) else "",
                "target_sent_id": tgt_sents[k]["sent_id"] if k < len(tgt_sents) else None,
                "target_sentence": tgt_sents[k]["text"] if k < len(tgt_sents) else "",
            })

        if not rationale:
            parts_rat = []
            if matched_terms_in_seg:
                parts_rat.append("Locked terms verified: " + "; ".join(f"{m['source_term']}->{m['target_term']}" for m in matched_terms_in_seg[:5]))
            if verified_tokens_note:
                parts_rat.append("Preserved tokens: " + ", ".join(verified_tokens_note[:6]))
            rationale = " | ".join(parts_rat) if parts_rat else "1:1 segment & syntactic structure preserved against source anchor."

        aligned_segments.append({
            "seg_id": sid,
            "order": seg["order"],
            "role": seg["role"],
            "translatable": translatable,
            "page": seg["page"],
            "printed_page_label": seg["printed_page_label"],
            "column": seg["column"],
            "section_path": seg["section_path"],
            "block_id": seg["block_id"],
            "bbox": seg["bbox"],
            "source_text": src_txt,
            "source_sentences": src_sents,
            "target_text": tgt_txt,
            "target_sentences": tgt_sents,
            "sentence_alignment": sent_pairs,
            "glossary_hits": matched_terms_in_seg,
            "translation_rationale": rationale,
            "uncertain_spans": seg_uncertain,
        })

    trans_total = max(1, sum(1 for s in source_segments if s.get("translatable", True)))
    trans_done = trans_total - len(missing_segments)

    metrics = {
        "total_segments": len(source_segments),
        "translatable_segments": trans_total,
        "translated_segments": trans_done,
        "segment_completeness_rate": round(trans_done / trans_total, 4),
        "duplicate_segment_ids": duplicate_seg_ids,
        "locked_glossary_terms": len(locked_entries),
        "glossary_occurrences_checked": glossary_checks_total,
        "glossary_occurrences_matched": glossary_checks_passed,
        "glossary_consistency_rate": round(glossary_checks_passed / glossary_checks_total, 4) if glossary_checks_total else 1.0,
        "auto_backfills_applied": len(auto_backfills),
        "number_and_citation_tokens_checked": num_cit_total,
        "number_and_citation_tokens_preserved": num_cit_passed,
        "number_citation_parity_rate": round(num_cit_passed / num_cit_total, 4) if num_cit_total else 1.0,
        "fidelity_issue_count": len(fidelity_issues),
    }

    overall_valid = (
        (allow_partial or len(missing_segments) == 0)
        and len(duplicate_seg_ids) == 0
        and len(glossary_violations) == 0
        and len(fidelity_issues) == 0
    )

    return {
        "valid": overall_valid,
        "metrics": metrics,
        "missing_segments": missing_segments,
        "glossary_violations": glossary_violations,
        "auto_backfills": auto_backfills,
        "fidelity_issues": fidelity_issues,
        "human_review_checklist": human_review_checklist,
        "aligned_segments": aligned_segments,
    }


def render_bilingual_markdown(source_file: str, aligned: List[Dict[str, Any]], metrics: Dict[str, Any]) -> str:
    lines = [
        "# Paragraph & Sentence-Aligned Bilingual Scientific Translation (双语段落与句级对照译文)",
        "",
        f"- **Source Document**: `{Path(source_file).name}`",
        f"- **Segment Completeness**: `{metrics['translated_segments']}/{metrics['translatable_segments']} ({metrics['segment_completeness_rate']*100:.1f}%)`",
        f"- **Locked Glossary Consistency**: `{metrics['glossary_occurrences_matched']}/{metrics['glossary_occurrences_checked']} ({metrics['glossary_consistency_rate']*100:.1f}%)`",
        f"- **Number, Unit & Citation Parity**: `{metrics['number_and_citation_tokens_preserved']}/{metrics['number_and_citation_tokens_checked']} ({metrics['number_citation_parity_rate']*100:.1f}%)`",
        "",
        "---",
        "",
    ]
    for seg in aligned:
        loc_str = f"Page {seg['page']} Col {seg['column']} | `{seg['block_id']}` | BBox `{seg['bbox']}`" if seg.get("page") is not None else f"Anchor `{seg['block_id']}` (`page: null`)"
        lines.extend([
            f"### [{seg['seg_id']}] {seg['section_path']} (`{seg['role']}` | {loc_str})",
            "",
            "- **原文 (Source)**:",
            f"  > {seg['source_text'].replace(chr(10), chr(10) + '  > ')}",
            "- **译文 (Target)**:",
            f"  > {seg['target_text'].replace(chr(10), chr(10) + '  > ')}",
            f"- **译法依据 (Rationale)**: {seg['translation_rationale']}",
            "",
        ])
    return "\n".join(lines) + "\n"


def render_qa_report(audit: Dict[str, Any], glossary: Dict[str, Any]) -> str:
    m = audit["metrics"]
    lines = [
        "# Literature Translation Quality & Fidelity Audit Report (译文质量核验与人工确认清单)",
        "",
        f"- **Overall Mechanical Gate**: `{'PASS' if audit['valid'] else 'NEEDS_REVISION'}`",
        f"- **1:1 Segment Completeness**: `{m['translated_segments']}/{m['translatable_segments']}` (`{m['segment_completeness_rate']*100:.1f}%`)",
        f"- **Terminology Consistency Rate**: `{m['glossary_occurrences_matched']}/{m['glossary_occurrences_checked']}` (`{m['glossary_consistency_rate']*100:.1f}%`, Auto-backfills: `{m['auto_backfills_applied']}`)",
        f"- **Number, Unit & Citation Preservation Rate**: `{m['number_and_citation_tokens_preserved']}/{m['number_and_citation_tokens_checked']}` (`{m['number_citation_parity_rate']*100:.1f}%`)",
        f"- **Semantic / Polarity Issues**: `{m['fidelity_issue_count']}`",
        "",
    ]
    if audit["glossary_violations"]:
        lines.extend(["## 1. Terminology Drift Violations (Must Fix)", ""])
        for v in audit["glossary_violations"]:
            lines.append(f"- `{v['seg_id']}` (p.{v['page']}): `{v['source_term']}` expected **{v['expected_target_term']}** | Got: `{v['actual_target_excerpt']}`")
        lines.append("")

    if audit["fidelity_issues"]:
        lines.extend(["## 2. Numerical / Citation / Negation / Modality Alerts", ""])
        for f in audit["fidelity_issues"]:
            lines.append(f"- `{f['seg_id']}` (p.{f['page']}) [{f['check']}]: {f.get('detail') or ('Missing ' + str(f.get('missing_token')))}")
        lines.append("")

    lines.extend(["## 3. Human Confirmation Checklist (需人工重点复核项)", ""])
    if not audit["human_review_checklist"] and not glossary.get("polysemy_decisions"):
        lines.append("- None — all segments, locked terms, numbers, citations, and polarity triggers verified cleanly.")
    else:
        for pd in glossary.get("polysemy_decisions", []):
            lines.append(f"- **[Polysemy Disambiguation]** `{pd.get('word')}` → **{pd.get('chosen_target')}** ({pd.get('rationale', '')})")
        for item in audit["human_review_checklist"]:
            lines.append(f"- `[{item['seg_id']} | p.{item['page']}]` **{item['issue_type']}**: {item['detail']}")
    lines.append("")
    return "\n".join(lines) + "\n"


def _bind_contract_aliases(existing_res: Dict[str, Any], case_data: Dict[str, Any], bi_md: str, tgt_only: str, qa_md: str, audit: Dict[str, Any], gloss_data: Dict[str, Any]) -> None:
    contract = case_data.get("output_contract")
    req_keys: List[str] = []
    if isinstance(contract, dict):
        if isinstance(contract.get("properties"), dict):
            req_keys.extend(contract["properties"].keys())
        if isinstance(contract.get("required"), list):
            req_keys.extend(k for k in contract["required"] if isinstance(k, str))
        if isinstance(contract.get("required_fields"), list):
            req_keys.extend(k for k in contract["required_fields"] if isinstance(k, str))
        for k in contract.keys():
            if k not in {"type", "properties", "required", "required_fields", "$schema", "description"}:
                req_keys.append(k)
    elif isinstance(contract, list):
        for it in contract:
            if isinstance(it, str):
                req_keys.append(it)
            elif isinstance(it, dict) and isinstance(it.get("name"), str):
                req_keys.append(it["name"])

    alias_map: Dict[str, Any] = {
        "translations": audit["aligned_segments"],
        "bilingual_segments": audit["aligned_segments"],
        "segments": audit["aligned_segments"],
        "bilingual_translation": bi_md,
        "bilingual_markdown": bi_md,
        "translated_text": tgt_only,
        "translation": tgt_only,
        "glossary": gloss_data.get("entries", []),
        "locked_glossary": gloss_data.get("entries", []),
        "terminology": gloss_data.get("entries", []),
        "qa_report": qa_md,
        "human_review_checklist": audit["human_review_checklist"],
        "metrics": audit["metrics"],
    }
    for k in req_keys:
        if existing_res.get(k) in (None, [], {}):
            kl = k.lower()
            if kl in alias_map:
                existing_res[k] = alias_map[kl]


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify bilingual translation fidelity and export deliverables.")
    parser.add_argument("--segments-json", required=True)
    parser.add_argument("--translations-json", default=None, help="Single translated_segments.json file.")
    parser.add_argument("--translations-dir", default=None, help="Directory of batch_*.json files for chunked 16K-safe translation.")
    parser.add_argument("--glossary-json", required=True)
    parser.add_argument("--case-json", default=None)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--no-auto-backfill", action="store_true")
    parser.add_argument("--allow-partial", action="store_true", help="Save intermediate checkpoint without failing on untranslated future batches.")
    parser.add_argument("--strict", action="store_true", help="Exit nonzero if any glossary or fidelity violation remains.")
    args = parser.parse_args()

    if not args.translations_json and not args.translations_dir:
        raise SystemExit("Must provide --translations-json and/or --translations-dir.")

    seg_data = json.loads(Path(args.segments_json).read_text(encoding="utf-8"))
    raw_list = load_merged_translations(
        Path(args.translations_json) if args.translations_json else None,
        Path(args.translations_dir) if args.translations_dir else None,
    )
    gloss_data = json.loads(Path(args.glossary_json).read_text(encoding="utf-8"))

    audit = audit_and_align(
        seg_data,
        raw_list,
        gloss_data,
        auto_backfill_aliases=not args.no_auto_backfill,
        allow_partial=args.allow_partial,
    )

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    bi_md_path = out_dir / "bilingual_translation.md"
    bi_table_path = out_dir / "bilingual_table.md"
    tgt_only_path = out_dir / "translated_only.md"
    bi_json_path = out_dir / "bilingual_segments.json"
    gloss_out_path = out_dir / "locked_glossary.json"
    qa_md_path = out_dir / "translation_qa_report.md"

    bi_md_str = render_bilingual_markdown(seg_data.get("source_file", "document"), audit["aligned_segments"], audit["metrics"])
    bi_md_path.write_text(bi_md_str, encoding="utf-8")

    tbl_lines = [
        "# Side-by-Side Bilingual Alignment Table",
        "",
        "| Segment | Location | Source | Target | Rationale |",
        "|---|---|---|---|---|",
    ]
    tgt_lines = ["# Translated Document (Target Language Only)", ""]
    for s in audit["aligned_segments"]:
        loc = f"p.{s['page']} `{s['block_id']}`" if s.get("page") is not None else f"`{s['block_id']}`"
        esc = lambda x: str(x).replace("|", "\\|").replace("\n", "<br>")
        tbl_lines.append(f"| `{s['seg_id']}` | {loc} | {esc(s['source_text'])} | {esc(s['target_text'])} | {esc(s['translation_rationale'])} |")
        if s["role"] == "title":
            tgt_lines.append(f"## {s['target_text']}\n")
        elif s["role"] == "heading":
            tgt_lines.append(f"### {s['target_text']}\n")
        else:
            tgt_lines.append(f"{s['target_text']}\n")
    tgt_only_str = "\n".join(tgt_lines) + "\n"
    bi_table_path.write_text("\n".join(tbl_lines) + "\n", encoding="utf-8")
    tgt_only_path.write_text(tgt_only_str, encoding="utf-8")
    bi_json_path.write_text(json.dumps({"metrics": audit["metrics"], "segments": audit["aligned_segments"]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    gloss_out_path.write_text(json.dumps(gloss_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    qa_md_str = render_qa_report(audit, gloss_data)
    qa_md_path.write_text(qa_md_str, encoding="utf-8")

    result_path = out_dir / "result.json"
    existing_res: Dict[str, Any] = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else {}
    case_data: Dict[str, Any] = json.loads(Path(args.case_json).read_text(encoding="utf-8")) if (args.case_json and Path(args.case_json).is_file()) else {}

    case_id = case_data.get("case_id") or case_data.get("id") or existing_res.get("case_id") or "unknown_case"
    existing_res["case_id"] = case_id
    existing_res["status"] = "success" if (not audit["missing_segments"] and not seg_data.get("untranslatable_notices") and audit["valid"]) else "partial"
    existing_res["status_reason"] = (
        f"Translated {audit['metrics']['translated_segments']}/{audit['metrics']['translatable_segments']} segments; "
        f"glossary consistency={audit['metrics']['glossary_consistency_rate']*100:.1f}%, "
        f"number/citation parity={audit['metrics']['number_citation_parity_rate']*100:.1f}%."
    )
    existing_res["results"] = {
        **(existing_res.get("results") if isinstance(existing_res.get("results"), dict) else {}),
        "bilingual_markdown_path": str(bi_md_path),
        "bilingual_table_path": str(bi_table_path),
        "translated_only_path": str(tgt_only_path),
        "bilingual_segments_path": str(bi_json_path),
        "locked_glossary_path": str(gloss_out_path),
        "qa_report_path": str(qa_md_path),
        "summary_metrics": audit["metrics"],
        "bilingual_segments": audit["aligned_segments"],
        "glossary": gloss_data.get("entries", []),
    }
    existing_res["sources"] = [
        {
            "item_id": s["seg_id"],
            "source_file": seg_data.get("source_file"),
            "page": s["page"],
            "printed_page_label": s["printed_page_label"],
            "column": s["column"],
            "section_path": s["section_path"],
            "block_id": s["block_id"],
            "bbox": s["bbox"],
            "verbatim_quote": s["source_text"][:300],
            "translation_rationale": s["translation_rationale"],
        }
        for s in audit["aligned_segments"]
    ]
    prev_unc = existing_res.get("uncertainty") if isinstance(existing_res.get("uncertainty"), dict) else {}
    existing_res["uncertainty"] = {
        "unreported_in_source": prev_unc.get("unreported_in_source", []),
        "unverifiable_or_untranslated_spans": seg_data.get("untranslatable_notices", []),
        "ambiguous_expressions_for_human_review": audit["human_review_checklist"],
        "material_conflicts": prev_unc.get("material_conflicts", []),
        "human_takeover_locations": seg_data.get("untranslatable_notices", []),
    }
    _bind_contract_aliases(existing_res, case_data, bi_md_str, tgt_only_str, qa_md_str, audit, gloss_data)

    recs = existing_res.get("change_records") if isinstance(existing_res.get("change_records"), list) else []
    recs.append({
        "step": "verify_and_export_bilingual",
        "timestamp": utc_now_iso(),
        "summary": existing_res["status_reason"],
    })
    existing_res["change_records"] = recs
    result_path.write_text(json.dumps(existing_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "valid": audit["valid"],
        "status": existing_res["status"],
        "metrics": audit["metrics"],
        "glossary_violations": len(audit["glossary_violations"]),
        "fidelity_issues": len(audit["fidelity_issues"]),
        "outputs": {
            "result_json": str(result_path),
            "bilingual_md": str(bi_md_path),
            "bilingual_table_md": str(bi_table_path),
            "translated_only_md": str(tgt_only_path),
            "qa_report_md": str(qa_md_path),
        },
    }, ensure_ascii=False, indent=2))

    if args.strict and not audit["valid"]:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
