#!/usr/bin/env python3
"""
inspect_and_segment.py — Universal case inspector, manuscript segmenter,
protected-anchor extractor, pre-audit diagnostic triager, and glossary-conflict detector
for scipdf-academic-polisher.
Zero mandatory external dependencies (Python 3.9+ standard library; optional fitz/pypdf for PDFs).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
DEFAULT_RESOURCES = SKILL_ROOT / "resources"

# Regex patterns for protected anchors
RE_CURRENCY = re.compile(r"(?:US|HK|CA|AU|NZ|SG)?\$\s*\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:million|billion|thousand|k|K|M|B))?\b")
RE_MATH_DISPLAY = re.compile(
    r"\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\begin\{(?:equation|align|gather|multline|eqnarray)\*?\}[\s\S]+?\\end\{(?:equation|align|gather|multline|eqnarray)\*?\}"
)
RE_MATH_INLINE = re.compile(r"(?<!\\)\$(?!\$)(?!\s*\d+(?:,\d{3})*(?:\.\d+)?\s*(?:million|billion|k|M|B|\b))(?:\\.|[^$\n])+?(?<!\\)\$|\\\((?:\\.|[^)])+?\\\)")
RE_LATEX_CITE = re.compile(r"\\(?:cite|citep|citet|citealp|citealt|parencite|textcite|autocite|Citep|Citet)(?:\[[^\]]*\])*\{[^}]+\}")
RE_LATEX_REF = re.compile(r"\\(?:ref|eqref|autoref|cref|Cref|pageref)\{[^}]+\}")
RE_BRACKET_CITE = re.compile(r"\[\s*\d+(?:\s*[-–—,~]\s*\d+)*\s*\]")
RE_AUTHORYEAR_CITE = re.compile(
    r"\((?:[A-Z][A-Za-z\-]+(?:\s+(?:and|&)\s+[A-Z][A-Za-z\-]+|\s+et\s+al\.?)?,?\s*(?:19|20)\d{2}[a-z]?(?:\s*;\s*)?)+\)"
)
RE_CROSSREF = re.compile(
    r"\b(?:Fig(?:ure|s)?\.?|Table(?:s)?|Tab\.|Eq(?:uation|s)?\.?|Section(?:s)?|Sec\.|Scheme(?:s)?|Algorithm(?:s)?|Appendix|Supplementary\s+(?:Fig(?:ure|\.)?|Table))\s*\(?\s*[A-Za-z]?\d+(?:\.\d+)*[a-z]?\s*\)?"
    r"|(?:图|表|公式|式|第)\s*\(?\s*[A-Za-z]?\d+(?:\.\d+)*\s*\)?(?:\s*(?:节|章|小节))?",
    re.IGNORECASE,
)
RE_NUMBER_UNIT = re.compile(
    r"(?<![A-Za-z0-9_])"
    r"(?:[pP]\s*[<=>≤≥]\s*0?\.\d+(?:[eE][+-]?\d+)?|"
    r"[+-]?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*[±]\s*\d+(?:\.\d+)?)?"
    r"(?:\s*[×xX*]\s*10(?:\^\{?[+-]?\d+\}?|[⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))?"
    r"(?:\s*(?:%|wt\.?%|vol\.?%|at\.?%|mol\.?%|°C|℃|K|mV|V|kV|mA|μA|uA|A|W|mW|kW|Hz|kHz|MHz|GHz|nm|μm|um|mm|cm|m|km|mg|g|kg|μg|ug|ng|mL|μL|uL|L|mol|mmol|μmol|umol|M|mM|μM|uM|Pa|kPa|MPa|GPa|bar|mbar|atm|h|hr|hrs|hours?|min|mins|minutes?|s|sec|secs|seconds?|ms|μs|ns|eV|keV|MeV|kJ|J|kcal|rpm|ppm|ppb|dB|h⁻¹|h-1|s⁻¹|s-1|m²/g|m2/g|m²\s*g⁻¹|cm⁻²|cm-2|mA/cm²|mA/cm2|mA\s*cm⁻²|mA\s*cm-2|小时|分钟|秒))?)"
    r"(?![A-Za-z0-9_])"
)
RE_URL = re.compile(r"https?://[^\s<>)\]]+")
RE_ABBR_DEF = re.compile(r"([A-Za-z][A-Za-z0-9\-\s]{3,80}?)\s*\(([A-Z][A-Z0-9\-/]{1,12})\)")
RE_MOJIBAKE = re.compile(r"\ufffd|Ã[\x80-\xbf]|â€[™œ\x9d]|锘")
RE_JAPANESE_KANA = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
RE_CJK = re.compile(r"[\u4e00-\u9fff]")
RE_GLOSSARY_NAME = re.compile(r"(?:^|[_\-\s.])(glossary|terminology|terms|lexicon|vocab)(?:$|[_\-\s.])", re.IGNORECASE)
RE_LIST_ITEM = re.compile(r"^(?:[-*•]\s+|\d+[.)]\s+|\([a-zA-Z0-9]+\)\s+|\\item\b)")

IGNORED_DISCOVERY_NAMES = {
    "case.json",
    "task.md",
    "instruction.md",
    "instructions.md",
    "style_guide.md",
    "rubric.md",
    "corpus-manifest.json",
    "manifest.json",
    "metadata.json",
    "challenge.json",
}

JSON_SCHEMA_META_KEYS = {
    "$schema", "$id", "title", "description", "type", "properties",
    "required", "additionalProperties", "items", "defs", "$defs", "examples"
}

NON_SPLIT_ABBRS = (
    "Fig.", "Figs.", "Eq.", "Eqs.", "Tab.", "Tabs.", "Ref.", "Refs.", "Sec.", "Secs.",
    "Vol.", "No.", "Nos.", "Dr.", "Prof.", "Mr.", "Ms.", "vs.", "e.g.", "i.e.",
    "et al.", "cf.", "approx.", "ca.", "etc.", "wt.", "vol.", "at.", "mol.",
    "St.", "Inc.", "Ltd.", "Dept.", "Univ.", "Jan.", "Feb.", "Mar.",
    "Apr.", "Aug.", "Sept.", "Oct.", "Nov.", "Dec."
)


def is_safe_path_candidate(val: str) -> bool:
    return bool(val) and len(val) < 240 and "\n" not in val and "\r" not in val and "\x00" not in val


def read_text_with_diagnostics(path: Path) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc not in ("utf-8-sig", "utf-8"):
                warnings.append(f"Non-UTF-8 encoding detected for {path.name}; decoded via {enc}.")
            if RE_MOJIBAKE.search(text):
                warnings.append(f"Potential mojibake / replacement character detected in {path.name}.")
            return text, warnings
        except UnicodeDecodeError:
            continue
    text = raw.decode("utf-8", errors="replace")
    warnings.append(f"Encoding errors detected in {path.name}; decoded with replacement characters.")
    return text, warnings


def read_docx_text(path: Path) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    paras: List[str] = []
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        body = root.find(".//w:body", ns)
        elements = list(body) if body is not None else root.findall(".//w:p", ns)
        for elem in elements:
            tag = elem.tag.rsplit("}", 1)[-1]
            if tag == "p":
                pstyle = elem.find(".//w:pStyle", ns)
                style_val = pstyle.attrib.get(f"{{{ns['w']}}}val", "") if pstyle is not None else ""
                runs = [t.text for t in elem.findall(".//w:t", ns) if t.text]
                line = "".join(runs).strip()
                if not line:
                    continue
                if style_val.lower().startswith("heading"):
                    lvl_digits = "".join(ch for ch in style_val if ch.isdigit())
                    lvl = min(max(int(lvl_digits), 1), 6) if lvl_digits else 2
                    paras.append(f"{'#' * lvl} {line}")
                else:
                    paras.append(line)
            elif tag == "tbl":
                rows_md: List[str] = []
                for r_idx, row in enumerate(elem.findall(".//w:tr", ns)):
                    cells = []
                    for cell in row.findall(".//w:tc", ns):
                        c_text = " ".join("".join(t.text for t in p.findall(".//w:t", ns) if t.text).strip() for p in cell.findall(".//w:p", ns)).strip()
                        cells.append(c_text.replace("|", "\\|"))
                    if cells:
                        rows_md.append("| " + " | ".join(cells) + " |")
                        if r_idx == 0:
                            rows_md.append("| " + " | ".join("---" for _ in cells) + " |")
                if rows_md:
                    paras.append("\n".join(rows_md))
    except Exception as exc:
        warnings.append(f"Failed to parse DOCX {path.name}: {exc}")
    return "\n\n".join(paras), warnings


def read_pdf_text(path: Path) -> Tuple[str, List[str]]:
    warnings: List[str] = []
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        pages = [page.get_text("text").strip() for page in doc if page.get_text("text").strip()]
        doc.close()
        if not pages:
            warnings.append(f"PDF {path.name} yielded empty text layer; scanned PDF may require OCR.")
        return "\n\n".join(pages), warnings
    except Exception:
        pass
    try:
        from pypdf import PdfReader  # type: ignore
        reader = PdfReader(str(path))
        pages = [(p.extract_text() or "").strip() for p in reader.pages if (p.extract_text() or "").strip()]
        return "\n\n".join(pages), warnings
    except Exception as exc:
        warnings.append(f"Unable to extract PDF text from {path.name}: {exc}")
        return "", warnings


def load_lexicon(resources_dir: Path) -> Dict[str, Any]:
    lex_path = resources_dir / "hedge_causality_lexicon.json"
    if lex_path.exists():
        return json.loads(lex_path.read_text(encoding="utf-8"))
    return {}


def detect_language(text: str, task_text: str = "") -> str:
    tl = task_text.lower()
    if any(k in tl for k in ("translate into english", "polish into english", "译为英文", "中译英", "英文摘要")):
        cjk_count = len(RE_CJK.findall(text))
        if cjk_count > 20:
            return "bilingual"
    cjk_count = len(RE_CJK.findall(text))
    latin_words = len(re.findall(r"\b[A-Za-z]{2,}\b", text))
    if cjk_count > 30 and latin_words > 25:
        return "bilingual"
    if cjk_count > latin_words * 2 and cjk_count > 10:
        return "zh"
    return "en"


def detect_register(task_text: str, case_data: Dict[str, Any], explicit_register: Optional[str]) -> Tuple[str, bool]:
    if explicit_register:
        return explicit_register, False
    for key in ("target_register", "register", "genre", "style", "document_type"):
        val = case_data.get(key)
        if isinstance(val, str) and val.strip():
            v = val.strip().lower()
            if "rebuttal" in v or "response" in v or "回复" in v:
                return "rebuttal", False
            if "grant" in v or "proposal" in v or "基金" in v or "申请" in v:
                return "grant_proposal", False
            if "thesis" in v or "dissertation" in v or "学位" in v:
                return "thesis", False
            if "abstract" in v or "摘要" in v:
                return "abstract", False
            if "journal" in v or "article" in v or "paper" in v or "manuscript" in v or "期刊" in v:
                return "journal_article", False
    haystack = (task_text + "\n" + json.dumps({k: v for k, v in case_data.items() if k not in ("text", "manuscript", "draft")}, ensure_ascii=False)).lower()
    if any(k in haystack for k in ("rebuttal", "response to reviewer", "point-by-point", "审稿回复", "点对点回复", "审稿意见")):
        return "rebuttal", False
    if any(k in haystack for k in ("grant", "proposal", "nsfc", "nih", "nsf", "基金申请", "自然基金", "申请书")):
        return "grant_proposal", False
    if any(k in haystack for k in ("thesis", "dissertation", "学位论文", "硕士论文", "博士论文")):
        return "thesis", False
    if any(k in haystack for k in ("abstract only", "english abstract", "standalone abstract", "英文摘要", "摘要润色")):
        return "abstract", False
    if any(k in haystack for k in ("journal", "manuscript", "paper", "article", "期刊论文", "论文润色", "学术论文")):
        return "journal_article", False
    return "journal_article", True


def protect_spans_for_split(text: str) -> Tuple[str, Dict[str, str]]:
    placeholders: Dict[str, str] = {}
    counter = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal counter
        key = f"__PROT_{counter}__"
        placeholders[key] = match.group(0)
        counter += 1
        return key

    masked = RE_CURRENCY.sub(repl, text)
    masked = RE_MATH_DISPLAY.sub(repl, masked)
    masked = RE_MATH_INLINE.sub(repl, masked)
    masked = RE_URL.sub(repl, masked)
    masked = RE_LATEX_CITE.sub(repl, masked)
    masked = RE_LATEX_REF.sub(repl, masked)
    return masked, placeholders


def restore_spans(text: str, placeholders: Dict[str, str]) -> str:
    out = text
    for key, val in placeholders.items():
        out = out.replace(key, val)
    return out


def split_sentences(paragraph: str) -> List[str]:
    masked, placeholders = protect_spans_for_split(paragraph.strip())
    if not masked:
        return []

    abbr_map: Dict[str, str] = {}
    for idx, abbr in enumerate(sorted(NON_SPLIT_ABBRS, key=len, reverse=True)):
        token = f"__ABBR{idx}__"
        if abbr in masked:
            masked = masked.replace(abbr, token)
            abbr_map[token] = abbr

    # Protect decimals (3.14, 0.05) and numbered initials (A. B. Smith)
    masked = re.sub(r"(\d)\.(\d)", r"\1__DOT__\2", masked)
    masked = re.sub(r"\b([A-Z])\.\s+(?=[A-Z]\b)", r"\1__DOT__ ", masked)

    # Fixed-width safe marker insertion (compatible with Python 3.9 - 3.14+)
    SPLIT_MARK = "\x1f<SENT_SPLIT>\x1f"
    masked = re.sub(r"([。！？；?!][”’\"'）)\]]*)\s*", r"\1" + SPLIT_MARK, masked)
    masked = re.sub(
        r"(\.[”’\"')\]]*)\s+(?=[A-Z0-9\u4e00-\u9fff\"'“‘(\[]|__PROT_|__ABBR|\\)",
        r"\1" + SPLIT_MARK,
        masked,
    )

    parts = masked.split(SPLIT_MARK)
    sentences: List[str] = []
    for part in parts:
        s = part.strip()
        if not s:
            continue
        s = s.replace("__DOT__", ".")
        for token, abbr in abbr_map.items():
            s = s.replace(token, abbr)
        s = restore_spans(s, placeholders).strip()
        if s:
            sentences.append(s)
    return sentences


def mask_non_negation_compounds(sentence: str, lexicon: Dict[str, Any]) -> Tuple[str, str]:
    zh_masked = sentence
    for comp in sorted(lexicon.get("zh_non_negation_compounds", []), key=len, reverse=True):
        if comp in zh_masked:
            zh_masked = zh_masked.replace(comp, " " * len(comp))
    en_lower = sentence.lower()
    for phrase in sorted(lexicon.get("en_non_negation_phrases", []), key=len, reverse=True):
        en_lower = re.sub(r"\b" + re.escape(phrase.lower()) + r"\b", " ", en_lower)
    return en_lower, zh_masked


def extract_claim_signals(sentence: str, lexicon: Dict[str, Any]) -> Dict[str, Any]:
    lower = sentence.lower()
    tiers = lexicon.get("claim_strength_tiers", {})
    matched_tiers: List[int] = []
    matched_terms: List[str] = []
    tier0_terms: List[str] = []

    for tier_data in tiers.values():
        lvl = int(tier_data.get("level", 0))
        for term in tier_data.get("en", []):
            if re.search(r"\b" + re.escape(term.lower()) + r"\b", lower):
                matched_tiers.append(lvl)
                matched_terms.append(term)
                if lvl == 0:
                    tier0_terms.append(term)
        for term in tier_data.get("zh", []):
            if term in sentence:
                matched_tiers.append(lvl)
                matched_terms.append(term)
                if lvl == 0:
                    tier0_terms.append(term)

    causality = []
    for term in lexicon.get("causality_markers", {}).get("en", []):
        if re.search(r"\b" + re.escape(term.lower()) + r"\b", lower):
            causality.append(term)
    for term in lexicon.get("causality_markers", {}).get("zh", []):
        if term in sentence:
            causality.append(term)

    correlation = []
    for term in lexicon.get("correlation_markers", {}).get("en", []):
        if re.search(r"\b" + re.escape(term.lower()) + r"\b", lower):
            correlation.append(term)
    for term in lexicon.get("correlation_markers", {}).get("zh", []):
        if term in sentence:
            correlation.append(term)

    en_neg_clean, zh_neg_clean = mask_non_negation_compounds(sentence, lexicon)

    prop_negations: List[str] = []
    neg_src = lexicon.get("propositional_negation_markers") or lexicon.get("negation_and_scope_markers") or {}
    for term in neg_src.get("en", []):
        if re.search(r"\b" + re.escape(term.lower()) + r"\b", en_neg_clean):
            prop_negations.append(term)
    for term in neg_src.get("zh", []):
        if term in zh_neg_clean:
            prop_negations.append(term)

    scalar_modifiers: List[str] = []
    scalar_src = lexicon.get("scalar_scope_modifiers", {})
    for term in scalar_src.get("en", []):
        if re.search(r"\b" + re.escape(term.lower()) + r"\b", lower):
            scalar_modifiers.append(term)
    for term in scalar_src.get("zh", []):
        if term in sentence:
            scalar_modifiers.append(term)

    return {
        "max_strength_tier": max(matched_tiers) if matched_tiers else None,
        "min_strength_tier": min(matched_tiers) if matched_tiers else None,
        "tier0_hedges": sorted(set(tier0_terms)),
        "strength_markers": sorted(set(matched_terms)),
        "causality_markers": sorted(set(causality)),
        "correlation_markers": sorted(set(correlation)),
        "negation_markers": sorted(set(prop_negations)),
        "scalar_scope_markers": sorted(set(scalar_modifiers)),
    }


def extract_protected_anchors(sentence: str) -> Dict[str, List[str]]:
    currencies = RE_CURRENCY.findall(sentence)
    text_no_curr = RE_CURRENCY.sub(" ", sentence)
    math_blocks = RE_MATH_DISPLAY.findall(text_no_curr) + RE_MATH_INLINE.findall(text_no_curr)
    text_no_math = RE_MATH_INLINE.sub(" ", RE_MATH_DISPLAY.sub(" ", text_no_curr))

    citations = (
        RE_LATEX_CITE.findall(text_no_math)
        + RE_BRACKET_CITE.findall(text_no_math)
        + RE_AUTHORYEAR_CITE.findall(text_no_math)
    )
    text_no_cites = RE_LATEX_CITE.sub(" ", text_no_math)
    text_no_cites = RE_BRACKET_CITE.sub(" ", text_no_cites)
    text_no_cites = RE_AUTHORYEAR_CITE.sub(" ", text_no_cites)

    cross_refs = RE_LATEX_REF.findall(text_no_math) + [m.group(0).strip() for m in RE_CROSSREF.finditer(text_no_cites)]
    text_no_refs = RE_CROSSREF.sub(" ", RE_LATEX_REF.sub(" ", text_no_cites))
    urls = RE_URL.findall(text_no_refs)
    text_clean = RE_URL.sub(" ", text_no_refs)

    numbers = [c.strip() for c in currencies if c.strip()] + [
        m.group(0).strip() for m in RE_NUMBER_UNIT.finditer(text_clean) if m.group(0).strip()
    ]
    abbr_defs = [f"{m.group(1).strip()} ({m.group(2).strip()})" for m in RE_ABBR_DEF.finditer(sentence)]

    return {
        "numbers_and_units": numbers,
        "citations": citations,
        "cross_refs": cross_refs,
        "math_blocks": math_blocks,
        "urls": urls,
        "abbr_definitions": abbr_defs,
    }


def compute_pre_audit_flags(sentence: str, claim_signals: Dict[str, Any], lexicon: Dict[str, Any]) -> List[str]:
    flags: List[str] = []
    for rule in lexicon.get("chinglish_and_colloquial_patterns", []):
        if re.search(rule["pattern"], sentence, flags=re.IGNORECASE):
            flags.append(f"lint:{rule['id']}")
    if claim_signals.get("max_strength_tier") == 3:
        flags.append("promotional_or_absolutist_tone")
    if claim_signals.get("tier0_hedges"):
        flags.append("contains_tentative_hedge_must_conserve")
    if claim_signals.get("negation_markers"):
        flags.append("contains_negation_must_conserve")
    return flags


def segment_manuscript(text: str, source_file: str, lexicon: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    lines = text.splitlines()
    sentences: List[Dict[str, Any]] = []
    anomalies: List[str] = []

    if RE_JAPANESE_KANA.search(text):
        anomalies.append(f"Mixed CJK/Japanese kana characters detected in {source_file}; verify intentionality.")

    current_section = "Preamble"
    para_lines: List[str] = []
    para_start_line = 1
    para_idx = 0
    sent_idx = 0

    def append_unit(
        unit_text: str,
        pid: str,
        l_start: int,
        l_end: int,
        is_structural: bool,
        is_heading: bool = False,
        is_list_item: bool = False,
    ) -> None:
        nonlocal sent_idx
        sent_idx += 1
        anchors = extract_protected_anchors(unit_text)
        signals = extract_claim_signals(unit_text, lexicon)
        flags = [] if is_structural else compute_pre_audit_flags(unit_text, signals, lexicon)
        entry: Dict[str, Any] = {
            "sentence_id": f"S{sent_idx:03d}",
            "section": current_section,
            "paragraph_id": pid,
            "source_file": source_file,
            "line_start": l_start,
            "line_end": l_end,
            "is_structural_block": is_structural,
            "text": unit_text,
            "anchors": anchors,
            "claim_signals": signals,
            "pre_audit_flags": flags,
        }
        if is_heading:
            entry["is_heading"] = True
        if is_list_item:
            entry["is_list_item"] = True
        sentences.append(entry)

    def flush_paragraph(end_line: int) -> None:
        nonlocal para_idx, para_lines
        if not para_lines:
            return
        para_idx += 1
        pid = f"P{para_idx:03d}"
        joined = "\n".join(para_lines).strip()
        if (
            joined.startswith("```")
            or joined.startswith("|")
            or joined.startswith("$$")
            or joined.startswith("\\begin{table")
            or joined.startswith("\\begin{figure")
            or joined.startswith("\\begin{equation")
            or joined.startswith("\\begin{align")
            or joined.startswith("%")
        ):
            append_unit(joined, pid, para_start_line, end_line, is_structural=True)
        else:
            single_para = " ".join(line.strip() for line in para_lines if line.strip())
            is_list = bool(RE_LIST_ITEM.match(single_para))
            if is_list:
                # Keep list item intact as a single unit or split internally while preserving bullet on first
                parts = split_sentences(single_para)
                for idx_p, s in enumerate(parts):
                    append_unit(s, pid, para_start_line, end_line, is_structural=False, is_list_item=(idx_p == 0))
            else:
                for s in split_sentences(single_para):
                    append_unit(s, pid, para_start_line, end_line, is_structural=False)
        para_lines = []

    in_code_fence = False
    in_tex_block_env: Optional[str] = None

    for line_no, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            if not in_code_fence:
                flush_paragraph(line_no - 1)
                para_start_line = line_no
                para_lines.append(raw_line)
                in_code_fence = True
            else:
                para_lines.append(raw_line)
                flush_paragraph(line_no)
                in_code_fence = False
            continue

        if in_code_fence:
            para_lines.append(raw_line)
            continue

        # Protect multi-line LaTeX math/table/figure environments as atomic structural blocks
        if in_tex_block_env is not None:
            para_lines.append(raw_line)
            if f"\\end{{{in_tex_block_env}}}" in stripped:
                flush_paragraph(line_no)
                in_tex_block_env = None
            continue

        env_m = re.match(r"^\\begin\{(table\*?|figure\*?|equation\*?|align\*?|gather\*?|tabular)\}", stripped)
        if env_m:
            flush_paragraph(line_no - 1)
            para_start_line = line_no
            para_lines.append(raw_line)
            env_name = env_m.group(1)
            if f"\\end{{{env_name}}}" in stripped:
                flush_paragraph(line_no)
            else:
                in_tex_block_env = env_name
            continue

        # Preserve pure LaTeX comment lines or preamble commands intact
        if stripped.startswith("%") or re.match(r"^\\(?:documentclass|usepackage|maketitle|bibliography|bibliographystyle|label)\b", stripped):
            flush_paragraph(line_no - 1)
            para_idx += 1
            append_unit(stripped, f"P{para_idx:03d}", line_no, line_no, is_structural=True)
            continue

        md_heading = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        tex_heading = re.match(r"^\\(section|subsection|subsubsection|chapter)\*?\{([^}]+)\}", stripped)
        if md_heading or tex_heading:
            flush_paragraph(line_no - 1)
            current_section = (md_heading.group(2) if md_heading else tex_heading.group(2)).strip()
            para_idx += 1
            append_unit(stripped, f"P{para_idx:03d}", line_no, line_no, is_structural=True, is_heading=True)
            continue

        if not stripped:
            flush_paragraph(line_no - 1)
            continue

        # Flush before starting a new Markdown/LaTeX list item so bullets don't collapse into one line
        if RE_LIST_ITEM.match(stripped) and para_lines:
            flush_paragraph(line_no - 1)

        if not para_lines:
            para_start_line = line_no
        para_lines.append(raw_line)

    flush_paragraph(len(lines))
    return sentences, anomalies


def parse_glossary_file(path: Path) -> Tuple[List[Dict[str, str]], List[Dict[str, Any]]]:
    entries: List[Dict[str, str]] = []
    conflicts: List[Dict[str, Any]] = []
    if not path.exists():
        return entries, conflicts

    suffix = path.suffix.lower()
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            items = data.get("terms") or data.get("glossary")
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        src = item.get("source") or item.get("zh") or item.get("term") or item.get("variant") or ""
                        tgt = item.get("target") or item.get("canonical") or item.get("en") or item.get("preferred") or ""
                        if src and tgt:
                            entries.append({"source": str(src).strip(), "target": str(tgt).strip(), "origin": path.name})
            else:
                for k, v in data.items():
                    if isinstance(v, (str, int, float)):
                        entries.append({"source": str(k).strip(), "target": str(v).strip(), "origin": path.name})
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    src = item.get("source") or item.get("zh") or item.get("term") or ""
                    tgt = item.get("target") or item.get("canonical") or item.get("en") or ""
                    if src and tgt:
                        entries.append({"source": str(src).strip(), "target": str(tgt).strip(), "origin": path.name})
    elif suffix in (".csv", ".tsv"):
        delim = "\t" if suffix == ".tsv" else ","
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f, delimiter=delim)
            for row_idx, row in enumerate(reader):
                if len(row) >= 2:
                    if row_idx == 0 and row[0].strip().lower() in ("source", "term", "zh", "中文", "原词", "variant"):
                        continue
                    if row[0].strip() and row[1].strip():
                        entries.append({"source": row[0].strip(), "target": row[1].strip(), "origin": path.name})
    else:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            for sep in ("->", "=>", "→", "\t", "：", ":"):
                if sep in line:
                    left, right = line.split(sep, 1)
                    if left.strip() and right.strip():
                        entries.append({"source": left.strip(" -*"), "target": right.strip(), "origin": path.name})
                    break

    seen: Dict[str, List[str]] = {}
    for e in entries:
        key = e["source"].lower()
        seen.setdefault(key, [])
        if e["target"] not in seen[key]:
            seen[key].append(e["target"])
    for key, targets in seen.items():
        if len(targets) > 1:
            conflicts.append({
                "source_term": key,
                "conflicting_targets": targets,
                "severity": "high",
                "action_required": "Choose one canonical target provisionally and flag for human confirmation."
            })
    return entries, conflicts


def is_glossary_filename(filename: str) -> bool:
    lname = filename.lower()
    if any(k in lname for k in ("术语", "词表", "词汇")):
        return True
    return bool(RE_GLOSSARY_NAME.search(lname))


def extract_contract_keys(raw_contract: Any) -> Tuple[List[str], Dict[str, Any]]:
    """Distinguish JSON-Schema style output_contract from literal key-value template fields."""
    required_keys: List[str] = []
    literal_defaults: Dict[str, Any] = {}
    if isinstance(raw_contract, list):
        required_keys = [str(k) for k in raw_contract if isinstance(k, str)]
    elif isinstance(raw_contract, dict):
        is_json_schema = (
            isinstance(raw_contract.get("properties"), dict)
            or (raw_contract.get("type") == "object" and isinstance(raw_contract.get("required"), list))
        )
        if is_json_schema:
            props = raw_contract.get("properties", {})
            req = raw_contract.get("required", [])
            if isinstance(req, list):
                required_keys.extend(str(k) for k in req if isinstance(k, str))
            if isinstance(props, dict):
                for k in props.keys():
                    if k not in required_keys:
                        required_keys.append(str(k))
        else:
            for k, v in raw_contract.items():
                if k in JSON_SCHEMA_META_KEYS:
                    continue
                required_keys.append(str(k))
                literal_defaults[str(k)] = v
    return required_keys, literal_defaults


def discover_input_files(case_path: Optional[Path], explicit_input: Optional[Path], case_data: Dict[str, Any]) -> Tuple[List[Path], List[Path]]:
    manuscripts: List[Path] = []
    glossaries: List[Path] = []

    if explicit_input and explicit_input.exists():
        manuscripts.append(explicit_input)

    if case_path and case_path.exists():
        base_dir = case_path.parent
        explicit_glossary_paths: Set[Path] = set()
        candidate_paths: List[Path] = []

        for gfield in ("glossary", "glossary_path", "terminology", "terms_file"):
            gval = case_data.get(gfield)
            if isinstance(gval, str) and is_safe_path_candidate(gval):
                gp = Path(gval)
                resolved = gp if gp.is_absolute() else base_dir / gp
                if resolved.exists() and resolved.is_file():
                    explicit_glossary_paths.add(resolved.resolve())
                    candidate_paths.append(resolved)

        for field in ("files", "inputs", "materials", "artifacts", "documents", "manuscript", "manuscript_path", "source_file", "draft_path"):
            val = case_data.get(field)
            if isinstance(val, str) and is_safe_path_candidate(val):
                p = Path(val)
                candidate_paths.append(p if p.is_absolute() else base_dir / p)
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str) and is_safe_path_candidate(item):
                        p = Path(item)
                        candidate_paths.append(p if p.is_absolute() else base_dir / p)
                    elif isinstance(item, dict):
                        raw_p = item.get("path") or item.get("file") or item.get("filename")
                        role = str(item.get("role") or item.get("type") or "").lower()
                        if isinstance(raw_p, str) and is_safe_path_candidate(raw_p):
                            p = Path(raw_p)
                            resolved = p if p.is_absolute() else base_dir / p
                            candidate_paths.append(resolved)
                            if "gloss" in role or "term" in role:
                                explicit_glossary_paths.add(resolved.resolve())

        if not candidate_paths and not manuscripts:
            for p in sorted(base_dir.rglob("*")):
                if (
                    p.is_file()
                    and p.name.lower() not in IGNORED_DISCOVERY_NAMES
                    and p.suffix.lower() in (".md", ".txt", ".tex", ".docx", ".pdf", ".csv", ".tsv", ".json")
                ):
                    candidate_paths.append(p)

        seen_resolved: Set[Path] = set()
        for p in candidate_paths:
            if not p.exists() or not p.is_file():
                continue
            rp = p.resolve()
            if rp in seen_resolved:
                continue
            seen_resolved.add(rp)

            if p.name.lower() in IGNORED_DISCOVERY_NAMES:
                continue

            if rp in explicit_glossary_paths or is_glossary_filename(p.name) or p.suffix.lower() in (".csv", ".tsv"):
                if p not in glossaries:
                    glossaries.append(p)
            elif p.suffix.lower() in (".md", ".txt", ".tex", ".docx", ".pdf"):
                if p not in manuscripts:
                    manuscripts.append(p)
            elif p.suffix.lower() == ".json" and p.name.lower() not in IGNORED_DISCOVERY_NAMES:
                if p not in manuscripts:
                    manuscripts.append(p)

    return manuscripts, glossaries


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect case & segment manuscript for academic polishing.")
    parser.add_argument("--case", type=Path, default=None, help="Path to /input/case.json")
    parser.add_argument("--task", type=Path, default=None, help="Path to /input/task.md")
    parser.add_argument("--input", type=Path, default=None, help="Direct path to manuscript file")
    parser.add_argument("--glossary", type=Path, default=None, help="Optional path to glossary file")
    parser.add_argument("--register", type=str, default=None, help="Explicit target register")
    parser.add_argument("--resources", type=Path, default=DEFAULT_RESOURCES, help="Path to resources directory")
    parser.add_argument("--out", type=Path, required=True, help="Output path for segmented_case.json")
    parser.add_argument("--early-output-dir", type=Path, default=None, help="Optional /app/output path to save an early partial result.json checkpoint")
    args = parser.parse_args()

    lexicon = load_lexicon(args.resources)
    case_data: Dict[str, Any] = {}
    if args.case and args.case.exists():
        case_data = json.loads(args.case.read_text(encoding="utf-8-sig"))

    task_text = ""
    if args.task and args.task.exists():
        task_text, _ = read_text_with_diagnostics(args.task)

    manuscript_files, glossary_files = discover_input_files(args.case, args.input, case_data)
    if args.glossary and args.glossary.exists() and args.glossary not in glossary_files:
        glossary_files.append(args.glossary)

    all_sentences: List[Dict[str, Any]] = []
    all_warnings: List[str] = []
    raw_texts: List[str] = []
    source_records: List[Dict[str, Any]] = []

    for mpath in manuscript_files:
        sfx = mpath.suffix.lower()
        if sfx == ".docx":
            text, warns = read_docx_text(mpath)
        elif sfx == ".pdf":
            text, warns = read_pdf_text(mpath)
        elif sfx == ".json":
            raw_obj = json.loads(mpath.read_text(encoding="utf-8-sig"))
            warns = []
            if isinstance(raw_obj, dict):
                parts = []
                for k in ("title", "abstract", "body", "text", "content", "manuscript", "draft"):
                    if isinstance(raw_obj.get(k), str) and raw_obj[k].strip():
                        parts.append(f"## {k}\n\n{raw_obj[k]}")
                if isinstance(raw_obj.get("sections"), list):
                    for sec in raw_obj["sections"]:
                        if isinstance(sec, dict):
                            heading = sec.get("heading") or sec.get("title") or "Section"
                            body = sec.get("text") or sec.get("content") or ""
                            if isinstance(sec.get("paragraphs"), list):
                                body = "\n\n".join(str(p.get("text", p) if isinstance(p, dict) else p) for p in sec["paragraphs"])
                            parts.append(f"## {heading}\n\n{body}")
                text = "\n\n".join(parts)
            else:
                text = json.dumps(raw_obj, ensure_ascii=False, indent=2)
        else:
            text, warns = read_text_with_diagnostics(mpath)

        all_warnings.extend(warns)
        raw_texts.append(text)
        sents, seg_warns = segment_manuscript(text, mpath.name, lexicon)
        offset = len(all_sentences)
        for i, s in enumerate(sents, start=1):
            s["sentence_id"] = f"S{offset + i:03d}"
            all_sentences.append(s)
        all_warnings.extend(seg_warns)
        source_records.append({
            "file": mpath.name,
            "path": str(mpath),
            "format": sfx.lstrip("."),
            "char_count": len(text),
            "sentence_count": len(sents),
        })

    # Fallback: check inline text inside case.json
    if not all_sentences:
        inline_text = case_data.get("text") or case_data.get("manuscript") or case_data.get("draft") or case_data.get("content") or ""
        if isinstance(inline_text, str) and inline_text.strip():
            raw_texts.append(inline_text)
            sents, seg_warns = segment_manuscript(inline_text, "case.json#inline", lexicon)
            all_sentences.extend(sents)
            all_warnings.extend(seg_warns)
            source_records.append({
                "file": "case.json#inline",
                "path": str(args.case) if args.case else "inline",
                "format": "inline_text",
                "char_count": len(inline_text),
                "sentence_count": len(sents),
            })
        else:
            all_warnings.append("No manuscript text found in input files or case.json; check input directory.")

    glossary_entries: List[Dict[str, str]] = []
    glossary_conflicts: List[Dict[str, Any]] = []
    for gpath in glossary_files:
        g_ent, g_conf = parse_glossary_file(gpath)
        glossary_entries.extend(g_ent)
        glossary_conflicts.extend(g_conf)

    if isinstance(case_data.get("glossary"), dict):
        for k, v in case_data["glossary"].items():
            glossary_entries.append({"source": str(k).strip(), "target": str(v).strip(), "origin": "case.json"})
    elif isinstance(case_data.get("glossary"), list):
        for item in case_data["glossary"]:
            if isinstance(item, dict):
                src = item.get("source") or item.get("zh") or item.get("term") or ""
                tgt = item.get("target") or item.get("canonical") or item.get("en") or ""
                if src and tgt:
                    glossary_entries.append({"source": str(src).strip(), "target": str(tgt).strip(), "origin": "case.json"})

    combined_text = "\n".join(raw_texts)
    target_register, register_inferred = detect_register(task_text, case_data, args.register)
    if register_inferred:
        all_warnings.append("Target register was not explicitly specified; defaulted to 'journal_article' (flag for human confirmation).")

    target_lang = detect_language(combined_text, task_text)
    if len(all_sentences) > 120:
        all_warnings.append(
            f"Long manuscript detected ({len(all_sentences)} units); use Patch Mode or --edits-dir batch files (<=40 edited sentences per batch) and save partial outputs early."
        )

    flagged_ids = [s["sentence_id"] for s in all_sentences if s.get("pre_audit_flags")]
    contract_keys, contract_literals = extract_contract_keys(case_data.get("output_contract"))

    output = {
        "case_id": case_data.get("case_id", "local-case"),
        "output_contract": case_data.get("output_contract", {}),
        "output_contract_required_keys": contract_keys,
        "output_contract_literal_defaults": contract_literals,
        "target_register": target_register,
        "register_was_defaulted": register_inferred,
        "target_language": target_lang,
        "sources": source_records,
        "glossary_raw": glossary_entries,
        "glossary_conflicts": glossary_conflicts,
        "anomalies_and_warnings": all_warnings,
        "pre_audit_summary": {
            "flagged_sentence_count": len(flagged_ids),
            "flagged_sentence_ids": flagged_ids,
        },
        "total_sentences": len(all_sentences),
        "sentences": all_sentences,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.early_output_dir:
        args.early_output_dir.mkdir(parents=True, exist_ok=True)
        early_result: Dict[str, Any] = dict(contract_literals)
        early_result.update({
            "case_id": output["case_id"],
            "status": "partial",
            "target_register": target_register,
            "target_language": target_lang,
            "polished_text": combined_text,
            "sources": source_records,
            "glossary": glossary_entries,
            "change_records": [],
            "uncertainty": all_warnings + ["Early Step-1 checkpoint written prior to sentence-level polishing."],
        })
        (args.early_output_dir / "result.json").write_text(json.dumps(early_result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": "ok",
        "case_id": output["case_id"],
        "total_sentences": output["total_sentences"],
        "flagged_sentences": len(flagged_ids),
        "target_register": target_register,
        "target_language": target_lang,
        "glossary_entries": len(glossary_entries),
        "glossary_conflicts": len(glossary_conflicts),
        "warnings": len(all_warnings),
        "out": str(args.out),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
