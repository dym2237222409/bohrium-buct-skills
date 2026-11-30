#!/usr/bin/env python3
"""
sync_format_and_verify.py — Deterministic in-text & bibliography synchronization,
Zero-Copy Patch Mode with untouched citation pre-linking & renumbering,
multi-format export (GB/T 7714-2015 numeric & author-year, APA 7th, IEEE,
Vancouver, Nature, ACS, Chicago 17th, Footnote Numeric, LaTeX/BibTeX, RIS, DOCX),
and 6-gate audit compiler for scipdf-citation-manager.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deduplicate_refs import prelink_sentence_text  # noqa: E402

DEFAULT_STYLES = SCRIPT_DIR.parent / "resources" / "citation_styles.json"
RE_PLACEHOLDER = re.compile(r"\{\{CITE:([^}]+)\}\}")
RE_CJK = re.compile(r"[\u4e00-\u9fff]")
RE_VALID_DOI = re.compile(r"^10\.\d{4,9}/[-._;()/:A-Za-z0-9]+$")
SCHEMA_META_KEYS = {"$schema", "$id", "$defs", "definitions", "title", "description", "type", "properties", "required", "additionalProperties"}


def compress_numeric_list(nums: List[int], range_sep: str, item_sep: str, min_len: int = 3) -> str:
    uniq = sorted(set(nums))
    if not uniq:
        return ""
    ranges: List[Tuple[int, int]] = []
    start = prev = uniq[0]
    for x in uniq[1:]:
        if x == prev + 1:
            prev = x
        else:
            ranges.append((start, prev))
            start = prev = x
    ranges.append((start, prev))
    parts: List[str] = []
    for a, b in ranges:
        if b - a + 1 >= min_len:
            parts.append(f"{a}{range_sep}{b}")
        elif b == a:
            parts.append(str(a))
        else:
            parts.extend(str(k) for k in range(a, b + 1))
    return item_sep.join(parts)


def split_last_first(author: str) -> Tuple[str, str]:
    a = (author or "").strip()
    if RE_CJK.search(a):
        return a, ""
    if "," in a:
        last, first = [x.strip() for x in a.split(",", 1)]
        return last, first
    parts = a.split()
    if len(parts) >= 2:
        if all(len(p.rstrip(".")) == 1 for p in parts[1:]) and len(parts[0]) > 1:
            return parts[0], " ".join(parts[1:])
        return parts[-1], " ".join(parts[:-1])
    return a, ""


def surname_of(author: str) -> str:
    last, _ = split_last_first(author)
    return last


def format_gbt_author(author: str, is_zh: bool) -> str:
    a = author.strip()
    if is_zh or RE_CJK.search(a):
        return a
    last, first = split_last_first(a)
    if first:
        initials = " ".join(p[0].upper() for p in re.split(r"[\s.\-]+", first) if p)
        return f"{last.upper()} {initials}".strip()
    return last.upper()


def format_initials_author(author: str, dot: bool = True, space: str = " ") -> str:
    a = author.strip()
    if RE_CJK.search(a):
        return a
    last, first = split_last_first(a)
    if first:
        suf = "." if dot else ""
        initials = space.join(f"{p[0].upper()}{suf}" for p in re.split(r"[\s.\-]+", first) if p)
        return f"{last}, {initials}".strip()
    return last


def format_chicago_author(author: str, invert_first: bool) -> str:
    a = author.strip()
    if RE_CJK.search(a):
        return a
    last, first = split_last_first(a)
    if not first:
        return last
    return f"{last}, {first}" if invert_first else f"{first} {last}"


def format_authors_for_style(ref: Dict[str, Any], style_name: str, style_cfg: Dict[str, Any]) -> str:
    authors = ref.get("authors", [])
    if not authors:
        return "[Author Missing]"
    is_zh = ref.get("language") == "zh" or bool(RE_CJK.search(ref.get("title", "")))

    if style_name in ("gbt7714_numeric", "gbt7714_author_year", "footnote_numeric"):
        max_a = int(style_cfg.get("max_authors_before_etal", 3))
        shown = [format_gbt_author(a, is_zh) for a in authors[:max_a]]
        s = ", ".join(shown)
        if len(authors) > max_a:
            s += f", {style_cfg.get('etal_zh' if is_zh else 'etal_en', 'et al.')}"
        return s

    if style_name == "apa7":
        formatted = [format_initials_author(a, dot=True, space=" ") for a in authors[:20]]
        if len(formatted) == 1:
            return formatted[0]
        if len(formatted) == 2:
            return f"{formatted[0]}, & {formatted[1]}"
        if len(authors) > 20:
            first19 = [format_initials_author(a, dot=True, space=" ") for a in authors[:19]]
            last1 = format_initials_author(authors[-1], dot=True, space=" ")
            return ", ".join(first19) + f", ... {last1}"
        return ", ".join(formatted[:-1]) + f", & {formatted[-1]}"

    if style_name == "nature":
        max_a = int(style_cfg.get("max_authors_before_etal", 5))
        if len(authors) > max_a:
            return f"{format_initials_author(authors[0], dot=True, space=' ')} et al."
        formatted = [format_initials_author(a, dot=True, space=" ") for a in authors]
        if len(formatted) == 1:
            return formatted[0]
        return ", ".join(formatted[:-1]) + f" & {formatted[-1]}"

    if style_name == "acs":
        max_a = int(style_cfg.get("max_authors_before_etal", 10))
        shown = [format_initials_author(a, dot=True, space=" ") for a in authors[:max_a]]
        s = "; ".join(shown)
        if len(authors) > max_a:
            s += "; et al."
        return s

    if style_name == "chicago_author_year":
        max_a = 10
        shown = [format_chicago_author(a, invert_first=(idx == 0)) for idx, a in enumerate(authors[:max_a])]
        if len(shown) == 1:
            return shown[0]
        if len(shown) == 2:
            return f"{shown[0]}, and {shown[1]}"
        if len(authors) > max_a:
            return ", ".join(shown[:7]) + ", et al."
        return ", ".join(shown[:-1]) + f", and {shown[-1]}"

    if style_name == "vancouver":
        max_a = int(style_cfg.get("max_authors_before_etal", 6))
        shown = []
        for a in authors[:max_a]:
            if RE_CJK.search(a):
                shown.append(a)
            else:
                last, first = split_last_first(a)
                inits = "".join(p[0].upper() for p in re.split(r"[\s.\-]+", first) if p)
                shown.append(f"{last} {inits}".strip())
        s = ", ".join(shown)
        if len(authors) > max_a:
            s += ", et al."
        return s

    # IEEE / default
    max_a = int(style_cfg.get("max_authors_before_etal", 6))
    shown_ieee: List[str] = []
    for a in authors[:max_a]:
        if RE_CJK.search(a):
            shown_ieee.append(a)
        else:
            last, first = split_last_first(a)
            inits = " ".join(f"{p[0].upper()}." for p in re.split(r"[\s.\-]+", first) if p)
            shown_ieee.append(f"{inits} {last}".strip())
    if len(authors) > max_a:
        return f"{shown_ieee[0]} et al."
    if len(shown_ieee) == 2:
        return f"{shown_ieee[0]} and {shown_ieee[1]}"
    if len(shown_ieee) > 2:
        return ", ".join(shown_ieee[:-1]) + f", and {shown_ieee[-1]}"
    return shown_ieee[0]


def effective_venue_of(ref: Dict[str, Any]) -> str:
    etype = ref.get("entry_type", "article")
    venue = (ref.get("venue") or "").strip()
    booktitle = (ref.get("booktitle") or "").strip()
    publisher = (ref.get("publisher") or "").strip()
    school = (ref.get("school") or "").strip()
    arxiv = (ref.get("arxiv_id") or "").strip()
    url = (ref.get("url") or "").strip()

    if etype in ("inproceedings", "conference"):
        cand = booktitle or venue or publisher
    elif etype in ("book", "incollection"):
        cand = publisher or venue or booktitle
    elif etype in ("phdthesis", "mastersthesis", "thesis"):
        cand = school or publisher or venue
    elif etype in ("preprint", "online", "misc"):
        if venue and venue.lower() not in ("arxiv", "pdf full-text source"):
            cand = venue
        elif arxiv:
            cand = f"arXiv:{arxiv}"
        else:
            cand = publisher or url or venue
    else:
        cand = venue or booktitle or publisher or school or (f"arXiv:{arxiv}" if arxiv else "")

    return cand if cand and cand != "PDF Full-Text Source" else ""


def format_reference_entry(
    ref: Dict[str, Any],
    style_name: str,
    style_cfg: Dict[str, Any],
    num: Optional[int],
    year_label: str,
) -> str:
    auth_str = format_authors_for_style(ref, style_name, style_cfg)
    title = (ref.get("title") or "[Title Missing]").rstrip(".")
    etype = ref.get("entry_type", "article")
    eff_venue = effective_venue_of(ref)
    vol = ref.get("volume", "")
    iss = ref.get("issue", "")
    pages = ref.get("pages", "")
    doi = ref.get("doi", "")
    url = ref.get("url", "")
    arxiv = ref.get("arxiv_id", "")

    default_gbt_codes = {
        "article": "[J]",
        "inproceedings": "[C]",
        "conference": "[C]",
        "book": "[M]",
        "incollection": "[M]",
        "phdthesis": "[D]",
        "mastersthesis": "[D]",
        "thesis": "[D]",
        "techreport": "[R]",
        "patent": "[P]",
        "standard": "[S]",
        "dataset": "[DS]",
        "preprint": "[EB/OL]",
        "misc": "[EB/OL]",
        "online": "[EB/OL]",
    }

    if style_name in ("gbt7714_numeric", "gbt7714_author_year", "footnote_numeric"):
        code_map = style_cfg.get("doc_type_codes") or default_gbt_codes
        dtype = code_map.get(etype, "[J]")
        vol_iss = f"{vol}({iss})" if (vol and iss) else vol
        venue_disp = eff_venue or ("[Venue Missing]" if not (arxiv or url) else "")

        is_ay = style_name == "gbt7714_author_year"
        yr_in_tail = "" if is_ay else year_label

        if dtype == "[C]":
            conf_name = ref.get("booktitle") or venue_disp or "[Conference Missing]"
            loc_parts = [x for x in (yr_in_tail, vol_iss) if x]
            tail = f"// {conf_name}"
            if loc_parts:
                tail += ", " + ", ".join(loc_parts)
            if pages:
                tail += f": {pages}"
            tail += "."
        elif dtype == "[EB/OL]":
            eb_parts = [x for x in (venue_disp, yr_in_tail) if x]
            tail = (". " + ", ".join(eb_parts) + ".") if eb_parts else "."
        else:
            pub_parts = [x for x in (venue_disp, yr_in_tail, vol_iss) if x]
            pub_tail = ", ".join(pub_parts)
            if pages:
                pub_tail = f"{pub_tail}: {pages}" if pub_tail else pages
            tail = f". {pub_tail}." if pub_tail else "."

        if doi:
            tail += f" DOI: {doi}."
        elif arxiv and f"arXiv:{arxiv}" not in tail:
            tail += f" arXiv:{arxiv}."
        elif url and url not in tail:
            tail += f" {url}."

        if is_ay:
            yr_head = f", {year_label}" if year_label else ""
            return f"{auth_str}{yr_head}. {title}{dtype}{tail}"
        prefix = f"[{num}] " if (style_name == "gbt7714_numeric" and num is not None) else ""
        return f"{prefix}{auth_str}. {title}{dtype}{tail}"

    venue_or_miss = eff_venue or "[Venue Missing]"

    if style_name == "apa7":
        vol_iss = f"*{vol}*({iss})" if (vol and iss) else (f"*{vol}*" if vol else "")
        parts = [f"*{venue_or_miss}*"]
        if vol_iss:
            parts.append(vol_iss)
        if pages:
            parts.append(pages)
        loc = ", ".join(parts) + "."
        doi_part = f" https://doi.org/{doi}" if doi else (f" https://arxiv.org/abs/{arxiv}" if arxiv else (f" {url}" if url else ""))
        return f"{auth_str} ({year_label or 'n.d.'}). {title}. {loc}{doi_part}"

    if style_name == "nature":
        prefix = f"{num}. " if num is not None else ""
        vol_str = f" **{vol}**" if vol else ""
        pg_str = f", {pages}" if pages else ""
        yr_str = f" ({year_label})" if year_label else ""
        doi_str = f" https://doi.org/{doi}" if doi else ""
        return f"{prefix}{auth_str.rstrip('.')}. {title}. *{venue_or_miss}*{vol_str}{pg_str}{yr_str}.{doi_str}"

    if style_name == "acs":
        prefix = f"({num}) " if num is not None else ""
        yr_str = f" **{year_label}**" if year_label else ""
        vol_str = f", *{vol}*" if vol else ""
        iss_str = f" ({iss})" if iss else ""
        pg_str = f", {pages}" if pages else ""
        doi_str = f" DOI: {doi}." if doi else ""
        return f"{prefix}{auth_str.rstrip('.')} {title}. *{venue_or_miss}*{yr_str}{vol_str}{iss_str}{pg_str}.{doi_str}"

    if style_name == "chicago_author_year":
        vol_iss = f" {vol} ({iss})" if (vol and iss) else (f" {vol}" if vol else "")
        pg_str = f": {pages}" if pages else ""
        doi_str = f" https://doi.org/{doi}." if doi else (f" {url}." if url else "")
        return f'{auth_str.rstrip(".")}. {year_label or "n.d."}. "{title}." *{venue_or_miss}*{vol_iss}{pg_str}.{doi_str}'

    if style_name == "vancouver":
        prefix = f"[{num}] " if num is not None else ""
        vol_iss = f";{vol}({iss})" if (vol and iss) else (f";{vol}" if vol else "")
        pg_str = f":{pages}" if pages else ""
        doi_str = f" doi:{doi}." if doi else ""
        return f"{prefix}{auth_str.rstrip('.')}. {title}. {venue_or_miss}. {year_label}{vol_iss}{pg_str}.{doi_str}"

    # IEEE / latex_bibtex human-readable fallback
    vol_iss = f"vol. {vol}, no. {iss}" if (vol and iss) else (f"vol. {vol}" if vol else "")
    pp = f"pp. {pages}" if pages else ""
    tail = ", ".join(x for x in (f"*{venue_or_miss}*", vol_iss, pp, year_label) if x) + "."
    if doi:
        tail += f" doi: {doi}."
    prefix = f"[{num}] " if num is not None else ""
    return f'{prefix}{auth_str}, "{title}," {tail}'


def format_author_year_intext(ref: Dict[str, Any], year_label: str, style_name: str) -> str:
    authors = ref.get("authors", [])
    is_zh = ref.get("language") == "zh" or bool(RE_CJK.search(ref.get("title", "")))
    if not authors:
        lead = "Unknown"
    elif len(authors) == 1:
        lead = surname_of(authors[0])
    elif len(authors) == 2:
        joiner = "和" if is_zh else (" & " if style_name == "apa7" else " and ")
        lead = f"{surname_of(authors[0])}{joiner}{surname_of(authors[1])}"
    else:
        lead = f"{surname_of(authors[0])}{' 等' if is_zh else ' et al.'}"
    sep = " " if style_name == "chicago_author_year" else ", "
    return f"{lead}{sep}{year_label or 'n.d.'}"


def escape_tex_outside_math(text: str) -> str:
    parts = re.split(r"(\$[^$]+\$)", text)
    out: List[str] = []
    for idx, seg in enumerate(parts):
        if idx % 2 == 1:
            out.append(seg)
        else:
            s = seg.replace("&", "\\&").replace("%", "\\%").replace("#", "\\#").replace("_", "\\_")
            out.append(s)
    return "".join(out)


def export_bibtex(refs: List[Dict[str, Any]]) -> str:
    blocks: List[str] = []
    for r in refs:
        etype = r.get("entry_type", "article")
        if etype in ("preprint", "online"):
            etype = "misc"
        key = r["cite_keys"][0] if r.get("cite_keys") else r["ref_id"]
        key = re.sub(r"[^A-Za-z0-9_:\-]", "_", key)
        lines = [f"@{etype}{{{key},"]
        if r.get("authors"):
            lines.append(f"  author = {{{' and '.join(r['authors'])}}},")
        if r.get("title"):
            lines.append(f"  title = {{{r['title']}}},")
        if etype == "inproceedings":
            bt = r.get("booktitle") or r.get("venue")
            if bt:
                lines.append(f"  booktitle = {{{bt}}},")
        elif etype in ("phdthesis", "mastersthesis"):
            sc = r.get("school") or r.get("venue")
            if sc:
                lines.append(f"  school = {{{sc}}},")
        elif r.get("venue") and r["venue"] != "PDF Full-Text Source":
            lines.append(f"  journal = {{{r['venue']}}},")
        if r.get("publisher"):
            lines.append(f"  publisher = {{{r['publisher']}}},")
        if r.get("year"):
            lines.append(f"  year = {{{r['year']}}},")
        if r.get("volume"):
            lines.append(f"  volume = {{{r['volume']}}},")
        if r.get("issue"):
            lines.append(f"  number = {{{r['issue']}}},")
        if r.get("pages"):
            lines.append(f"  pages = {{{r['pages'].replace('-', '--')}}},")
        if r.get("doi"):
            lines.append(f"  doi = {{{r['doi']}}},")
        if r.get("arxiv_id"):
            lines.append(f"  eprint = {{{r['arxiv_id']}}},")
            lines.append("  archivePrefix = {arXiv},")
        if r.get("url"):
            lines.append(f"  url = {{{r['url']}}},")
        lines.append("}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def export_ris(refs: List[Dict[str, Any]]) -> str:
    blocks: List[str] = []
    ty_rev = {
        "article": "JOUR",
        "inproceedings": "CONF",
        "conference": "CONF",
        "book": "BOOK",
        "incollection": "CHAP",
        "phdthesis": "THES",
        "mastersthesis": "THES",
        "techreport": "RPRT",
        "preprint": "GEN",
        "online": "ELEC",
    }
    for r in refs:
        lines = [f"TY  - {ty_rev.get(r.get('entry_type', 'article'), 'JOUR')}"]
        lines.append(f"ID  - {r['ref_id']}")
        for a in r.get("authors", []):
            lines.append(f"AU  - {a}")
        if r.get("title"):
            lines.append(f"TI  - {r['title']}")
        eff_v = effective_venue_of(r)
        if eff_v:
            lines.append(f"JO  - {eff_v}")
        if r.get("publisher"):
            lines.append(f"PB  - {r['publisher']}")
        if r.get("year"):
            lines.append(f"PY  - {r['year']}")
        if r.get("volume"):
            lines.append(f"VL  - {r['volume']}")
        if r.get("issue"):
            lines.append(f"IS  - {r['issue']}")
        if r.get("pages"):
            sp_ep = r["pages"].split("-", 1)
            lines.append(f"SP  - {sp_ep[0]}")
            if len(sp_ep) > 1:
                lines.append(f"EP  - {sp_ep[1]}")
        if r.get("doi"):
            lines.append(f"DO  - {r['doi']}")
        if r.get("url"):
            lines.append(f"UR  - {r['url']}")
        lines.append("ER  -")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def strip_residual_adjacent_markers(txt: str, old_markers: List[str]) -> Tuple[str, List[str]]:
    """
    Removes accidental side-by-side residual old markers left next to {{CITE:...}},
    e.g., 'activity [2]{{CITE:REF001}}' -> 'activity {{CITE:REF001}}',
    and merges adjacent '{{CITE:A}}{{CITE:B}}' into '{{CITE:A,B}}'.
    """
    stripped_notes: List[str] = []
    cur = txt

    # 1. Strip explicit old_markers immediately before or after {{CITE:...}}
    for om in old_markers:
        if not om:
            continue
        esc = re.escape(om)
        pat_before = re.compile(rf"{esc}\s*(\{{\{{CITE:[^}}]+\}}\}})")
        pat_after = re.compile(rf"(\{{\{{CITE:[^}}]+\}}\}})\s*{esc}")
        if pat_before.search(cur):
            cur = pat_before.sub(r"\1", cur)
            stripped_notes.append(om)
        if pat_after.search(cur):
            cur = pat_after.sub(r"\1", cur)
            stripped_notes.append(om)

    # 2. Strip generic residual numeric / LaTeX cite markers directly adjacent to {{CITE:...}}
    pat_num_before = re.compile(r"(\^?\[\s*\d+(?:\s*[-–—,]\s*\d+)*\s*\]|<sup>\s*\d+(?:\s*[-–—,]\s*\d+)*\s*</sup>|\\cite[a-z]*\{[^}]+\})\s*(\{\{CITE:[^}]+\}\})")
    pat_num_after = re.compile(r"(\{\{CITE:[^}]+\}\})\s*(\^?\[\s*\d+(?:\s*[-–—,]\s*\d+)*\s*\]|<sup>\s*\d+(?:\s*[-–—,]\s*\d+)*\s*</sup>|\\cite[a-z]*\{[^}]+\})")
    for pat, repl_fn in (
        (pat_num_before, lambda m: (stripped_notes.append(m.group(1)) or "") + m.group(2)),
        (pat_num_after, lambda m: m.group(1) + (stripped_notes.append(m.group(2)) or "")),
    ):
        while pat.search(cur):
            cur = pat.sub(repl_fn, cur, count=1)

    # 3. Merge adjacent {{CITE:A}} {{CITE:B}} at exact same spot
    pat_adj_ph = re.compile(r"\{\{CITE:([^}]+)\}\}[\s,;]*\{\{CITE:([^}]+)\}\}")
    while pat_adj_ph.search(cur):
        cur = pat_adj_ph.sub(r"{{CITE:\1,\2}}", cur)

    return cur, stripped_notes


def auto_verify_untouched_claim(sent_text: str, ref: Dict[str, Any]) -> Dict[str, str]:
    clean_claim = RE_PLACEHOLDER.sub("", sent_text).lower()
    evidence_pool = f"{ref.get('title', '')} {ref.get('title_en', '')} {ref.get('title_zh', '')} {ref.get('abstract', '')} {ref.get('fulltext_excerpt', '')}".lower()
    has_rich = bool(ref.get("abstract") or ref.get("fulltext_excerpt"))
    # Extract substantive words / CJK bigrams
    en_words = {w for w in re.findall(r"[a-zA-Z]{4,}", clean_claim) if w not in {"this", "that", "with", "from", "have", "been", "were", "both", "also", "such", "into", "over", "than", "more", "most"}}
    cjk_str = "".join(RE_CJK.findall(clean_claim))
    cjk_grams = {cjk_str[i : i + 2] for i in range(max(0, len(cjk_str) - 1))}
    tokens = en_words | cjk_grams
    hits = [t for t in tokens if t in evidence_pool]
    if len(hits) >= 2 and has_rich:
        return {
            "alignment_status": "supported",
            "evidence_basis": f"Auto-verified existing manuscript citation against library abstract/fulltext (matched terms: {', '.join(sorted(hits)[:5])}).",
        }
    if len(hits) >= 1:
        return {
            "alignment_status": "partial_support",
            "evidence_basis": f"Auto-verified existing manuscript citation against bibliographic title/metadata (matched terms: {', '.join(sorted(hits)[:5])}).",
        }
    return {
        "alignment_status": "insufficient_evidence_in_metadata",
        "evidence_basis": "Existing manuscript citation preserved and renumbered; library entry lacks abstract/overlapping terms for full claim verification.",
    }


def write_clean_docx(markdown_text: str, docx_path: Path) -> bool:
    """
    Writes a clean styled .docx (headings, paragraphs, tables, superscripts)
    without raw Markdown '#' hashes. Uses python-docx if installed, otherwise
    falls back to a pure-stdlib OOXML .docx builder.
    """
    blocks = [b for b in markdown_text.split("\n\n") if b.strip()]

    # Try python-docx first if available
    try:
        import docx as _docx  # type: ignore

        doc = _docx.Document()
        for blk in blocks:
            lines = blk.splitlines()
            st0 = lines[0].strip()
            mh = re.match(r"^(#{1,6})\s+(.+)$", st0)
            if mh and len(lines) == 1:
                lvl = min(4, len(mh.group(1)))
                doc.add_heading(re.sub(r"\*+", "", mh.group(2).strip()), level=lvl)
                continue
            if st0.startswith("|") and len(lines) >= 2:
                rows_data = []
                for ln in lines:
                    s_ln = ln.strip().strip("|")
                    cells = [c.strip() for c in s_ln.split("|")]
                    if all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                        continue
                    rows_data.append(cells)
                if rows_data:
                    ncols = max(len(r) for r in rows_data)
                    tbl = doc.add_table(rows=len(rows_data), cols=ncols)
                    for r_i, r_cells in enumerate(rows_data):
                        for c_i, val in enumerate(r_cells):
                            tbl.cell(r_i, c_i).text = val
                continue
            for ln in (lines if any(l.lstrip().startswith(("- ", "* ")) for l in lines) else [" ".join(lines)]):
                p = doc.add_paragraph()
                segs = re.split(r"(<sup>[^<]+</sup>|\^\[\d+(?:[-–,]\s*\d+)*\])", ln)
                for seg in segs:
                    if not seg:
                        continue
                    if seg.lower().startswith("<sup>") and seg.lower().endswith("</sup>"):
                        r = p.add_run(re.sub(r"</?sup>", "", seg, flags=re.IGNORECASE))
                        r.font.superscript = True
                    elif seg.startswith("^[") and seg.endswith("]"):
                        r = p.add_run(seg[1:])
                        r.font.superscript = True
                    else:
                        p.add_run(re.sub(r"\*([^*]+)\*", r"\1", seg))
        doc.save(str(docx_path))
        return True
    except Exception:
        pass

    # Pure-stdlib OOXML fallback (.docx is a ZIP of XML parts)
    try:
        w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

        def make_runs_xml(line_str: str) -> str:
            segs = re.split(r"(<sup>[^<]+</sup>|\^\[\d+(?:[-–,]\s*\d+)*\])", line_str)
            r_xml: List[str] = []
            for seg in segs:
                if not seg:
                    continue
                is_sup = False
                clean_s = seg
                if seg.lower().startswith("<sup>") and seg.lower().endswith("</sup>"):
                    clean_s = re.sub(r"</?sup>", "", seg, flags=re.IGNORECASE)
                    is_sup = True
                elif seg.startswith("^[") and seg.endswith("]"):
                    clean_s = seg[1:]
                    is_sup = True
                else:
                    clean_s = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean_s)
                    clean_s = re.sub(r"\*([^*]+)\*", r"\1", clean_s)
                esc_s = html.escape(clean_s)
                rpr = "<w:rPr><w:vertAlign w:val=\"superscript\"/></w:rPr>" if is_sup else ""
                r_xml.append(f"<w:r>{rpr}<w:t xml:space=\"preserve\">{esc_s}</w:t></w:r>")
            return "".join(r_xml)

        body_parts: List[str] = []
        for blk in blocks:
            lines = blk.splitlines()
            st0 = lines[0].strip()
            mh = re.match(r"^(#{1,6})\s+(.+)$", st0)
            if mh and len(lines) == 1:
                lvl = min(4, len(mh.group(1)))
                htxt = html.escape(re.sub(r"\*+", "", mh.group(2).strip()))
                sz = {1: 32, 2: 28, 3: 24, 4: 22}.get(lvl, 22)
                body_parts.append(
                    f"<w:p><w:pPr><w:pStyle w:val=\"Heading{lvl}\"/></w:pPr>"
                    f"<w:r><w:rPr><w:b/><w:sz w:val=\"{sz}\"/></w:rPr><w:t>{htxt}</w:t></w:r></w:p>"
                )
                continue
            if st0.startswith("|") and len(lines) >= 2:
                rows_xml: List[str] = []
                for ln in lines:
                    cells = [c.strip() for c in ln.strip().strip("|").split("|")]
                    if all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                        continue
                    tc_xml = "".join(f"<w:tc><w:p>{make_runs_xml(c)}</w:p></w:tc>" for c in cells)
                    rows_xml.append(f"<w:tr>{tc_xml}</w:tr>")
                if rows_xml:
                    body_parts.append(f"<w:tbl>{''.join(rows_xml)}</w:tbl>")
                continue
            is_list = any(l.lstrip().startswith(("- ", "* ")) or re.match(r"^\d+\.\s+", l.lstrip()) for l in lines)
            for ln in (lines if is_list else [" ".join(lines)]):
                body_parts.append(f"<w:p>{make_runs_xml(ln)}</w:p>")

        doc_xml = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            f"<w:document xmlns:w=\"{w_ns}\"><w:body>{''.join(body_parts)}<w:sectPr/></w:body></w:document>"
        )
        content_types = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">"
            "<Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/>"
            "<Default Extension=\"xml\" ContentType=\"application/xml\"/>"
            "<Override PartName=\"/word/document.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml\"/>"
            "</Types>"
        )
        rels_xml = (
            "<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"yes\"?>"
            "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">"
            "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"word/document.xml\"/>"
            "</Relationships>"
        )
        with zipfile.ZipFile(docx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types)
            zf.writestr("_rels/.rels", rels_xml)
            zf.writestr("word/document.xml", doc_xml)
        return True
    except Exception:
        return False


def try_render_office_previews(docx_path: Path, out_dir: Path) -> Dict[str, str]:
    previews: Dict[str, str] = {}
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return previews
    try:
        subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(docx_path)],
            capture_output=True,
            timeout=45,
        )
        pdf_cand = out_dir / f"{docx_path.stem}.pdf"
        if pdf_cand.exists() and pdf_cand.stat().st_size > 0:
            previews["manuscript_preview_pdf"] = pdf_cand.name
            try:
                import fitz  # type: ignore

                doc = fitz.open(str(pdf_cand))
                if len(doc) > 0:
                    pix = doc[0].get_pixmap(dpi=150)
                    png_path = out_dir / f"{docx_path.stem}_page1.png"
                    pix.save(str(png_path))
                    if png_path.exists():
                        previews["manuscript_preview_png"] = png_path.name
                doc.close()
            except Exception:
                pdftoppm = shutil.which("pdftoppm")
                if pdftoppm:
                    prefix = out_dir / f"{docx_path.stem}_page"
                    subprocess.run([pdftoppm, "-png", "-f", "1", "-l", "1", str(pdf_cand), str(prefix)], capture_output=True, timeout=30)
                    for png_c in sorted(out_dir.glob(f"{docx_path.stem}_page*.png")):
                        previews["manuscript_preview_png"] = png_c.name
                        break
    except Exception:
        pass
    return previews


def bind_output_contract(
    output_contract: Any,
    case_meta: Dict[str, Any],
    plan_custom: Dict[str, Any],
    base_payload: Dict[str, Any],
    out_dir: Path,
    primary_manuscript_file: str,
    manuscript_full_text: str,
    formatted_bib_entries: List[Dict[str, Any]],
    deduped: Dict[str, Any],
    audit_report: Dict[str, Any],
) -> Dict[str, Any]:
    result_payload: Dict[str, Any] = {}
    expected_keys: Set[str] = set()
    prop_schemas: Dict[str, Any] = {}

    if isinstance(output_contract, dict):
        is_schema = (
            output_contract.get("type") == "object" and isinstance(output_contract.get("properties"), dict)
        ) or "$schema" in output_contract
        if is_schema:
            prop_schemas = output_contract.get("properties", {}) if isinstance(output_contract.get("properties"), dict) else {}
            expected_keys.update(prop_schemas.keys())
            for rk in ("required", "required_fields"):
                if isinstance(output_contract.get(rk), list):
                    expected_keys.update(x for x in output_contract[rk] if isinstance(x, str))
        else:
            for k, v in output_contract.items():
                if k == "required_fields" and isinstance(v, list):
                    expected_keys.update(x for x in v if isinstance(x, str))
                elif k not in SCHEMA_META_KEYS:
                    result_payload[k] = v
                    expected_keys.add(k)

    # Copy deliverables if custom filenames were requested in case_meta or flat output_contract
    ext_source_map = {
        ".md": out_dir / "manuscript_updated.md",
        ".tex": out_dir / "manuscript_updated.tex",
        ".docx": out_dir / "manuscript_updated.docx",
        ".bib": out_dir / "references_clean.bib",
        ".ris": out_dir / "references_clean.ris",
    }
    for container in (case_meta.get("output_files"), case_meta.get("expected_outputs"), result_payload):
        vals = container.values() if isinstance(container, dict) else (container if isinstance(container, list) else [])
        for v in vals:
            if isinstance(v, str) and len(v) < 160 and "\n" not in v:
                vp = Path(v)
                suf = vp.suffix.lower()
                if suf in ext_source_map and ext_source_map[suf].exists():
                    dest = out_dir / vp.name
                    if dest.resolve() != ext_source_map[suf].resolve():
                        shutil.copyfile(ext_source_map[suf], dest)

    result_payload.update(base_payload)

    # Apply non-null custom fields supplied by Agent in citation_plan.json
    if isinstance(plan_custom, dict):
        for k, v in plan_custom.items():
            if v is not None:
                result_payload[k] = v

    # Auto-bind semantic contract keys if missing or None
    auto_bindings: Dict[str, Any] = {
        "updated_manuscript": primary_manuscript_file,
        "manuscript_updated": primary_manuscript_file,
        "revised_manuscript": primary_manuscript_file,
        "manuscript": primary_manuscript_file,
        "manuscript_text": manuscript_full_text,
        "formatted_references": [e["formatted"] for e in formatted_bib_entries],
        "references_formatted": "references_formatted.md",
        "reference_list": [e["formatted"] for e in formatted_bib_entries],
        "bibliography": "references_formatted.md",
        "bibtex": "references_clean.bib",
        "clean_bib": "references_clean.bib",
        "ris": "references_clean.ris",
        "dedup_log": deduped.get("kept_separate_audit", []),
        "dedup_report": "dedup_and_merge_report.json",
        "verification_report": "citation_audit_report.json",
        "audit_report": "citation_audit_report.json",
    }
    for k in expected_keys:
        if result_payload.get(k) is None and k in auto_bindings:
            sch_type = (prop_schemas.get(k) or {}).get("type") if isinstance(prop_schemas.get(k), dict) else None
            val = auto_bindings[k]
            if sch_type == "string" and isinstance(val, list):
                val = "\n".join(str(x) for x in val)
            elif sch_type == "object" and isinstance(val, str) and val.endswith(".json") and (out_dir / val).exists():
                val = json.loads((out_dir / val).read_text(encoding="utf-8"))
            result_payload[k] = val

    return result_payload


def main() -> int:
    parser = argparse.ArgumentParser(description="Synchronize citations, format bibliography, and run 6-gate audit.")
    parser.add_argument("--parsed", type=Path, required=True, help="Path to parsed_case.json")
    parser.add_argument("--deduped", type=Path, required=True, help="Path to deduped_refs.json")
    parser.add_argument("--plan", type=Path, required=True, help="Path to citation_plan.json")
    parser.add_argument("--styles", type=Path, default=DEFAULT_STYLES, help="Path to citation_styles.json")
    parser.add_argument("--out-dir", type=Path, required=True, help="Output directory")
    parser.add_argument("--strict", action="store_true", help="Exit code 2 if any hard gate ERROR exists")
    args = parser.parse_args()

    parsed = json.loads(args.parsed.read_text(encoding="utf-8-sig"))
    deduped = json.loads(args.deduped.read_text(encoding="utf-8-sig"))
    plan = json.loads(args.plan.read_text(encoding="utf-8-sig"))
    styles_all = json.loads(args.styles.read_text(encoding="utf-8")).get("styles", {})

    style_name = plan.get("target_style") or parsed.get("target_style") or "gbt7714_numeric"
    style_cfg = styles_all.get(style_name, styles_all["gbt7714_numeric"])
    mode = style_cfg.get("mode", "numeric")
    superscript = bool(plan.get("superscript_numeric", style_cfg.get("superscript_default", False)))

    deduped_refs_list: List[Dict[str, Any]] = deduped.get("references", [])
    ref_by_id: Dict[str, Dict[str, Any]] = {r["ref_id"]: r for r in deduped_refs_list}
    key_to_ref: Dict[str, str] = deduped.get("cite_key_to_ref_id", {})
    lower_key_to_ref: Dict[str, str] = {k.lower(): v for k, v in key_to_ref.items()}

    effective_num_map: Dict[str, str] = {}
    effective_num_map.update(deduped.get("sequence_number_to_ref_id", {}))
    effective_num_map.update(deduped.get("orig_number_to_ref_id", {}))
    if not effective_num_map:
        raw_to_ref = deduped.get("raw_id_to_ref_id", {})
        for seq_i, r in enumerate(parsed.get("raw_references", []), start=1):
            rid = raw_to_ref.get(r.get("raw_id", ""))
            if rid:
                effective_num_map[str(seq_i)] = rid
                if isinstance(r.get("orig_number"), int):
                    effective_num_map[str(r["orig_number"])] = rid
    max_valid_num = max([int(k) for k in effective_num_map.keys() if k.isdigit()] + [0])

    issues: List[Dict[str, Any]] = []
    human_review: List[Dict[str, Any]] = []
    change_records: List[Dict[str, Any]] = []
    old_to_new_map: List[Dict[str, Any]] = []

    # Step A: Merge Zero-Copy Sentence Patches onto full parsed manuscript_sentences backbone
    # (Fixes smoking-gun key mismatch AND pre-links untouched citations so nothing is ever lost!)
    orig_parsed_sents: List[Dict[str, Any]] = parsed.get("manuscript_sentences") or parsed.get("sentences") or []
    raw_plan_sents: List[Dict[str, Any]] = (
        plan.get("sentence_patches")
        if plan.get("sentence_patches") is not None
        else (plan.get("sentences") or [])
    )

    orig_sids = {s["sentence_id"] for s in orig_parsed_sents if "sentence_id" in s}
    plan_by_sid: Dict[str, Dict[str, Any]] = {}
    insertions_after: Dict[str, List[Dict[str, Any]]] = {}
    standalone_new_sents: List[Dict[str, Any]] = []

    for ps in raw_plan_sents:
        ins_target = ps.get("insert_after_sentence_id")
        sid = ps.get("sentence_id", "")
        if ins_target and sid not in orig_sids:
            insertions_after.setdefault(ins_target, []).append(ps)
        elif sid in orig_sids:
            plan_by_sid[sid] = ps
        else:
            standalone_new_sents.append(ps)

    use_backbone_merge = bool(orig_parsed_sents) and (
        bool(plan.get("patch_mode"))
        or ("sentence_patches" in plan)
        or bool(insertions_after)
        or any(ps.get("action") == "delete" for ps in raw_plan_sents)
        or (len(plan_by_sid) < len(orig_parsed_sents) and (bool(plan_by_sid) or not raw_plan_sents))
    )

    sentences_plan: List[Dict[str, Any]] = []
    if use_backbone_merge:
        for ins_s in insertions_after.get("START", []):
            sentences_plan.append({
                "section": "Body",
                "paragraph_id": "P000",
                "block_type": "prose",
                "is_structural_block": False,
                "original_text": "",
                "action": "insert",
                **ins_s,
                "_patched_by_agent": True,
            })

        for osent in orig_parsed_sents:
            sid = osent["sentence_id"]
            if sid in plan_by_sid:
                ps = plan_by_sid[sid]
                if ps.get("action") == "delete":
                    old_m = ps.get("old_citation_markers") or osent.get("existing_citation_markers", [])
                    change_records.append({
                        "sentence_id": sid,
                        "section": osent.get("section", "Body"),
                        "action": "delete",
                        "original": osent.get("text", ""),
                        "updated": "",
                        "reason": ps.get("change_reason", "Sentence deleted per citation plan."),
                    })
                    if old_m:
                        old_to_new_map.append({
                            "sentence_id": sid,
                            "old_markers": old_m,
                            "new_markers": [],
                            "action": "delete",
                        })
                else:
                    merged = {**osent, **ps}
                    merged.setdefault("original_text", osent.get("text", ""))
                    if "text_with_placeholders" not in merged or merged["text_with_placeholders"] is None:
                        pre_t, pre_om, _ = prelink_sentence_text(osent, deduped_refs_list, key_to_ref, effective_num_map, max_valid_num)
                        merged["text_with_placeholders"] = pre_t
                        merged.setdefault("old_citation_markers", pre_om)
                    merged["_patched_by_agent"] = True
                    sentences_plan.append(merged)
            else:
                pre_txt, pre_old_m, pre_rids = prelink_sentence_text(
                    osent, deduped_refs_list, key_to_ref, effective_num_map, max_valid_num
                )
                sentences_plan.append({
                    **osent,
                    "original_text": osent.get("text", ""),
                    "text_with_placeholders": pre_txt,
                    "old_citation_markers": pre_old_m if pre_old_m else osent.get("existing_citation_markers", []),
                    "action": "renumber_only" if pre_rids else "unchanged",
                    "_patched_by_agent": False,
                })

            for ins_s in insertions_after.get(sid, []):
                sentences_plan.append({
                    "section": osent.get("section", "Body"),
                    "paragraph_id": osent.get("paragraph_id", ""),
                    "block_type": "prose",
                    "is_structural_block": False,
                    "original_text": "",
                    "action": "insert_after",
                    **ins_s,
                    "_patched_by_agent": True,
                })

        for ns in standalone_new_sents:
            if ns.get("action") != "delete":
                sentences_plan.append({**ns, "_patched_by_agent": True})
    else:
        for ps in raw_plan_sents:
            if ps.get("action") == "delete":
                change_records.append({
                    "sentence_id": ps["sentence_id"],
                    "section": ps.get("section", "Body"),
                    "action": "delete",
                    "original": ps.get("original_text", ""),
                    "updated": "",
                    "reason": ps.get("change_reason", "Deleted."),
                })
                continue
            sentences_plan.append({**ps, "_patched_by_agent": True})

    def resolve_id(tok: str) -> str:
        t = tok.strip()
        if t in ref_by_id:
            return t
        if t in key_to_ref:
            return key_to_ref[t]
        if t.lower() in lower_key_to_ref:
            return lower_key_to_ref[t.lower()]
        if t.isdigit() and t in effective_num_map:
            return effective_num_map[t]
        return t

    # Clean residual old markers adjacent to {{CITE:...}} and collect ordered cited IDs
    ordered_cited_ids: List[str] = []
    cited_pairs: List[Tuple[str, str, bool]] = []  # (sid, rid, patched_by_agent)

    for s in sentences_plan:
        sid = s["sentence_id"]
        old_m_list = list(s.get("old_citation_markers") or s.get("old_markers") or [])
        cleaned_ph, stripped_res = strip_residual_adjacent_markers(s.get("text_with_placeholders", ""), old_m_list)
        if stripped_res:
            s["text_with_placeholders"] = cleaned_ph
            s["_stripped_residual_markers"] = stripped_res
            for rm in stripped_res:
                if rm not in old_m_list:
                    old_m_list.append(rm)
            s["old_citation_markers"] = old_m_list

        txt = s.get("text_with_placeholders", "")
        matches = list(RE_PLACEHOLDER.finditer(txt))
        if s.get("is_caption") and matches and not s.get("caption_cite_is_source_attribution", False):
            issues.append({
                "gate": "Gate6_PlacementHygiene",
                "severity": "WARNING",
                "sentence_id": sid,
                "message": "Citation placed inside figure/table caption without 'caption_cite_is_source_attribution: true'.",
            })
        for m in matches:
            raw_tokens = [x.strip() for x in m.group(1).split(",") if x.strip()]
            if len(raw_tokens) >= 5 and txt.rstrip("。.!? ").endswith(m.group(0)):
                issues.append({
                    "gate": "Gate6_PlacementHygiene",
                    "severity": "WARNING",
                    "sentence_id": sid,
                    "message": f"Large citation cluster ({len(raw_tokens)} refs) placed at sentence end; verify claim-level placement.",
                })
            for rt in raw_tokens:
                rid = resolve_id(rt)
                cited_pairs.append((sid, rid, bool(s.get("_patched_by_agent", True))))
                if rid not in ref_by_id:
                    issues.append({
                        "gate": "Gate1_NoOrphanCitations",
                        "severity": "ERROR",
                        "sentence_id": sid,
                        "message": f"Orphan or fabricated citation '{rt}' does not exist in deduplicated library.",
                    })
                    human_review.append({
                        "type": "orphan_or_fabricated_citation",
                        "sentence_id": sid,
                        "ref_id": rt,
                        "note": "Citation not found in provided bibliography; cannot fabricate record.",
                    })
                elif rid not in ordered_cited_ids:
                    ordered_cited_ids.append(rid)

    # Step B: Assign numbers (numeric / footnote / latex_cite) or alphabetical order + 2023a/b (author-year)
    ref_number_map: Dict[str, int] = {}
    ref_year_label_map: Dict[str, str] = {}
    if mode in ("numeric", "footnote", "latex_cite"):
        final_bib_ids = list(ordered_cited_ids)
        for i, rid in enumerate(final_bib_ids, start=1):
            ref_number_map[rid] = i
            ref_year_label_map[rid] = ref_by_id[rid].get("year", "")
    else:
        final_bib_ids = sorted(
            ordered_cited_ids,
            key=lambda rid: (
                surname_of(ref_by_id[rid]["authors"][0]).lower() if ref_by_id[rid].get("authors") else "zzz",
                ref_by_id[rid].get("year", "9999"),
                ref_by_id[rid].get("title", "").lower(),
            ),
        )
        groups: Dict[Tuple[str, str], List[str]] = {}
        for rid in final_bib_ids:
            r = ref_by_id[rid]
            fa = surname_of(r["authors"][0]).lower() if r.get("authors") else "unknown"
            yr = r.get("year", "")
            groups.setdefault((fa, yr), []).append(rid)
        for (_, yr), rids in groups.items():
            if len(rids) == 1:
                ref_year_label_map[rids[0]] = yr
            else:
                for idx_l, rid in enumerate(rids):
                    ref_year_label_map[rid] = f"{yr}{chr(ord('a') + idx_l)}"

    # Pre-format bibliography entries (needed for LaTeX footnotes and reference list)
    formatted_bib_map: Dict[str, str] = {}
    for rid in final_bib_ids:
        r = ref_by_id[rid]
        formatted_bib_map[rid] = format_reference_entry(
            r, style_name, style_cfg, ref_number_map.get(rid), ref_year_label_map.get(rid, r.get("year", ""))
        )

    # Step C: Rewrite manuscript sentences with final synchronized citations (both MD and TeX variants)
    updated_sentences: List[Dict[str, Any]] = []
    re_adj_brackets = re.compile(r"(?<!\^)\[\d+(?:\s*[-–,]\s*\d+)*\]\s*\[\d+(?:\s*[-–,]\s*\d+)*\](?!\()")
    re_dup_ay = re.compile(r"(\([A-Z\u4e00-\u9fff][^()]{2,40}(?:19|20)\d{2}[a-z]?\))\s*\1")

    for s in sentences_plan:
        sid = s["sentence_id"]
        txt = s.get("text_with_placeholders", "")
        new_markers_in_sent: List[str] = []

        def render_for_target(for_tex: bool) -> str:
            def _repl(match: re.Match[str]) -> str:
                raw_tokens = [x.strip() for x in match.group(1).split(",") if x.strip()]
                rids: List[str] = []
                for rt in raw_tokens:
                    resolved = resolve_id(rt)
                    if resolved not in rids:
                        rids.append(resolved)
                if any(rid not in ref_by_id for rid in rids):
                    tag = f"[UNVERIFIED:{','.join(rids)}]"
                    if not for_tex:
                        new_markers_in_sent.append(tag)
                    return tag

                if mode == "latex_cite":
                    keys = [
                        re.sub(r"[^A-Za-z0-9_:\-]", "_", ref_by_id[rid]["cite_keys"][0] if ref_by_id[rid].get("cite_keys") else rid)
                        for rid in rids
                    ]
                    marker = f"\\cite{{{','.join(keys)}}}"
                elif mode == "footnote":
                    nums = [ref_number_map[rid] for rid in rids]
                    if for_tex:
                        fn_body = "; ".join(escape_tex_outside_math(formatted_bib_map[rid]) for rid in rids)
                        marker = f"\\footnote{{{fn_body}}}"
                    else:
                        marker = "".join(f"[^{n}]" for n in nums)
                elif mode == "numeric":
                    nums = [ref_number_map[rid] for rid in rids]
                    r_sep = "--" if (for_tex and style_name == "nature") else style_cfg.get("range_sep", "-")
                    inner = compress_numeric_list(
                        nums,
                        range_sep=r_sep,
                        item_sep=style_cfg.get("in_text_sep", ","),
                        min_len=int(style_cfg.get("min_range_length", 3)),
                    )
                    if style_name == "nature" or style_cfg.get("html_superscript"):
                        marker = f"\\textsuperscript{{{inner}}}" if for_tex else f"<sup>{inner}</sup>"
                    else:
                        core = f"{style_cfg.get('in_text_open', '[')}{inner}{style_cfg.get('in_text_close', ']')}"
                        if superscript:
                            marker = f"\\textsuperscript{{{core}}}" if for_tex else f"^{core}"
                        else:
                            marker = core
                else:
                    parts = [format_author_year_intext(ref_by_id[rid], ref_year_label_map[rid], style_name) for rid in rids]
                    marker = f"{style_cfg.get('in_text_open', '(')}{style_cfg.get('in_text_sep', '; ').join(parts)}{style_cfg.get('in_text_close', ')')}"

                if not for_tex:
                    new_markers_in_sent.append(marker)
                return marker

            return RE_PLACEHOLDER.sub(_repl, txt)

        rendered_md = render_for_target(for_tex=False)
        rendered_tex = render_for_target(for_tex=True)

        # Gate check for duplicate or unmerged adjacent markers like [2][1] or [1][1]
        btype = s.get("block_type", "prose")
        if btype not in ("code_fence", "display_math", "latex_command"):
            no_math = re.sub(r"\$[^$]+\$", "", rendered_md)
            adj_m = re_adj_brackets.search(no_math)
            dup_ay_m = re_dup_ay.search(no_math)
            if adj_m or dup_ay_m:
                bad_tok = adj_m.group(0) if adj_m else dup_ay_m.group(0)  # type: ignore[union-attr]
                issues.append({
                    "gate": "Gate3_ContiguousNumbering",
                    "severity": "ERROR",
                    "sentence_id": sid,
                    "message": f"Duplicate or unmerged adjacent citation markers '{bad_tok}' detected in rendered text.",
                })

        updated_sentences.append({
            **s,
            "rendered_text": rendered_md,
            "rendered_tex": rendered_tex,
            "new_citation_markers": new_markers_in_sent,
        })
        old_m = s.get("old_citation_markers") or s.get("old_markers") or []
        if old_m or new_markers_in_sent:
            old_to_new_map.append({
                "sentence_id": sid,
                "old_markers": old_m,
                "new_markers": new_markers_in_sent,
                "action": s.get("action", "unchanged"),
            })
        orig_txt = s.get("original_text", rendered_md)
        if s.get("action", "unchanged") != "unchanged" or orig_txt != rendered_md:
            reason = s.get("change_reason", "")
            if s.get("_stripped_residual_markers"):
                extra = f"Auto-stripped residual marker(s) {s['_stripped_residual_markers']}."
                reason = f"{reason} {extra}".strip()
            elif not reason and not s.get("_patched_by_agent", True):
                reason = "Automatically preserved and synchronized citation in untouched sentence."
            change_records.append({
                "sentence_id": sid,
                "section": s.get("section", "Body"),
                "action": s.get("action", "update"),
                "original": orig_txt,
                "updated": rendered_md,
                "reason": reason,
            })

    # Step D: Gate 2, Gate 3, Gate 4, Gate 5 checks
    if mode in ("numeric", "footnote"):
        expected_nums = list(range(1, len(final_bib_ids) + 1))
        actual_nums = [ref_number_map[rid] for rid in final_bib_ids]
        if actual_nums != expected_nums:
            issues.append({
                "gate": "Gate3_ContiguousNumbering",
                "severity": "ERROR",
                "sentence_id": None,
                "message": f"Non-contiguous numbering detected: expected {expected_nums}, got {actual_nums}.",
            })

    cited_set = set(final_bib_ids)
    uncited_ids = [rid for rid in ref_by_id if rid not in cited_set]

    req_fields = style_cfg.get("required_fields", ["authors", "title", "year", "venue"])
    for rid in final_bib_ids:
        r = ref_by_id[rid]
        miss = []
        for f in req_fields:
            if f == "venue":
                if not (effective_venue_of(r) or r.get("url")):
                    miss.append(f)
            elif not r.get(f):
                miss.append(f)
        if miss:
            issues.append({
                "gate": "Gate4_MetadataCompleteness",
                "severity": "WARNING",
                "sentence_id": None,
                "message": f"Cited reference {rid} is missing required metadata fields: {miss}.",
            })
            human_review.append({
                "type": "missing_metadata",
                "ref_id": rid,
                "missing_fields": miss,
                "note": "Do not fabricate missing fields; supply verified metadata manually.",
            })
        if r.get("doi") and not RE_VALID_DOI.match(r["doi"]):
            issues.append({
                "gate": "Gate4_MetadataCompleteness",
                "severity": "WARNING",
                "sentence_id": None,
                "message": f"Cited reference {rid} has malformed DOI '{r['doi']}'.",
            })

    # Gate 5: Claim-to-reference alignment audit
    align_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for al in plan.get("claim_alignments", []):
        rid = resolve_id(al["ref_id"])
        align_map[(al["sentence_id"], rid)] = {**al, "ref_id": rid}

    sent_lookup = {s["sentence_id"]: s for s in updated_sentences}
    seen_pairs: Set[Tuple[str, str]] = set()
    for sid, rid, patched_by_agent in cited_pairs:
        if rid not in ref_by_id or (sid, rid) in seen_pairs:
            continue
        seen_pairs.add((sid, rid))
        al = align_map.get((sid, rid))
        if not al and not patched_by_agent:
            # Untouched pre-linked citation in Zero-Copy Patch Mode: auto-verify against metadata/abstract
            auto_al = auto_verify_untouched_claim(sent_lookup[sid].get("text_with_placeholders", ""), ref_by_id[rid])
            al = {
                "sentence_id": sid,
                "ref_id": rid,
                "alignment_status": auto_al["alignment_status"],
                "evidence_basis": auto_al["evidence_basis"],
                "auto_verified_untouched": True,
            }
            align_map[(sid, rid)] = al

        if not al:
            issues.append({
                "gate": "Gate5_ClaimAlignmentCoverage",
                "severity": "WARNING",
                "sentence_id": sid,
                "message": f"Missing claim-to-reference alignment record for ({sid}, {rid}).",
            })
        else:
            st = al.get("alignment_status", "")
            if st in ("mismatch", "fabricated_or_unverified", "insufficient_evidence_in_metadata"):
                sev = "ERROR" if st == "fabricated_or_unverified" else "WARNING"
                if not al.get("auto_verified_untouched"):
                    issues.append({
                        "gate": "Gate5_ClaimAlignmentCoverage",
                        "severity": sev,
                        "sentence_id": sid,
                        "message": f"Claim alignment for ({sid}, {rid}) flagged as '{st}': {al.get('evidence_basis', '')}",
                    })
                human_review.append({
                    "type": f"claim_{st}",
                    "sentence_id": sid,
                    "ref_id": rid,
                    "note": al.get("evidence_basis", ""),
                })

    for fc in deduped.get("field_conflicts", []):
        human_review.append({"type": "dedup_field_conflict", **fc})

    # Step E: Lossless reconstruction of updated manuscript (preserving tables, lists, code, math, TeX)
    out_dir = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    def reconstruct_manuscript_body(field_name: str) -> str:
        blocks: List[str] = []
        cur_pid: Optional[str] = None
        cur_is_list = False
        buf: List[str] = []

        def flush_blk() -> None:
            nonlocal buf, cur_is_list
            if not buf:
                return
            if cur_is_list:
                blocks.append("\n".join(buf))
            else:
                joined = ""
                for p in buf:
                    if not joined:
                        joined = p
                    elif re.search(r"[\u4e00-\u9fff。！？；：”’）]$", joined) and re.match(r"^[\u4e00-\u9fff“‘（]", p):
                        joined += p
                    else:
                        joined += " " + p
                blocks.append(joined)
            buf = []
            cur_is_list = False

        for s in updated_sentences:
            pid = s.get("paragraph_id")
            is_struct = bool(s.get("is_structural_block"))
            is_list = bool(s.get("is_list_item"))
            val = s[field_name]
            if is_struct:
                flush_blk()
                blocks.append(val)
                cur_pid = None
                continue
            if pid != cur_pid or is_list != cur_is_list:
                flush_blk()
                cur_pid = pid
                cur_is_list = is_list
            buf.append(val)
        flush_blk()
        return "\n\n".join(blocks)

    manuscript_body_md = reconstruct_manuscript_body("rendered_text")
    manuscript_body_tex = reconstruct_manuscript_body("rendered_tex")

    formatted_bib_entries: List[Dict[str, Any]] = []
    bib_md_lines = [f"# References ({style_cfg.get('label', style_name)})", ""]
    for rid in final_bib_ids:
        r = ref_by_id[rid]
        num = ref_number_map.get(rid)
        yl = ref_year_label_map.get(rid, r.get("year", ""))
        formatted_str = formatted_bib_map[rid]
        bib_md_lines.append(formatted_str)
        bib_md_lines.append("")
        formatted_bib_entries.append({
            "ref_id": rid,
            "number": num,
            "year_label": yl,
            "formatted": formatted_str,
            "doi": r.get("doi", ""),
            "title": r.get("title", ""),
            "merged_raw_ids": r.get("merged_raw_ids", []),
        })

    # Choose localized heading (avoiding duplicate References sections)
    stripped_hds = parsed.get("stripped_embedded_bibliography_headings", [])
    is_cjk_ms = len(RE_CJK.findall(manuscript_body_md)) > 40
    if stripped_hds and RE_CJK.search(stripped_hds[0]):
        ref_sec_heading = "## 参考文献"
    elif is_cjk_ms and style_name.startswith("gbt7714"):
        ref_sec_heading = "## 参考文献"
    else:
        ref_sec_heading = "## References"

    if mode == "footnote":
        fn_heading = "## 注释与参考文献" if is_cjk_ms else "## Notes and References"
        fn_defs = [f"[^{e['number']}]: {e['formatted']}" for e in formatted_bib_entries]
        manuscript_full = (
            manuscript_body_md.rstrip()
            + f"\n\n{fn_heading}\n\n"
            + "\n\n".join(fn_defs)
            + "\n"
        )
    else:
        manuscript_full = (
            manuscript_body_md.rstrip()
            + f"\n\n{ref_sec_heading}\n\n"
            + "\n\n".join(e["formatted"] for e in formatted_bib_entries)
            + "\n"
        )

    (out_dir / "manuscript_updated.md").write_text(manuscript_full, encoding="utf-8")
    primary_manuscript_file = "manuscript_updated.md"

    # Native LaTeX deliverable (.tex) — compilable with preamble & bibliography preserved
    src_exts = {
        f".{str(s.get('format', '')).lstrip('.').lower()}"
        for s in parsed.get("sources", [])
        if isinstance(s, dict) and s.get("role") == "manuscript"
    }
    contract_str = json.dumps(
        {
            "output_contract": parsed.get("output_contract", {}),
            "case_metadata": parsed.get("case_metadata", {}),
            "target_format": plan.get("target_format", ""),
        },
        ensure_ascii=False,
    ).lower()
    want_tex = mode == "latex_cite" or ".tex" in src_exts or ".tex" in contract_str or "latex" in contract_str
    manuscript_tex_name: Optional[str] = None
    if want_tex:
        manuscript_tex_name = "manuscript_updated.tex"
        tex_out = manuscript_body_tex.rstrip()
        if mode == "latex_cite" or "\\bibliography{" in tex_out:
            bib_block = ""
            if "\\bibliography{" not in tex_out:
                bib_block = "\n\n\\bibliographystyle{unsrt}\n\\bibliography{references_clean}\n"
            else:
                tex_out = re.sub(r"\\bibliography\{[^}]+\}", r"\\bibliography{references_clean}", tex_out)
        elif mode == "footnote":
            bib_block = "\n"
        else:
            bib_items_tex = ["\\begin{thebibliography}{99}"]
            for e in formatted_bib_entries:
                r = ref_by_id[e["ref_id"]]
                key = re.sub(r"[^A-Za-z0-9_:\-]", "_", r["cite_keys"][0] if r.get("cite_keys") else e["ref_id"])
                clean_entry = re.sub(r"^\[\d+\]\s*|^\(\d+\)\s*|^\d+\.\s*", "", e["formatted"])
                clean_entry = re.sub(r"\*\*([^*]+)\*\*", r"\\textbf{\1}", clean_entry)
                clean_entry = re.sub(r"\*([^*]+)\*", r"\\textit{\1}", clean_entry)
                bib_items_tex.append(f"\\bibitem{{{key}}} {escape_tex_outside_math(clean_entry)}")
            bib_items_tex.append("\\end{thebibliography}")
            bib_block = "\n\n" + "\n\n".join(bib_items_tex) + "\n"

        if "\\end{document}" in tex_out:
            idx_end = tex_out.rfind("\\end{document}")
            tex_final = tex_out[:idx_end].rstrip() + bib_block + "\n\\end{document}\n"
        else:
            tex_final = tex_out + bib_block
        (out_dir / manuscript_tex_name).write_text(tex_final, encoding="utf-8")
        if ".tex" in src_exts:
            primary_manuscript_file = manuscript_tex_name

    # Native Word deliverable (.docx) + optional real PDF/PNG preview
    want_docx = ".docx" in src_exts or ".docx" in contract_str
    manuscript_docx_name: Optional[str] = None
    office_previews: Dict[str, str] = {}
    if want_docx:
        docx_cand = out_dir / "manuscript_updated.docx"
        if write_clean_docx(manuscript_full, docx_cand):
            manuscript_docx_name = docx_cand.name
            if ".docx" in src_exts:
                primary_manuscript_file = manuscript_docx_name
            office_previews = try_render_office_previews(docx_cand, out_dir)

    (out_dir / "references_formatted.md").write_text("\n".join(bib_md_lines), encoding="utf-8")
    cited_ref_objs = [ref_by_id[rid] for rid in final_bib_ids]
    (out_dir / "references_clean.bib").write_text(export_bibtex(cited_ref_objs), encoding="utf-8")
    (out_dir / "references_clean.ris").write_text(export_ris(cited_ref_objs), encoding="utf-8")

    # Dedup report
    (out_dir / "dedup_and_merge_report.json").write_text(json.dumps(deduped, ensure_ascii=False, indent=2), encoding="utf-8")
    dedup_md = [
        "# 文献去重与防误合并审计报告",
        "",
        f"- 原始条目数：{deduped.get('raw_count', 0)} → 去重后规范条目数：{deduped.get('deduplicated_count', 0)}（归并组数：{deduped.get('merged_duplicate_groups', 0)}）",
        f"- 防误合并保护对数（`kept_separate_audit`）：{len(deduped.get('kept_separate_audit', []))} | 字段冲突数：{len(deduped.get('field_conflicts', []))}",
        "",
        "## 已归并重复组",
        "",
    ]
    for r in deduped_refs_list:
        if len(r.get("merged_raw_ids", [])) > 1:
            dedup_md.append(f"- `{r['ref_id']}`（主记录 `{r['canonical_raw_id']}`）合并 `{r['merged_raw_ids']}`：{r['title']} | 依据：`{r.get('merge_rationale', [])}`")
    dedup_md.extend(["", "## 防误合并保留对（严禁合并）", ""])
    for ks in deduped.get("kept_separate_audit", []):
        dedup_md.append(f"- `{ks['raw_id_a']}` vs `{ks['raw_id_b']}`：原因 `{ks['guard_reason']}`（标题相似度 `{ks['title_similarity']}`）")
    (out_dir / "dedup_and_merge_report.md").write_text("\n".join(dedup_md) + "\n", encoding="utf-8")

    # Citation Audit Report
    hard_errors = [i for i in issues if i["severity"] == "ERROR"]
    warnings = [i for i in issues if i["severity"] == "WARNING"]
    audit_report = {
        "case_id": parsed.get("case_id", "local-citation-case"),
        "target_style": style_name,
        "passed_all_hard_gates": len(hard_errors) == 0,
        "hard_error_count": len(hard_errors),
        "warning_count": len(warnings),
        "old_to_new_map": old_to_new_map,
        "cited_count": len(final_bib_ids),
        "uncited_library_entries": [
            {"ref_id": rid, "title": ref_by_id[rid].get("title", ""), "year": ref_by_id[rid].get("year", "")}
            for rid in uncited_ids
        ],
        "claim_alignments": list(align_map.values()),
        "issues": issues,
        "human_review_items": human_review,
    }
    (out_dir / "citation_audit_report.json").write_text(json.dumps(audit_report, ensure_ascii=False, indent=2), encoding="utf-8")

    audit_md = [
        "# 引用双向同步与 6 道门禁核验报告",
        "",
        f"- 目标规范：`{style_cfg.get('label', style_name)}` | 硬门禁全通过：`{audit_report['passed_all_hard_gates']}`",
        f"- 已引用文献数：{len(final_bib_ids)} | 文献库未引用条目：{len(uncited_ids)} | 硬错误：{len(hard_errors)} | 警告：{len(warnings)}",
        "",
        "## 旧→新引用编号映射",
        "",
        "| 句号 | 动作 | 原引用标记 | 新引用标记 |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for m in old_to_new_map:
        audit_md.append(f"| `{m['sentence_id']}` | `{m['action']}` | `{', '.join(m['old_markers'])}` | `{', '.join(m['new_markers'])}` |")
    audit_md.extend(["", "## 论断—文献逐句匹配核验", "", "| 句号 | 文献 ID | 匹配状态 | 依据 |", "| :--- | :--- | :--- | :--- |"])
    for al in align_map.values():
        audit_md.append(f"| `{al['sentence_id']}` | `{al['ref_id']}` | `{al['alignment_status']}` | {al.get('evidence_basis', '').replace('|', '\\|')} |")
    (out_dir / "citation_audit_report.md").write_text("\n".join(audit_md) + "\n", encoding="utf-8")

    deliverables_map: Dict[str, str] = {
        "manuscript_updated": primary_manuscript_file,
        "manuscript_md": "manuscript_updated.md",
        "references_formatted": "references_formatted.md",
        "references_bib": "references_clean.bib",
        "references_ris": "references_clean.ris",
        "dedup_report_json": "dedup_and_merge_report.json",
        "dedup_report_md": "dedup_and_merge_report.md",
        "citation_audit_json": "citation_audit_report.json",
        "citation_audit_md": "citation_audit_report.md",
    }
    if manuscript_tex_name:
        deliverables_map["manuscript_tex"] = manuscript_tex_name
    if manuscript_docx_name:
        deliverables_map["manuscript_docx"] = manuscript_docx_name
    deliverables_map.update(office_previews)

    uncertainty = list(parsed.get("warnings", [])) + list(plan.get("uncertainty", []))
    base_payload = {
        "case_id": parsed.get("case_id", "local-citation-case"),
        "status": "completed" if len(hard_errors) == 0 else "partial",
        "target_style": style_name,
        "deliverables": deliverables_map,
        "summary_metrics": {
            "raw_library_entries": deduped.get("raw_count", 0),
            "deduplicated_library_entries": deduped.get("deduplicated_count", 0),
            "merged_duplicate_groups": deduped.get("merged_duplicate_groups", 0),
            "kept_separate_guarded_pairs": len(deduped.get("kept_separate_audit", [])),
            "cited_reference_count": len(final_bib_ids),
            "uncited_library_count": len(uncited_ids),
            "hard_gate_errors": len(hard_errors),
            "warnings": len(warnings),
        },
        "sources": parsed.get("sources", []),
        "old_to_new_map": old_to_new_map,
        "cited_references": formatted_bib_entries,
        "uncited_library_entries": audit_report["uncited_library_entries"],
        "claim_alignments": list(align_map.values()),
        "change_records": change_records,
        "human_review_items": human_review,
        "uncertainty": uncertainty,
    }

    result_payload = bind_output_contract(
        output_contract=parsed.get("output_contract", {}),
        case_meta=parsed.get("case_metadata", {}),
        plan_custom=plan.get("custom_contract_fields", {}),
        base_payload=base_payload,
        out_dir=out_dir,
        primary_manuscript_file=primary_manuscript_file,
        manuscript_full_text=manuscript_full,
        formatted_bib_entries=formatted_bib_entries,
        deduped=deduped,
        audit_report=audit_report,
    )
    (out_dir / "result.json").write_text(json.dumps(result_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": result_payload["status"],
        "case_id": result_payload["case_id"],
        "target_style": style_name,
        "cited_count": len(final_bib_ids),
        "hard_gate_errors": len(hard_errors),
        "warnings": len(warnings),
        "out_dir": str(out_dir),
    }, ensure_ascii=False))
    if args.strict and hard_errors:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
