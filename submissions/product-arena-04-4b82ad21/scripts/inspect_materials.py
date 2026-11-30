#!/usr/bin/env python3
"""Inspect and index input research materials and bibliographies for Introduction & Related Work writing.

Separates author materials (drafts, outlines, experimental tables/notes, inline case.json/task.md facts)
from reference literature (.bib, .ris, .enw, CNKI .txt, .nbib, .csv/.tsv, JSON/JSONL, and full-text reference PDFs).
Pure Python stdlib (with optional graceful PDF fallback if pymupdf/pypdf/pdftotext is installed).
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

TEXT_EXTS = {".md", ".txt", ".tex", ".rst", ".yaml", ".yml"}
BIB_EXTS = {".bib", ".ris", ".enw", ".nbib", ".medline"}
TABLE_EXTS = {".csv", ".tsv"}
JSON_EXTS = {".json", ".jsonl"}

REF_DIR_NAMES = {"papers", "refs", "references", "literature", "bib", "bibliography", "related_work", "citations"}
AUTHOR_HINT_WORDS = ("author", "draft", "outline", "experiment", "result", "method", "note", "our_", "manuscript", "summary", "作者", "实验", "提纲", "草稿", "结果", "方法")
REF_HINT_WORDS = ("ref", "refs", "reference", "references", "literature", "bib", "bibliography", "cnki", "endnote", "pubmed", "related", "参考文献", "文献")

JSON_SCHEMA_META_KEYS = {
    "$schema", "$id", "title", "description", "type", "properties",
    "required", "additionalProperties", "items", "defs", "$defs", "examples"
}

RE_DOI = re.compile(r"(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
RE_CJK = re.compile(r"[\u4e00-\u9fff]")


def safe_read_text(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except Exception:
            continue
    return ""


def extract_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        blocks: List[str] = []
        body = root.find("w:body", ns)
        elems = list(body) if body is not None else root.findall(".//w:p", ns)
        for elem in elems:
            tag = elem.tag.split("}")[-1]
            if tag == "p":
                line = "".join(t.text for t in elem.findall(".//w:t", ns) if t.text).strip()
                if line:
                    blocks.append(line)
            elif tag == "tbl":
                for tr in elem.findall(".//w:tr", ns):
                    cells = [
                        " ".join("".join(t.text for t in p.findall(".//w:t", ns) if t.text).strip() for p in tc.findall(".//w:p", ns)).strip()
                        for tc in tr.findall("./w:tc", ns)
                    ]
                    if any(cells):
                        blocks.append(" | ".join(cells))
        return "\n\n".join(blocks)
    except Exception:
        return ""


def extract_pdf_text(path: Path) -> Tuple[str, Dict[str, str], Optional[str]]:
    """Attempt best-effort PDF text & metadata extraction without failing if no backend exists."""
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(path))
        meta = {k: str(v or "") for k, v in (doc.metadata or {}).items()}
        pages = [page.get_text("text") for page in doc]
        doc.close()
        return "\n".join(pages), meta, None
    except Exception:
        pass
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(path))
        raw_meta = reader.metadata or {}
        meta = {str(k).lstrip("/").lower(): str(v or "") for k, v in raw_meta.items()}
        pages = [p.extract_text() or "" for p in reader.pages]
        return "\n".join(pages), meta, None
    except Exception:
        pass
    if shutil.which("pdftotext"):
        try:
            proc = subprocess.run(
                ["pdftotext", str(path), "-"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                return proc.stdout, {}, None
        except Exception:
            pass
    return "", {}, f"No PDF text extractor (pymupdf/pypdf/pdftotext) succeeded for {path.name}"


def clean_bib_val(val: str) -> str:
    v = val.strip().rstrip(",").strip()
    while len(v) >= 2 and ((v.startswith("{") and v.endswith("}")) or (v.startswith('"') and v.endswith('"'))):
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
    return re.sub(r"\s+", " ", v).strip()


def parse_bibtex(text: str, source_file: str) -> List[Dict[str, Any]]:
    """Balanced-brace BibTeX parser supporting arbitrarily nested braces like {Selective {CO$_2$} capture}."""
    entries: List[Dict[str, Any]] = []
    pos = 0
    n = len(text)
    while pos < n:
        at = text.find("@", pos)
        if at == -1:
            break
        m = re.match(r"@([A-Za-z]+)\s*\{\s*([^,\s\}]+)\s*,", text[at:])
        if not m:
            pos = at + 1
            continue
        entry_type = m.group(1).lower()
        key = m.group(2).strip()
        if entry_type in {"comment", "preamble", "string"}:
            pos = at + m.end()
            continue
        depth = 1
        cur = at + m.end()
        body_start = cur
        while cur < n and depth > 0:
            if text[cur] == "{":
                depth += 1
            elif text[cur] == "}":
                depth -= 1
            cur += 1
        body = text[body_start : cur - 1]
        pos = cur

        fields: Dict[str, str] = {}
        f_pos = 0
        while f_pos < len(body):
            fm = re.match(r"[\s,]*([A-Za-z0-9_-]+)\s*=\s*", body[f_pos:])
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
                raw_val = body[v_start + 1 : p - 1]
                f_pos = p
            elif ch == '"':
                p = v_start + 1
                while p < len(body):
                    if body[p] == '"' and body[p - 1] != "\\":
                        break
                    p += 1
                raw_val = body[v_start + 1 : p]
                f_pos = p + 1
            else:
                p = v_start
                while p < len(body) and body[p] not in ",\n\r":
                    p += 1
                raw_val = body[v_start:p]
                f_pos = p + 1
            fields[fname] = clean_bib_val(raw_val)

        venue = fields.get("journal") or fields.get("journaltitle") or fields.get("booktitle") or fields.get("publisher") or ""
        ym = re.search(r"(19|20)\d{2}", fields.get("year") or fields.get("date") or "")
        yr = ym.group(0) if ym else fields.get("year", "")
        entries.append({
            "ref_id": key,
            "entry_type": entry_type,
            "title": fields.get("title", ""),
            "authors": fields.get("author", ""),
            "year": yr,
            "venue": venue,
            "volume": fields.get("volume", ""),
            "pages": fields.get("pages", ""),
            "doi": fields.get("doi", ""),
            "abstract": fields.get("abstract", ""),
            "source_file": source_file,
            "metadata_complete": bool(fields.get("author") and yr and (venue or fields.get("title"))),
        })
    return entries


def parse_ris(text: str, source_file: str) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {}
    authors: List[str] = []
    idx = 0

    def flush() -> None:
        nonlocal idx, current, authors
        if not current and not authors:
            return
        if not current.get("title") and not authors:
            current = {}
            authors = []
            return
        idx += 1
        ref_id = current.get("ref_id") or f"ris_ref_{idx}"
        auth_str = "; ".join(authors)
        entries.append({
            "ref_id": ref_id,
            "entry_type": current.get("entry_type", "article"),
            "title": current.get("title", ""),
            "authors": auth_str,
            "year": current.get("year", ""),
            "venue": current.get("venue", ""),
            "doi": current.get("doi", ""),
            "abstract": current.get("abstract", ""),
            "source_file": source_file,
            "metadata_complete": bool(auth_str and current.get("year") and (current.get("venue") or current.get("title"))),
        })
        current = {}
        authors = []

    for line in text.splitlines():
        m = re.match(r"^([A-Z0-9]{2})\s*-\s*(.*)$", line.strip())
        if not m:
            continue
        tag, val = m.group(1), m.group(2).strip()
        if tag == "TY":
            flush()
            current = {"entry_type": val}
        elif tag in {"AU", "A1"}:
            if val:
                authors.append(val)
        elif tag in {"TI", "T1"}:
            current["title"] = val
        elif tag in {"PY", "Y1", "DA"}:
            ym = re.search(r"(19|20)\d{2}", val)
            current["year"] = ym.group(0) if ym else val
        elif tag in {"JO", "JF", "T2", "BT", "JA"}:
            current.setdefault("venue", val)
        elif tag == "DO":
            current["doi"] = val
        elif tag in {"AB", "N2"}:
            current["abstract"] = val
        elif tag == "ID":
            current["ref_id"] = val
        elif tag == "ER":
            flush()
    flush()
    return entries


def parse_enw_or_cnki(text: str, source_file: str) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    blocks = re.split(r"\n\s*\n+", text.strip())
    for idx, blk in enumerate(blocks, start=1):
        title, venue, year, doi, abstract = "", "", "", "", ""
        authors: List[str] = []
        for raw_line in blk.splitlines():
            s = raw_line.strip()
            if s.startswith("%"):
                tag, val = s[:2], s[2:].strip()
                if tag == "%T":
                    title = val
                elif tag == "%A":
                    authors.append(val)
                elif tag in ("%J", "%B"):
                    venue = venue or val
                elif tag == "%D":
                    ym = re.search(r"(19|20)\d{2}", val)
                    year = ym.group(0) if ym else val
                elif tag == "%R":
                    doi = val
                elif tag == "%X":
                    abstract = val
            elif ":" in s or "：" in s:
                k, v = re.split(r"[:：]", s, maxsplit=1)
                kl, v = k.strip().lower(), v.strip()
                if kl in ("title", "title-题名", "题名", "篇名"):
                    title = v
                elif kl in ("author", "author-作者", "作者"):
                    authors.extend([a.strip() for a in re.split(r"[;；,，]", v) if a.strip()])
                elif kl in ("source", "source-文献来源", "文献来源", "刊名", "journal"):
                    venue = v
                elif kl in ("year", "year-年", "年", "出版年"):
                    ym = re.search(r"(19|20)\d{2}", v)
                    year = ym.group(0) if ym else v
                elif kl == "doi":
                    doi = v
                elif kl in ("summary", "summary-摘要", "摘要", "abstract"):
                    abstract = v
        if title:
            auth_str = "; ".join(authors)
            entries.append({
                "ref_id": f"cnki_ref_{idx}",
                "entry_type": "article",
                "title": title,
                "authors": auth_str,
                "year": year,
                "venue": venue,
                "doi": doi,
                "abstract": abstract,
                "source_file": source_file,
                "metadata_complete": bool(auth_str and year and title),
            })
    return entries


def parse_csv_bib(text: str, source_file: str, delimiter: str = ",") -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        return []
    f_lower = {f.strip().lower(): f for f in reader.fieldnames if f}
    if not ("title" in f_lower or "题名" in f_lower or "paper_title" in f_lower):
        return []
    if not any(k in f_lower for k in ("author", "authors", "year", "doi", "venue", "journal", "作者", "年份")):
        return []
    for idx, row in enumerate(reader, start=1):
        norm = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
        title = norm.get("title") or norm.get("paper_title") or norm.get("题名") or ""
        if not title:
            continue
        authors = norm.get("authors") or norm.get("author") or norm.get("作者") or ""
        year = norm.get("year") or norm.get("年份") or ""
        venue = norm.get("venue") or norm.get("journal") or norm.get("booktitle") or norm.get("刊名") or ""
        rid = norm.get("ref_id") or norm.get("cite_key") or norm.get("id") or norm.get("key") or f"csv_ref_{idx}"
        entries.append({
            "ref_id": rid,
            "entry_type": norm.get("type") or "article",
            "title": title,
            "authors": authors,
            "year": year,
            "venue": venue,
            "doi": norm.get("doi") or "",
            "abstract": norm.get("abstract") or norm.get("摘要") or "",
            "source_file": source_file,
            "metadata_complete": bool(authors and year and title),
        })
    return entries


def extract_refs_from_json_obj(obj: Any, source_file: str) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _walk(item)
        elif isinstance(node, dict):
            keys_lower = {k.lower(): k for k in node.keys()}
            has_title = "title" in keys_lower and isinstance(node.get(keys_lower["title"]), str)
            has_bib_signal = any(k in keys_lower for k in ("author", "authors", "year", "citation_key", "bibtex_key", "ref_id", "doi", "venue", "journal"))
            # Avoid treating top-level case.json with a case 'title' as a bib entry unless it has author/doi/venue
            is_case_root = "case_id" in keys_lower or "output_contract" in keys_lower
            if has_title and has_bib_signal and not is_case_root:
                ref_id = (
                    node.get(keys_lower.get("ref_id", ""))
                    or node.get(keys_lower.get("citation_key", ""))
                    or node.get(keys_lower.get("bibtex_key", ""))
                    or node.get(keys_lower.get("id", ""))
                    or node.get(keys_lower.get("key", ""))
                )
                authors_val = node.get(keys_lower.get("authors", "")) or node.get(keys_lower.get("author", "")) or ""
                if isinstance(authors_val, list):
                    authors_val = "; ".join(str(a) for a in authors_val)
                year_val = str(node.get(keys_lower.get("year", ""), "")).strip()
                venue_val = (
                    node.get(keys_lower.get("venue", ""))
                    or node.get(keys_lower.get("journal", ""))
                    or node.get(keys_lower.get("booktitle", ""))
                    or node.get(keys_lower.get("source", ""))
                    or ""
                )
                title_val = str(node.get(keys_lower["title"], "")).strip()
                if not ref_id:
                    first_tok = re.sub(r"[^A-Za-z0-9]+", "", str(authors_val).split(",")[0].split(";")[0])[:12].lower() or "ref"
                    ref_id = f"{first_tok}{year_val or len(found) + 1}"
                found.append({
                    "ref_id": str(ref_id).strip(),
                    "entry_type": str(node.get("type", "article")),
                    "title": title_val,
                    "authors": str(authors_val).strip(),
                    "year": year_val,
                    "venue": str(venue_val).strip(),
                    "doi": str(node.get(keys_lower.get("doi", ""), "")).strip(),
                    "abstract": str(node.get(keys_lower.get("abstract", "")) or node.get(keys_lower.get("summary", "")) or "").strip(),
                    "source_file": source_file,
                    "metadata_complete": bool(authors_val and year_val and (venue_val or title_val)),
                })
            for v in node.values():
                if isinstance(v, (dict, list)):
                    _walk(v)

    _walk(obj)
    return found


def extract_reference_paper_record(text: str, meta: Dict[str, str], path: Path, rel: str, idx: int) -> Dict[str, Any]:
    """Extract bibliographic record + abstract/findings directly from a full-text reference PDF/DOCX/MD."""
    head = text[:5000]
    doi_m = RE_DOI.search(meta.get("doi", "") + " " + meta.get("subject", "") + " " + head)
    doi = doi_m.group(1).rstrip(".,;)]}") if doi_m else ""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    meta_title = (meta.get("title") or "").strip()
    bad_meta = ("untitled", "microsoft word", ".doc", ".pdf", "manuscript")
    title = meta_title if (len(meta_title) > 10 and not any(b in meta_title.lower() for b in bad_meta)) else ""
    if not title:
        for l in lines[:12]:
            clean_l = l.lstrip("# ").strip()
            if 12 <= len(clean_l) <= 220 and not re.match(r"^(?:doi|http|arxiv|vol\.|issn|\d{4}|page\s+\d+)", clean_l, re.IGNORECASE):
                title = clean_l
                break
    if not title:
        title = path.stem.replace("_", " ")

    authors = (meta.get("author") or "").strip()
    if not authors and len(lines) >= 2:
        for l in lines[1:6]:
            if l != title and 4 <= len(l) <= 140 and ("," in l or " and " in l or RE_CJK.search(l)):
                if not re.search(r"(?:university|institute|department|abstract|学院|大学|摘要)", l, re.IGNORECASE):
                    authors = l
                    break

    ym = re.search(r"\b(19|20)\d{2}\b", head + " " + path.stem)
    year = ym.group(0) if ym else ""

    m_ab = re.search(
        r"(?:^|\n)\s*(?:Abstract|ABSTRACT|摘\s*要)\s*[:：.\-—]?\s*(.+?)(?=\n\s*(?:1\.?\s+Introduction|I\.\s+INTRODUCTION|Keywords|关键词|1\s+引言)|\Z)",
        text[:10000],
        re.DOTALL,
    )
    abstract = re.sub(r"\s+", " ", m_ab.group(1)).strip()[:1500] if m_ab else re.sub(r"\s+", " ", text[:1000]).strip()
    clean_stem = re.sub(r"[^A-Za-z0-9_]+", "_", path.stem).strip("_") or f"paper_{idx}"
    return {
        "ref_id": clean_stem,
        "entry_type": "article",
        "title": title,
        "authors": authors,
        "year": year,
        "venue": "",
        "doi": doi,
        "abstract": abstract,
        "source_file": rel,
        "metadata_complete": bool(authors and year and title),
    }


def extract_inline_refs_from_text(text: str, source_file: str) -> List[Dict[str, Any]]:
    refs: List[Dict[str, Any]] = []
    for line in text.splitlines():
        m = re.match(r"^\s*(?:\[(\d{1,3}|[A-Za-z][A-Za-z0-9_.:-]{2,30})\]|(\d{1,3})\.)\s+(.{20,})$", line)
        if not m:
            continue
        rid = (m.group(1) or m.group(2) or "").strip()
        rest = m.group(3).strip()
        ym = re.search(r"\b((?:19|20)\d{2})[a-z]?\b", rest)
        year = ym.group(1) if ym else ""
        if not year and "doi" not in rest.lower() and "et al" not in rest.lower() and "[j]" not in rest.lower():
            continue
        author_part = re.split(r"\.\s+|。", rest)[0][:90].strip()
        refs.append({
            "ref_id": f"ref_{rid}" if rid.isdigit() else rid,
            "orig_number": int(rid) if rid.isdigit() else None,
            "entry_type": "article",
            "title": rest[:240],
            "authors": author_part,
            "year": year,
            "venue": "",
            "doi": "",
            "abstract": "",
            "source_file": source_file,
            "metadata_complete": bool(author_part and year),
        })
    return refs


def normalize_numeric_str(tok: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", tok.strip())


def extract_author_evidence(text: str, source_file: str) -> Dict[str, Any]:
    """Extract figures, tables, sections, equations, and ALL numeric tokens (zero truncation) from author materials."""
    tables = sorted(set(re.findall(r"(?:Table|Tab\.|表)\s*[A-Za-z]?\d+(?:\.\d+)?", text, re.IGNORECASE)))
    figures = sorted(set(re.findall(r"(?:Figure|Fig\.|图)\s*[A-Za-z]?\d+(?:\.\d+)?", text, re.IGNORECASE)))
    sections = sorted(set(re.findall(r"(?:Section|Sec\.|第)\s*\d+(?:\.\d+)?(?:\s*[节章])?", text, re.IGNORECASE)))
    raw_nums = re.findall(
        r"(?<![A-Za-z0-9_])-?\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:%|wt%|GPU|bar|MPa|kPa|K|°C|℃|h|hr|hours|ms|s|nm|μm|um|mm|cm|mL|mg|g|kg|mol|mmol|mM|eV|mV|V|mA|A|W|mW|Hz|MHz|GHz|GB|MB|x|×))?",
        text,
    )
    num_set: Set[str] = set()
    for n in raw_nums:
        ns = n.strip()
        if ns:
            num_set.add(ns)
            num_set.add(normalize_numeric_str(ns))
    return {
        "source_file": source_file,
        "tables": tables,
        "figures": figures,
        "sections": sections,
        "numeric_tokens": sorted(num_set),
        "char_count": len(text),
    }


def classify_file_role(path: Path, rel: str, case_data: Dict[str, Any]) -> str:
    """Classify a file into 'bibliography', 'reference_paper', 'author_material', or 'meta'."""
    name_l = path.name.lower()
    ext = path.suffix.lower()
    parts_l = {p.lower() for p in Path(rel).parts[:-1]}

    if name_l in ("case.json", "task.md", "result.json", "challenge.json", "corpus-manifest.json"):
        return "meta"
    if ext in BIB_EXTS:
        return "bibliography"

    # Check explicit role mapping in case.json
    raw_json_str = json.dumps({k: v for k, v in case_data.items() if k in ("bibliography", "references", "papers", "literature")}, ensure_ascii=False)
    if path.name in raw_json_str or rel in raw_json_str:
        return "reference_paper" if ext == ".pdf" else "bibliography"

    if parts_l & REF_DIR_NAMES:
        return "reference_paper" if ext in (".pdf", ".docx", ".md", ".txt") else "bibliography"

    stem_l = path.stem.lower()
    if any(w in stem_l for w in AUTHOR_HINT_WORDS):
        return "author_material"
    if any(stem_l == w or stem_l.startswith(w + "_") or stem_l.startswith(w + "-") for w in REF_HINT_WORDS):
        return "reference_paper" if ext == ".pdf" else "bibliography"
    if ext == ".pdf" and re.match(r"^(?:10\.\d{4}|paper[_\-\d]|ref[_\-\d]|\d{4}[_\-][a-z])", stem_l):
        return "reference_paper"

    return "author_material"


def extract_contract_keys(raw_contract: Any) -> Tuple[List[str], Dict[str, Any]]:
    required_keys: List[str] = []
    literal_defaults: Dict[str, Any] = {}
    if isinstance(raw_contract, list):
        required_keys = [str(k) for k in raw_contract if isinstance(k, str)]
    elif isinstance(raw_contract, dict):
        if isinstance(raw_contract.get("required_fields"), list):
            required_keys.extend(str(k) for k in raw_contract["required_fields"] if isinstance(k, str))
        is_schema = isinstance(raw_contract.get("properties"), dict) or "$schema" in raw_contract
        if is_schema:
            for k in (raw_contract.get("required") or []):
                if isinstance(k, str) and k not in required_keys:
                    required_keys.append(k)
            for k in (raw_contract.get("properties") or {}).keys():
                if isinstance(k, str) and k not in required_keys:
                    required_keys.append(k)
        else:
            for k, v in raw_contract.items():
                if k in JSON_SCHEMA_META_KEYS or k == "required_fields":
                    continue
                if k not in required_keys:
                    required_keys.append(str(k))
                literal_defaults[str(k)] = v
    return required_keys, literal_defaults


def detect_task_preferences(case_data: Dict[str, Any], task_md: str, author_texts: List[str]) -> Dict[str, Any]:
    lang = case_data.get("language") or case_data.get("target_language")
    tl = task_md.lower()
    if not lang:
        if any(k in tl for k in ("write in english", "in english", "english introduction", "用英文", "英文撰写", "英文起草")):
            lang = "en"
        elif any(k in tl for k in ("write in chinese", "in chinese", "用中文", "中文撰写", "中文起草")):
            lang = "zh"
        else:
            sample = task_md + "\n" + "\n".join(author_texts[:3])[:4000]
            zh_chars = len(RE_CJK.findall(sample))
            en_words = len(re.findall(r"\b[A-Za-z]{3,}\b", sample))
            lang = "zh" if zh_chars * 1.5 > en_words and zh_chars >= 8 else "en"

    style = case_data.get("citation_style") or case_data.get("reference_style")
    combined_directives = (json.dumps({k: v for k, v in case_data.items() if k != "output_contract"}, ensure_ascii=False) + "\n" + task_md).lower()
    if not style:
        if "\\cite" in combined_directives or "latex" in combined_directives or ".tex" in combined_directives:
            style = "latex-cite"
        elif "pandoc" in combined_directives or "[@" in combined_directives:
            style = "pandoc-key"
        elif "apa" in combined_directives or "author-year" in combined_directives or "作者-年份" in combined_directives or "著者-出版年" in combined_directives:
            style = "author-year"
        else:
            # Default to clean publication-ready sequential numeric [1], [2]
            style = "numeric"

    output_contract = case_data.get("output_contract") or {}
    req_keys, lit_defaults = extract_contract_keys(output_contract)
    return {
        "case_id": str(case_data.get("case_id") or case_data.get("id") or "unknown-case"),
        "language": lang,
        "citation_style": style,
        "output_contract": output_contract,
        "output_contract_required_keys": req_keys,
        "output_contract_literal_defaults": lit_defaults,
        "raw_case_keys": sorted(case_data.keys()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect and index inputs for Introduction & Related Work writing.")
    parser.add_argument("--input-dir", required=True, help="Directory containing case.json, task.md, and source files.")
    parser.add_argument("--out", required=True, help="Output path for material_manifest.json.")
    parser.add_argument("--early-output-dir", default=None, help="Optional /app/output directory to save an early partial result.json.")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    if not input_dir.exists():
        print(f"ERROR: input directory not found: {input_dir}", file=sys.stderr)
        return 2

    case_data: Dict[str, Any] = {}
    task_md = ""
    warnings: List[str] = []
    files_indexed: List[Dict[str, Any]] = []
    literature_by_id: Dict[str, Dict[str, Any]] = {}
    author_evidence: List[Dict[str, Any]] = []
    author_texts: List[str] = []

    case_path = input_dir / "case.json"
    if case_path.exists():
        try:
            case_data = json.loads(safe_read_text(case_path))
            # Extract inline bibliography from case.json if present
            for bk in ("bibliography", "references", "literature", "papers"):
                if bk in case_data and isinstance(case_data[bk], (list, dict)):
                    for ref in extract_refs_from_json_obj(case_data[bk], f"case.json#{bk}"):
                        literature_by_id.setdefault(ref["ref_id"], ref)
            # Extract inline author facts/numbers from case.json (excluding pure bib subtrees)
            author_case_subset = {
                k: v for k, v in case_data.items()
                if k not in ("bibliography", "references", "literature", "papers", "output_contract")
            }
            if author_case_subset:
                author_evidence.append(extract_author_evidence(json.dumps(author_case_subset, ensure_ascii=False), "case.json"))
        except Exception as exc:
            warnings.append(f"Failed to parse case.json: {exc}")
    else:
        warnings.append("case.json not found in input directory; using fallback defaults.")

    task_path = input_dir / "task.md"
    if task_path.exists():
        task_md = safe_read_text(task_path)
        if task_md.strip():
            author_evidence.append(extract_author_evidence(task_md, "task.md"))

    inline_ref_candidates: List[Dict[str, Any]] = []
    ref_paper_idx = 0

    for path in sorted(input_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(input_dir).as_posix()
        ext = path.suffix.lower()
        role = classify_file_role(path, rel, case_data)
        files_indexed.append({"path": rel, "ext": ext, "role": role, "size_bytes": path.stat().st_size})
        if role == "meta":
            continue

        if ext == ".bib":
            for ref in parse_bibtex(safe_read_text(path), rel):
                literature_by_id[ref["ref_id"]] = ref
        elif ext == ".ris":
            for ref in parse_ris(safe_read_text(path), rel):
                literature_by_id[ref["ref_id"]] = ref
        elif ext in {".enw"}:
            for ref in parse_enw_or_cnki(safe_read_text(path), rel):
                literature_by_id[ref["ref_id"]] = ref
        elif ext in {".nbib", ".medline"}:
            text = safe_read_text(path)
            # Reuse simple PMID/TI/FAU parser
            for idx_m, blk in enumerate(re.split(r"\n\s*\n+", text.strip()), start=1):
                ti = re.findall(r"^TI\s*-\s*(.+)$", blk, re.MULTILINE)
                au = re.findall(r"^(?:FAU|AU)\s*-\s*(.+)$", blk, re.MULTILINE)
                dp = re.findall(r"^DP\s*-\s*(\d{4})", blk, re.MULTILINE)
                jt = re.findall(r"^JT\s*-\s*(.+)$", blk, re.MULTILINE)
                pmid = re.findall(r"^PMID-\s*(\d+)", blk, re.MULTILINE)
                if ti:
                    rid = f"pmid_{pmid[0]}" if pmid else f"nbib_{idx_m}"
                    literature_by_id[rid] = {
                        "ref_id": rid,
                        "entry_type": "article",
                        "title": ti[0].strip(),
                        "authors": "; ".join(au),
                        "year": dp[0] if dp else "",
                        "venue": jt[0].strip() if jt else "",
                        "doi": "",
                        "abstract": "",
                        "source_file": rel,
                        "metadata_complete": bool(au and dp and ti),
                    }
        elif ext in TABLE_EXTS:
            text = safe_read_text(path)
            delim = "\t" if ext == ".tsv" else ","
            bib_rows = parse_csv_bib(text, rel, delimiter=delim)
            if bib_rows and role == "bibliography":
                for ref in bib_rows:
                    literature_by_id.setdefault(ref["ref_id"], ref)
            else:
                if bib_rows:
                    for ref in bib_rows:
                        literature_by_id.setdefault(ref["ref_id"], ref)
                author_texts.append(text)
                author_evidence.append(extract_author_evidence(text, rel))
        elif ext in JSON_EXTS:
            raw = safe_read_text(path)
            try:
                objs = [json.loads(line) for line in raw.splitlines() if line.strip()] if ext == ".jsonl" else json.loads(raw)
                extracted_refs = extract_refs_from_json_obj(objs, rel)
                for ref in extracted_refs:
                    literature_by_id.setdefault(ref["ref_id"], ref)
                if role == "author_material" or not extracted_refs:
                    author_texts.append(raw)
                    author_evidence.append(extract_author_evidence(raw, rel))
            except Exception as exc:
                warnings.append(f"Could not parse JSON file {rel}: {exc}")
        elif ext in TEXT_EXTS:
            text = safe_read_text(path)
            if re.search(r"@\w+\s*\{[^,\s]+,", text):
                for ref in parse_bibtex(text, rel):
                    literature_by_id.setdefault(ref["ref_id"], ref)
            elif re.search(r"^TY\s*-\s*[A-Z0-9]+", text, re.MULTILINE):
                for ref in parse_ris(text, rel):
                    literature_by_id.setdefault(ref["ref_id"], ref)
            elif re.search(r"^(?:SrcDatabase|Title-题名|Author-作者)\s*[:：]", text, re.MULTILINE):
                for ref in parse_enw_or_cnki(text, rel):
                    literature_by_id.setdefault(ref["ref_id"], ref)
            elif role == "bibliography":
                for ref in extract_inline_refs_from_text(text, rel):
                    literature_by_id.setdefault(ref["ref_id"], ref)
            elif role == "reference_paper":
                ref_paper_idx += 1
                rec = extract_reference_paper_record(text, {}, path, rel, ref_paper_idx)
                literature_by_id.setdefault(rec["ref_id"], rec)
            else:
                author_texts.append(text)
                author_evidence.append(extract_author_evidence(text, rel))
                inline_ref_candidates.extend(extract_inline_refs_from_text(text, rel))
        elif ext == ".docx":
            text = extract_docx_text(path)
            if text:
                if role == "reference_paper":
                    ref_paper_idx += 1
                    rec = extract_reference_paper_record(text, {}, path, rel, ref_paper_idx)
                    literature_by_id.setdefault(rec["ref_id"], rec)
                else:
                    author_texts.append(text)
                    author_evidence.append(extract_author_evidence(text, rel))
                    inline_ref_candidates.extend(extract_inline_refs_from_text(text, rel))
        elif ext == ".pdf":
            text, meta, err = extract_pdf_text(path)
            if err:
                warnings.append(err)
            if text:
                if role == "reference_paper":
                    ref_paper_idx += 1
                    rec = extract_reference_paper_record(text, meta, path, rel, ref_paper_idx)
                    literature_by_id.setdefault(rec["ref_id"], rec)
                else:
                    author_texts.append(text)
                    author_evidence.append(extract_author_evidence(text, rel))
                    inline_ref_candidates.extend(extract_inline_refs_from_text(text, rel))

    # Only fall back to inline numbered ref lines inside author drafts if no structured bibliography was found
    if not literature_by_id and inline_ref_candidates:
        for ref in inline_ref_candidates:
            literature_by_id.setdefault(ref["ref_id"], ref)

    prefs = detect_task_preferences(case_data, task_md, author_texts)
    literature_list = list(literature_by_id.values())
    if not literature_list:
        warnings.append(
            "No structured bibliography or reference entries detected in input materials. "
            "Do NOT fabricate citations; emit [CITATION_NEEDED] markers and status='partial'."
        )

    years = [int(r["year"]) for r in literature_list if re.fullmatch(r"(19|20)\d{2}", str(r.get("year", "")))]
    manifest = {
        "case_id": prefs["case_id"],
        "language": prefs["language"],
        "citation_style": prefs["citation_style"],
        "output_contract": prefs["output_contract"],
        "output_contract_required_keys": prefs["output_contract_required_keys"],
        "output_contract_literal_defaults": prefs["output_contract_literal_defaults"],
        "raw_case_keys": prefs["raw_case_keys"],
        "files_indexed": files_indexed,
        "literature_inventory": literature_list,
        "literature_stats": {
            "total_refs": len(literature_list),
            "complete_metadata_refs": sum(1 for r in literature_list if r.get("metadata_complete")),
            "min_year": min(years) if years else None,
            "max_year": max(years) if years else None,
        },
        "author_evidence_index": {
            "files": author_evidence,
            "all_tables": sorted({t for item in author_evidence for t in item["tables"]}),
            "all_figures": sorted({f for item in author_evidence for f in item["figures"]}),
            "all_numeric_tokens": sorted({n for item in author_evidence for n in item["numeric_tokens"]}),
        },
        "input_warnings": warnings,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.early_output_dir:
        early_dir = Path(args.early_output_dir)
        early_dir.mkdir(parents=True, exist_ok=True)
        early_res: Dict[str, Any] = dict(prefs["output_contract_literal_defaults"])
        early_res.update({
            "case_id": manifest["case_id"],
            "status": "partial",
            "skill_name": "scipdf-intro-related-writer",
            "manuscript": "",
            "sources": [{"source_file": f["path"], "role": f["role"]} for f in files_indexed],
            "uncertainty": [{"item": w, "category": "early_checkpoint", "action_needed": "Pending Step 2-3 compilation"} for w in (warnings or ["Materials indexed; drafting in progress."])],
            "change_records": [],
        })
        (early_dir / "result.json").write_text(json.dumps(early_res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "status": "ok",
                "case_id": manifest["case_id"],
                "language": manifest["language"],
                "citation_style": manifest["citation_style"],
                "files_indexed": len(files_indexed),
                "total_refs": len(literature_list),
                "warnings": len(warnings),
                "out": str(out_path),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
