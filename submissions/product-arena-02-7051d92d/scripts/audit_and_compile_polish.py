#!/usr/bin/env python3
"""
audit_and_compile_polish.py — Automated 7-gate semantic/fact preservation auditor,
before/after quality gain scorer, and multi-artifact compiler for scipdf-academic-polisher.
Supports single --edits JSON or chunked --edits-dir batch directory + Zero-Copy Patch Mode.
Zero mandatory external dependencies (Python 3.9+ standard library).
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
from inspect_and_segment import (  # noqa: E402
    DEFAULT_RESOURCES,
    RE_ABBR_DEF,
    RE_CURRENCY,
    extract_claim_signals,
    extract_contract_keys,
    extract_protected_anchors,
    load_lexicon,
)

SUPERSCRIPT_MAP = str.maketrans({
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁻": "-", "⁺": "+",
})

UNIT_SYNONYMS = [
    (r"(?<=\d)hours?\b", "h"),
    (r"(?<=\d)hrs?\b", "h"),
    (r"(?<=\d)小时", "h"),
    (r"(?<=\d)minutes?\b", "min"),
    (r"(?<=\d)mins?\b", "min"),
    (r"(?<=\d)分钟", "min"),
    (r"(?<=\d)seconds?\b", "s"),
    (r"(?<=\d)secs?\b", "s"),
    (r"(?<=\d)秒", "s"),
    (r"wt\.%", "wt%"),
    (r"vol\.%", "vol%"),
    (r"at\.%", "at%"),
    (r"mol\.%", "mol%"),
    (r"\^\{([+-]?\d+)\}", r"\1"),
    (r"\^([+-]?\d+)", r"\1"),
]


def normalize_sid(raw_id: str) -> str:
    s = str(raw_id).strip()
    m = re.match(r"^[sS](\d+)$", s)
    if m:
        return f"S{int(m.group(1)):03d}"
    return s


def normalize_num_token(tok: str) -> str:
    s = tok.translate(SUPERSCRIPT_MAP)
    s = s.replace("℃", "°C").replace("μ", "u").replace("µ", "u").replace("−", "-")
    # Strip thousand-grouping commas inside digits (1,000 -> 1000)
    s = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    s = re.sub(r"\s+", "", s).lower()
    for pat, repl in UNIT_SYNONYMS:
        s = re.sub(pat, repl, s)
    return s


def expand_bracket_cite_numbers(cite_tok: str) -> Optional[Set[int]]:
    s = cite_tok.strip()
    if not (s.startswith("[") and s.endswith("]")):
        return None
    inner = s[1:-1].replace("–", "-").replace("—", "-").replace("~", "-")
    nums: Set[int] = set()
    for part in inner.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            bounds = [b.strip() for b in part.split("-", 1)]
            if len(bounds) == 2 and bounds[0].isdigit() and bounds[1].isdigit():
                lo, hi = int(bounds[0]), int(bounds[1])
                if 0 <= hi - lo <= 200:
                    nums.update(range(lo, hi + 1))
                    continue
        if part.isdigit():
            nums.add(int(part))
        else:
            return None
    return nums if nums else None


def normalize_citations_for_compare(cites: List[str]) -> Tuple[Set[int], List[str]]:
    numeric_set: Set[int] = set()
    other_cites: List[str] = []
    for c in cites:
        expanded = expand_bracket_cite_numbers(c)
        if expanded is not None:
            numeric_set.update(expanded)
        else:
            norm = re.sub(r"\s+", " ", c.strip()).replace("–", "-").replace("—", "-")
            norm = re.sub(r"et\s+al\.,?", "et al.,", norm)
            other_cites.append(norm.lower())
    return numeric_set, sorted(other_cites)


def canonicalize_crossref(ref: str) -> str:
    s = ref.strip()
    if s.startswith("\\"):
        return re.sub(r"\s+", "", s)
    sl = s.lower()
    kind = "ref"
    if sl.startswith(("fig", "图")) or "fig" in sl:
        kind = "fig"
    elif sl.startswith(("tab", "表")) or "table" in sl:
        kind = "table"
    elif sl.startswith(("eq", "公式", "式")):
        kind = "eq"
    elif sl.startswith(("sec", "第")):
        kind = "sec"
    elif sl.startswith("scheme"):
        kind = "scheme"
    elif sl.startswith("alg"):
        kind = "alg"
    elif sl.startswith("app"):
        kind = "appendix"
    m = re.search(r"([a-z]?\d+(?:\.\d+)*[a-z]?)", sl)
    ident = m.group(1) if m else re.sub(r"\s+", "", sl)
    return f"{kind}:{ident}"


def compute_edit_ratio(orig: str, rev: str) -> float:
    if not orig and not rev:
        return 0.0
    sm = difflib.SequenceMatcher(
        None,
        orig.split() if " " in orig else list(orig),
        rev.split() if " " in rev else list(rev),
    )
    return round(1.0 - sm.ratio(), 4)


def render_inline_diff(orig: str, rev: str) -> str:
    if orig == rev:
        return rev
    a_tokens = orig.split(" ") if " " in orig else list(orig)
    b_tokens = rev.split(" ") if " " in rev else list(rev)
    sep = " " if " " in orig else ""
    sm = difflib.SequenceMatcher(None, a_tokens, b_tokens)
    out: List[str] = []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            out.append(sep.join(a_tokens[i1:i2]))
        elif op == "delete":
            out.append(f"[-{sep.join(a_tokens[i1:i2])}-]")
        elif op == "insert":
            out.append(f"[+{sep.join(b_tokens[j1:j2])}+]")
        elif op == "replace":
            out.append(f"[-{sep.join(a_tokens[i1:i2])}-][+{sep.join(b_tokens[j1:j2])}+]")
    return sep.join(x for x in out if x)


def check_unbalanced_math_or_brackets(text: str) -> List[str]:
    issues: List[str] = []
    # Mask currency like $50,000 or US$1.5M before counting LaTeX inline $
    no_curr = RE_CURRENCY.sub(" ", text)
    no_display = re.sub(r"\$\$[\s\S]+?\$\$", "", no_curr)
    singles = re.findall(r"(?<!\\)\$", no_display)
    if len(singles) % 2 != 0:
        issues.append("Unbalanced inline LaTeX '$' delimiter.")
    if text.count("\\(") != text.count("\\)"):
        issues.append("Unbalanced '\\(' and '\\)' math delimiters.")
    if text.count("\\[") != text.count("\\]"):
        issues.append("Unbalanced '\\[' and '\\]' math delimiters.")
    return issues


def extract_heading_signature(text: str) -> str:
    s = text.strip()
    md = re.match(r"^(#{1,6})\s+", s)
    if md:
        return f"md:{len(md.group(1))}"
    tex = re.match(r"^\\(chapter|section|subsection|subsubsection)\*?\b", s)
    if tex:
        return f"tex:{tex.group(1)}"
    return "other"


def count_style_issues(text: str, glossary: List[Dict[str, Any]], lexicon: Dict[str, Any]) -> Dict[str, int]:
    chinglish_hits = 0
    for rule in lexicon.get("chinglish_and_colloquial_patterns", []):
        chinglish_hits += len(re.findall(rule["pattern"], text, flags=re.IGNORECASE))
    deprecated_hits = 0
    tl = text.lower()
    for term_entry in glossary:
        canonical = (term_entry.get("canonical") or "").strip()
        for var in term_entry.get("variants", []):
            vs = var.strip()
            if vs and vs.lower() != canonical.lower() and vs.lower() not in canonical.lower():
                deprecated_hits += len(re.findall(r"(?<![A-Za-z0-9\-])" + re.escape(vs.lower()) + r"(?![A-Za-z0-9\-])", tl))
    sig = extract_claim_signals(text, lexicon)
    promo_hits = 1 if sig.get("max_strength_tier") == 3 else 0
    return {
        "chinglish_or_colloquial_hits": chinglish_hits,
        "deprecated_term_hits": deprecated_hits,
        "promotional_tone_hits": promo_hits,
    }


def audit_sentence(
    orig_item: Dict[str, Any],
    edit_item: Dict[str, Any],
    glossary: List[Dict[str, Any]],
    lexicon: Dict[str, Any],
    style_profile: Dict[str, Any],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    orig = orig_item["text"]
    rev = edit_item["revised"]
    sid = orig_item["sentence_id"]
    changed = bool(edit_item.get("changed", orig != rev))
    edit_types = edit_item.get("edit_types") or (["no_change"] if not changed else [])
    reason = (edit_item.get("reason") or "").strip()
    issues: List[Dict[str, Any]] = []

    orig_anchors = orig_item.get("anchors") or extract_protected_anchors(orig)
    rev_anchors = extract_protected_anchors(rev)

    # Gate 1: Numbers, units, statistical markers
    if changed and not edit_item.get("allow_numeric_format_change", False):
        orig_nums = [normalize_num_token(x) for x in orig_anchors.get("numbers_and_units", [])]
        rev_nums = [normalize_num_token(x) for x in rev_anchors.get("numbers_and_units", [])]
        missing_nums = [x for x in orig_nums if x not in rev_nums]
        added_nums = [x for x in rev_nums if x not in orig_nums]
        if missing_nums:
            issues.append({
                "gate": "Gate1_NumbersAndUnits",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": f"Numeric/unit tokens altered or dropped: {missing_nums}",
            })
        if added_nums:
            issues.append({
                "gate": "Gate1_NumbersAndUnits",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": f"Unverified new numeric/unit tokens introduced: {added_nums}",
            })

    # Gate 2: Citations & Cross-References
    if changed:
        orig_num_cites, orig_other_cites = normalize_citations_for_compare(orig_anchors.get("citations", []))
        rev_num_cites, rev_other_cites = normalize_citations_for_compare(rev_anchors.get("citations", []))
        if orig_num_cites != rev_num_cites or orig_other_cites != rev_other_cites:
            issues.append({
                "gate": "Gate2_CitationsAndRefs",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": f"Citation mismatch: original={orig_anchors.get('citations', [])}, revised={rev_anchors.get('citations', [])}",
            })

        orig_refs = sorted(canonicalize_crossref(x) for x in orig_anchors.get("cross_refs", []))
        rev_refs = sorted(canonicalize_crossref(x) for x in rev_anchors.get("cross_refs", []))
        if orig_refs != rev_refs:
            issues.append({
                "gate": "Gate2_CitationsAndRefs",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": f"Figure/Table/Eq cross-reference mismatch: original={orig_anchors.get('cross_refs', [])}, revised={rev_anchors.get('cross_refs', [])}",
            })

    # Gate 3: LaTeX / Math / Markup Preservation
    orig_math = [re.sub(r"\s+", " ", m.strip()) for m in orig_anchors.get("math_blocks", [])]
    rev_math = [re.sub(r"\s+", " ", m.strip()) for m in rev_anchors.get("math_blocks", [])]
    if changed and orig_math != rev_math:
        issues.append({
            "gate": "Gate3_MathAndMarkup",
            "severity": "ERROR",
            "sentence_id": sid,
            "message": f"LaTeX math block altered: original={orig_math}, revised={rev_math}",
        })
    if changed:
        for m_err in check_unbalanced_math_or_brackets(rev):
            issues.append({
                "gate": "Gate3_MathAndMarkup",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": m_err,
            })
    if orig_item.get("is_heading") and changed:
        orig_hsig = extract_heading_signature(orig)
        rev_hsig = extract_heading_signature(rev)
        if orig_hsig != rev_hsig:
            issues.append({
                "gate": "Gate3_MathAndMarkup",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": f"Heading structure altered from '{orig_hsig}' to '{rev_hsig}'.",
            })

    # Gate 4: Claim-Strength (Hedge), Causality vs Correlation, and Negation Conservation
    orig_sig = extract_claim_signals(orig, lexicon)
    rev_sig = extract_claim_signals(rev, lexicon)

    if changed:
        orig_max = orig_sig.get("max_strength_tier")
        rev_max = rev_sig.get("max_strength_tier")
        if rev_max is not None:
            if (orig_max is None and rev_max >= 2) or (orig_max is not None and rev_max > orig_max and rev_max >= 2):
                issues.append({
                    "gate": "Gate4_ClaimStrengthAndPolarity",
                    "severity": "ERROR",
                    "sentence_id": sid,
                    "message": (
                        f"Claim strength inflated from tier {orig_max} ({orig_sig.get('strength_markers')}) "
                        f"to tier {rev_max} ({rev_sig.get('strength_markers')})."
                    ),
                })
            elif rev_max == 3 and (orig_max is None or orig_max < 3):
                issues.append({
                    "gate": "Gate4_ClaimStrengthAndPolarity",
                    "severity": "ERROR",
                    "sentence_id": sid,
                    "message": f"Absolutist/promotional language introduced: {rev_sig.get('strength_markers')}.",
                })

        # Hedge disappearance check (tentative Tier-0 hedges completely stripped)
        if orig_sig.get("tier0_hedges") and not rev_sig.get("tier0_hedges") and not edit_item.get("allow_hedge_drop", False):
            issues.append({
                "gate": "Gate4_ClaimStrengthAndPolarity",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": (
                    f"Tentative hedge marker(s) {orig_sig['tier0_hedges']} disappeared during polishing, "
                    "turning a cautious claim into an unhedged assertion."
                ),
            })

        # Correlation upgraded to causation without prior causality marker
        if orig_sig.get("correlation_markers") and not orig_sig.get("causality_markers") and rev_sig.get("causality_markers"):
            issues.append({
                "gate": "Gate4_ClaimStrengthAndPolarity",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": (
                    f"Correlation ({orig_sig['correlation_markers']}) improperly upgraded to "
                    f"causality ({rev_sig['causality_markers']})."
                ),
            })

        # Propositional negation polarity flip check (compound-safe)
        orig_has_neg = bool(orig_sig.get("negation_markers"))
        rev_has_neg = bool(rev_sig.get("negation_markers"))
        if orig_has_neg != rev_has_neg:
            issues.append({
                "gate": "Gate4_ClaimStrengthAndPolarity",
                "severity": "ERROR",
                "sentence_id": sid,
                "message": (
                    f"Propositional negation polarity flipped: original={orig_sig.get('negation_markers')}, "
                    f"revised={rev_sig.get('negation_markers')}."
                ),
            })

        # Scalar scope modifier warning (non-blocking warning for review)
        if bool(orig_sig.get("scalar_scope_markers")) != bool(rev_sig.get("scalar_scope_markers")):
            issues.append({
                "gate": "Gate4_ClaimStrengthAndPolarity",
                "severity": "WARNING",
                "sentence_id": sid,
                "message": (
                    f"Scalar/scope modifier changed: original={orig_sig.get('scalar_scope_markers')}, "
                    f"revised={rev_sig.get('scalar_scope_markers')}; verify scope equivalence."
                ),
            })

    # Gate 5: Glossary Consistency Sweep (check banned/deprecated variants across ALL non-structural sentences)
    if not orig_item.get("is_structural_block"):
        rev_lower = rev.lower()
        for term_entry in glossary:
            canonical = (term_entry.get("canonical") or "").strip()
            for var in term_entry.get("variants", []):
                var_s = var.strip()
                if not var_s or var_s.lower() == canonical.lower():
                    continue
                if var_s.lower() in canonical.lower():
                    continue
                if re.search(r"[\u4e00-\u9fff]", var_s):
                    hit = var_s in rev
                else:
                    hit = bool(re.search(r"(?<![A-Za-z0-9\-])" + re.escape(var_s.lower()) + r"(?![A-Za-z0-9\-])", rev_lower))
                if hit:
                    issues.append({
                        "gate": "Gate5_GlossaryConsistency",
                        "severity": "ERROR",
                        "sentence_id": sid,
                        "message": f"Deprecated glossary variant '{var_s}' remains in text; canonical term is '{canonical}'.",
                    })

        # Gate 6: Register & Anti-Promotional / Chinglish Lint
        for rule in lexicon.get("chinglish_and_colloquial_patterns", []):
            if re.search(rule["pattern"], rev, flags=re.IGNORECASE):
                issues.append({
                    "gate": "Gate6_RegisterAndChinglishLint",
                    "severity": "WARNING",
                    "sentence_id": sid,
                    "message": f"Pattern {rule['id']} remains in revised text: {rule['suggestion']}",
                })

    # Gate 7: Minimal-Edit Ratio & Explainability
    edit_ratio = compute_edit_ratio(orig, rev)
    max_ratio = float(style_profile.get("max_recommended_edit_ratio", 0.65))
    restructure_allowed = bool(set(edit_types) & {"chinglish_restructure", "syntax_clarity"})
    if changed and edit_ratio > max_ratio and not restructure_allowed:
        issues.append({
            "gate": "Gate7_MinimalEditAndExplainability",
            "severity": "WARNING",
            "sentence_id": sid,
            "message": f"High edit ratio ({edit_ratio:.2f} > {max_ratio:.2f}) without 'chinglish_restructure'/'syntax_clarity' justification.",
        })
    if changed and (not edit_types or edit_types == ["no_change"] or not reason):
        issues.append({
            "gate": "Gate7_MinimalEditAndExplainability",
            "severity": "ERROR",
            "sentence_id": sid,
            "message": "Modified sentence is missing required valid 'edit_types' or 'reason'.",
        })

    metrics = {
        "edit_ratio": edit_ratio,
        "protected_tokens_verified": not any(i["severity"] == "ERROR" and i["gate"].startswith(("Gate1", "Gate2", "Gate3")) for i in issues),
        "claim_strength_verified": not any(i["severity"] == "ERROR" and i["gate"] == "Gate4_ClaimStrengthAndPolarity" for i in issues),
        "glossary_verified": not any(i["severity"] == "ERROR" and i["gate"] == "Gate5_GlossaryConsistency" for i in issues),
    }
    return issues, metrics


def audit_abbreviations_cross_document(
    ordered_sentences: List[Dict[str, Any]],
    declared_abbrs: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    issues: List[Dict[str, Any]] = []
    tracker: List[Dict[str, Any]] = []
    abbr_list = {a["abbr"]: a.get("full_form", "") for a in declared_abbrs if a.get("abbr")}
    section_indep = {a["abbr"]: bool(a.get("section_independent", False)) for a in declared_abbrs if a.get("abbr")}

    first_def: Dict[str, str] = {}
    def_counts: Dict[str, List[str]] = {}
    def_sections: Dict[str, List[str]] = {}
    first_use: Dict[str, str] = {}

    for s in ordered_sentences:
        sid = s["sentence_id"]
        text = s["revised"]
        sec = (s.get("section") or "").lower()
        for m in RE_ABBR_DEF.finditer(text):
            abbr = m.group(2).strip()
            full = m.group(1).strip()
            abbr_list.setdefault(abbr, full)
            def_counts.setdefault(abbr, []).append(sid)
            def_sections.setdefault(abbr, []).append(sec)
            if abbr not in first_def:
                first_def[abbr] = sid

    for abbr in sorted(abbr_list.keys()):
        pat = re.compile(r"\b" + re.escape(abbr) + r"\b")
        for s in ordered_sentences:
            if s.get("is_heading"):
                continue
            if pat.search(s["revised"]):
                first_use[abbr] = s["sentence_id"]
                break

        defs = def_counts.get(abbr, [])
        secs = def_sections.get(abbr, [])
        fu = first_use.get(abbr)
        fd = first_def.get(abbr)
        status = "ok"
        # Allow Abstract + Main Text independent definition without warning if 2 defs and first is in abstract
        abstract_plus_body = (len(defs) == 2 and secs and ("abstract" in secs[0] or "摘要" in secs[0]) and secs[0] != secs[1])

        if fu and not fd:
            status = "undefined_abbreviation"
            issues.append({
                "gate": "Gate5_GlossaryConsistency",
                "severity": "WARNING",
                "sentence_id": fu,
                "message": f"Abbreviation '{abbr}' is used at {fu} without a first-mention full definition.",
            })
        elif fu and fd and fu != fd:
            status = "defined_after_first_use"
            issues.append({
                "gate": "Gate5_GlossaryConsistency",
                "severity": "WARNING",
                "sentence_id": fu,
                "message": f"Abbreviation '{abbr}' first appears at {fu} before its definition at {fd}.",
            })
        elif len(defs) > 1 and not section_indep.get(abbr, False) and not abstract_plus_body:
            status = "redefined_multiple_times"
            issues.append({
                "gate": "Gate5_GlossaryConsistency",
                "severity": "WARNING",
                "sentence_id": defs[1],
                "message": f"Abbreviation '{abbr}' is redefined multiple times at {defs}.",
            })

        tracker.append({
            "abbr": abbr,
            "full_form": abbr_list[abbr],
            "first_use_sentence_id": fu,
            "first_definition_sentence_id": fd,
            "definition_count": len(defs),
            "status": status,
        })
    return issues, tracker


def reconstruct_manuscript(ordered_sentences: List[Dict[str, Any]]) -> str:
    blocks: List[str] = []
    current_pid: Optional[str] = None
    current_parts: List[str] = []

    def flush() -> None:
        nonlocal current_parts
        if current_parts:
            joined = ""
            for part in current_parts:
                if not joined:
                    joined = part
                elif re.search(r"[\u4e00-\u9fff。！？；”’）]$", joined) and re.match(r"^[\u4e00-\u9fff“‘（]", part):
                    joined += part
                else:
                    joined += " " + part
            blocks.append(joined)
            current_parts = []

    for s in ordered_sentences:
        pid = s.get("paragraph_id")
        if s.get("is_structural_block") or pid != current_pid:
            flush()
            current_pid = pid
        current_parts.append(s["revised"])
        if s.get("is_structural_block"):
            flush()
            current_pid = None

    flush()
    return "\n\n".join(blocks) + "\n"


def load_edits_bundle(edits_path: Optional[Path], edits_dir: Optional[Path]) -> Dict[str, Any]:
    merged: Dict[str, Any] = {
        "glossary": [],
        "abbreviations": [],
        "sentences": [],
        "uncertainty": [],
    }
    files_to_load: List[Path] = []
    if edits_path and edits_path.exists():
        files_to_load.append(edits_path)
    if edits_dir and edits_dir.exists():
        files_to_load.extend(sorted(p for p in edits_dir.glob("*.json") if p.is_file()))

    if not files_to_load:
        raise FileNotFoundError("Neither --edits nor --edits-dir contained readable JSON draft files.")

    seen_canonicals: Set[str] = set()
    seen_abbrs: Set[str] = set()
    by_sid: Dict[str, Dict[str, Any]] = {}

    for fp in files_to_load:
        data = json.loads(fp.read_text(encoding="utf-8-sig"))
        if isinstance(data, list):
            data = {"sentences": data}
        for scalar_k in ("case_id", "target_register", "target_language"):
            if data.get(scalar_k) and not merged.get(scalar_k):
                merged[scalar_k] = data[scalar_k]
        for g in data.get("glossary", []):
            if isinstance(g, dict) and g.get("canonical"):
                ck = g["canonical"].strip().lower()
                if ck not in seen_canonicals:
                    seen_canonicals.add(ck)
                    merged["glossary"].append(g)
        for a in data.get("abbreviations", []):
            if isinstance(a, dict) and a.get("abbr"):
                ak = a["abbr"].strip()
                if ak not in seen_abbrs:
                    seen_abbrs.add(ak)
                    merged["abbreviations"].append(a)
        for u in data.get("uncertainty", []):
            if isinstance(u, str) and u not in merged["uncertainty"]:
                merged["uncertainty"].append(u)
        s_list = data.get("sentences") or data.get("sentence_patches") or data.get("patches") or data.get("edits") or []
        for item in s_list:
            if isinstance(item, dict) and item.get("sentence_id"):
                nsid = normalize_sid(item["sentence_id"])
                item = dict(item)
                item["sentence_id"] = nsid
                by_sid[nsid] = item

    merged["sentences"] = list(by_sid.values())
    return merged


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit sentence-level academic edits and compile deliverables.")
    parser.add_argument("--segmented", type=Path, required=True, help="Path to segmented_case.json")
    parser.add_argument("--edits", type=Path, default=None, help="Path to edits_draft.json")
    parser.add_argument("--edits-dir", type=Path, default=None, help="Directory of chunked batch_*.json edit files")
    parser.add_argument("--resources", type=Path, default=DEFAULT_RESOURCES, help="Path to resources dir")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory (e.g. /app/output)")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if any hard gate ERROR exists")
    parser.add_argument("--require-explicit-all", action="store_true", help="Require every unchanged sentence to appear explicitly in edits_draft.json")
    args = parser.parse_args()

    segmented = json.loads(args.segmented.read_text(encoding="utf-8-sig"))
    edits = load_edits_bundle(args.edits, args.edits_dir)
    lexicon = load_lexicon(args.resources)
    profiles = json.loads((args.resources / "style_profiles.json").read_text(encoding="utf-8")).get("profiles", {})

    target_register = edits.get("target_register") or segmented.get("target_register") or "journal_article"
    style_profile = profiles.get(target_register, profiles.get("journal_article", {}))
    glossary = edits.get("glossary", [])
    declared_abbrs = edits.get("abbreviations", [])

    orig_sentences: List[Dict[str, Any]] = segmented.get("sentences", [])
    edits_by_id: Dict[str, Dict[str, Any]] = {normalize_sid(e["sentence_id"]): e for e in edits.get("sentences", [])}

    all_issues: List[Dict[str, Any]] = []
    compiled_sentences: List[Dict[str, Any]] = []
    human_review_items: List[Dict[str, Any]] = []

    for conf in segmented.get("glossary_conflicts", []):
        human_review_items.append({
            "type": "glossary_conflict",
            "sentence_id": None,
            "detail": conf,
        })

    before_counts = {"chinglish_or_colloquial_hits": 0, "deprecated_term_hits": 0, "promotional_tone_hits": 0}
    after_counts = {"chinglish_or_colloquial_hits": 0, "deprecated_term_hits": 0, "promotional_tone_hits": 0}

    for orig_item in orig_sentences:
        sid = normalize_sid(orig_item["sentence_id"])
        orig_item["sentence_id"] = sid
        if sid not in edits_by_id:
            if args.require_explicit_all and not orig_item.get("is_structural_block"):
                all_issues.append({
                    "gate": "Gate7_MinimalEditAndExplainability",
                    "severity": "ERROR",
                    "sentence_id": sid,
                    "message": f"Sentence {sid} missing from edits_draft.json; retained original text.",
                })
            edit_item = {
                "sentence_id": sid,
                "original": orig_item["text"],
                "revised": orig_item["text"],
                "changed": False,
                "edit_types": ["no_change"],
                "reason": "No linguistic issue detected; preserved original verbatim.",
                "risk_level": "low",
                "needs_human_confirmation": False,
                "confirmation_note": "",
            }
        else:
            edit_item = dict(edits_by_id[sid])
            edit_item.setdefault("original", orig_item["text"])

        if not orig_item.get("is_structural_block"):
            b_c = count_style_issues(orig_item["text"], glossary, lexicon)
            a_c = count_style_issues(edit_item["revised"], glossary, lexicon)
            for k in before_counts:
                before_counts[k] += b_c[k]
                after_counts[k] += a_c[k]

        sent_issues, sent_metrics = audit_sentence(orig_item, edit_item, glossary, lexicon, style_profile)
        all_issues.extend(sent_issues)

        changed_flag = bool(edit_item.get("changed", orig_item["text"] != edit_item["revised"]))
        record = {
            "sentence_id": sid,
            "section": orig_item.get("section", "Body"),
            "paragraph_id": orig_item.get("paragraph_id", "P001"),
            "source_file": orig_item.get("source_file", ""),
            "line_range": [orig_item.get("line_start", 1), orig_item.get("line_end", 1)],
            "is_structural_block": bool(orig_item.get("is_structural_block", False)),
            "original": orig_item["text"],
            "revised": edit_item["revised"],
            "inline_diff": render_inline_diff(orig_item["text"], edit_item["revised"]) if changed_flag else orig_item["text"],
            "changed": changed_flag,
            "edit_types": edit_item.get("edit_types") or (["no_change"] if not changed_flag else []),
            "reason": edit_item.get("reason", ""),
            "risk_level": edit_item.get("risk_level", "low"),
            "needs_human_confirmation": bool(edit_item.get("needs_human_confirmation", False)),
            "confirmation_note": edit_item.get("confirmation_note", ""),
            "gate_status": "FAIL" if any(i["severity"] == "ERROR" for i in sent_issues) else ("WARN" if sent_issues else "PASS"),
            "gate_issues": sent_issues,
            **sent_metrics,
        }
        compiled_sentences.append(record)
        if record["needs_human_confirmation"] or record["gate_status"] == "FAIL":
            human_review_items.append({
                "type": "sentence_review",
                "sentence_id": sid,
                "section": record["section"],
                "risk_level": record["risk_level"],
                "note": record["confirmation_note"] or "; ".join(i["message"] for i in sent_issues),
            })

    abbr_issues, abbr_tracker = audit_abbreviations_cross_document(compiled_sentences, declared_abbrs)
    all_issues.extend(abbr_issues)

    hard_errors = [i for i in all_issues if i["severity"] == "ERROR"]
    warnings = [i for i in all_issues if i["severity"] == "WARNING"]

    quality_gain_scorecard = {
        "chinglish_and_colloquial_before": before_counts["chinglish_or_colloquial_hits"],
        "chinglish_and_colloquial_after": after_counts["chinglish_or_colloquial_hits"],
        "deprecated_term_variants_before": before_counts["deprecated_term_hits"],
        "deprecated_term_variants_after": after_counts["deprecated_term_hits"],
        "promotional_tone_before": before_counts["promotional_tone_hits"],
        "promotional_tone_after": after_counts["promotional_tone_hits"],
        "protected_anchor_conservation_rate": round(
            sum(1 for r in compiled_sentences if r["protected_tokens_verified"]) / max(len(compiled_sentences), 1), 4
        ),
        "claim_strength_conservation_rate": round(
            sum(1 for r in compiled_sentences if r["claim_strength_verified"]) / max(len(compiled_sentences), 1), 4
        ),
    }

    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Polished manuscript + unified diff + optional DOCX
    manuscript_text = reconstruct_manuscript(compiled_sentences)
    orig_reconstructed = reconstruct_manuscript([{**r, "revised": r["original"]} for r in compiled_sentences])
    src_formats = [s.get("format") for s in segmented.get("sources", [])]
    ext = ".tex" if src_formats == ["tex"] else (".txt" if src_formats == ["txt"] else ".md")
    polished_filename = f"polished_manuscript{ext}"
    (out_dir / polished_filename).write_text(manuscript_text, encoding="utf-8")

    diff_str = "".join(difflib.unified_diff(
        orig_reconstructed.splitlines(keepends=True),
        manuscript_text.splitlines(keepends=True),
        fromfile="a/original_manuscript",
        tofile=f"b/{polished_filename}",
    ))
    (out_dir / "changes.diff").write_text(diff_str or "# No text changes.\n", encoding="utf-8")

    docx_filename = None
    if "docx" in src_formats:
        try:
            import docx as _docx  # type: ignore
            doc = _docx.Document()
            for blk in manuscript_text.split("\n\n"):
                if blk.strip():
                    doc.add_paragraph(blk.strip())
            docx_filename = "polished_manuscript.docx"
            doc.save(str(out_dir / docx_filename))
        except Exception:
            docx_filename = None

    # 2. Side-by-Side Comparison & Inline Diff Document
    comp_lines = [
        f"# 原文—润色稿逐句对照与行内差异视图（{segmented.get('case_id', 'local-case')}）",
        "",
        f"- 目标体裁：`{target_register}` | 目标语言：`{edits.get('target_language', segmented.get('target_language'))}`",
        f"- 质量增益对比：中式英语/口语化 `{before_counts['chinglish_or_colloquial_hits']} → {after_counts['chinglish_or_colloquial_hits']}` | 术语不一致变体 `{before_counts['deprecated_term_hits']} → {after_counts['deprecated_term_hits']}` | 夸大宣传语 `{before_counts['promotional_tone_hits']} → {after_counts['promotional_tone_hits']}`",
        "",
    ]
    for r in compiled_sentences:
        if r["is_structural_block"] and not r["changed"]:
            continue
        badge = "已修改" if r["changed"] else "保持原样"
        comp_lines.append(f"### `{r['sentence_id']}` [{r['section']}] — {badge}（门禁：**{r['gate_status']}**）")
        comp_lines.append(f"- **原文**：{r['original']}")
        comp_lines.append(f"- **润色**：{r['revised']}")
        if r["changed"]:
            comp_lines.append(f"- **差异**：{r['inline_diff']}")
            comp_lines.append(f"- **类型与理由**：`{', '.join(r['edit_types'])}` — {r['reason']}")
        comp_lines.append("")
    (out_dir / "bilingual_comparison.md").write_text("\n".join(comp_lines) + "\n", encoding="utf-8")

    # 3. Revision log (Markdown + JSONL)
    md_lines = [
        f"# 学术语言润色逐句修改台账（{segmented.get('case_id', 'local-case')}）",
        "",
        f"- 目标体裁：`{target_register}` | 目标语言：`{edits.get('target_language', segmented.get('target_language'))}`",
        f"- 总句数：{len(compiled_sentences)} | 修改句数：{sum(1 for r in compiled_sentences if r['changed'])} | 硬门禁错误：{len(hard_errors)} | 警告：{len(warnings)}",
        "",
        "| 句号 | 章节 | 原文 | 改文 | 修改类型 | 修改理由 | 风险 | 门禁 | 人工确认 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    jsonl_lines: List[str] = []
    for r in compiled_sentences:
        jsonl_lines.append(json.dumps(r, ensure_ascii=False))

        def esc(s: str) -> str:
            return s.replace("|", "\\|").replace("\n", "<br>")

        md_lines.append(
            f"| `{r['sentence_id']}` | {esc(r['section'])} | {esc(r['original'])} | {esc(r['revised'])} | "
            f"`{', '.join(r['edit_types'])}` | {esc(r['reason'])} | {r['risk_level']} | **{r['gate_status']}** | "
            f"{'是' if r['needs_human_confirmation'] else '否'} |"
        )
    (out_dir / "revision_log.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    (out_dir / "revision_log.jsonl").write_text("\n".join(jsonl_lines) + "\n", encoding="utf-8")

    # 4. Glossary & Abbreviations
    glossary_bundle = {
        "glossary": glossary,
        "glossary_conflicts": segmented.get("glossary_conflicts", []),
        "abbreviations": abbr_tracker,
    }
    (out_dir / "glossary_and_abbreviations.json").write_text(json.dumps(glossary_bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    g_md = ["# 术语表与缩略语首现跟踪表", "", "## 统一术语表", "", "| 规范表达 | 中文 | 英文 | 已消除变体 | 来源 |", "| :--- | :--- | :--- | :--- | :--- |"]
    for g in glossary:
        g_md.append(f"| {g.get('canonical', '')} | {g.get('zh', '')} | {g.get('en', '')} | {', '.join(g.get('variants', []))} | {g.get('source', '')} |")
    if segmented.get("glossary_conflicts"):
        g_md.extend(["", "## 术语表内部冲突记录（需人工确认）", ""])
        for c in segmented["glossary_conflicts"]:
            g_md.append(f"- 源词 `{c['source_term']}` 存在冲突译法/写法：{c['conflicting_targets']} — {c['action_required']}")
    g_md.extend(["", "## 缩略语首现检查", "", "| 缩写 | 全称 | 首次出现 | 首次定义 | 定义次数 | 状态 |", "| :--- | :--- | :--- | :--- | :--- | :--- |"])
    for a in abbr_tracker:
        g_md.append(f"| `{a['abbr']}` | {a['full_form']} | `{a['first_use_sentence_id']}` | `{a['first_definition_sentence_id']}` | {a['definition_count']} | {a['status']} |")
    (out_dir / "glossary_and_abbreviations.md").write_text("\n".join(g_md) + "\n", encoding="utf-8")

    # 5. QA Audit Report
    qa_report = {
        "case_id": segmented.get("case_id", "local-case"),
        "passed_all_hard_gates": len(hard_errors) == 0,
        "hard_error_count": len(hard_errors),
        "warning_count": len(warnings),
        "quality_gain_scorecard": quality_gain_scorecard,
        "issues": all_issues,
        "human_review_items": human_review_items,
    }
    (out_dir / "qa_audit_report.json").write_text(json.dumps(qa_report, ensure_ascii=False, indent=2), encoding="utf-8")
    qa_md = [
        "# 7 道自动化保真门禁与质量增益核验报告",
        "",
        f"- 全部硬门禁通过：`{qa_report['passed_all_hard_gates']}`",
        f"- 硬门禁错误数：`{len(hard_errors)}` | 提醒/警告数：`{len(warnings)}` | 需人工确认项：`{len(human_review_items)}`",
        f"- 受保护锚点（数字/单位/引用/公式）守恒率：`{quality_gain_scorecard['protected_anchor_conservation_rate'] * 100:.1f}%`",
        f"- 限定词与因果/否定极性守恒率：`{quality_gain_scorecard['claim_strength_conservation_rate'] * 100:.1f}%`",
        "",
        "## 润色前后可验证质量增益",
        "",
        f"- 中式英语/口语化模式命中：`{before_counts['chinglish_or_colloquial_hits']}` → `{after_counts['chinglish_or_colloquial_hits']}`",
        f"- 术语表废弃变体残留：`{before_counts['deprecated_term_hits']}` → `{after_counts['deprecated_term_hits']}`",
        f"- 绝对化/宣传化表述：`{before_counts['promotional_tone_hits']}` → `{after_counts['promotional_tone_hits']}`",
        "",
        "## 问题清单",
        "",
    ]
    if not all_issues:
        qa_md.append("- 无门禁异常。")
    else:
        for iss in all_issues:
            qa_md.append(f"- [{iss['severity']}] `{iss['gate']}` (`{iss['sentence_id']}`): {iss['message']}")
    (out_dir / "qa_audit_report.md").write_text("\n".join(qa_md) + "\n", encoding="utf-8")

    # 6. Harbor result.json preserving case_id & ALL original output_contract fields cleanly
    uncertainty = list(segmented.get("anomalies_and_warnings", [])) + list(edits.get("uncertainty", []))
    contract_keys, contract_literals = extract_contract_keys(segmented.get("output_contract"))

    deliverables_map = {
        "polished_manuscript": polished_filename,
        "bilingual_comparison_md": "bilingual_comparison.md",
        "changes_diff": "changes.diff",
        "revision_log_md": "revision_log.md",
        "revision_log_jsonl": "revision_log.jsonl",
        "glossary_json": "glossary_and_abbreviations.json",
        "glossary_md": "glossary_and_abbreviations.md",
        "qa_audit_report": "qa_audit_report.json",
        "qa_audit_report_md": "qa_audit_report.md",
    }
    if docx_filename:
        deliverables_map["polished_manuscript_docx"] = docx_filename

    change_records = [
        {
            "sentence_id": r["sentence_id"],
            "section": r["section"],
            "source_file": r["source_file"],
            "line_range": r["line_range"],
            "original": r["original"],
            "revised": r["revised"],
            "changed": r["changed"],
            "edit_types": r["edit_types"],
            "reason": r["reason"],
            "risk_level": r["risk_level"],
            "gate_status": r["gate_status"],
            "needs_human_confirmation": r["needs_human_confirmation"],
        }
        for r in compiled_sentences
    ]

    result_payload: Dict[str, Any] = dict(contract_literals)
    result_payload.update({
        "case_id": segmented.get("case_id", "local-case"),
        "status": "completed" if len(hard_errors) == 0 else "partial",
        "target_register": target_register,
        "target_language": edits.get("target_language", segmented.get("target_language", "en")),
        "polished_text": manuscript_text,
        "deliverables": deliverables_map,
        "summary_metrics": {
            "total_sentences": len(compiled_sentences),
            "changed_sentences": sum(1 for r in compiled_sentences if r["changed"]),
            "unchanged_sentences": sum(1 for r in compiled_sentences if not r["changed"]),
            "hard_gate_errors": len(hard_errors),
            "warnings": len(warnings),
            "human_confirmation_count": len(human_review_items),
            "quality_gain_scorecard": quality_gain_scorecard,
        },
        "sources": segmented.get("sources", []),
        "glossary": glossary,
        "abbreviations": abbr_tracker,
        "change_records": change_records,
        "human_review_items": human_review_items,
        "uncertainty": uncertainty,
    })

    # Bind common alias keys if requested by JSON-Schema output_contract
    alias_bindings = {
        "revised_text": manuscript_text,
        "polished_manuscript": manuscript_text,
        "edits": [c for c in change_records if c["changed"]],
        "revision_log": change_records,
        "modifications": [c for c in change_records if c["changed"]],
        "terminology": glossary,
        "warnings": uncertainty,
    }
    for req_k in contract_keys:
        if req_k not in result_payload and req_k in alias_bindings:
            result_payload[req_k] = alias_bindings[req_k]

    (out_dir / "result.json").write_text(json.dumps(result_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": result_payload["status"],
        "case_id": result_payload["case_id"],
        "total_sentences": len(compiled_sentences),
        "changed_sentences": result_payload["summary_metrics"]["changed_sentences"],
        "hard_gate_errors": len(hard_errors),
        "warnings": len(warnings),
        "out_dir": str(out_dir),
    }, ensure_ascii=False))
    if args.strict and hard_errors:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
