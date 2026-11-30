#!/usr/bin/env python3
"""7-gate deterministic auditor and publication-grade multi-artifact compiler for Introduction & Related Work.

Supports:
  - Decoupled prose file (--prose /app/work/prose_draft.md) OR inline prose_sections in writing_plan.json
    to stay well below LLM single-response output token limits.
  - Automatic citation rendering & 100% synchronized reference numbering ([1..N] / Author-Year / \\cite{key} / [@key])
    with appended '## 参考文献 / References' section so deliverables are drop-in publication-ready.
  - Full Chinese / English localization across Markdown, LaTeX (.tex), Comparison Matrix, and Audit Checklist.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent

JSON_SCHEMA_META_KEYS = {
    "$schema", "$id", "title", "description", "type", "properties",
    "required", "additionalProperties", "items", "defs", "$defs", "examples"
}

RE_AUTHORYEAR_STRICT = re.compile(
    r"\(((?:(?:[A-Z][A-Za-z\-']+(?:\s+(?:and|&)\s+[A-Z][A-Za-z\-']+|\s+et\s+al\.?)?|[\u4e00-\u9fa5]{2,4}(?:等|和[\u4e00-\u9fa5]{2,4})?)\s*[,，]\s*(?:19|20)\d{2}[a-z]?(?:\s*[;；]\s*)?)+)\)"
)


def load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def parse_prose_markdown_file(prose_path: Path) -> Dict[str, str]:
    """Parse decoupled Markdown prose draft with section markers into the 4 canonical prose slots."""
    raw = prose_path.read_text(encoding="utf-8-sig")
    sections: Dict[str, List[str]] = {
        "background": [],
        "related_work": [],
        "research_gap": [],
        "contributions": [],
    }
    current_slot: Optional[str] = None
    for line in raw.splitlines():
        hm = re.match(r"^#{1,3}\s*(.+?)\s*$", line.strip())
        if hm:
            title_l = hm.group(1).lower()
            if any(k in title_l for k in ("background", "motivation", "研究背景", "背景与动机", "1.1")):
                current_slot = "background"
                continue
            if any(k in title_l for k in ("related work", "literature", "prior work", "相关工作")):
                # Keep ### subsection headings inside related_work if already in related_work!
                if line.strip().startswith("###") and current_slot == "related_work":
                    sections["related_work"].append(line)
                else:
                    current_slot = "related_work"
                continue
            if any(k in title_l for k in ("research gap", "gap", "研究空白", "问题聚焦", "1.2")):
                current_slot = "research_gap"
                continue
            if any(k in title_l for k in ("contribution", "主要贡献", "本文贡献", "1.3")):
                current_slot = "contributions"
                continue
            if current_slot == "related_work" and line.strip().startswith("###"):
                sections["related_work"].append(line)
                continue
            if line.strip().startswith("# "):
                continue
        if current_slot:
            sections[current_slot].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items() if "\n".join(v).strip()}


def extract_citations_from_text(text: str) -> Dict[str, List[str]]:
    """Extract citation tokens across LaTeX, Pandoc, numeric, and strict author-year conventions."""
    keys: List[str] = []
    # 1. LaTeX \cite{a, b}
    for m in re.finditer(r"\\cite[a-zA-Z*]*\{([^}]+)\}", text):
        for k in m.group(1).split(","):
            tok = k.strip()
            if tok:
                keys.append(tok)
    # 2. Pandoc [@key1; @key2]
    for m in re.finditer(r"\[([^\]]*@[^\]]+)\]", text):
        for km in re.finditer(r"@([A-Za-z0-9_.:-]+)", m.group(1)):
            keys.append(km.group(1))
    # 3. Numeric [1], [1, 3], [1-3] (excluding markdown links [txt](url))
    numeric_ids: List[str] = []
    for m in re.finditer(r"\[(\d+(?:\s*[-–—,]\s*\d+)*)\](?!\()", text):
        raw = m.group(1)
        for part in re.split(r"\s*,\s*", raw):
            if any(d in part for d in ("-", "–", "—")):
                bounds = re.split(r"[-–—]", part)
                if len(bounds) == 2 and bounds[0].strip().isdigit() and bounds[1].strip().isdigit():
                    lo, hi = int(bounds[0].strip()), int(bounds[1].strip())
                    if 0 < hi - lo <= 50:
                        numeric_ids.extend(str(i) for i in range(lo, hi + 1))
            elif part.strip().isdigit():
                numeric_ids.append(part.strip())
    # 4. Strict Author-year (Smith et al., 2023; 王浩等, 2024) — ignores (2048 tokens) or (1980 cm-1)!
    author_years: List[str] = []
    for m in RE_AUTHORYEAR_STRICT.finditer(text):
        inner = m.group(1)
        for seg in re.split(r"[;；]", inner):
            if seg.strip():
                author_years.append(seg.strip())

    return {
        "keys": keys,
        "numeric_ids": numeric_ids,
        "author_years": author_years,
    }


def match_author_year_to_ref_id(ay_token: str, inventory: List[Dict[str, Any]]) -> Optional[str]:
    ym = re.search(r"((?:19|20)\d{2})", ay_token)
    if not ym:
        return None
    year = ym.group(1)
    prefix = ay_token.split(year)[0]
    surname_candidates = re.findall(r"[A-Za-z]{2,}|[\u4e00-\u9fa5]{1,3}", prefix)
    surname_candidates = [
        re.sub(r"等$", "", s).lower()
        for s in surname_candidates
        if s.lower() not in {"et", "al", "and", "等", "人"}
    ]
    surname_candidates = [s for s in surname_candidates if s]
    for ref in inventory:
        if str(ref.get("year", "")).strip() != year:
            continue
        hay = f"{ref.get('authors', '')} {ref.get('ref_id', '')}".lower()
        if any(s in hay for s in surname_candidates):
            return str(ref["ref_id"])
    return None


def extract_claim_numbers_clean(text: str) -> List[str]:
    """Extract factual numbers after stripping Table/Fig/Section labels, citations, and thousand commas."""
    s = re.sub(r"\\cite[a-zA-Z*]*\{[^}]+\}", " ", text)
    s = re.sub(r"\[[^\]]*@[^\]]+\]", " ", s)
    s = re.sub(r"\[\d+(?:\s*[-–—,]\s*\d+)*\]", " ", s)
    s = RE_AUTHORYEAR_STRICT.sub(" ", s)
    s = re.sub(r"(?:Table|Tab\.|Figure|Fig\.|Section|Sec\.|Eq\.|Equation|Scheme|表|图|公式|第)\s*[A-Za-z]?\d+(?:\.\d+)?(?:\s*[节章])?", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"[（(]\s*\d+\s*[)）]", " ", s)  # strip list enumerators like （1）（2）
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    # Strip chemical formula subscripts like CO2, N2, Fe-N4, H2O, SO2, CH4, O2
    s = re.sub(r"\b(?:CO|CH|NH|NO|SO|Fe-?N|TiO|Al2O|SiO|H2O|H2SO|O|N|H)\d+\b", " ", s)
    return re.findall(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?", s)


def resolve_prose_sections(plan: Dict[str, Any], prose_file: Optional[Path]) -> Dict[str, str]:
    inline = plan.get("prose_sections") or {}
    merged = {
        "background": str(inline.get("background", "")).strip(),
        "related_work": str(inline.get("related_work", "")).strip(),
        "research_gap": str(inline.get("research_gap", "")).strip(),
        "contributions": str(inline.get("contributions", "")).strip(),
    }
    if prose_file and prose_file.exists():
        from_md = parse_prose_markdown_file(prose_file)
        for k, v in from_md.items():
            if v:
                merged[k] = v
    return merged


def run_audit(
    manifest: Dict[str, Any],
    plan: Dict[str, Any],
    prose: Dict[str, str],
    lexicon: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    issues: List[Dict[str, Any]] = []
    gates: Dict[str, Dict[str, Any]] = {}

    inventory = manifest.get("literature_inventory", [])
    ref_map = {str(r["ref_id"]): r for r in inventory}
    orig_num_map = {str(r["orig_number"]): str(r["ref_id"]) for r in inventory if r.get("orig_number") is not None}

    author_idx = manifest.get("author_evidence_index", {})
    allowed_numbers: Set[str] = set()
    for tok in author_idx.get("all_numeric_tokens", []):
        clean_tok = re.sub(r"(?<=\d),(?=\d{3}\b)", "", str(tok))
        for n in re.findall(r"-?\d+(?:\.\d+)?", clean_tok):
            allowed_numbers.add(n)
    for r in inventory:
        if r.get("year"):
            allowed_numbers.add(str(r["year"]).strip())
    # Allow structural counts (number of groups, contributions, cited works)
    allowed_numbers.update({
        str(len(plan.get("related_work_groups", []))),
        str(len(plan.get("contributions", []))),
        str(len(inventory)),
    })

    bg_text = prose.get("background", "")
    rw_text = prose.get("related_work", "")
    gap_text = prose.get("research_gap", "")
    contrib_text = prose.get("contributions", "")
    full_prose = "\n\n".join([bg_text, gap_text, contrib_text, rw_text])

    # --- Gate 1: Four-Part Structural Completeness ---
    g1_errors: List[str] = []
    for sec_name, sec_val in [
        ("background", bg_text),
        ("related_work", rw_text),
        ("research_gap", gap_text),
        ("contributions", contrib_text),
    ]:
        if len(sec_val) < 30:
            g1_errors.append(f"Section '{sec_name}' is missing or too short ({len(sec_val)} chars).")
    if not plan.get("background_claims"):
        g1_errors.append("background_claims list is empty.")
    if not plan.get("gap_derivations"):
        g1_errors.append("gap_derivations list is empty.")
    if not plan.get("contributions"):
        g1_errors.append("contributions list is empty.")
    gates["gate1_structural_completeness"] = {"passed": not g1_errors, "errors": g1_errors}
    for e in g1_errors:
        issues.append({"gate": "gate1_structural_completeness", "severity": "error", "message": e})

    # --- Gate 2: Cliché & Empty-Opener Lint ---
    g2_errors: List[str] = []
    for lang_key in ("zh", "en"):
        for pat in lexicon.get("empty_background_cliches", {}).get(lang_key, []):
            m = re.search(pat, bg_text, re.IGNORECASE)
            if m:
                g2_errors.append(f"Empty background cliché matched: '{m.group(0)}'")
    gates["gate2_cliche_and_opener_lint"] = {"passed": not g2_errors, "errors": g2_errors}
    for e in g2_errors:
        issues.append({"gate": "gate2_cliche_and_opener_lint", "severity": "error", "message": e})

    # --- Gate 3: Thematic Grouping & Anti-Listing Check ---
    g3_errors: List[str] = []
    groups = plan.get("related_work_groups", [])
    if len(groups) < 2 and len(inventory) >= 2:
        g3_errors.append(f"Related work must organize literature into >= 2 thematic groups (found {len(groups)}).")
    for g in groups:
        dims = g.get("comparison_dimensions") or []
        if len(dims) < 2:
            g3_errors.append(f"Group '{g.get('group_id')}' specifies fewer than 2 comparison dimensions.")
        if len(str(g.get("group_synthesis", "")).strip()) < 20:
            g3_errors.append(f"Group '{g.get('group_id')}' lacks comparative group_synthesis.")
        for w in g.get("works", []):
            for req_f in ("ref_id", "core_method", "key_finding", "applicable_condition", "limitation"):
                if not str(w.get(req_f, "")).strip():
                    g3_errors.append(f"Work '{w.get('ref_id', '?')}' in group '{g.get('group_id')}' missing '{req_f}'.")

    dump_hits = 0
    for lang_key in ("zh", "en"):
        for pat in lexicon.get("chronological_listing_markers", {}).get(lang_key, []):
            if re.search(pat, rw_text, re.IGNORECASE | re.DOTALL):
                dump_hits += 1
    comp_hits = 0
    for lang_key in ("zh", "en"):
        for pat in lexicon.get("comparative_synthesis_signals", {}).get(lang_key, []):
            if re.search(pat, rw_text, re.IGNORECASE):
                comp_hits += 1
    if dump_hits >= 2 and comp_hits == 0:
        g3_errors.append("Related work prose resembles a chronological paper-by-paper abstract dump without comparative synthesis.")
    gates["gate3_thematic_grouping_anti_listing"] = {
        "passed": not g3_errors,
        "group_count": len(groups),
        "comparative_signal_hits": comp_hits,
        "errors": g3_errors,
    }
    for e in g3_errors:
        issues.append({"gate": "gate3_thematic_grouping_anti_listing", "severity": "error", "message": e})

    # --- Gate 4: Gap Derivation Chain Check ---
    g4_errors: List[str] = []
    gaps = plan.get("gap_derivations", [])
    for gap in gaps:
        gid = gap.get("gap_id", "?")
        derived = gap.get("derived_from_refs") or []
        if inventory and not derived and gap.get("evidence_status") != "author_judgment":
            g4_errors.append(f"Gap '{gid}' has no derived_from_refs despite non-empty bibliography.")
        for rid in derived:
            if rid not in ref_map:
                g4_errors.append(f"Gap '{gid}' cites unknown ref_id '{rid}' not in literature_inventory.")
        if not str(gap.get("limitation_or_conflict", "")).strip():
            g4_errors.append(f"Gap '{gid}' missing explicit limitation_or_conflict.")
        if not str(gap.get("how_this_work_addresses", "")).strip():
            g4_errors.append(f"Gap '{gid}' missing how_this_work_addresses mapping.")
    gates["gate4_gap_derivation_chain"] = {"passed": not g4_errors, "gap_count": len(gaps), "errors": g4_errors}
    for e in g4_errors:
        issues.append({"gate": "gate4_gap_derivation_chain", "severity": "error", "message": e})

    # --- Gate 5: Contribution <-> Evidence 1:1 Alignment ---
    g5_errors: List[str] = []
    g5_warnings: List[str] = []
    contribs = plan.get("contributions", [])
    for c in contribs:
        cid = c.get("contrib_id", "?")
        supp = c.get("supporting_evidence") or []
        vstatus = c.get("verification_status", "verified")
        if vstatus == "verified" and not supp:
            g5_errors.append(f"Contribution '{cid}' marked verified but has empty supporting_evidence.")
        if not str(c.get("scope_boundary", "")).strip():
            g5_warnings.append(f"Contribution '{cid}' omits explicit scope_boundary.")
        c_nums = extract_claim_numbers_clean(str(c.get("statement", ""))) + [
            n for nc in (c.get("numeric_claims") or []) for n in extract_claim_numbers_clean(str(nc))
        ]
        for num in c_nums:
            if num in {"1", "2", "3", "4", "5"}:
                continue
            if allowed_numbers and num not in allowed_numbers and vstatus == "verified":
                g5_errors.append(
                    f"Contribution '{cid}' mentions ungrounded number '{num}' not found in author_evidence_index."
                )
    gates["gate5_contribution_evidence_alignment"] = {
        "passed": not g5_errors,
        "contribution_count": len(contribs),
        "errors": g5_errors,
        "warnings": g5_warnings,
    }
    for e in g5_errors:
        issues.append({"gate": "gate5_contribution_evidence_alignment", "severity": "error", "message": e})
    for w in g5_warnings:
        issues.append({"gate": "gate5_contribution_evidence_alignment", "severity": "warning", "message": w})

    # --- Gate 6: Citation Integrity & Coverage (Tracking ordered appearance) ---
    g6_errors: List[str] = []
    g6_warnings: List[str] = []
    cited_parsed = extract_citations_from_text(full_prose)
    ordered_used_refs: List[str] = []

    def _mark_used(rid: str) -> None:
        if rid in ref_map and rid not in ordered_used_refs:
            ordered_used_refs.append(rid)

    for k in cited_parsed["keys"]:
        if k in ref_map:
            _mark_used(k)
        else:
            g6_errors.append(f"Fabricated or unknown in-text citation key: '{k}'.")
    for nid in cited_parsed["numeric_ids"]:
        if nid in ref_map:
            _mark_used(nid)
        elif nid in orig_num_map:
            _mark_used(orig_num_map[nid])
        elif inventory and 1 <= int(nid) <= len(inventory):
            _mark_used(str(inventory[int(nid) - 1]["ref_id"]))
        else:
            g6_errors.append(f"Numeric citation '[{nid}]' out of range or absent from bibliography.")
    for ay in cited_parsed["author_years"]:
        matched_rid = match_author_year_to_ref_id(ay, inventory)
        if matched_rid:
            _mark_used(matched_rid)
        else:
            g6_errors.append(f"Author-year citation '({ay})' does not match any verified bibliography entry.")

    for g in groups:
        for w in g.get("works", []):
            rid = str(w.get("ref_id", "")).strip()
            if rid in ref_map:
                _mark_used(rid)
            elif rid:
                g6_errors.append(f"Related work group '{g.get('group_id')}' references unknown ref_id '{rid}'.")
    for bc in plan.get("background_claims", []):
        for sid in bc.get("source_ids", []):
            if sid in ref_map:
                _mark_used(sid)

    if inventory and not ordered_used_refs:
        g6_errors.append("Input bibliography is non-empty, yet zero verified references are cited.")

    coverage_ratio = round(len(ordered_used_refs) / len(inventory), 3) if inventory else 0.0
    if inventory and coverage_ratio < 0.5:
        g6_warnings.append(
            f"Only {len(ordered_used_refs)}/{len(inventory)} ({coverage_ratio:.0%}) of input references were cited; check if key/recent works were missed."
        )
    missing_meta = [r["ref_id"] for r in inventory if r["ref_id"] in ordered_used_refs and not r.get("metadata_complete")]
    if missing_meta:
        g6_warnings.append(f"Used references with incomplete source metadata: {', '.join(missing_meta)}.")

    gates["gate6_citation_integrity_coverage"] = {
        "passed": not g6_errors,
        "verified_refs_used": len(ordered_used_refs),
        "total_input_refs": len(inventory),
        "coverage_ratio": coverage_ratio,
        "errors": g6_errors,
        "warnings": g6_warnings,
    }
    for e in g6_errors:
        issues.append({"gate": "gate6_citation_integrity_coverage", "severity": "error", "message": e})
    for w in g6_warnings:
        issues.append({"gate": "gate6_citation_integrity_coverage", "severity": "warning", "message": w})

    # --- Gate 7: Traceability, Overclaim & Uncertainty Honesty ---
    g7_errors: List[str] = []
    g7_warnings: List[str] = []
    for bc in plan.get("background_claims", []):
        if bc.get("evidence_type") == "cited_fact" and not (bc.get("source_ids") or []):
            g7_errors.append(f"Background claim '{bc.get('claim_id')}' marked cited_fact without source_ids.")
    for lang_key in ("zh", "en"):
        for pat in lexicon.get("overclaim_patterns", {}).get(lang_key, []):
            m = re.search(pat, full_prose, re.IGNORECASE)
            if m:
                g7_errors.append(f"Unsupported overclaim phrasing detected: '{m.group(0)}'")
    if not inventory and not (plan.get("uncertainties") or []):
        g7_errors.append("Bibliography is empty, so uncertainties must explicitly record missing references.")

    gates["gate7_traceability_and_honesty"] = {
        "passed": not g7_errors,
        "errors": g7_errors,
        "warnings": g7_warnings,
    }
    for e in g7_errors:
        issues.append({"gate": "gate7_traceability_and_honesty", "severity": "error", "message": e})
    for w in g7_warnings:
        issues.append({"gate": "gate7_traceability_and_honesty", "severity": "warning", "message": w})

    overall_pass = all(g["passed"] for g in gates.values())
    return {
        "overall_pass": overall_pass,
        "gates": gates,
        "verified_refs_used": ordered_used_refs,
        "coverage_ratio": coverage_ratio,
    }, issues


def compress_int_ranges(nums: List[int]) -> str:
    if not nums:
        return ""
    s_nums = sorted(set(nums))
    ranges: List[str] = []
    start = prev = s_nums[0]
    for v in s_nums[1:]:
        if v == prev + 1:
            prev = v
        else:
            ranges.append(f"{start}–{prev}" if prev - start >= 2 else (f"{start}, {prev}" if prev > start else str(start)))
            start = prev = v
    ranges.append(f"{start}–{prev}" if prev - start >= 2 else (f"{start}, {prev}" if prev > start else str(start)))
    return "[" + ", ".join(ranges) + "]"


def format_short_author_year(ref: Dict[str, Any], lang: str) -> str:
    auth = str(ref.get("authors", "")).strip()
    yr = str(ref.get("year") or "n.d.").strip()
    if not auth:
        return f"({ref.get('ref_id', 'Ref')}, {yr})"
    parts = [p.strip() for p in re.split(r"\s+and\s+|;|\uff1b", auth) if p.strip()]
    first = parts[0].split(",")[0].strip()
    if re.search(r"[\u4e00-\u9fa5]", first):
        suffix = "等" if len(parts) > 1 else ""
        return f"{first}{suffix}（{yr}）" if lang == "zh" else f"{first} et al., {yr}"
    suffix = " et al." if len(parts) >= 3 else (f" & {parts[1].split(',')[0].strip()}" if len(parts) == 2 else "")
    return f"{first}{suffix}, {yr}"


def synchronize_prose_citations(
    text: str,
    style: str,
    lang: str,
    ref_map: Dict[str, Dict[str, Any]],
    seq_list: List[str],
) -> str:
    """Render [@key] / \\cite{key} / [n] consistently to target citation_style while recording appearance order in seq_list."""

    def get_seq_num(rid: str) -> int:
        if rid not in seq_list:
            seq_list.append(rid)
        return seq_list.index(rid) + 1

    if style == "pandoc-key":
        # Keep [@key] intact, still record appearance order for references_cited.md
        for m in re.finditer(r"\[([^\]]*@[^\]]+)\]", text):
            for km in re.finditer(r"@([A-Za-z0-9_.:-]+)", m.group(1)):
                if km.group(1) in ref_map:
                    get_seq_num(km.group(1))
        return text

    if style == "latex-cite":
        # Convert any [@k1; @k2] into \cite{k1,k2}
        def _p2tex(m: re.Match[str]) -> str:
            ks = [km.group(1) for km in re.finditer(r"@([A-Za-z0-9_.:-]+)", m.group(1)) if km.group(1) in ref_map]
            if not ks:
                return m.group(0)
            for k in ks:
                get_seq_num(k)
            return "\\cite{" + ", ".join(ks) + "}"

        out = re.sub(r"\[([^\]]*@[^\]]+)\]", _p2tex, text)
        for m in re.finditer(r"\\cite[a-zA-Z*]*\{([^}]+)\}", out):
            for k in m.group(1).split(","):
                if k.strip() in ref_map:
                    get_seq_num(k.strip())
        return out

    if style == "author-year":
        def _p2ay(m: re.Match[str]) -> str:
            ks = [km.group(1) for km in re.finditer(r"@([A-Za-z0-9_.:-]+)", m.group(1)) if km.group(1) in ref_map]
            if not ks:
                return m.group(0)
            labels = []
            for k in ks:
                get_seq_num(k)
                labels.append(format_short_author_year(ref_map[k], lang))
            return "(" + "; ".join(labels) + ")"

        return re.sub(r"\[([^\]]*@[^\]]+)\]", _p2ay, text)

    # Default: "numeric" — convert [@k1; @k2] and \cite{k1,k2} into synchronized sequential [1], [1–3]
    def _keys_to_num(ks: List[str], fallback: str) -> str:
        valid = [k for k in ks if k in ref_map]
        if not valid:
            return fallback
        nums = [get_seq_num(k) for k in valid]
        return compress_int_ranges(nums)

    out = re.sub(
        r"\[([^\]]*@[^\]]+)\]",
        lambda m: _keys_to_num([km.group(1) for km in re.finditer(r"@([A-Za-z0-9_.:-]+)", m.group(1))], m.group(0)),
        text,
    )
    out = re.sub(
        r"\\cite[a-zA-Z*]*\{([^}]+)\}",
        lambda m: _keys_to_num([k.strip() for k in m.group(1).split(",") if k.strip()], m.group(0)),
        out,
    )
    return out


def format_reference_line(idx: int, r: Dict[str, Any], style: str, lang: str) -> str:
    authors = (r.get("authors") or "[Author Missing]").replace(" and ", ", ")
    year = r.get("year") or "n.d."
    title = (r.get("title") or "[Title Missing]").rstrip(".")
    venue = (r.get("venue") or "").rstrip(".")
    vol = r.get("volume") or ""
    pages = r.get("pages") or ""
    doi = r.get("doi") or ""

    vol_pages = ""
    if vol and pages:
        vol_pages = f", {vol}: {pages}"
    elif vol:
        vol_pages = f", {vol}"
    elif pages:
        vol_pages = f": {pages}"

    doi_part = f" DOI: {doi}." if doi else ""
    if style == "numeric":
        if lang == "zh":
            v_str = f"[J]. {venue}, {year}{vol_pages}." if venue else f". {year}."
            return f"[{idx}] {authors}. {title}{v_str}{doi_part}"
        v_str = f" *{venue}*, {year}{vol_pages}." if venue else f" ({year})."
        return f"[{idx}] {authors}. {title}.{v_str}{doi_part}"
    return (
        f"[{idx}] {authors} ({year}). {title}. {venue}{vol_pages}.{doi_part} (`{r['ref_id']}`)"
    )


def escape_latex_prose(text: str) -> str:
    """Safely escape bare %, &, # and _ outside LaTeX math/commands and convert Markdown bold/citations."""
    # Convert [@k1; @k2] to \cite{k1,k2} first for LaTeX
    s = re.sub(
        r"\[([^\]]*@[^\]]+)\]",
        lambda m: "\\cite{" + ", ".join(km.group(1) for km in re.finditer(r"@([A-Za-z0-9_.:-]+)", m.group(1))) + "}",
        text,
    )
    # Protect existing math $...$ and commands \cmd{...}
    protected: Dict[str, str] = {}
    counter = 0

    def _prot(m: re.Match[str]) -> str:
        nonlocal counter
        tok = f"@@LATEXPROT{counter}@@"
        protected[tok] = m.group(0)
        counter += 1
        return tok

    s = re.sub(r"\$\$[\s\S]+?\$\$|(?<!\\)\$[^$\n]+?(?<!\\)\$|\\[A-Za-z*]+(?:\[[^\]]*\])?(?:\{[^}]*\})*", _prot, s)
    # Convert **bold** and ### headings inside related work
    s = re.sub(r"^###\s+(.+)$", r"\\subsection{\1}", s, flags=re.MULTILINE)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\\textbf{\1}", s)
    # Escape bare %, &, #, _
    s = re.sub(r"(?<!\\)%", r"\\%", s)
    s = re.sub(r"(?<!\\)&", r"\\&", s)
    s = re.sub(r"(?<!\\)#", r"\\#", s)
    s = re.sub(r"(?<!\\)_", r"\\_", s)
    for tok, orig in protected.items():
        s = s.replace(tok, orig)
    return s


def compile_markdown_manuscript(
    plan: Dict[str, Any],
    prose: Dict[str, str],
    ref_map: Dict[str, Dict[str, Any]],
    default_refs_order: List[str],
) -> Tuple[str, List[str]]:
    lang = plan.get("language", "zh")
    style = plan.get("citation_style", "numeric")
    seq_refs: List[str] = []

    # Synchronize citations in standard academic narrative order:
    # Section 1: Introduction (1.1 Background -> 1.2 Research Gap & Motivation -> 1.3 Contributions)
    # Section 2: Related Work (Thematic comparison across groups)
    bg_s = synchronize_prose_citations(prose.get("background", ""), style, lang, ref_map, seq_refs)
    gap_s = synchronize_prose_citations(prose.get("research_gap", ""), style, lang, ref_map, seq_refs)
    co_s = synchronize_prose_citations(prose.get("contributions", ""), style, lang, ref_map, seq_refs)
    rw_s = synchronize_prose_citations(prose.get("related_work", ""), style, lang, ref_map, seq_refs)

    for r_id in default_refs_order:
        if r_id in ref_map and r_id not in seq_refs:
            seq_refs.append(r_id)

    if lang == "zh":
        parts = [
            "# 引言与相关工作",
            "",
            "## 1. 引言",
            "",
            "### 1.1 研究背景与问题挑战",
            "",
            bg_s,
            "",
            "### 1.2 研究空白与切入点",
            "",
            gap_s,
            "",
            "### 1.3 本文主要贡献",
            "",
            co_s,
            "",
            "## 2. 相关工作",
            "",
            rw_s,
        ]
        if seq_refs:
            parts.extend(["", "## 参考文献", ""])
            for idx, rid in enumerate(seq_refs, start=1):
                parts.append(format_reference_line(idx, ref_map[rid], style, lang))
    else:
        parts = [
            "# Introduction and Related Work",
            "",
            "## 1. Introduction",
            "",
            "### 1.1 Research Background and Motivation",
            "",
            bg_s,
            "",
            "### 1.2 Research Gap",
            "",
            gap_s,
            "",
            "### 1.3 Summary of Contributions",
            "",
            co_s,
            "",
            "## 2. Related Work",
            "",
            rw_s,
        ]
        if seq_refs:
            parts.extend(["", "## References", ""])
            for idx, rid in enumerate(seq_refs, start=1):
                parts.append(format_reference_line(idx, ref_map[rid], style, lang))

    parts.append("")
    return "\n".join(parts), seq_refs


def compile_latex_manuscript(plan: Dict[str, Any], prose: Dict[str, str]) -> str:
    lang = plan.get("language", "zh")
    bg_t = escape_latex_prose(prose.get("background", ""))
    gap_t = escape_latex_prose(prose.get("research_gap", ""))
    co_t = escape_latex_prose(prose.get("contributions", ""))
    rw_t = escape_latex_prose(prose.get("related_work", ""))

    if lang == "zh":
        return (
            "% Auto-compiled editable LaTeX draft (UTF-8 / XeLaTeX + ctex compatible)\n"
            "\\section{引言}\n"
            "\\subsection{研究背景与问题挑战}\n"
            f"{bg_t}\n\n"
            "\\subsection{研究空白与切入点}\n"
            f"{gap_t}\n\n"
            "\\subsection{本文主要贡献}\n"
            f"{co_t}\n\n"
            "\\section{相关工作}\n"
            f"{rw_t}\n"
        )
    return (
        "% Auto-compiled editable LaTeX draft\n"
        "\\section{Introduction}\n"
        "\\subsection{Research Background and Motivation}\n"
        f"{bg_t}\n\n"
        "\\subsection{Research Gap}\n"
        f"{gap_t}\n\n"
        "\\subsection{Summary of Contributions}\n"
        f"{co_t}\n\n"
        "\\section{Related Work}\n"
        f"{rw_t}\n"
    )


def compile_comparison_matrix(plan: Dict[str, Any], ref_map: Dict[str, Dict[str, Any]]) -> str:
    is_zh = plan.get("language", "zh") == "zh"
    lines = ["# 相关工作分组对比与空白推导矩阵" if is_zh else "# Related Work Comparison & Gap Derivation Matrix", ""]
    for g in plan.get("related_work_groups", []):
        lines.append(f"## {g.get('group_title', g.get('group_id', 'Group'))}")
        if is_zh:
            lines.append(f"- **分组维度轴**：`{g.get('grouping_axis', '')}`")
            lines.append(f"- **横向比较指标**：{', '.join(g.get('comparison_dimensions', []))}")
            lines.append("")
            lines.append("| 文献 ID | 作者 / 年份 / 来源 | 核心方法路线 | 关键结论 | 适用条件 | 局限性 | 来源定位 |")
        else:
            lines.append(f"- **Grouping Axis**: `{g.get('grouping_axis', '')}`")
            lines.append(f"- **Comparison Dimensions**: {', '.join(g.get('comparison_dimensions', []))}")
            lines.append("")
            lines.append("| Ref ID | Author / Year / Venue | Core Method | Key Finding | Applicable Condition | Limitation | Source Locator |")
        lines.append("|---|---|---|---|---|---|---|")
        for w in g.get("works", []):
            rid = str(w.get("ref_id", ""))
            meta = ref_map.get(rid, {})
            meta_str = f"{meta.get('authors', 'N/A')} ({meta.get('year', 'N/A')}) {meta.get('venue', '')}".strip()
            row = [
                f"`{rid}`",
                meta_str.replace("|", "/"),
                str(w.get("core_method", "")).replace("|", "/"),
                str(w.get("key_finding", "")).replace("|", "/"),
                str(w.get("applicable_condition", "")).replace("|", "/"),
                str(w.get("limitation", "")).replace("|", "/"),
                str(w.get("source_locator", "")).replace("|", "/"),
            ]
            lines.append("| " + " | ".join(row) + " |")
        lines.append("")
        syn_label = "**组内横向综合评述**" if is_zh else "**Group Synthesis**"
        lines.append(f"{syn_label}：{g.get('group_synthesis', '')}" if is_zh else f"{syn_label}: {g.get('group_synthesis', '')}")
        lines.append("")

    # Also append explicit Gap Derivation & Contribution 1:1 Alignment tables for instant reviewer verification
    if plan.get("gap_derivations"):
        lines.append("## 研究空白推导链" if is_zh else "## Research Gap Derivation Chain")
        lines.append("")
        lines.append("| 空白编号 | 推导依据文献 | 已引工作局限或冲突 | 凝练研究空白 | 本文对应解决机制 | 证据状态 |" if is_zh else "| Gap ID | Derived From | Limitation / Conflict | Research Gap | How Addressed | Status |")
        lines.append("|---|---|---|---|---|---|")
        for gap in plan["gap_derivations"]:
            lines.append(
                f"| `{gap.get('gap_id', '')}` | {', '.join(gap.get('derived_from_refs', []))} | "
                f"{str(gap.get('limitation_or_conflict', '')).replace('|', '/')} | "
                f"{str(gap.get('gap_statement', '')).replace('|', '/')} | "
                f"{str(gap.get('how_this_work_addresses', '')).replace('|', '/')} | `{gap.get('evidence_status', '')}` |"
            )
        lines.append("")

    if plan.get("contributions"):
        lines.append("## 本文贡献与正文证据 1:1 对照表" if is_zh else "## Contribution-to-Evidence 1:1 Alignment")
        lines.append("")
        lines.append("| 贡献编号 | 贡献表述 | 对应正文/图表证据 | 核验数值 | 适用边界说明 | 状态 |" if is_zh else "| ID | Contribution Statement | Supporting Evidence | Grounded Numbers | Scope Boundary | Status |")
        lines.append("|---|---|---|---|---|---|")
        for c in plan["contributions"]:
            lines.append(
                f"| `{c.get('contrib_id', '')}` | {str(c.get('statement', '')).replace('|', '/')} | "
                f"{', '.join(c.get('supporting_evidence', []))} | {', '.join(str(x) for x in (c.get('numeric_claims') or []))} | "
                f"{str(c.get('scope_boundary', '')).replace('|', '/')} | `{c.get('verification_status', '')}` |"
            )
        lines.append("")

    return "\n".join(lines)


def compile_review_checklist(audit: Dict[str, Any], issues: List[Dict[str, Any]], plan: Dict[str, Any]) -> str:
    is_zh = plan.get("language", "zh") == "zh"
    lines = [
        "# 引言与相关工作 7 道门禁核验清单" if is_zh else "# Introduction & Related Work Audit Checklist",
        "",
        f"- **总审计结果**：`{'PASS' if audit['overall_pass'] else 'FAIL'}`" if is_zh else f"- **Overall Audit Pass**: `{'PASS' if audit['overall_pass'] else 'FAIL'}`",
        f"- **已核验引用文献数**：`{len(audit['verified_refs_used'])}`（文献库覆盖率：`{audit['coverage_ratio']:.1%}`）"
        if is_zh
        else f"- **Verified Citations Used**: `{len(audit['verified_refs_used'])}` (Coverage: `{audit['coverage_ratio']:.1%}`)",
        "",
        "## 门禁明细" if is_zh else "## Gate Summary",
        "",
        "| 门禁项 | 状态 | 详情 |" if is_zh else "| Gate | Status | Details |",
        "|---|---|---|",
    ]
    for gname, ginfo in audit["gates"].items():
        status = "PASS" if ginfo["passed"] else "FAIL"
        errs = ginfo.get("errors") or []
        warns = ginfo.get("warnings") or []
        detail = "; ".join(errs + warns) if (errs or warns) else "OK"
        lines.append(f"| `{gname}` | **{status}** | {detail.replace('|', '/')} |")

    lines.append("")
    lines.append("## 待人工确认项与材料边界说明" if is_zh else "## Uncertainties & Items Requiring Author Confirmation")
    lines.append("")
    uncertainties = plan.get("uncertainties") or []
    if uncertainties:
        for u in uncertainties:
            lines.append(f"- **[{u.get('category', 'note')}]** {u.get('item', '')} -> *建议处理*：{u.get('action_needed', '')}")
    else:
        lines.append("- 无额外待确认项。" if is_zh else "- None flagged.")

    if issues:
        lines.append("")
        lines.append("## 详细审计记录" if is_zh else "## Detailed Audit Findings")
        lines.append("")
        for it in issues:
            lines.append(f"- `[{it['severity'].upper()}]` ({it['gate']}): {it['message']}")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit writing plan and compile Introduction & Related Work deliverables.")
    parser.add_argument("--manifest", required=True, help="Path to material_manifest.json.")
    parser.add_argument("--plan", required=True, help="Path to writing_plan.json.")
    parser.add_argument("--prose", default=None, help="Optional path to decoupled prose_draft.md.")
    parser.add_argument("--output-dir", required=True, help="Directory for final deliverables.")
    args = parser.parse_args()

    manifest = load_json(Path(args.manifest))
    plan = load_json(Path(args.plan))
    if not plan.get("language"):
        plan["language"] = manifest.get("language", "zh")
    if not plan.get("citation_style"):
        plan["citation_style"] = manifest.get("citation_style", "numeric")

    prose_path = Path(args.prose) if args.prose else None
    prose = resolve_prose_sections(plan, prose_path)
    plan["prose_sections"] = prose

    lexicon = load_json(SKILL_ROOT / "resources" / "cliche_and_overclaim_lexicon.json")
    audit, issues = run_audit(manifest, plan, prose, lexicon)

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    ref_map = {str(r["ref_id"]): r for r in manifest.get("literature_inventory", [])}
    manuscript_md, synced_ref_order = compile_markdown_manuscript(plan, prose, ref_map, audit["verified_refs_used"])
    matrix_md = compile_comparison_matrix(plan, ref_map)
    checklist_md = compile_review_checklist(audit, issues, plan)

    (out_dir / "introduction_and_related_work.md").write_text(manuscript_md, encoding="utf-8")
    (out_dir / "comparison_matrix.md").write_text(matrix_md, encoding="utf-8")
    (out_dir / "review_checklist.md").write_text(checklist_md, encoding="utf-8")

    # Export synchronized references_cited.md + references_cited.bib in exact manuscript citation order
    is_zh = plan.get("language", "zh") == "zh"
    cited_objs = [ref_map[k] for k in synced_ref_order if k in ref_map]
    ref_md_lines = ["# 已核验引用文献列表（与正文编号严格一致）" if is_zh else "# Verified Cited References", ""]
    bib_blocks: List[str] = []
    for idx_r, r in enumerate(cited_objs, start=1):
        ref_md_lines.append(format_reference_line(idx_r, r, plan.get("citation_style", "numeric"), plan.get("language", "zh")))
        bib_lines = [f"@{r.get('entry_type') or 'article'}{{{r['ref_id']},"]
        for bf, rk in (("author", "authors"), ("title", "title"), ("journal", "venue"), ("year", "year"), ("volume", "volume"), ("pages", "pages"), ("doi", "doi")):
            if r.get(rk):
                bib_lines.append(f"  {bf} = {{{r[rk]}}},")
        bib_lines.append("}")
        bib_blocks.append("\n".join(bib_lines))
    (out_dir / "references_cited.md").write_text("\n\n".join(ref_md_lines) + "\n", encoding="utf-8")
    (out_dir / "references_cited.bib").write_text("\n\n".join(bib_blocks) + ("\n" if bib_blocks else ""), encoding="utf-8")

    manuscript_tex_name = None
    if plan.get("target_format") in {"latex", "both"} or manifest.get("citation_style") == "latex-cite":
        tex_body = compile_latex_manuscript(plan, prose)
        manuscript_tex_name = "introduction_and_related_work.tex"
        (out_dir / manuscript_tex_name).write_text(tex_body, encoding="utf-8")

    traceability = {
        "case_id": manifest.get("case_id", plan.get("case_id", "unknown-case")),
        "background_claims": plan.get("background_claims", []),
        "related_work_groups": plan.get("related_work_groups", []),
        "gap_derivations": plan.get("gap_derivations", []),
        "contributions": plan.get("contributions", []),
        "verified_references_used": cited_objs,
    }
    (out_dir / "evidence_traceability.json").write_text(
        json.dumps(traceability, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    has_missing_material = bool(manifest.get("input_warnings")) and not manifest.get("literature_inventory")
    status = "completed" if (audit["overall_pass"] and not has_missing_material) else "partial"

    combined_uncertainty = list(plan.get("uncertainties") or [])
    for w in manifest.get("input_warnings", []):
        combined_uncertainty.append({"item": w, "category": "input_material", "action_needed": "Verify source materials"})
    for it in issues:
        if it["severity"] == "error":
            combined_uncertainty.append(
                {"item": it["message"], "category": it["gate"], "action_needed": "Revise draft before final submission"}
            )

    sources = [
        {
            "ref_id": ref["ref_id"],
            "title": ref.get("title", ""),
            "authors": ref.get("authors", ""),
            "year": ref.get("year", ""),
            "venue": ref.get("venue", ""),
            "source_file": ref.get("source_file", ""),
        }
        for ref in cited_objs
    ]
    for f in manifest.get("files_indexed", []):
        sources.append({"source_file": f["path"], "type": f.get("role", "input_file")})

    literal_defaults = manifest.get("output_contract_literal_defaults") or {}
    req_keys = manifest.get("output_contract_required_keys") or []

    result: Dict[str, Any] = dict(literal_defaults)
    result.update({
        "case_id": manifest.get("case_id", plan.get("case_id", "unknown-case")),
        "status": status,
        "skill_name": "scipdf-intro-related-writer",
        "deliverables": {
            "manuscript_md": "introduction_and_related_work.md",
            "manuscript_tex": manuscript_tex_name,
            "comparison_matrix_md": "comparison_matrix.md",
            "references_cited_md": "references_cited.md",
            "references_cited_bib": "references_cited.bib",
            "evidence_traceability_json": "evidence_traceability.json",
            "review_checklist_md": "review_checklist.md",
        },
        "manuscript": manuscript_md,
        "summary": {
            "related_work_group_count": len(plan.get("related_work_groups", [])),
            "verified_citations_used": len(synced_ref_order),
            "literature_coverage_ratio": audit["coverage_ratio"],
            "gaps_derived": len(plan.get("gap_derivations", [])),
            "contributions_aligned": len(plan.get("contributions", [])),
            "audit_passed": audit["overall_pass"],
        },
        "sources": sources,
        "uncertainty": combined_uncertainty,
        "change_records": plan.get("change_records", []),
        "audit_gates": audit["gates"],
    })

    alias_map = {
        "introduction": prose.get("background", "") + "\n\n" + prose.get("research_gap", "") + "\n\n" + prose.get("contributions", ""),
        "related_work": prose.get("related_work", ""),
        "research_gap": prose.get("research_gap", ""),
        "contributions": plan.get("contributions", []),
        "references": cited_objs,
        "comparison_matrix": matrix_md,
    }
    for field in req_keys:
        if isinstance(field, str) and field not in JSON_SCHEMA_META_KEYS and field not in result:
            result[field] = plan.get(field) if field in plan else alias_map.get(field)

    (out_dir / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": status,
                "overall_pass": audit["overall_pass"],
                "error_count": sum(1 for i in issues if i["severity"] == "error"),
                "warning_count": sum(1 for i in issues if i["severity"] == "warning"),
                "output_dir": str(out_dir),
            },
            ensure_ascii=False,
        )
    )
    return 0 if audit["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
