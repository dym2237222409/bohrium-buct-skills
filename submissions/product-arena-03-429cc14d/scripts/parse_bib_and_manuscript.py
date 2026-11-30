#!/usr/bin/env python3
"""
parse_bib_and_manuscript.py — Universal manuscript & multi-format bibliography parser
(BibTeX, RIS, EndNote .enw & XML, CNKI export, PubMed .nbib/MEDLINE, CSV/TSV,
JSON/JSONL, reference full-text PDFs, embedded manuscript bibliographies, and
lossless Markdown/LaTeX/DOCX/PDF manuscripts) for scipdf-citation-manager.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

RE_DOI = re.compile(r"(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
RE_ARXIV = re.compile(r"(?:arXiv[:\s\/]*)(\d{4}\.\d{4,5}(?:v\d+)?)", re.IGNORECASE)
RE_BRACKET_CITE = re.compile(r"\^?\[\s*\d+(?:\s*[-–—,]\s*\d+)*\s*\]")
RE_SUP_CITE = re.compile(r"<sup>\s*\d+(?:\s*[-–—,]\s*\d+)*\s*</sup>", re.IGNORECASE)
RE_FOOTNOTE_CITE = re.compile(r"\[\^[A-Za-z0-9_\-]+\](?!:)")
RE_LATEX_CITE = re.compile(
    r"\\(?:cite|citep|citet|parencite|textcite|autocite|nocite|textsuperscript)(?:\[[^\]]*\])*\{[^}]+\}"
)
RE_AUTHORYEAR_CITE = re.compile(
    r"\((?:[A-Z\u4e00-\u9fff][A-Za-z\u4e00-\u9fff\-']+(?:\s*(?:and|&|和)\s*[A-Z\u4e00-\u9fff][A-Za-z\u4e00-\u9fff\-']+|\s*(?:et\s+al\.?|等))?[,，\s]\s*(?:19|20)\d{2}[a-z]?(?:\s*[;；]\s*)?)+\)"
)
RE_CAPTION = re.compile(r"^(?:Fig(?:ure|\.)?|Table|Tab\.|图|表)\s*\d+", re.IGNORECASE)
RE_CJK = re.compile(r"[\u4e00-\u9fff]")

MANUSCRIPT_KEYS = (
    "manuscript",
    "manuscript_path",
    "manuscript_file",
    "draft",
    "draft_path",
    "document",
    "document_path",
    "paper",
    "article_text",
)
BIB_KEYS = (
    "bibliography",
    "bibliography_path",
    "references",
    "references_path",
    "bib_files",
    "bib",
    "library",
    "ref_library",
    "literature",
)
GENERIC_KEYS = ("files", "inputs", "materials", "artifacts", "attachments")

UNAMBIGUOUS_BIB_EXTS = {".bib", ".ris", ".enw", ".nbib", ".medline", ".ciw", ".jsonl", ".csv", ".tsv", ".xml", ".bbl"}
SCHEMA_META_KEYS = {"$schema", "$id", "$defs", "definitions", "title", "description", "type", "properties", "required", "additionalProperties"}


def is_safe_path_candidate(s: Any) -> bool:
    if not isinstance(s, str):
        return False
    st = s.strip()
    if not st or len(st) >= 240 or "\n" in st or "\r" in st:
        return False
    if st.startswith(("{", "[", "@", "#", "%0", "TY  -", "PMID-")):
        return False
    return True


def safe_resolve_path(raw: str, base: Path) -> Optional[Path]:
    if not is_safe_path_candidate(raw):
        return None
    try:
        p = Path(raw.strip())
        cand = p if p.is_absolute() else (base / p)
        if cand.exists():
            return cand
    except OSError:
        return None
    return None


def read_text_safe(path: Path) -> Tuple[str, List[str]]:
    warns: List[str] = []
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            if enc not in ("utf-8-sig", "utf-8"):
                warns.append(f"Decoded {path.name} using fallback encoding {enc}.")
            return text, warns
        except UnicodeDecodeError:
            continue
    warns.append(f"Encoding errors detected in {path.name}.")
    return raw.decode("utf-8", errors="replace"), warns


def read_pdf_text(path: Path) -> Tuple[str, Dict[str, str], List[str]]:
    warns: List[str] = []
    meta: Dict[str, str] = {}
    # 1. Try PyMuPDF (fitz)
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(path))
        md = doc.metadata or {}
        meta = {k: str(v or "").strip() for k, v in md.items()}
        pages = [page.get_text("text") for page in doc]
        doc.close()
        return "\n\n".join(pages), meta, warns
    except Exception:
        pass
    # 2. Try pypdf / PyPDF2
    for mod_name in ("pypdf", "PyPDF2"):
        try:
            mod = __import__(mod_name)
            reader = mod.PdfReader(str(path))
            if reader.metadata:
                for k, v in reader.metadata.items():
                    meta[str(k).lstrip("/").lower()] = str(v or "").strip()
            pages = [(pg.extract_text() or "") for pg in reader.pages]
            return "\n\n".join(pages), meta, warns
        except Exception:
            continue
    # 3. Try pdftotext CLI
    try:
        proc = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", str(path), "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout, meta, warns
    except Exception:
        pass
    warns.append(f"Unable to extract text from PDF '{path.name}' (no fitz/pypdf/pdftotext available or encrypted PDF).")
    return "", meta, warns


def _extract_docx_para_text(p_elem: ET.Element, ns: Dict[str, str]) -> str:
    parts: List[str] = []
    # Check paragraph style for Heading
    heading_prefix = ""
    ppr = p_elem.find("w:pPr", ns)
    if ppr is not None:
        pstyle = ppr.find("w:pStyle", ns)
        if pstyle is not None:
            val = pstyle.attrib.get(f"{{{ns['w']}}}val", "")
            m_h = re.match(r"^Heading(\d)$", val, re.IGNORECASE)
            if m_h:
                lvl = max(1, min(6, int(m_h.group(1))))
                heading_prefix = "#" * lvl + " "
            elif val.lower() == "title":
                heading_prefix = "# "
        numpr = ppr.find("w:numPr", ns)
        if numpr is not None and not heading_prefix:
            heading_prefix = "- "

    for child in p_elem:
        tag = child.tag.split("}")[-1]
        if tag == "r":
            rpr = child.find("w:rPr", ns)
            is_sup = False
            if rpr is not None:
                va = rpr.find("w:vertAlign", ns)
                if va is not None and va.attrib.get(f"{{{ns['w']}}}val") == "superscript":
                    is_sup = True
            fn_ref = child.find("w:footnoteReference", ns)
            if fn_ref is not None:
                fid = fn_ref.attrib.get(f"{{{ns['w']}}}id", "")
                if fid and fid not in ("0", "-1"):
                    parts.append(f"[^{fid}]")
                    continue
            t_str = "".join(t.text for t in child.findall(".//w:t", ns) if t.text)
            if is_sup and t_str.strip():
                ts = t_str.strip()
                if re.match(r"^\d+(?:\s*[-–—,]\s*\d+)*$", ts):
                    parts.append(f"^[{ts}]")
                elif ts.startswith("[") and ts.endswith("]"):
                    parts.append(f"^{ts}")
                else:
                    parts.append(t_str)
            else:
                parts.append(t_str)
        elif tag == "hyperlink":
            parts.append("".join(t.text for t in child.findall(".//w:t", ns) if t.text))
    line = "".join(parts).strip()
    if not line:
        return ""
    if heading_prefix and not line.startswith(("#", "- ", "* ")):
        return heading_prefix + line
    return line


def read_docx_text(path: Path) -> Tuple[str, List[str]]:
    warns: List[str] = []
    blocks: List[str] = []
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
            fn_bytes = zf.read("word/footnotes.xml") if "word/footnotes.xml" in zf.namelist() else None
        root = ET.fromstring(xml_bytes)
        body = root.find("w:body", ns)
        elems = list(body) if body is not None else root.findall(".//w:p", ns)
        for elem in elems:
            tag = elem.tag.split("}")[-1]
            if tag == "p":
                line = _extract_docx_para_text(elem, ns)
                if line:
                    blocks.append(line)
            elif tag == "tbl":
                table_lines: List[str] = []
                rows = elem.findall(".//w:tr", ns)
                for r_idx, tr in enumerate(rows):
                    cells: List[str] = []
                    for tc in tr.findall("./w:tc", ns):
                        cell_paras = [_extract_docx_para_text(p, ns) for p in tc.findall(".//w:p", ns)]
                        cell_txt = " ".join(cp.lstrip("# ").strip() for cp in cell_paras if cp).replace("|", "\\|")
                        cells.append(cell_txt)
                    if cells:
                        table_lines.append("| " + " | ".join(cells) + " |")
                        if r_idx == 0:
                            table_lines.append("| " + " | ".join("---" for _ in cells) + " |")
                if table_lines:
                    blocks.append("\n".join(table_lines))
        if fn_bytes:
            fn_root = ET.fromstring(fn_bytes)
            for fn in fn_root.findall(".//w:footnote", ns):
                fid = fn.attrib.get(f"{{{ns['w']}}}id", "")
                ftype = fn.attrib.get(f"{{{ns['w']}}}type", "")
                if ftype in ("separator", "continuationSeparator") or fid in ("0", "-1", ""):
                    continue
                fn_txt = " ".join(
                    "".join(t.text for t in p.findall(".//w:t", ns) if t.text).strip()
                    for p in fn.findall(".//w:p", ns)
                ).strip()
                if fn_txt:
                    blocks.append(f"[^{fid}]: {fn_txt}")
    except Exception as exc:
        warns.append(f"Failed to read DOCX {path.name}: {exc}")
    return "\n\n".join(blocks), warns


def normalize_doi(raw: Optional[str]) -> str:
    if not raw:
        return ""
    cleaned = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw.strip(), flags=re.IGNORECASE)
    m = RE_DOI.search(cleaned)
    if not m:
        return ""
    return m.group(1).rstrip(".,;)]}>").lower()


def normalize_arxiv(raw: Optional[str]) -> str:
    if not raw:
        return ""
    m = RE_ARXIV.search(raw)
    return m.group(1).lower() if m else ""


def clean_bib_val(val: str) -> str:
    v = val.strip().rstrip(",").strip()
    while len(v) >= 2 and ((v.startswith("{") and v.endswith("}")) or (v.startswith('"') and v.endswith('"'))):
        # Only strip outer braces if they stay balanced throughout v[1:-1]
        if v.startswith("{"):
            depth = 0
            balanced = True
            for ch in v[1:-1]:
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth < 0:
                        balanced = False
                        break
            if not balanced or depth != 0:
                break
        v = v[1:-1].strip()
    v = re.sub(r"\s+", " ", v)
    return v


def split_authors(raw: str) -> List[str]:
    if not raw:
        return []
    cleaned = raw.strip()
    if re.search(r"\s+(?:and|AND)\s+", cleaned):
        parts = re.split(r"\s+(?:and|AND)\s+", cleaned)
    elif ";" in cleaned or "；" in cleaned:
        parts = re.split(r"[;；]", cleaned)
    elif "、" in cleaned:
        parts = cleaned.split("、")
    else:
        if RE_CJK.search(cleaned):
            parts = [p.strip() for p in re.split(r"[,，\s]+", cleaned) if p.strip()]
        else:
            # Check if multiple "Last, F." or "First Last" separated by commas
            comma_chunks = [c.strip() for c in cleaned.split(",") if c.strip()]
            if len(comma_chunks) >= 3 and all(" " in c for c in comma_chunks):
                parts = comma_chunks
            else:
                parts = [cleaned]
    out: List[str] = []
    for p in parts:
        tok = p.strip().strip("{}")
        if tok and tok.lower() not in ("et al.", "et al", "等", "others"):
            out.append(tok)
    return out


def build_canonical_raw_record(
    idx: int,
    source_file: str,
    source_format: str,
    cite_key: str,
    entry_type: str,
    authors: List[str],
    title: str,
    year: str,
    venue: str,
    volume: str = "",
    issue: str = "",
    pages: str = "",
    doi: str = "",
    arxiv_id: str = "",
    url: str = "",
    abstract: str = "",
    title_zh: str = "",
    title_en: str = "",
    publisher: str = "",
    booktitle: str = "",
    school: str = "",
    pmid: str = "",
    orig_number: Optional[int] = None,
    fulltext_excerpt: str = "",
    raw_text: str = "",
) -> Dict[str, Any]:
    doi_norm = normalize_doi(doi or url or raw_text)
    arxiv_norm = normalize_arxiv(arxiv_id or url or venue or raw_text)
    etype = (entry_type or "article").lower().strip()
    venue_clean = (venue or "").strip()
    if arxiv_norm and etype in ("misc", "online", "article", "unpublished", "") and (
        "arxiv" in venue_clean.lower() or "preprint" in venue_clean.lower() or not venue_clean
    ):
        etype = "preprint"

    is_zh = bool(RE_CJK.search(title or ""))
    if is_zh and not title_zh:
        title_zh = title
    if not is_zh and title and not title_en:
        title_en = title

    eff_venue = venue_clean or booktitle.strip() or publisher.strip() or school.strip()
    if not eff_venue and arxiv_norm:
        eff_venue = f"arXiv:{arxiv_norm}"

    yr_match = re.search(r"\b(19|20)\d{2}\b", str(year or ""))
    yr_str = yr_match.group(0) if yr_match else ""

    missing = []
    for fld, val in (("authors", authors), ("title", title), ("year", yr_str), ("venue", eff_venue or url)):
        if not val:
            missing.append(fld)

    rec: Dict[str, Any] = {
        "raw_id": f"RAW{idx:03d}",
        "cite_key": cite_key or f"ref_{idx:03d}",
        "source_file": source_file,
        "source_format": source_format,
        "entry_type": etype,
        "language": "zh" if is_zh else "en",
        "authors": authors,
        "title": (title or "").strip(),
        "title_zh": (title_zh or "").strip(),
        "title_en": (title_en or "").strip(),
        "year": yr_str,
        "venue": venue_clean,
        "booktitle": (booktitle or "").strip(),
        "publisher": (publisher or "").strip(),
        "school": (school or "").strip(),
        "volume": str(volume or "").strip(),
        "issue": str(issue or "").strip(),
        "pages": str(pages or "").strip().replace("--", "-").replace("–", "-"),
        "doi": doi_norm,
        "arxiv_id": arxiv_norm,
        "pmid": str(pmid or "").strip(),
        "url": str(url or "").strip(),
        "abstract": str(abstract or "").strip(),
        "fulltext_excerpt": str(fulltext_excerpt or "").strip(),
        "orig_number": orig_number,
        "missing_fields": missing,
    }
    return rec


def parse_bibtex(text: str, source_file: str, start_idx: int) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    i = 0
    n = len(text)
    idx = start_idx
    while i < n:
        at = text.find("@", i)
        if at == -1:
            break
        m = re.match(r"@([A-Za-z]+)\s*\{\s*([^,\s\}]+)\s*,", text[at:])
        if not m:
            i = at + 1
            continue
        etype = m.group(1).lower()
        key = m.group(2).strip()
        if etype in ("comment", "preamble", "string"):
            i = at + m.end()
            continue
        depth = 1
        pos = at + m.end()
        body_start = pos
        while pos < n and depth > 0:
            if text[pos] == "{":
                depth += 1
            elif text[pos] == "}":
                depth -= 1
            pos += 1
        body = text[body_start : pos - 1]
        i = pos

        fields: Dict[str, str] = {}
        f_pos = 0
        while f_pos < len(body):
            fm = re.match(r"[\s,]*([A-Za-z0-9_\-]+)\s*=\s*", body[f_pos:])
            if not fm:
                f_pos += 1
                continue
            fname = fm.group(1).lower()
            v_start = f_pos + fm.end()
            if v_start >= len(body):
                break
            ch = body[v_start]
            if ch == "{":
                d = 1
                p = v_start + 1
                while p < len(body) and d > 0:
                    if body[p] == "{":
                        d += 1
                    elif body[p] == "}":
                        d -= 1
                    p += 1
                fval = body[v_start + 1 : p - 1]
                f_pos = p
            elif ch == '"':
                p = v_start + 1
                while p < len(body):
                    if body[p] == '"' and body[p - 1] != "\\":
                        break
                    p += 1
                fval = body[v_start + 1 : p]
                f_pos = p + 1
            else:
                p = v_start
                while p < len(body) and body[p] not in ",\n\r":
                    p += 1
                fval = body[v_start:p]
                f_pos = p + 1
            fields[fname] = clean_bib_val(fval)

        idx += 1
        records.append(build_canonical_raw_record(
            idx=idx,
            source_file=source_file,
            source_format="bibtex",
            cite_key=key,
            entry_type=etype,
            authors=split_authors(fields.get("author", "")),
            title=fields.get("title", ""),
            title_zh=fields.get("title_zh", ""),
            title_en=fields.get("title_en", ""),
            year=fields.get("year") or fields.get("date") or "",
            venue=fields.get("journal") or fields.get("journaltitle") or fields.get("booktitle") or fields.get("howpublished") or "",
            booktitle=fields.get("booktitle", ""),
            publisher=fields.get("publisher") or fields.get("organization") or "",
            school=fields.get("school") or fields.get("institution") or "",
            volume=fields.get("volume", ""),
            issue=fields.get("number") or fields.get("issue") or "",
            pages=fields.get("pages", ""),
            doi=fields.get("doi", ""),
            arxiv_id=fields.get("eprint", ""),
            pmid=fields.get("pmid", ""),
            url=fields.get("url", ""),
            abstract=fields.get("abstract", ""),
            raw_text=body,
        ))
    return records


def parse_ris(text: str, source_file: str, start_idx: int) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    idx = start_idx
    cur: Dict[str, Any] = {}
    authors: List[str] = []

    def flush() -> None:
        nonlocal idx, cur, authors
        if not cur and not authors:
            return
        title = cur.get("TI") or cur.get("T1") or cur.get("CT") or ""
        if not title and not authors:
            cur = {}
            authors = []
            return
        idx += 1
        ty_map = {
            "JOUR": "article",
            "JFULL": "article",
            "CONF": "inproceedings",
            "CPAPER": "inproceedings",
            "BOOK": "book",
            "CHAP": "incollection",
            "THES": "phdthesis",
            "RPRT": "techreport",
            "PAT": "patent",
            "STAND": "standard",
            "ELEC": "online",
            "WEB": "online",
            "GEN": "misc",
            "UNPB": "preprint",
        }
        etype = ty_map.get(cur.get("TY", "JOUR").upper(), "article")
        records.append(build_canonical_raw_record(
            idx=idx,
            source_file=source_file,
            source_format="ris",
            cite_key=cur.get("ID") or cur.get("AN") or f"ris_{idx:03d}",
            entry_type=etype,
            authors=authors,
            title=title,
            year=cur.get("PY") or cur.get("Y1") or cur.get("DA") or "",
            venue=cur.get("JO") or cur.get("JF") or cur.get("T2") or cur.get("JA") or "",
            booktitle=cur.get("T2") if etype == "inproceedings" else "",
            publisher=cur.get("PB", ""),
            volume=cur.get("VL", ""),
            issue=cur.get("IS", ""),
            pages=f"{cur.get('SP', '')}-{cur.get('EP', '')}".strip("-") if cur.get("SP") else "",
            doi=cur.get("DO") or cur.get("M3") or "",
            url=cur.get("UR") or cur.get("L2") or "",
            abstract=cur.get("AB") or cur.get("N2") or "",
            raw_text=" ".join(f"{k}:{v}" for k, v in cur.items()),
        ))
        cur = {}
        authors = []

    last_tag = ""
    for line in text.splitlines():
        m = re.match(r"^([A-Z0-9]{2})\s*-\s*(.*)$", line.strip())
        if m:
            tag, val = m.group(1), m.group(2).strip()
            last_tag = tag
            if tag == "ER":
                flush()
                last_tag = ""
            elif tag in ("AU", "A1", "A2"):
                if val:
                    authors.append(val)
            else:
                cur[tag] = (cur[tag] + " " + val).strip() if tag in cur and tag in ("AB", "N2", "TI", "T1") else val
        elif last_tag in ("AB", "N2", "TI", "T1") and line.strip():
            cur[last_tag] = (cur.get(last_tag, "") + " " + line.strip()).strip()
    flush()
    return records


def parse_nbib_medline(text: str, source_file: str, start_idx: int) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    idx = start_idx
    blocks = re.split(r"\n\s*\n+|(?=\nPMID-\s)", text.strip())
    for blk in blocks:
        if not blk.strip():
            continue
        tags: Dict[str, List[str]] = {}
        cur_tag = ""
        for raw_line in blk.splitlines():
            m = re.match(r"^([A-Z]{2,4})\s*-\s*(.*)$", raw_line)
            if m:
                cur_tag = m.group(1).strip()
                tags.setdefault(cur_tag, []).append(m.group(2).strip())
            elif cur_tag and raw_line.startswith("  ") and tags.get(cur_tag):
                tags[cur_tag][-1] = (tags[cur_tag][-1] + " " + raw_line.strip()).strip()
        title = " ".join(tags.get("TI", [])).strip().rstrip(".")
        orig_title = " ".join(tags.get("TT", [])).strip().strip("[]").rstrip(".")
        if not title and not orig_title:
            continue
        authors = tags.get("FAU") or tags.get("AU") or []
        pmid = (tags.get("PMID") or [""])[0]
        venue = (tags.get("JT") or tags.get("TA") or tags.get("BTI") or [""])[0]
        dp = (tags.get("DP") or tags.get("DEP") or [""])[0]
        vol = (tags.get("VI") or [""])[0]
        iss = (tags.get("IP") or [""])[0]
        pg = (tags.get("PG") or [""])[0]
        ab = " ".join(tags.get("AB", [])).strip()
        doi = ""
        for cand in (tags.get("LID", []) + tags.get("AID", [])):
            if "[doi]" in cand.lower() or "10." in cand:
                d = normalize_doi(cand)
                if d:
                    doi = d
                    break
        pt_list = " ".join(tags.get("PT", [])).lower()
        etype = "inproceedings" if "congress" in pt_list or "conference" in pt_list else "article"
        idx += 1
        records.append(build_canonical_raw_record(
            idx=idx,
            source_file=source_file,
            source_format="nbib_medline",
            cite_key=f"pmid_{pmid}" if pmid else f"nbib_{idx:03d}",
            entry_type=etype,
            authors=[a.strip() for a in authors if a.strip()],
            title=title or orig_title,
            title_en=title if not RE_CJK.search(title) else "",
            title_zh=orig_title if RE_CJK.search(orig_title) else "",
            year=dp,
            venue=venue,
            volume=vol,
            issue=iss,
            pages=pg,
            doi=doi,
            pmid=pmid,
            abstract=ab,
            raw_text=blk,
        ))
    return records


def parse_endnote_xml(text: str, source_file: str, start_idx: int) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    idx = start_idx
    try:
        root = ET.fromstring(text.strip())
    except Exception:
        return []

    def strip_ns(el: ET.Element) -> None:
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
        for ch in el:
            strip_ns(ch)

    strip_ns(root)

    def txt_of(parent: Optional[ET.Element], path: str) -> str:
        if parent is None:
            return ""
        el = parent.find(path)
        if el is None:
            return ""
        return re.sub(r"\s+", " ", "".join(el.itertext())).strip()

    rec_elems = root.findall(".//record")
    for r_el in rec_elems:
        title = txt_of(r_el, "titles/title") or txt_of(r_el, "title")
        if not title:
            continue
        authors = [
            re.sub(r"\s+", " ", "".join(a_el.itertext())).strip()
            for a_el in (r_el.findall(".//contributors/authors/author") or r_el.findall(".//authors/author"))
        ]
        authors = [a for a in authors if a]
        venue = (
            txt_of(r_el, "periodical/full-title")
            or txt_of(r_el, "titles/secondary-title")
            or txt_of(r_el, "secondary-title")
        )
        year = txt_of(r_el, "dates/year") or txt_of(r_el, "year")
        vol = txt_of(r_el, "volume")
        iss = txt_of(r_el, "number") or txt_of(r_el, "issue")
        pages = txt_of(r_el, "pages")
        doi = txt_of(r_el, "electronic-resource-num") or txt_of(r_el, "doi")
        url = txt_of(r_el, "urls/related-urls/url") or txt_of(r_el, "urls/web-urls/url") or txt_of(r_el, "url")
        abstract = txt_of(r_el, "abstract")
        publisher = txt_of(r_el, "publisher")
        rtype_el = r_el.find("ref-type")
        rtype_str = ((rtype_el.attrib.get("name", "") if rtype_el is not None else "") + " " + txt_of(r_el, "ref-type")).lower()
        etype = "article"
        if "conf" in rtype_str or "proceeding" in rtype_str:
            etype = "inproceedings"
        elif "book" in rtype_str:
            etype = "book"
        elif "thesis" in rtype_str or "dissertation" in rtype_str:
            etype = "phdthesis"
        rec_num = txt_of(r_el, "rec-number")
        idx += 1
        records.append(build_canonical_raw_record(
            idx=idx,
            source_file=source_file,
            source_format="endnote_xml",
            cite_key=f"enxml_{rec_num or idx}",
            entry_type=etype,
            authors=authors,
            title=title,
            year=year,
            venue=venue,
            publisher=publisher,
            volume=vol,
            issue=iss,
            pages=pages,
            doi=doi,
            url=url,
            abstract=abstract,
        ))
    return records


def parse_endnote_or_cnki(text: str, source_file: str, start_idx: int) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    idx = start_idx
    blocks = re.split(r"\n\s*\n+", text.strip())
    for blk in blocks:
        lines = [l.strip() for l in blk.splitlines() if l.strip()]
        if not lines:
            continue
        is_enw = any(re.match(r"^%[0A-Z]\s+", l) for l in lines)
        is_cnki = any(
            re.match(
                r"^(?:SrcDatabase|Title|Title-题名|题名|篇名|Author|Author-作者|作者|Source|Source-文献来源|文献来源|刊名|Year|Year-年|年|PubTime|DOI|RT|A1|T1)\s*[:：]",
                l,
                re.IGNORECASE,
            )
            for l in lines
        )
        if not (is_enw or is_cnki):
            continue

        authors: List[str] = []
        fields: Dict[str, str] = {}
        for l in lines:
            if is_enw and l.startswith("%") and len(l) >= 3:
                tag, val = l[:2], l[2:].strip()
                if tag == "%A":
                    authors.append(val)
                else:
                    fields[tag] = (fields[tag] + " " + val).strip() if tag in fields and tag in ("%T", "%X") else val
            else:
                m = re.match(r"^([A-Za-z0-9_\-\s\u4e00-\u9fff]+?)\s*[:：]\s*(.+)$", l)
                if m:
                    k = m.group(1).strip().lower()
                    v = m.group(2).strip()
                    if k in ("author", "authors", "author-作者", "作者", "a1", "第一责任人"):
                        authors.extend(split_authors(v))
                    else:
                        fields[k] = v

        title = (
            fields.get("%T")
            or fields.get("title")
            or fields.get("title-题名")
            or fields.get("题名")
            or fields.get("篇名")
            or fields.get("t1")
            or ""
        )
        if not title:
            continue
        idx += 1
        etype_raw = fields.get("%0") or fields.get("srcdatabase") or fields.get("srcdatabase-来源库") or fields.get("rt") or "article"
        erl = etype_raw.lower()
        if any(k in erl for k in ("thesis", "dissertation", "博士", "硕士", "学位")):
            etype = "phdthesis"
        elif any(k in erl for k in ("conf", "proceeding", "会议")):
            etype = "inproceedings"
        elif any(k in erl for k in ("book", "图书", "专著")):
            etype = "book"
        else:
            etype = "article"

        records.append(build_canonical_raw_record(
            idx=idx,
            source_file=source_file,
            source_format="endnote" if is_enw else "cnki",
            cite_key=fields.get("%F") or f"{'enw' if is_enw else 'cnki'}_{idx:03d}",
            entry_type=etype,
            authors=authors,
            title=title,
            title_en=fields.get("title_en") or fields.get("english title") or fields.get("英文题名") or fields.get("%O") or "",
            title_zh=fields.get("title_zh") or (title if RE_CJK.search(title) else ""),
            year=fields.get("%D") or fields.get("year") or fields.get("year-年") or fields.get("年") or fields.get("pubtime") or fields.get("yr") or "",
            venue=fields.get("%J") or fields.get("%B") or fields.get("source") or fields.get("source-文献来源") or fields.get("文献来源") or fields.get("刊名") or fields.get("journal") or fields.get("jf") or "",
            publisher=fields.get("%I") or fields.get("publisher") or fields.get("出版社") or "",
            school=fields.get("学位授予单位") or fields.get("school") or "",
            volume=fields.get("%V") or fields.get("volume") or fields.get("卷") or fields.get("vo") or "",
            issue=fields.get("%N") or fields.get("issue") or fields.get("period") or fields.get("期") or fields.get("is") or "",
            pages=fields.get("%P") or fields.get("pages") or fields.get("page") or fields.get("页码") or fields.get("op") or "",
            doi=fields.get("%R") or fields.get("doi") or "",
            url=fields.get("%U") or fields.get("url") or "",
            abstract=fields.get("%X") or fields.get("summary") or fields.get("summary-摘要") or fields.get("abstract") or fields.get("摘要") or fields.get("ab") or "",
            raw_text=blk,
        ))
    return records


def parse_json_refs(data: Any, source_file: str, start_idx: int) -> List[Dict[str, Any]]:
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("references") or data.get("items") or data.get("library") or data.get("entries") or data.get("papers") or []
    else:
        return []
    if not isinstance(items, list):
        return []
    records: List[Dict[str, Any]] = []
    idx = start_idx
    for obj in items:
        if not isinstance(obj, dict):
            continue
        title = obj.get("title") or obj.get("title_en") or obj.get("title_zh") or ""
        if not title:
            continue
        raw_auth = obj.get("authors") or obj.get("author") or []
        authors: List[str] = []
        if isinstance(raw_auth, str):
            authors = split_authors(raw_auth)
        elif isinstance(raw_auth, list):
            for a in raw_auth:
                if isinstance(a, str):
                    authors.append(a.strip())
                elif isinstance(a, dict):
                    name = a.get("literal") or a.get("name") or f"{a.get('family', '')}, {a.get('given', '')}".strip(", ")
                    if name:
                        authors.append(name)
        year = obj.get("year") or obj.get("pub_year") or ""
        if not year and isinstance(obj.get("issued"), dict):
            dp = obj["issued"].get("date-parts")
            if isinstance(dp, list) and dp and isinstance(dp[0], list) and dp[0]:
                year = str(dp[0][0])
        orig_num = obj.get("orig_number") or obj.get("number") if isinstance(obj.get("orig_number"), int) else None
        idx += 1
        records.append(build_canonical_raw_record(
            idx=idx,
            source_file=source_file,
            source_format="json",
            cite_key=str(obj.get("id") or obj.get("cite_key") or obj.get("key") or f"json_{idx:03d}"),
            entry_type=str(obj.get("type") or obj.get("entry_type") or "article").replace("article-journal", "article").replace("paper-conference", "inproceedings"),
            authors=authors,
            title=str(title),
            title_zh=str(obj.get("title_zh") or ""),
            title_en=str(obj.get("title_en") or ""),
            year=str(year),
            venue=str(obj.get("venue") or obj.get("container-title") or obj.get("journal") or obj.get("booktitle") or ""),
            booktitle=str(obj.get("booktitle") or ""),
            publisher=str(obj.get("publisher") or ""),
            school=str(obj.get("school") or obj.get("institution") or ""),
            volume=str(obj.get("volume") or ""),
            issue=str(obj.get("issue") or obj.get("number") or ""),
            pages=str(obj.get("pages") or obj.get("page") or ""),
            doi=str(obj.get("doi") or obj.get("DOI") or ""),
            arxiv_id=str(obj.get("arxiv_id") or obj.get("arxiv") or ""),
            pmid=str(obj.get("pmid") or obj.get("PMID") or ""),
            url=str(obj.get("url") or obj.get("URL") or ""),
            abstract=str(obj.get("abstract") or obj.get("summary") or ""),
            orig_number=orig_num,
            raw_text=json.dumps(obj, ensure_ascii=False),
        ))
    return records


def parse_jsonl_refs(text: str, source_file: str, start_idx: int) -> List[Dict[str, Any]]:
    objs: List[Dict[str, Any]] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                objs.append(obj)
        except Exception:
            continue
    return parse_json_refs(objs, source_file, start_idx)


def parse_csv_tsv_refs(text: str, source_file: str, start_idx: int, delimiter: str = ",") -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    idx = start_idx
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter)
    for row in reader:
        norm = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items() if k is not None}
        title = norm.get("title") or norm.get("题名") or norm.get("篇名") or norm.get("paper_title") or norm.get("article_title") or ""
        if not title:
            continue
        raw_auth = norm.get("authors") or norm.get("author") or norm.get("作者") or ""
        year = norm.get("year") or norm.get("pub_year") or norm.get("publication_year") or norm.get("年份") or norm.get("年") or ""
        venue = norm.get("venue") or norm.get("journal") or norm.get("source") or norm.get("container_title") or norm.get("booktitle") or norm.get("刊名") or norm.get("文献来源") or ""
        idx += 1
        records.append(build_canonical_raw_record(
            idx=idx,
            source_file=source_file,
            source_format="tsv" if delimiter == "\t" else "csv",
            cite_key=norm.get("cite_key") or norm.get("id") or norm.get("key") or f"csv_{idx:03d}",
            entry_type=norm.get("type") or norm.get("entry_type") or "article",
            authors=split_authors(raw_auth),
            title=title,
            title_zh=norm.get("title_zh") or "",
            title_en=norm.get("title_en") or "",
            year=year,
            venue=venue,
            booktitle=norm.get("booktitle") or "",
            publisher=norm.get("publisher") or norm.get("出版社") or "",
            volume=norm.get("volume") or norm.get("卷") or "",
            issue=norm.get("issue") or norm.get("number") or norm.get("期") or "",
            pages=norm.get("pages") or norm.get("page") or norm.get("页码") or "",
            doi=norm.get("doi") or "",
            arxiv_id=norm.get("arxiv_id") or norm.get("arxiv") or "",
            pmid=norm.get("pmid") or "",
            url=norm.get("url") or norm.get("link") or "",
            abstract=norm.get("abstract") or norm.get("summary") or norm.get("摘要") or "",
            raw_text=json.dumps(norm, ensure_ascii=False),
        ))
    return records


def _parse_single_plaintext_entry(
    body: str,
    idx: int,
    source_file: str,
    source_format: str,
    cite_key: str,
    orig_number: Optional[int],
) -> Dict[str, Any]:
    clean_body = re.sub(r"\s+", " ", body).strip()
    doi = normalize_doi(clean_body)
    arxiv = normalize_arxiv(clean_body)
    url_m = re.search(r"(https?://[^\s,;]+)", clean_body)
    url = url_m.group(1).rstrip(".)]") if url_m else ""

    etype = "article"
    if "[C]" in clean_body or "//" in clean_body:
        etype = "inproceedings"
    elif "[M]" in clean_body:
        etype = "book"
    elif "[D]" in clean_body:
        etype = "phdthesis"
    elif "[EB/OL]" in clean_body or (arxiv and "arxiv" in clean_body.lower()):
        etype = "preprint"

    # Strip trailing DOI/URL for cleaner author/title/venue splitting
    core = re.sub(r"\s*(?:DOI[:\s]*|doi[:\s]*|https?://(?:dx\.)?doi\.org/)10\.\d{4,9}/[^\s]+", "", clean_body)
    core = re.sub(r"\s*https?://[^\s]+", "", core).strip()

    # Check APA style: Authors (2023a). Title. Venue, Vol(Iss), Pages.
    m_apa = re.match(r"^(.+?)\s*\(((?:19|20)\d{2})[a-z]?\)\.\s*(.+?)\.\s*(.+)$", core)
    # Check IEEE style: Authors, "Title," Venue, ...
    m_ieee = re.match(r'^(.+?),\s*["“](.+?)["”],?\s*(.+)$', core)

    vol = ""
    iss = ""
    pages = ""
    if m_apa:
        authors = split_authors(m_apa.group(1).replace(" & ", " and "))
        year = m_apa.group(2)
        title = re.sub(r"\[[A-Z/]+\]$", "", m_apa.group(3)).strip().strip("*")
        rest = m_apa.group(4).strip().rstrip(".")
        venue = rest.split(",")[0].strip().strip("*")
    elif m_ieee:
        authors = split_authors(m_ieee.group(1))
        title = m_ieee.group(2).strip().rstrip(",")
        rest = m_ieee.group(3)
        ym = re.search(r"\b((?:19|20)\d{2})\b", rest)
        year = ym.group(1) if ym else ""
        venue = rest.split(",")[0].strip().strip("*")
    else:
        ym = re.search(r"\b((?:19|20)\d{2})\b", core)
        year = ym.group(1) if ym else ""
        parts = [p.strip() for p in re.split(r"\.\s+|。", core) if p.strip()]
        if len(parts) >= 2:
            auth_raw = re.sub(r",\s*(?:19|20)\d{2}[a-z]?$", "", parts[0]).strip()
            authors = split_authors(auth_raw)
            t_seg = parts[1]
            if "//" in t_seg:
                t_part, b_part = t_seg.split("//", 1)
                title = re.sub(r"\[[A-Z/]+\]$", "", t_part).strip()
                venue = b_part.split(",")[0].strip()
            else:
                title = re.sub(r"\[[A-Z/]+\]$", "", t_seg).strip()
                venue = parts[2].split(",")[0].strip().strip("*") if len(parts) >= 3 else ""
        else:
            authors = []
            title = core
            venue = ""

    m_vi = re.search(r"\b(\d+)\s*\(\s*([A-Za-z0-9\-]+)\s*\)\s*[:：,]\s*(\d+(?:\s*[-–]\s*\d+)?)", core)
    if m_vi:
        vol, iss, pages = m_vi.group(1), m_vi.group(2), m_vi.group(3)
    else:
        m_vp = re.search(r",\s*(\d+)\s*[:：]\s*(\d+(?:\s*[-–]\s*\d+)?)", core)
        if m_vp:
            vol, pages = m_vp.group(1), m_vp.group(2)
        else:
            m_pp = re.search(r"(?:pp?\.\s*|:\s*)(\d+\s*[-–]\s*\d+)", core, re.IGNORECASE)
            if m_pp:
                pages = m_pp.group(1)
            m_vol = re.search(r"vol\.\s*(\d+)", core, re.IGNORECASE)
            if m_vol:
                vol = m_vol.group(1)
            m_no = re.search(r"no\.\s*(\d+)", core, re.IGNORECASE)
            if m_no:
                iss = m_no.group(1)

    return build_canonical_raw_record(
        idx=idx,
        source_file=source_file,
        source_format=source_format,
        cite_key=cite_key,
        entry_type=etype,
        authors=authors,
        title=title,
        year=year,
        venue=venue,
        volume=vol,
        issue=iss,
        pages=pages,
        doi=doi,
        arxiv_id=arxiv,
        url=url,
        orig_number=orig_number,
        raw_text=clean_body,
    )


def parse_plaintext_refs(text: str, source_file: str, start_idx: int, source_format: str = "plaintext_list") -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    idx = start_idx

    # Handle LaTeX \bibitem{key} entries if present
    if "\\bibitem" in text:
        clean_tex = re.sub(r"\\(?:begin|end)\{thebibliography\}(?:\{[^}]*\})?", "", text)
        bibitems = list(re.finditer(r"\\bibitem(?:\[([^\]]*)\])?\{([^}]+)\}", clean_tex))
        for b_i, bm in enumerate(bibitems):
            end_pos = bibitems[b_i + 1].start() if b_i + 1 < len(bibitems) else len(clean_tex)
            key = bm.group(2).strip()
            body = clean_tex[bm.end() : end_pos].strip()
            body = re.sub(r"\\(?:newblock|emph|textit|textbf)\b", " ", body)
            body = body.replace("{", "").replace("}", "").replace("~", " ")
            idx += 1
            records.append(_parse_single_plaintext_entry(
                body=body,
                idx=idx,
                source_file=source_file,
                source_format="latex_bibitem",
                cite_key=key,
                orig_number=b_i + 1,
            ))
        if records:
            return records

    # Multi-line numbered items ([1] ..., 1. ..., (1) ...) OR unnumbered author-year lines
    items: List[Tuple[Optional[int], str]] = []
    cur_num: Optional[int] = None
    cur_lines: List[str] = []
    has_numbered = bool(re.search(r"^\s*(?:\[\d+\]|\(\d+\)|\d+\.)\s+\S", text, re.MULTILINE))

    for raw_line in text.splitlines():
        s = raw_line.strip()
        if not s:
            if not has_numbered and cur_lines:
                items.append((None, " ".join(cur_lines)))
                cur_lines = []
            continue
        if re.match(r"^(?:#{1,6}\s*)?(?:References|Bibliography|参考文献|引用文献)\s*[:：]?$", s, re.IGNORECASE):
            continue
        m_num = re.match(r"^(?:\[(\d+)\]|\((\d+)\)|(\d+)\.)\s+(.+)$", s)
        if m_num:
            if cur_lines:
                items.append((cur_num, " ".join(cur_lines)))
            num_str = m_num.group(1) or m_num.group(2) or m_num.group(3)
            cur_num = int(num_str)
            cur_lines = [m_num.group(4).strip()]
        elif has_numbered:
            if cur_lines:
                cur_lines.append(s)
        else:
            # Unnumbered author-year list: each line with a year starts a new ref if previous ended with '.'
            if cur_lines and re.search(r"\((?:19|20)\d{2}[a-z]?\)", s):
                items.append((None, " ".join(cur_lines)))
                cur_lines = [s]
            else:
                cur_lines.append(s)
    if cur_lines:
        items.append((cur_num, " ".join(cur_lines)))

    for seq_i, (orig_n, body) in enumerate(items, start=1):
        if len(body) < 12:
            continue
        idx += 1
        onum = orig_n if orig_n is not None else seq_i
        ckey = f"orig_{orig_n}" if orig_n is not None else f"ref_{idx:03d}"
        records.append(_parse_single_plaintext_entry(
            body=body,
            idx=idx,
            source_file=source_file,
            source_format=source_format,
            cite_key=ckey,
            orig_number=onum,
        ))
    return records


def parse_reference_pdf(path: Path, start_idx: int) -> Tuple[List[Dict[str, Any]], List[str]]:
    text, meta, warns = read_pdf_text(path)
    if not text.strip():
        return [], warns
    head = text[:5000]
    doi = normalize_doi(meta.get("doi") or meta.get("subject") or head)
    arxiv = normalize_arxiv(head)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    # Heuristic title: metadata title (if non-generic) or first substantive line
    meta_title = meta.get("title", "").strip()
    bad_meta = ("untitled", "microsoft word", ".doc", ".pdf", "arxiv", "manuscript")
    title = meta_title if (len(meta_title) > 10 and not any(b in meta_title.lower() for b in bad_meta)) else ""
    if not title:
        for l in lines[:12]:
            if 12 <= len(l) <= 220 and not re.match(r"^(?:doi|http|arxiv|vol\.|issn|\d{4}|page\s+\d+)", l, re.IGNORECASE):
                title = l
                break
    if not title:
        title = path.stem.replace("_", " ")

    authors = split_authors(meta.get("author", ""))
    ym = re.search(r"\b(19|20)\d{2}\b", head)
    year = ym.group(0) if ym else ""

    # Extract abstract
    m_ab = re.search(
        r"(?:^|\n)\s*(?:Abstract|ABSTRACT|摘\s*要)\s*[:：.\-—]?\s*(.+?)(?=\n\s*(?:1\.?\s+Introduction|I\.\s+INTRODUCTION|Keywords|Index Terms|关键词|1\s+引言)|\Z)",
        text[:10000],
        re.DOTALL,
    )
    abstract = re.sub(r"\s+", " ", m_ab.group(1)).strip()[:1600] if m_ab else re.sub(r"\s+", " ", text[:1200]).strip()
    # Body snippet excluding trailing References section
    body_cut = re.split(r"\n\s*(?:References|REFERENCES|Bibliography|参考文献)\s*\n", text)[0]
    excerpt = re.sub(r"\s+", " ", body_cut[:3000]).strip()

    rec = build_canonical_raw_record(
        idx=start_idx + 1,
        source_file=path.name,
        source_format="pdf_fulltext",
        cite_key=re.sub(r"[^A-Za-z0-9_]", "_", path.stem),
        entry_type="preprint" if (arxiv and not doi) else "article",
        authors=authors,
        title=title,
        year=year,
        venue="PDF Full-Text Source",
        doi=doi,
        arxiv_id=arxiv,
        abstract=abstract,
        fulltext_excerpt=excerpt,
        raw_text=head,
    )
    return [rec], warns


def split_embedded_bibliography(text: str, ext: str) -> Tuple[str, str, str]:
    """
    Detects and strips an embedded References / 参考文献 / thebibliography section
    from a manuscript so sync_format_and_verify.py never emits duplicate reference
    sections, and returns (clean_body_text, embedded_bib_text, stripped_heading).
    """
    if ext == ".tex" or "\\begin{thebibliography}" in text:
        m_bib = re.search(r"(\\begin\{thebibliography\}\{[^}]*\}.*?\\end\{thebibliography\})", text, re.DOTALL)
        if m_bib:
            bib_chunk = m_bib.group(1)
            clean_body = (text[: m_bib.start()].rstrip() + "\n\n" + text[m_bib.end() :].lstrip()).strip()
            return clean_body, bib_chunk, "\\begin{thebibliography}"

    lines = text.splitlines()
    re_bib_hd = re.compile(
        r"^(?:(#{1,6})\s*)?(?:\d+(?:\.\d+)*[.\s、]+)?(References|Bibliography|Literature Cited|Works Cited|参考文献|引用文献)\s*[:：]?\s*$",
        re.IGNORECASE,
    )
    re_next_sec = re.compile(
        r"^(?:#{1,3}\s+|\d+\.\s+)(?:Appendix|Appendices|Supplementary|Acknowledgments?|附录|致谢)\b",
        re.IGNORECASE,
    )

    bib_start_idx: Optional[int] = None
    bib_heading_str = ""
    for i in range(len(lines) - 1, -1, -1):
        st = lines[i].strip()
        m = re_bib_hd.match(st)
        if m:
            # Verify non-heading text precedes it (so a pure standalone references.md isn't treated as empty manuscript)
            preceding_nonempty = [x for x in lines[:i] if x.strip()]
            if not preceding_nonempty:
                break
            bib_start_idx = i
            bib_heading_str = st
            break

    if bib_start_idx is None:
        return text, "", ""

    # Find where bibliography ends (EOF or trailing Appendix/Acknowledgments heading)
    bib_end_idx = len(lines)
    for j in range(bib_start_idx + 1, len(lines)):
        if re_next_sec.match(lines[j].strip()):
            bib_end_idx = j
            break

    bib_lines = lines[bib_start_idx + 1 : bib_end_idx]
    non_empty_bib = [x.strip() for x in bib_lines if x.strip()]
    # Confirm lines look like references (or empty placeholder section to be populated)
    ref_like = sum(
        1
        for x in non_empty_bib
        if re.match(r"^(?:\[\d+\]|\(\d+\)|\d+\.)", x) or re.search(r"\b(?:19|20)\d{2}\b", x) or "10." in x
    )
    if non_empty_bib and ref_like == 0:
        return text, "", ""

    kept_lines = lines[:bib_start_idx] + lines[bib_end_idx:]
    return "\n".join(kept_lines).rstrip(), "\n".join(bib_lines).strip(), bib_heading_str


def extract_all_markers(s: str) -> List[str]:
    return (
        RE_LATEX_CITE.findall(s)
        + RE_BRACKET_CITE.findall(s)
        + RE_SUP_CITE.findall(s)
        + RE_FOOTNOTE_CITE.findall(s)
        + RE_AUTHORYEAR_CITE.findall(s)
    )


def parse_manuscript_sentences(text: str, source_file: str, ext: str = ".md") -> Tuple[List[Dict[str, Any]], List[str]]:
    sentences: List[Dict[str, Any]] = []
    warnings: List[str] = []
    section = "Body"
    para_idx = 0
    sent_idx = 0
    para_buf: List[str] = []
    is_tex = ext == ".tex" or "\\documentclass" in text or "\\begin{document}" in text

    def append_block(
        blk_text: str,
        block_type: str,
        is_structural: bool = True,
        is_heading: bool = False,
        is_list_item: bool = False,
        scan_cites: bool = False,
        shared_pid: Optional[str] = None,
    ) -> str:
        nonlocal para_idx, sent_idx
        if shared_pid is None:
            para_idx += 1
            pid = f"P{para_idx:03d}"
        else:
            pid = shared_pid
        sent_idx += 1
        markers = extract_all_markers(blk_text) if scan_cites else []
        is_cap = bool(RE_CAPTION.match(blk_text.strip()) or "\\caption{" in blk_text)
        if is_cap and markers:
            warnings.append(
                f"Sentence S{sent_idx:03d} appears to be a caption with citation marker(s) {markers}; verify if citing figure source."
            )
        sentences.append({
            "sentence_id": f"S{sent_idx:03d}",
            "section": section,
            "paragraph_id": pid,
            "source_file": source_file,
            "block_type": block_type,
            "is_structural_block": is_structural,
            "is_heading": is_heading,
            "is_list_item": is_list_item,
            "is_caption": is_cap,
            "text": blk_text,
            "existing_citation_markers": markers,
        })
        return pid

    def flush_para() -> None:
        nonlocal para_idx, sent_idx, para_buf
        if not para_buf:
            return
        para_idx += 1
        pid = f"P{para_idx:03d}"
        joined = " ".join(x.strip() for x in para_buf if x.strip())
        parts = re.split(r"(?<=[。！？])\s*|(?<=[.!?])\s+(?=[A-Z\u4e00-\u9fff0-9\[(\"\\])", joined)
        for p in parts:
            s = p.strip()
            if not s:
                continue
            sent_idx += 1
            markers = extract_all_markers(s)
            is_cap = bool(RE_CAPTION.match(s))
            if is_cap and markers:
                warnings.append(
                    f"Sentence S{sent_idx:03d} appears to be a caption with citation marker(s) {markers}; verify if citing figure source."
                )
            sentences.append({
                "sentence_id": f"S{sent_idx:03d}",
                "section": section,
                "paragraph_id": pid,
                "source_file": source_file,
                "block_type": "prose",
                "is_structural_block": False,
                "is_heading": False,
                "is_list_item": False,
                "is_caption": is_cap,
                "text": s,
                "existing_citation_markers": markers,
            })
        para_buf = []

    raw_lines = text.splitlines()
    n_lines = len(raw_lines)
    idx = 0
    active_list_pid: Optional[str] = None

    re_tex_env_open = re.compile(
        r"^\\begin\{(table\*?|figure\*?|equation\*?|align\*?|gather\*?|multline\*?|itemize|enumerate|description|tabular\*?|algorithm\*?|lstlisting|verbatim)\}"
    )
    re_tex_cmd_line = re.compile(
        r"^\\(?:documentclass|usepackage|title|author|date|maketitle|begin\{document\}|end\{document\}|begin\{abstract\}|end\{abstract\}|bibliographystyle|bibliography|label|centering|includegraphics|newcommand|def)\b"
    )
    re_list_line = re.compile(r"^(\s*)(?:[-*+]\s+|\d+[.)]\s+|\(\d+\)\s+)\S")

    while idx < n_lines:
        raw_line = raw_lines[idx]
        st = raw_line.strip()

        # 1. Blank line
        if not st:
            flush_para()
            active_list_pid = None
            idx += 1
            continue

        # 2. Fenced code block (``` or ~~~)
        m_fence = re.match(r"^(`{3,}|~{3,})", st)
        if m_fence:
            flush_para()
            active_list_pid = None
            fence_tok = m_fence.group(1)
            code_lines = [raw_line]
            idx += 1
            while idx < n_lines:
                code_lines.append(raw_lines[idx])
                if raw_lines[idx].strip().startswith(fence_tok):
                    idx += 1
                    break
                idx += 1
            append_block("\n".join(code_lines), block_type="code_fence", is_structural=True, scan_cites=False)
            continue

        # 3. Display math block ($$ ... $$ or \[ ... \])
        if st.startswith("$$") or st.startswith("\\["):
            flush_para()
            active_list_pid = None
            close_tok = "$$" if st.startswith("$$") else "\\]"
            math_lines = [raw_line]
            if not (len(st) > len(close_tok) and st.endswith(close_tok) and st != "$$"):
                idx += 1
                while idx < n_lines:
                    math_lines.append(raw_lines[idx])
                    if raw_lines[idx].strip().endswith(close_tok):
                        idx += 1
                        break
                    idx += 1
            else:
                idx += 1
            append_block("\n".join(math_lines), block_type="display_math", is_structural=True, scan_cites=False)
            continue

        # 4. LaTeX multi-line environments (tables, figures, equations, lists)
        if is_tex:
            m_env = re_tex_env_open.match(st)
            if m_env:
                flush_para()
                active_list_pid = None
                env_name = m_env.group(1)
                end_pat = f"\\end{{{env_name}}}"
                env_lines = [raw_line]
                if end_pat not in st:
                    idx += 1
                    while idx < n_lines:
                        env_lines.append(raw_lines[idx])
                        if end_pat in raw_lines[idx]:
                            idx += 1
                            break
                        idx += 1
                else:
                    idx += 1
                scan_env_cites = env_name not in ("equation", "equation*", "align", "align*", "gather", "gather*", "lstlisting", "verbatim")
                append_block("\n".join(env_lines), block_type=f"latex_env_{env_name}", is_structural=True, scan_cites=scan_env_cites)
                continue

            if st.startswith("%") or re_tex_cmd_line.match(st):
                flush_para()
                active_list_pid = None
                append_block(raw_line, block_type="latex_command", is_structural=True, scan_cites=False)
                idx += 1
                continue

        # 5. Markdown / LaTeX Section Headings
        mh = re.match(r"^(#{1,6})\s+(.+)$", st)
        th = re.match(r"^\\(?:part|chapter|section|subsection|subsubsection|paragraph)\*?\{(.+)\}\s*$", st)
        if mh or th:
            flush_para()
            active_list_pid = None
            section = (mh.group(2) if mh else th.group(1)).strip()
            append_block(st, block_type="heading", is_structural=True, is_heading=True, scan_cites=True)
            idx += 1
            continue

        # 6. Markdown Table (| ... |)
        if st.startswith("|") and ("|" in st[1:]):
            flush_para()
            active_list_pid = None
            tbl_lines = [raw_line.rstrip()]
            idx += 1
            while idx < n_lines and raw_lines[idx].strip().startswith("|"):
                tbl_lines.append(raw_lines[idx].rstrip())
                idx += 1
            append_block("\n".join(tbl_lines), block_type="markdown_table", is_structural=True, scan_cites=True)
            continue

        # 7. Markdown Footnote definition ([^id]: ...)
        if re.match(r"^\[\^[^\]]+\]:\s+", st):
            flush_para()
            active_list_pid = None
            append_block(raw_line.rstrip(), block_type="footnote_def", is_structural=True, scan_cites=True)
            idx += 1
            continue

        # 8. Markdown Blockquote (> ...)
        if st.startswith(">"):
            flush_para()
            active_list_pid = None
            bq_lines = [raw_line.rstrip()]
            idx += 1
            while idx < n_lines and raw_lines[idx].strip().startswith(">"):
                bq_lines.append(raw_lines[idx].rstrip())
                idx += 1
            append_block("\n".join(bq_lines), block_type="blockquote", is_structural=True, scan_cites=True)
            continue

        # 9. Bullet / Numbered List items (kept as distinct list items, never space-joined!)
        if re_list_line.match(raw_line):
            flush_para()
            active_list_pid = append_block(
                raw_line.rstrip(),
                block_type="list_item",
                is_structural=False,
                is_list_item=True,
                scan_cites=True,
                shared_pid=active_list_pid,
            )
            idx += 1
            continue

        # 10. Regular prose line
        active_list_pid = None
        para_buf.append(st)
        idx += 1

    flush_para()
    return sentences, warnings


def classify_generic_file(path: Path, has_non_pdf_manuscript: bool) -> str:
    """Returns 'bibliography', 'manuscript', 'reference_pdf', or 'ignore'."""
    suf = path.suffix.lower()
    stem = path.stem.lower()
    parts_lower = {p.lower() for p in path.parts}

    if path.name.lower() in ("case.json", "task.md", "result.json"):
        return "ignore"
    if suf in UNAMBIGUOUS_BIB_EXTS:
        return "bibliography"
    if suf in (".docx", ".tex"):
        return "manuscript"
    if suf == ".pdf":
        if parts_lower & {"papers", "refs", "references", "literature", "bib", "library", "citations"}:
            return "reference_pdf"
        if has_non_pdf_manuscript or re.match(r"^(?:ref|paper|lit|source|cite)[_\-\d]", stem):
            return "reference_pdf"
        return "manuscript"
    if suf == ".json":
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, list) and data and isinstance(data[0], dict) and ("title" in data[0] or "DOI" in data[0] or "doi" in data[0]):
                return "bibliography"
            if isinstance(data, dict):
                if any(k in data for k in ("references", "items", "library", "entries")) and "manuscript" not in data:
                    return "bibliography"
                if any(k in data for k in ("manuscript", "draft", "sections", "paragraphs")):
                    return "manuscript"
        except Exception:
            pass
        return "ignore"

    if suf in (".md", ".txt"):
        text, _ = read_text_safe(path)
        st = text.strip()
        # Check strong bibliography signatures in content first
        if (
            re.search(r"^@\w+\s*\{", st, re.MULTILINE)
            or re.search(r"^TY\s*-\s*\w+", st, re.MULTILINE)
            or re.search(r"^%[0ATJDV]\s+", st, re.MULTILINE)
            or re.search(r"^(?:SrcDatabase|Title-题名|Author-作者)\s*[:：]", st, re.MULTILINE)
            or re.search(r"^PMID-\s*\d+", st, re.MULTILINE)
        ):
            return "bibliography"
        non_empty = [l.strip() for l in st.splitlines() if l.strip()]
        headings = [l for l in non_empty if re.match(r"^#{1,4}\s+\S", l)]
        num_ref_lines = [l for l in non_empty if re.match(r"^(?:\[\d+\]|\d+\.)\s+.{15,}", l)]
        # Pure reference list file (no narrative multi-section headings, majority numbered refs)
        if non_empty and len(headings) <= 1 and len(num_ref_lines) >= max(1, int(0.6 * len(non_empty))):
            return "bibliography"
        if stem in ("refs", "references", "bibliography", "bib", "cnki", "refs_cnki", "endnote", "参考文献", "文献列表") and len(headings) <= 1:
            return "bibliography"
        return "manuscript"
    return "ignore"


def dispatch_parse_bib_text(text: str, source_name: str, suf: str, start_idx: int) -> List[Dict[str, Any]]:
    st = text.strip()
    if not st:
        return []
    if suf == ".jsonl":
        return parse_jsonl_refs(st, source_name, start_idx)
    if suf == ".csv":
        return parse_csv_tsv_refs(st, source_name, start_idx, delimiter=",")
    if suf == ".tsv":
        return parse_csv_tsv_refs(st, source_name, start_idx, delimiter="\t")
    if suf == ".xml" or st.startswith("<?xml") or "<records>" in st[:500]:
        return parse_endnote_xml(st, source_name, start_idx)
    if suf == ".bib" or re.search(r"@\w+\s*\{[^,\s]+,", st):
        return parse_bibtex(st, source_name, start_idx)
    if suf == ".ris" or re.search(r"^TY\s*-\s*[A-Z0-9]+", st, re.MULTILINE):
        return parse_ris(st, source_name, start_idx)
    if suf in (".nbib", ".medline") or re.search(r"^PMID-\s*\d+", st, re.MULTILINE) or re.search(r"^FAU\s*-\s+", st, re.MULTILINE):
        return parse_nbib_medline(st, source_name, start_idx)
    if suf == ".json":
        try:
            return parse_json_refs(json.loads(st), source_name, start_idx)
        except Exception:
            return []
    if (
        suf == ".enw"
        or re.search(r"^%[0ATJDV]\s+", st, re.MULTILINE)
        or re.search(r"^(?:SrcDatabase|Title|Title-题名|题名|篇名|Author-作者)\s*[:：]", st, re.MULTILINE)
    ):
        return parse_endnote_or_cnki(st, source_name, start_idx)
    return parse_plaintext_refs(st, source_name, start_idx)


def detect_target_style(task_text: str, case_data: Dict[str, Any], explicit_style: Optional[str]) -> Tuple[str, bool]:
    if explicit_style:
        return explicit_style, False
    for k in ("target_style", "citation_style", "style", "reference_style"):
        v = case_data.get(k)
        if isinstance(v, str) and v.strip():
            vs = v.strip().lower()
            if vs in (
                "gbt7714_numeric", "gbt7714_author_year", "apa7", "ieee", "vancouver",
                "nature", "acs", "chicago_author_year", "footnote_numeric", "latex_bibtex"
            ):
                return vs, False
    hay = (task_text + "\n" + json.dumps({k: v for k, v in case_data.items() if k not in ("manuscript", "references", "bibliography")}, ensure_ascii=False)).lower()
    if "latex_bibtex" in hay or ("bibtex" in hay and "\\cite" in hay):
        return "latex_bibtex", False
    if "footnote" in hay or "脚注引用" in hay or "脚注制" in hay or "脚注形式" in hay:
        return "footnote_numeric", False
    if "nature" in hay and ("style" in hay or "格式" in hay or "规范" in hay or "superscript" in hay):
        return "nature", False
    if re.search(r"\bacs\b", hay) and ("style" in hay or "格式" in hay or "规范" in hay or "chemical" in hay):
        return "acs", False
    if "chicago" in hay:
        return "chicago_author_year", False
    if "apa" in hay:
        return "apa7", False
    if "ieee" in hay:
        return "ieee", False
    if "vancouver" in hay or "温哥华" in hay:
        return "vancouver", False
    if ("7714" in hay or "gb/t" in hay or "国标" in hay) and ("著者" in hay or "作者-出版年" in hay or "author-year" in hay or "author_year" in hay):
        return "gbt7714_author_year", False
    if "7714" in hay or "gb/t" in hay or "顺序编码" in hay:
        return "gbt7714_numeric", False
    return "gbt7714_numeric", True


def build_safe_contract_skeleton(output_contract: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not isinstance(output_contract, dict):
        return out
    is_json_schema = (
        output_contract.get("type") == "object"
        and isinstance(output_contract.get("properties"), dict)
    ) or "$schema" in output_contract
    if is_json_schema:
        props = output_contract.get("properties", {})
        if isinstance(props, dict):
            for k in props:
                out.setdefault(k, None)
        for req_key in ("required", "required_fields"):
            req_list = output_contract.get(req_key)
            if isinstance(req_list, list):
                for k in req_list:
                    if isinstance(k, str):
                        out.setdefault(k, None)
    else:
        for k, v in output_contract.items():
            if k == "required_fields" and isinstance(v, list):
                for rk in v:
                    if isinstance(rk, str):
                        out.setdefault(rk, None)
            elif k not in SCHEMA_META_KEYS:
                out[k] = v
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="Parse manuscript & multi-format bibliography files.")
    parser.add_argument("--case", type=Path, default=None, help="Path to /input/case.json")
    parser.add_argument("--task", type=Path, default=None, help="Path to /input/task.md")
    parser.add_argument("--manuscript", type=Path, default=None, help="Direct manuscript path")
    parser.add_argument("--bib", type=Path, action="append", default=[], help="Direct bibliography file path(s)")
    parser.add_argument("--style", type=str, default=None, help="Explicit target citation style")
    parser.add_argument("--out", type=Path, required=True, help="Output parsed_case.json")
    parser.add_argument("--output-dir", type=Path, default=None, help="Optional /app/output directory for early partial result.json")
    args = parser.parse_args()

    case_data: Dict[str, Any] = {}
    if args.case and args.case.exists():
        case_data = json.loads(args.case.read_text(encoding="utf-8-sig"))
    task_text = ""
    if args.task and args.task.exists():
        task_text, _ = read_text_safe(args.task)

    manuscript_paths: List[Path] = [args.manuscript] if args.manuscript and args.manuscript.exists() else []
    inline_manuscripts: List[Tuple[str, str]] = []
    bib_paths: List[Path] = [p for p in args.bib if p.exists()]
    ref_pdf_paths: List[Path] = []
    inline_bib_texts: List[Tuple[str, str]] = []
    inline_bib_dicts: List[Tuple[str, Any]] = []

    if args.case and args.case.exists():
        base = args.case.parent

        # 1. Explicit manuscript keys (strictly separated from bibliography keys)
        for mk in MANUSCRIPT_KEYS:
            val = case_data.get(mk)
            if not val:
                continue
            if isinstance(val, str):
                rp = safe_resolve_path(val, base)
                if rp and rp.is_file():
                    if rp not in manuscript_paths:
                        manuscript_paths.append(rp)
                elif len(val.strip()) > 20 or "\n" in val:
                    inline_manuscripts.append((f"case.json#{mk}", val))
            elif isinstance(val, dict):
                if val.get("path"):
                    rp = safe_resolve_path(str(val["path"]), base)
                    if rp and rp.is_file() and rp not in manuscript_paths:
                        manuscript_paths.append(rp)
                elif val.get("content") or val.get("text"):
                    inline_manuscripts.append((f"case.json#{mk}", str(val.get("content") or val.get("text"))))
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        rp = safe_resolve_path(item, base)
                        if rp and rp.is_file() and rp not in manuscript_paths:
                            manuscript_paths.append(rp)

        # 2. Explicit bibliography keys
        for bk in BIB_KEYS:
            val = case_data.get(bk)
            if not val:
                continue
            if isinstance(val, str):
                rp = safe_resolve_path(val, base)
                if rp:
                    if rp.is_file():
                        target_list = ref_pdf_paths if rp.suffix.lower() == ".pdf" else bib_paths
                        if rp not in target_list:
                            target_list.append(rp)
                    elif rp.is_dir():
                        for sub in sorted(rp.rglob("*")):
                            if sub.is_file():
                                target_list = ref_pdf_paths if sub.suffix.lower() == ".pdf" else bib_paths
                                if sub not in target_list:
                                    target_list.append(sub)
                elif len(val.strip()) > 15:
                    inline_bib_texts.append((f"case.json#{bk}", val))
            elif isinstance(val, list):
                dict_refs = [x for x in val if isinstance(x, dict) and ("title" in x or "title_en" in x or "title_zh" in x or "doi" in x or "DOI" in x) and "path" not in x]
                if dict_refs:
                    inline_bib_dicts.append((f"case.json#{bk}", dict_refs))
                for item in val:
                    if isinstance(item, str):
                        rp = safe_resolve_path(item, base)
                        if rp and rp.is_file():
                            target_list = ref_pdf_paths if rp.suffix.lower() == ".pdf" else bib_paths
                            if rp not in target_list:
                                target_list.append(rp)
                        elif len(item.strip()) > 20 and ("\n" in item or item.lstrip().startswith(("@", "[", "1."))):
                            inline_bib_texts.append((f"case.json#{bk}", item))
                    elif isinstance(item, dict) and item.get("path"):
                        rp = safe_resolve_path(str(item["path"]), base)
                        if rp and rp.is_file():
                            target_list = ref_pdf_paths if rp.suffix.lower() == ".pdf" else bib_paths
                            if rp not in target_list:
                                target_list.append(rp)
            elif isinstance(val, dict):
                if val.get("path"):
                    rp = safe_resolve_path(str(val["path"]), base)
                    if rp and rp.is_file() and rp not in bib_paths:
                        bib_paths.append(rp)
                elif any(k in val for k in ("references", "items", "entries")):
                    inline_bib_dicts.append((f"case.json#{bk}", val))

        # 3. Generic file containers + directory discovery fallback
        generic_cands: List[Tuple[Path, Optional[str]]] = []
        for gk in GENERIC_KEYS:
            val = case_data.get(gk)
            if isinstance(val, str):
                rp = safe_resolve_path(val, base)
                if rp and rp.is_file():
                    generic_cands.append((rp, None))
            elif isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        rp = safe_resolve_path(item, base)
                        if rp and rp.is_file():
                            generic_cands.append((rp, None))
                    elif isinstance(item, dict) and item.get("path"):
                        rp = safe_resolve_path(str(item["path"]), base)
                        role_hint = str(item.get("role") or item.get("type") or "").lower() or None
                        if rp and rp.is_file():
                            generic_cands.append((rp, role_hint))

        if not generic_cands and not manuscript_paths and not inline_manuscripts and not bib_paths and not inline_bib_dicts and not inline_bib_texts:
            for p in sorted(base.rglob("*")):
                if p.is_file() and p.name.lower() not in ("case.json", "task.md", "result.json"):
                    generic_cands.append((p, None))
        else:
            # Also scan papers/ or refs/ subdirectories if present next to case.json
            for sub_dir_name in ("papers", "refs", "references", "literature", "bib"):
                sd = base / sub_dir_name
                if sd.exists() and sd.is_dir():
                    for p in sorted(sd.rglob("*")):
                        if p.is_file():
                            generic_cands.append((p, "bibliography"))

        has_non_pdf_ms = bool(manuscript_paths or inline_manuscripts) or any(
            p.suffix.lower() in (".md", ".docx", ".tex") and (rh in (None, "manuscript", "draft"))
            for p, rh in generic_cands
        )

        for p, role_hint in generic_cands:
            if p in manuscript_paths or p in bib_paths or p in ref_pdf_paths:
                continue
            if role_hint in ("manuscript", "draft", "document"):
                manuscript_paths.append(p)
            elif role_hint in ("bibliography", "references", "bib", "library", "literature"):
                if p.suffix.lower() == ".pdf":
                    ref_pdf_paths.append(p)
                else:
                    bib_paths.append(p)
            else:
                cls = classify_generic_file(p, has_non_pdf_manuscript=has_non_pdf_ms)
                if cls == "manuscript":
                    manuscript_paths.append(p)
                elif cls == "bibliography":
                    bib_paths.append(p)
                elif cls == "reference_pdf":
                    ref_pdf_paths.append(p)

    all_warnings: List[str] = []
    sources: List[Dict[str, Any]] = []
    all_sentences: List[Dict[str, Any]] = []
    raw_refs: List[Dict[str, Any]] = []
    stripped_bib_headings: List[str] = []

    def process_manuscript_content(raw_text: str, label: str, ext: str) -> None:
        clean_body, embedded_bib, bib_hd = split_embedded_bibliography(raw_text, ext)
        sents, sw = parse_manuscript_sentences(clean_body, label, ext=ext)
        offset = len(all_sentences)
        for i, s in enumerate(sents, start=1):
            s["sentence_id"] = f"S{offset + i:03d}"
            all_sentences.append(s)
        all_warnings.extend(sw)
        sources.append({
            "role": "manuscript",
            "file": label,
            "format": ext.lstrip(".") or "md",
            "sentence_count": len(sents),
            "stripped_embedded_bibliography": bool(bib_hd),
        })
        if bib_hd:
            stripped_bib_headings.append(bib_hd)
            emb_refs = parse_plaintext_refs(
                embedded_bib,
                source_file=f"{label}#embedded_bibliography",
                start_idx=len(raw_refs),
                source_format="embedded_bibliography",
            )
            raw_refs.extend(emb_refs)
            sources.append({
                "role": "embedded_bibliography",
                "file": f"{label}#embedded_bibliography",
                "format": "embedded_bibliography",
                "record_count": len(emb_refs),
            })

    for mp in manuscript_paths:
        suf = mp.suffix.lower()
        if suf == ".docx":
            text, warns = read_docx_text(mp)
        elif suf == ".pdf":
            text, _, warns = read_pdf_text(mp)
        else:
            text, warns = read_text_safe(mp)
        all_warnings.extend(warns)
        process_manuscript_content(text, mp.name, suf)

    for label, text in inline_manuscripts:
        ext = ".tex" if "\\begin{document}" in text else ".md"
        process_manuscript_content(text, label, ext)

    for bp in bib_paths:
        text, warns = read_text_safe(bp)
        all_warnings.extend(warns)
        suf = bp.suffix.lower()
        parsed_recs = dispatch_parse_bib_text(text, bp.name, suf, len(raw_refs))
        if not parsed_recs:
            all_warnings.append(f"No reference records extracted from {bp.name}; verify format.")
        raw_refs.extend(parsed_recs)
        sources.append({"role": "bibliography", "file": bp.name, "format": suf.lstrip("."), "record_count": len(parsed_recs)})

    for label, text in inline_bib_texts:
        parsed_recs = dispatch_parse_bib_text(text, label, ".txt", len(raw_refs))
        raw_refs.extend(parsed_recs)
        sources.append({"role": "bibliography", "file": label, "format": "inline_text", "record_count": len(parsed_recs)})

    for label, d_items in inline_bib_dicts:
        parsed_recs = parse_json_refs(d_items, label, len(raw_refs))
        raw_refs.extend(parsed_recs)
        sources.append({"role": "bibliography", "file": label, "format": "inline_json", "record_count": len(parsed_recs)})

    for rpdf in ref_pdf_paths:
        pdf_recs, warns = parse_reference_pdf(rpdf, len(raw_refs))
        all_warnings.extend(warns)
        raw_refs.extend(pdf_recs)
        sources.append({"role": "reference_fulltext_pdf", "file": rpdf.name, "format": "pdf", "record_count": len(pdf_recs)})

    target_style, style_defaulted = detect_target_style(task_text, case_data, args.style)
    if style_defaulted:
        all_warnings.append("Target citation style not explicitly specified; defaulted to 'gbt7714_numeric'.")

    output = {
        "case_id": case_data.get("case_id", "local-citation-case"),
        "output_contract": case_data.get("output_contract", {}),
        "case_metadata": {k: v for k, v in case_data.items() if k not in ("manuscript", "references", "bibliography")},
        "target_style": target_style,
        "style_was_defaulted": style_defaulted,
        "stripped_embedded_bibliography_headings": stripped_bib_headings,
        "sources": sources,
        "warnings": all_warnings,
        "manuscript_sentences": all_sentences,
        "raw_references": raw_refs,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    # Optional Step 1 early honest partial result.json
    if args.output_dir is not None:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        early_res = build_safe_contract_skeleton(case_data.get("output_contract", {}))
        early_res.update({
            "case_id": output["case_id"],
            "status": "partial",
            "stage": "parsed_inputs",
            "target_style": target_style,
            "sources": sources,
            "summary_metrics": {
                "manuscript_sentences": len(all_sentences),
                "raw_library_entries": len(raw_refs),
            },
            "uncertainty": list(all_warnings) + ["Pipeline at Step 1 (inputs parsed; deduplication and citation synchronization pending)."],
        })
        (args.output_dir / "result.json").write_text(json.dumps(early_res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(json.dumps({
        "status": "ok",
        "case_id": output["case_id"],
        "target_style": target_style,
        "manuscript_sentences": len(all_sentences),
        "raw_references": len(raw_refs),
        "stripped_embedded_bib": len(stripped_bib_headings),
        "warnings": len(all_warnings),
        "out": str(args.out),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
