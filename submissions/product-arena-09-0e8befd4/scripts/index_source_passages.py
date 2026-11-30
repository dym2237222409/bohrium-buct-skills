#!/usr/bin/env python3
"""
index_source_passages.py — Universal Multi-Format & Multi-Paper Passage Indexer + Claim Candidate Ranker

Indexes every source passage across JATS/JSON corpora, XML, PDF (with 2-column XY-Cut,
geometric tables, ligature healing & adaptive Tesseract OCR), DOCX, HTML, LaTeX, and Markdown:
1. Strictly isolates per-paper metadata (source_id, doi, title, authors, year, sha256, license)
   reconciling corpus-manifest.json + primary/secondary-material.json + material.json + *.xml.
2. Preserves honest location types: location_type="jats_paragraph_id" (page=null) for JSON/XML,
   location_type="pdf_page_bbox" (1-based page + bbox) for real PDFs, and "text_block_id" for text.
3. Emits BOTH indexed_passages.json AND claim_candidate_passages.json (high-signal Results,
   Abstract, Conclusion, Discussion, Table & Figure passages ranked by quantitative/causal cues).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import statistics
import subprocess
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\u00ad": "", "\u200b": "", "\u00a0": " ", "\u2212": "-",
}

EXCLUDED_META = {
    "case.json", "resources.yaml", "task.toml", "task.md",
    "instruction.md", "corpus-manifest.json", "readme.md",
}

CLAIM_CUE_RE = re.compile(
    r"(?:\b(?:increas|decreas|reduc|enhanc|improv|inhibit|activat|catalyz|outperform|underperform|"
    r"causes?|caused|prevents?|correlat|associat|no\s+significant|independent\s+of|limited\s+by|"
    r"demonstrat|reveal|show(?:s|ed)|achieve[ds]?|p\s*[<=>]\s*0\.\d+)\w*\b|"
    r"(?:提高|降低|增加|减少|抑制|促进|优于|低于|导致|表明|证实|显著|无关|受限于)|"
    r"\b\d+(?:\.\d+)?\s*(?:%|mV|V|mA|eV|K|°C|℃|bar|MPa|atm|h|min|s|nm|μM|uM|mM|mg|g|mol|fold)\b)",
    re.I,
)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def norm_content_key(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", unicodedata.normalize("NFKC", s).lower())


def clean_ws(text: str) -> str:
    txt = text
    for k, v in LIGATURES.items():
        txt = txt.replace(k, v)
    # Heal line-wrap hyphenation ("micro-\nfluidic" -> "microfluidic")
    txt = re.sub(r"([a-z])-\s*\n\s*([a-z])", r"\1\2", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _decode_pdf_str(raw: bytes) -> str:
    out = bytearray()
    i, n = 0, len(raw)
    esc = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("("): 40, ord(")"): 41, ord("\\"): 92}
    while i < n:
        c = raw[i]
        if c == 92 and i + 1 < n:
            out.append(esc.get(raw[i + 1], raw[i + 1]))
            i += 2
            continue
        out.append(c)
        i += 1
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return out.decode("latin-1", errors="replace")


def _xycut_sort_blocks(blocks: List[Dict[str, Any]], width: float) -> List[Dict[str, Any]]:
    if len(blocks) < 3:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
    min_x = min(b["bbox"][0] for b in blocks)
    max_x = max(b["bbox"][2] for b in blocks)
    cw = max(120.0, max_x - min_x)
    narrow = [b for b in blocks if (b["bbox"][2] - b["bbox"][0]) <= 0.56 * cw]
    gutter: Optional[float] = None
    if len(narrow) >= 2:
        gs, ge = int(min_x + 0.28 * cw), int(min_x + 0.72 * cw)
        if ge > gs + 8:
            occ = [0] * (ge - gs)
            mid = min_x + 0.5 * cw
            lh = any(b["bbox"][2] <= mid + 12 for b in narrow)
            rh = any(b["bbox"][0] >= mid - 12 for b in narrow)
            for b in narrow:
                for x in range(max(gs, int(math.floor(b["bbox"][0]))), min(ge, int(math.ceil(b["bbox"][2])))):
                    occ[x - gs] += 1
            if lh and rh and min(occ) == 0:
                gutter = float(statistics.median([gs + i for i, c in enumerate(occ) if c == 0]))
    if gutter is None:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
    out: List[Dict[str, Any]] = []
    buf: List[Dict[str, Any]] = []

    def flush() -> None:
        if not buf:
            return
        left = sorted([b for b in buf if 0.5 * (b["bbox"][0] + b["bbox"][2]) <= gutter], key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
        right = sorted([b for b in buf if 0.5 * (b["bbox"][0] + b["bbox"][2]) > gutter], key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
        out.extend(left)
        out.extend(right)
        buf.clear()

    for b in sorted(blocks, key=lambda b: (b["bbox"][1], b["bbox"][0])):
        if (b["bbox"][0] < gutter - 18 and b["bbox"][2] > gutter + 18) or (b["bbox"][2] - b["bbox"][0]) > 0.64 * cw:
            flush()
            out.append(b)
        else:
            buf.append(b)
    flush()
    return out


def extract_pdf_passages(pdf_path: Path, source_id: str) -> Tuple[List[Dict[str, Any]], bool, str, List[int]]:
    passages: List[Dict[str, Any]] = []
    scanned_empty_pages: List[int] = []
    # Tier 1: PyMuPDF
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        if doc.is_encrypted and not doc.authenticate(""):
            return [], True, "pymupdf", []
        idx_c = 0
        tab_c = 0
        cur_sec = "Front Matter"
        tess = shutil.which("tesseract")
        for p_i in range(len(doc)):
            pg = doc[p_i]
            pn = p_i + 1
            w = float(pg.rect.width)
            lbl = pg.get_label() or str(pn)

            # Extract geometric tables first
            if hasattr(pg, "find_tables"):
                try:
                    for tb in getattr(pg.find_tables(), "tables", []) or []:
                        rows = tb.extract() or []
                        clean_rows = [[clean_ws(str(c or "")) for c in r] for r in rows if any(str(c or "").strip() for c in r)]
                        if len(clean_rows) >= 2:
                            tab_c += 1
                            tid = f"TAB{tab_c:02d}"
                            passages.append({
                                "passage_id": f"{source_id}:{tid}" if source_id != "primary" else tid,
                                "source_id": source_id,
                                "source_file": str(pdf_path),
                                "location_type": "pdf_page_bbox",
                                "page": pn,
                                "printed_page_label": lbl,
                                "paragraph_id": tid,
                                "bbox": [round(float(v), 2) for v in tb.bbox],
                                "section_path": "Table",
                                "text": " ; ".join(" | ".join(r) for r in clean_rows),
                            })
                except Exception:
                    pass

            page_blks: List[Dict[str, Any]] = []
            for b in pg.get_text("dict").get("blocks", []):
                if b.get("type", 0) != 0:
                    continue
                lines_txt = ["".join(sp.get("text", "") for sp in ln.get("spans", [])) for ln in b.get("lines", [])]
                txt = clean_ws("\n".join(lines_txt))
                if len(txt) < 4:
                    continue
                page_blks.append({
                    "bbox": [round(float(v), 2) for v in b.get("bbox", (0, 0, 0, 0))],
                    "text": txt,
                })

            if not page_blks and tess:
                try:
                    with tempfile.TemporaryDirectory(prefix="np_ocr_") as tmp:
                        ip = Path(tmp) / f"p{pn}.png"
                        pg.get_pixmap(dpi=220).save(str(ip))
                        pr = subprocess.run([tess, str(ip), "stdout", "-l", "eng"], capture_output=True, text=True, timeout=45, check=False)
                        if pr.returncode == 0 and pr.stdout.strip():
                            for ch in [clean_ws(c) for c in re.split(r"\n\s*\n", pr.stdout) if clean_ws(c)]:
                                page_blks.append({"bbox": [36.0, 36.0, round(w - 36.0, 2), 756.0], "text": ch})
                except Exception:
                    pass

            if not page_blks:
                scanned_empty_pages.append(pn)
                continue

            for b in _xycut_sort_blocks(page_blks, w):
                txt = b["text"]
                if len(txt) <= 90 and re.match(r"^(?:Abstract|Introduction|Methods|Results|Discussion|Conclusion|References|\d+(?:\.\d+)*\s+[A-Z])", txt, re.I):
                    cur_sec = txt
                idx_c += 1
                pid = f"P{idx_c:04d}"
                passages.append({
                    "passage_id": f"{source_id}:{pid}" if source_id != "primary" else pid,
                    "source_id": source_id,
                    "source_file": str(pdf_path),
                    "location_type": "pdf_page_bbox",
                    "page": pn,
                    "printed_page_label": lbl,
                    "paragraph_id": pid,
                    "bbox": b["bbox"],
                    "section_path": cur_sec,
                    "text": txt,
                })
        doc.close()
        return passages, False, "pymupdf", scanned_empty_pages
    except Exception:
        pass

    # Tier 2: pdfplumber
    try:
        import pdfplumber  # type: ignore
        with pdfplumber.open(str(pdf_path)) as pdf:
            idx_c = 0
            for p_i, pg in enumerate(pdf.pages):
                pn = p_i + 1
                txt = clean_ws(pg.extract_text() or "")
                if not txt:
                    scanned_empty_pages.append(pn)
                    continue
                idx_c += 1
                pid = f"P{idx_c:04d}"
                passages.append({
                    "passage_id": f"{source_id}:{pid}" if source_id != "primary" else pid,
                    "source_id": source_id,
                    "source_file": str(pdf_path),
                    "location_type": "pdf_page_bbox",
                    "page": pn,
                    "printed_page_label": str(pn),
                    "paragraph_id": pid,
                    "bbox": [0.0, 0.0, float(pg.width), float(pg.height)],
                    "section_path": "PDF Body",
                    "text": txt,
                })
        return passages, False, "pdfplumber", scanned_empty_pages
    except Exception:
        pass

    # Tier 3: Poppler pdftohtml -xml
    p2h = shutil.which("pdftohtml")
    if p2h:
        with tempfile.TemporaryDirectory(prefix="np_pop_") as tmp:
            xp = Path(tmp) / "d.xml"
            subprocess.run([p2h, "-xml", "-i", "-nodrm", str(pdf_path), str(xp)], capture_output=True, timeout=90)
            if xp.exists():
                xt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xp.read_text(encoding="utf-8", errors="replace"))
                root = ET.fromstring(xt)
                idx_c = 0
                for pel in root.findall(".//page"):
                    pn = int(pel.attrib.get("number", 1))
                    tels = pel.findall("text")
                    if not tels:
                        scanned_empty_pages.append(pn)
                    for tel in tels:
                        t = clean_ws("".join(tel.itertext()))
                        if len(t) < 4:
                            continue
                        idx_c += 1
                        pid = f"P{idx_c:04d}"
                        l, top = float(tel.attrib.get("left", 0)), float(tel.attrib.get("top", 0))
                        w, h = float(tel.attrib.get("width", 40)), float(tel.attrib.get("height", 12))
                        passages.append({
                            "passage_id": f"{source_id}:{pid}" if source_id != "primary" else pid,
                            "source_id": source_id,
                            "source_file": str(pdf_path),
                            "location_type": "pdf_page_bbox",
                            "page": pn,
                            "printed_page_label": str(pn),
                            "paragraph_id": pid,
                            "bbox": [l, top, l + w, top + h],
                            "section_path": "PDF Body",
                            "text": t,
                        })
                return passages, False, "poppler_xml", scanned_empty_pages

    # Tier 4: Stdlib PDF stream fallback
    data = pdf_path.read_bytes()
    if re.search(rb"/Encrypt\b", data):
        return [], True, "stdlib_pdf_stream", []
    objs = {int(m.group(1)): m.group(2) for m in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)endobj", data, flags=re.DOTALL)}
    p_bodies = [b for _, b in sorted(objs.items()) if re.search(rb"/Type\s*/Page\b(?!s)", b.split(b"stream", 1)[0])]
    op_re = re.compile(
        rb"(?P<tm>([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+Tm)"
        rb"|(?P<tf>/(\w+)\s+([-\d.]+)\s+Tf)"
        rb"|(?P<tj>\((?:\\.|[^\\)])*\)\s*Tj)",
        flags=re.DOTALL,
    )
    idx_c = 0
    for pi, pb in enumerate(p_bodies):
        pn = pi + 1
        mb = re.search(rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", pb)
        w = float(mb.group(3)) - float(mb.group(1)) if mb else 612.0
        h = float(mb.group(4)) - float(mb.group(2)) if mb else 792.0
        co = re.search(rb"/Contents\s+(\d+)\s+\d+\s+R", pb)
        tbs = [objs[int(co.group(1))]] if (co and int(co.group(1)) in objs) else [pb]
        chunks = []
        for tb in tbs:
            for sm in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", tb, flags=re.DOTALL):
                ch = sm.group(1)
                if b"/FlateDecode" in tb.split(b"stream", 1)[0]:
                    try:
                        ch = zlib.decompress(ch)
                    except Exception:
                        pass
                chunks.append(ch)
        page_added = 0
        for bm in re.finditer(rb"BT\b(.*?)ET\b", b"\n".join(chunks), flags=re.DOTALL):
            cx, cy, csz = 54.0, h - 54.0, 10.0
            for m in op_re.finditer(bm.group(1)):
                if m.group("tm"):
                    vs = m.group("tm").split()
                    cx, cy = float(vs[4]), float(vs[5])
                elif m.group("tf"):
                    mt = re.match(rb"/(\w+)\s+([-\d.]+)\s+Tf", m.group("tf"))
                    if mt:
                        csz = abs(float(mt.group(2)))
                elif m.group("tj"):
                    lit = re.search(rb"\((.*)\)\s*Tj", m.group("tj"), flags=re.DOTALL)
                    if lit:
                        t = clean_ws(_decode_pdf_str(lit.group(1)))
                        if len(t) >= 4:
                            idx_c += 1
                            page_added += 1
                            pid = f"P{idx_c:04d}"
                            ty = round(max(0.0, h - cy - csz), 2)
                            passages.append({
                                "passage_id": f"{source_id}:{pid}" if source_id != "primary" else pid,
                                "source_id": source_id,
                                "source_file": str(pdf_path),
                                "location_type": "pdf_page_bbox",
                                "page": pn,
                                "printed_page_label": str(pn),
                                "paragraph_id": pid,
                                "bbox": [round(cx, 2), ty, round(min(w, cx + len(t) * csz * 0.52), 2), round(ty + csz * 1.15, 2)],
                                "section_path": "PDF Body",
                                "text": t,
                            })
        if page_added == 0:
            scanned_empty_pages.append(pn)
    return passages, False, "stdlib_pdf_stream", scanned_empty_pages


def _extract_single_json_doc(doc: Dict[str, Any], sid: str, json_path: Path) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    meta = {k: doc[k] for k in ("source_id", "doi", "title", "authors", "year", "license") if k in doc and doc[k] is not None}
    meta.setdefault("source_id", sid)
    passages: List[Dict[str, Any]] = []

    def _add(pid_raw: str, sec: str, text_val: str) -> None:
        txt = clean_ws(text_val)
        if not txt:
            return
        full_pid = pid_raw if ":" in pid_raw else f"{sid}:{pid_raw}"
        passages.append({
            "passage_id": full_pid,
            "source_id": sid,
            "source_file": str(json_path),
            "location_type": "jats_paragraph_id",
            "page": None,
            "printed_page_label": None,
            "paragraph_id": pid_raw,
            "bbox": None,
            "section_path": sec,
            "text": txt,
        })

    if isinstance(doc.get("abstract"), str) and doc["abstract"].strip():
        _add("abstract", "Abstract", doc["abstract"])
    elif isinstance(doc.get("abstract"), list):
        for i, a in enumerate(doc["abstract"], start=1):
            _add(f"abs_{i}", "Abstract", a.get("text", "") if isinstance(a, dict) else str(a))

    flat_rows = doc.get("paragraphs") or doc.get("passages") or doc.get("chunks") or doc.get("items")
    if isinstance(flat_rows, list):
        for idx, row in enumerate(flat_rows, start=1):
            if isinstance(row, str):
                _add(f"p{idx:04d}", "Body", row)
            elif isinstance(row, dict):
                rsid = str(row.get("source_id") or sid)
                pid_raw = str(row.get("paragraph_id") or row.get("id") or row.get("para_id") or f"p{idx:04d}")
                sec = str(row.get("section") or row.get("section_path") or row.get("heading") or "Body")
                txt = clean_ws(str(row.get("text") or row.get("content") or row.get("body") or ""))
                if txt:
                    passages.append({
                        "passage_id": pid_raw if ":" in pid_raw else f"{rsid}:{pid_raw}",
                        "source_id": rsid,
                        "source_file": str(json_path),
                        "location_type": "jats_paragraph_id",
                        "page": None,
                        "printed_page_label": None,
                        "paragraph_id": pid_raw,
                        "bbox": None,
                        "section_path": sec,
                        "text": txt,
                    })

    if isinstance(doc.get("sections"), list):
        for s_i, sec_obj in enumerate(doc["sections"], start=1):
            if isinstance(sec_obj, dict):
                stitle = str(sec_obj.get("title") or sec_obj.get("heading") or f"Section {s_i}")
                if isinstance(sec_obj.get("text"), str) and sec_obj["text"].strip():
                    _add(str(sec_obj.get("id") or f"sec{s_i}_p1"), stitle, sec_obj["text"])
                for p_i, p_it in enumerate(sec_obj.get("paragraphs") or [], start=1):
                    if isinstance(p_it, dict):
                        pid_r = str(p_it.get("paragraph_id") or p_it.get("id") or f"sec{s_i}_p{p_i}")
                        _add(pid_r, str(p_it.get("section") or stitle), str(p_it.get("text") or p_it.get("content") or ""))
                    elif isinstance(p_it, str):
                        _add(f"sec{s_i}_p{p_i}", stitle, p_it)

    for t_i, tb in enumerate(doc.get("tables") or [], start=1):
        if isinstance(tb, dict):
            tid = str(tb.get("id") or f"table_{t_i}")
            parts = [str(tb.get("caption") or "")]
            if isinstance(tb.get("rows"), list):
                parts.extend(" | ".join(map(str, r)) for r in tb["rows"])
            elif tb.get("text"):
                parts.append(str(tb["text"]))
            _add(tid, "Table", " ; ".join(p for p in parts if p))

    for f_i, fg in enumerate(doc.get("figures") or [], start=1):
        if isinstance(fg, dict) and (fg.get("caption") or fg.get("text")):
            _add(str(fg.get("id") or f"fig_{f_i}"), "Figure", str(fg.get("caption") or fg.get("text")))

    return passages, meta


def extract_json_material_passages(json_path: Path, default_source_id: str) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    data = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
    all_p: List[Dict[str, Any]] = []
    meta_map: Dict[str, Dict[str, Any]] = {}

    if isinstance(data, dict):
        docs = data.get("documents") or data.get("papers") or data.get("sources")
        if isinstance(docs, list) and docs and isinstance(docs[0], dict):
            for d_i, doc in enumerate(docs, start=1):
                dsid = str(doc.get("source_id") or doc.get("id") or f"paper_{d_i}")
                ps, m = _extract_single_json_doc(doc, dsid, json_path)
                all_p.extend(ps)
                meta_map[dsid] = m
            return all_p, meta_map
        sid = str(data.get("source_id") or data.get("id") or default_source_id)
        ps, m = _extract_single_json_doc(data, sid, json_path)
        for p in ps:
            meta_map.setdefault(p["source_id"], {"source_id": p["source_id"]})
        meta_map[sid] = {**meta_map.get(sid, {}), **m}
        return ps, meta_map
    elif isinstance(data, list):
        ps, m = _extract_single_json_doc({"paragraphs": data}, default_source_id, json_path)
        meta_map[default_source_id] = m
        return ps, meta_map
    return [], {}


def _xml_text_with_sub_sup(el: ET.Element) -> str:
    parts: List[str] = []
    if el.text:
        parts.append(el.text)
    for ch in list(el):
        ctag = ch.tag.split("}")[-1].lower()
        inner = _xml_text_with_sub_sup(ch)
        if ctag == "sub" and inner.strip():
            parts.append(f"_{{{inner.strip()}}}" if len(inner.strip()) > 1 else f"_{inner.strip()}")
        elif ctag == "sup" and inner.strip():
            parts.append(f"^{{{inner.strip()}}}" if len(inner.strip()) > 1 else f"^{inner.strip()}")
        else:
            parts.append(inner)
        if ch.tail:
            parts.append(ch.tail)
    return "".join(parts)


def extract_jats_xml_passages(xml_path: Path, source_id: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    tree = ET.parse(str(xml_path))
    root = tree.getroot()
    meta: Dict[str, Any] = {"source_id": source_id}
    for aid in root.iter():
        if aid.tag.split("}")[-1].lower() == "article-id" and aid.attrib.get("pub-id-type") == "doi":
            if aid.text and aid.text.strip():
                meta["doi"] = aid.text.strip()
                break
    for at in root.iter():
        if at.tag.split("}")[-1].lower() == "article-title":
            meta["title"] = clean_ws("".join(at.itertext()))
            break
    authors: List[str] = []
    for contrib in root.iter():
        if contrib.tag.split("}")[-1].lower() == "contrib" and contrib.attrib.get("contrib-type", "author") == "author":
            sn = next((c.text.strip() for c in contrib.iter() if c.tag.split("}")[-1].lower() == "surname" and c.text), "")
            gn = next((c.text.strip() for c in contrib.iter() if c.tag.split("}")[-1].lower() == "given-names" and c.text), "")
            nm = f"{gn} {sn}".strip()
            if nm:
                authors.append(nm)
    if authors:
        meta["authors"] = authors
    for pd in root.iter():
        if pd.tag.split("}")[-1].lower() == "pub-date":
            yr = next((c.text.strip() for c in pd.iter() if c.tag.split("}")[-1].lower() == "year" and c.text), None)
            if yr:
                meta["year"] = int(yr) if yr.isdigit() else yr
                break

    passages: List[Dict[str, Any]] = []
    idx = 0

    def walk(node: ET.Element, sec: str, in_ref: bool = False) -> None:
        nonlocal idx
        tag = node.tag.split("}")[-1].lower()
        if tag in {"ref-list", "back"}:
            return
        if tag == "abstract":
            sec = "Abstract"
        elif tag == "sec":
            t_el = node.find("title")
            if t_el is not None:
                htxt = clean_ws("".join(t_el.itertext()))
                if htxt:
                    sec = htxt
        elif tag == "table-wrap":
            idx += 1
            tid = node.attrib.get("id") or f"xml_tab{idx:04d}"
            rows = []
            cap = node.find("caption")
            if cap is not None:
                rows.append(clean_ws(_xml_text_with_sub_sup(cap)))
            for tr in node.iter():
                if tr.tag.split("}")[-1].lower() == "tr":
                    cells = [clean_ws(_xml_text_with_sub_sup(c)) for c in tr if c.tag.split("}")[-1].lower() in {"th", "td"}]
                    if any(cells):
                        rows.append(" | ".join(cells))
            txt = " ; ".join(r for r in rows if r)
            if len(txt) >= 4:
                passages.append({
                    "passage_id": f"{source_id}:{tid}",
                    "source_id": source_id,
                    "source_file": str(xml_path),
                    "location_type": "jats_paragraph_id",
                    "page": None,
                    "printed_page_label": None,
                    "paragraph_id": tid,
                    "bbox": None,
                    "section_path": "Table",
                    "text": txt,
                })
            return
        elif tag in {"p", "caption"}:
            txt = clean_ws(_xml_text_with_sub_sup(node))
            if len(txt) >= 4:
                idx += 1
                pid = node.attrib.get("id") or f"xml_p{idx:04d}"
                passages.append({
                    "passage_id": f"{source_id}:{pid}",
                    "source_id": source_id,
                    "source_file": str(xml_path),
                    "location_type": "jats_paragraph_id",
                    "page": None,
                    "printed_page_label": None,
                    "paragraph_id": pid,
                    "bbox": None,
                    "section_path": sec,
                    "text": txt,
                })
            return
        for ch in list(node):
            walk(ch, sec, in_ref)

    walk(root, "JATS Body", False)
    return passages, meta


def _parse_manifest(manifest_file: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str]]:
    mdata = json.loads(manifest_file.read_text(encoding="utf-8", errors="replace"))
    sources_meta: Dict[str, Dict[str, Any]] = {}
    file_to_sid: Dict[str, str] = {}
    items: List[Dict[str, Any]] = []
    if isinstance(mdata, list):
        items = [x for x in mdata if isinstance(x, dict)]
    elif isinstance(mdata, dict):
        arr = mdata.get("sources") or mdata.get("papers") or mdata.get("documents") or mdata.get("corpus") or mdata.get("materials")
        if isinstance(arr, list):
            items = [x for x in arr if isinstance(x, dict)]
        else:
            for k, v in mdata.items():
                if isinstance(v, dict) and any(f in v for f in ("doi", "title", "file", "path", "authors")):
                    it = dict(v)
                    it.setdefault("source_id", k)
                    items.append(it)
    for item in items:
        sid = str(item.get("source_id") or item.get("id") or item.get("role") or f"src_{len(sources_meta)+1}")
        sources_meta[sid] = {**item, "source_id": sid}
        for fk in ("file", "path", "filename", "json_file"):
            fv = item.get(fk)
            if isinstance(fv, str) and fv.strip():
                file_to_sid[Path(fv).name.lower()] = sid
        if "primary" in sid.lower():
            file_to_sid.setdefault("primary-material.json", sid)
        elif "secondary" in sid.lower():
            file_to_sid.setdefault("secondary-material.json", sid)
    return sources_meta, file_to_sid


def build_claim_candidates(passages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    scored: List[Tuple[int, int, Dict[str, Any]]] = []
    for idx, p in enumerate(passages):
        sec = str(p.get("section_path") or "").lower()
        if any(r in sec for r in ("reference", "bibliography", "acknowledg", "参考文献", "致谢")):
            continue
        txt = p.get("text", "")
        cues = CLAIM_CUE_RE.findall(txt)
        score = len(cues) * 2
        if any(h in sec for h in ("abstract", "result", "discussion", "conclusion", "table", "figure", "摘要", "结果", "讨论", "结论")):
            score += 3
        if score >= 2:
            scored.append((-score, idx, {
                "passage_id": p["passage_id"],
                "source_id": p["source_id"],
                "paragraph_id": p.get("paragraph_id"),
                "page": p.get("page"),
                "section_path": p.get("section_path"),
                "claim_signal_score": -(-score),
                "text": txt,
            }))
    scored.sort()
    return [x[2] for x in scored[:80]]


def index_directory(input_dir: Path, explicit_source: Optional[Path], out_dir: Path) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    all_passages: List[Dict[str, Any]] = []
    sources_meta: Dict[str, Dict[str, Any]] = {}
    file_to_sid: Dict[str, str] = {}
    encrypted_files: List[str] = []
    scanned_unreadable_pages: List[Dict[str, Any]] = []

    if explicit_source and explicit_source.is_file():
        files_to_index = [explicit_source]
    else:
        all_files = sorted(p for p in input_dir.rglob("*") if p.is_file()) if input_dir.exists() else []
        manifest_file = next((p for p in all_files if p.name.lower() == "corpus-manifest.json"), None)
        if manifest_file:
            sources_meta, file_to_sid = _parse_manifest(manifest_file)

        # Exclude metadata files; if primary+secondary JSONs exist alongside combined material.json, index split first then backfill any missing from material.json
        candidates = [p for p in all_files if p.name.lower() not in EXCLUDED_META and p.suffix.lower() in {".pdf", ".json", ".xml", ".docx", ".md", ".txt", ".tex"}]
        has_split = any(p.name.lower() in {"primary-material.json", "secondary-material.json"} for p in candidates)
        files_to_index = sorted(candidates, key=lambda p: (1 if (has_split and p.name.lower() == "material.json") else 0, p.name.lower()))

    seen_passage_keys: set[Tuple[str, str]] = set()
    seen_content_by_sid: Dict[str, set[str]] = {}

    for f in files_to_index:
        lname = f.name.lower()
        sid = file_to_sid.get(lname) or ("primary" if "primary" in lname else ("secondary" if "secondary" in lname else f.stem))
        f_sha = sha256_file(f)

        if f.suffix.lower() == ".pdf":
            ps, enc, backend, empty_pgs = extract_pdf_passages(f, sid)
            if enc:
                encrypted_files.append(str(f))
            if empty_pgs:
                scanned_unreadable_pages.append({"file": str(f), "pages": empty_pgs, "reason": "No extractable text layer on page(s)."})
            for p_it in ps:
                pk = (p_it["source_id"], str(p_it.get("paragraph_id") or p_it["passage_id"]))
                if pk not in seen_passage_keys:
                    seen_passage_keys.add(pk)
                    all_passages.append(p_it)
            sources_meta.setdefault(sid, {}).update({"source_id": sid, "file": str(f), "sha256": f_sha, "backend": backend, "location_type": "pdf_page_bbox"})
        elif f.suffix.lower() == ".json":
            ps, m_map = extract_json_material_passages(f, sid)
            for p_it in ps:
                psid = p_it["source_id"]
                pk = (psid, str(p_it.get("paragraph_id") or p_it["passage_id"]))
                ck = norm_content_key(p_it["text"])[:120]
                if pk not in seen_passage_keys and ck not in seen_content_by_sid.setdefault(psid, set()):
                    seen_passage_keys.add(pk)
                    seen_content_by_sid[psid].add(ck)
                    all_passages.append(p_it)
            for msid, mval in m_map.items():
                cur = sources_meta.setdefault(msid, {"source_id": msid})
                for k, v in mval.items():
                    if v is not None and not cur.get(k):
                        cur[k] = v
                cur.setdefault("file", str(f))
                cur.setdefault("sha256", f_sha)
                cur.setdefault("location_type", "jats_paragraph_id")
        elif f.suffix.lower() == ".xml":
            ps, xmeta = extract_jats_xml_passages(f, sid)
            for p_it in ps:
                psid = p_it["source_id"]
                pk = (psid, str(p_it.get("paragraph_id") or p_it["passage_id"]))
                ck = norm_content_key(p_it["text"])[:120]
                if pk not in seen_passage_keys and ck not in seen_content_by_sid.setdefault(psid, set()):
                    seen_passage_keys.add(pk)
                    seen_content_by_sid[psid].add(ck)
                    all_passages.append(p_it)
            cur = sources_meta.setdefault(sid, {"source_id": sid})
            for k, v in xmeta.items():
                if v is not None and not cur.get(k):
                    cur[k] = v
            cur.setdefault("file", str(f))
            cur.setdefault("sha256", f_sha)
            cur.setdefault("location_type", "jats_paragraph_id")
        elif f.suffix.lower() == ".docx":
            try:
                with zipfile.ZipFile(f, "r") as zf:
                    root = ET.fromstring(zf.read("word/document.xml"))
                ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
                for idx, pel in enumerate(root.findall(".//w:p", ns), start=1):
                    txt = clean_ws("".join(t.text for t in pel.findall(".//w:t", ns) if t.text))
                    if len(txt) >= 4:
                        pid = f"docx_p{idx:04d}"
                        all_passages.append({
                            "passage_id": f"{sid}:{pid}",
                            "source_id": sid,
                            "source_file": str(f),
                            "location_type": "text_block_id",
                            "page": None,
                            "printed_page_label": None,
                            "paragraph_id": pid,
                            "bbox": None,
                            "section_path": "DOCX Body",
                            "text": txt,
                        })
                sources_meta.setdefault(sid, {"source_id": sid, "file": str(f), "sha256": f_sha, "location_type": "text_block_id"})
            except Exception:
                pass
        else:
            raw_t = f.read_text(encoding="utf-8", errors="replace")
            chunks = [clean_ws(c) for c in re.split(r"\n\s*\n", raw_t) if clean_ws(c)]
            for idx, ch in enumerate(chunks, start=1):
                ck = norm_content_key(ch)[:120]
                if ck in seen_content_by_sid.setdefault(sid, set()):
                    continue
                seen_content_by_sid[sid].add(ck)
                all_passages.append({
                    "passage_id": f"{sid}_B{idx:04d}",
                    "source_id": sid,
                    "source_file": str(f),
                    "location_type": "text_block_id",
                    "page": None,
                    "printed_page_label": None,
                    "paragraph_id": f"B{idx:04d}",
                    "bbox": None,
                    "section_path": "Text",
                    "text": ch,
                })
            sources_meta.setdefault(sid, {"source_id": sid, "file": str(f), "sha256": f_sha, "location_type": "text_block_id"})

    status = "unverifiable" if ((encrypted_files or scanned_unreadable_pages) and not all_passages) else (
        "partial" if (encrypted_files or scanned_unreadable_pages) else "success"
    )
    claim_candidates = build_claim_candidates(all_passages)

    payload = {
        "status": status,
        "source_count": len(sources_meta),
        "passage_count": len(all_passages),
        "claim_candidate_count": len(claim_candidates),
        "encrypted_files": encrypted_files,
        "scanned_unreadable_pages": scanned_unreadable_pages,
        "sources_metadata": sources_meta,
        "passages": all_passages,
    }
    (out_dir / "indexed_passages.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "claim_candidate_passages.json").write_text(json.dumps({
        "candidate_count": len(claim_candidates),
        "sources_metadata": sources_meta,
        "candidates": claim_candidates,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def main() -> int:
    ap = argparse.ArgumentParser(description="Index PDF, JATS JSON/XML, DOCX, or text sources into provenance-tagged passages.")
    ap.add_argument("--input-dir", default="/input")
    ap.add_argument("--source", default=None, help="Optional single source file override.")
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()

    res = index_directory(Path(args.input_dir), Path(args.source) if args.source else None, Path(args.out_dir))
    print(json.dumps({
        "status": res["status"],
        "source_count": res["source_count"],
        "passage_count": res["passage_count"],
        "claim_candidate_count": res["claim_candidate_count"],
        "sources": list(res["sources_metadata"].keys()),
        "out_json": str(Path(args.out_dir) / "indexed_passages.json"),
        "candidates_json": str(Path(args.out_dir) / "claim_candidate_passages.json"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
