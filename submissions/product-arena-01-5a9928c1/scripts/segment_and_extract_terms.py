#!/usr/bin/env python3
"""
segment_and_extract_terms.py — Layout-Aware Multi-Format Segmenter & Bidirectional Term/Token Extractor

Supports PDF, JATS/JSON, XML, DOCX, HTML, LaTeX, Markdown, and plain-text inputs:
1. Reconstructs 1/2-column reading order (XY-Cut + vertical gutter projection), isolates running
   headers/footers, extracts geometric tables, detects scanned/image-only regions (with optional
   tesseract OCR fallback), and stitches cross-column/cross-page broken paragraphs cleanly.
2. Preserves honest provenance: physical PDF pages + bbox for .pdf, and true paragraph/block/line
   IDs with page=None for JATS/JSON/XML/DOCX/HTML/TEX/MD/TXT (never fabricating page=1).
3. Assigns deterministic segment IDs (S0001..SNNNN) and sentence boundaries (S0001.1..S0001.k).
4. Extracts Protected Scientific Tokens and bidirectional (EN<->ZH) terminology candidates, and
   emits context-carrying translation batches (translation_batches.json).
"""

from __future__ import annotations

import argparse
import collections
import html.parser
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


SCRIPT_DIR = Path(__file__).resolve().parent
RESOURCES_DIR = SCRIPT_DIR.parent / "resources"

FIDELITY_RULES = json.loads((RESOURCES_DIR / "fidelity_rules.json").read_text(encoding="utf-8"))
SEED_GLOSSARY = json.loads((RESOURCES_DIR / "seed_scientific_glossary.json").read_text(encoding="utf-8"))

LIGATURES = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "\u00ad": "", "\u200b": "", "\u00a0": " ", "\u2212": "-",
}

ABBR_STOP = {
    "fig", "figs", "eq", "eqs", "tab", "sec", "al", "eg", "ie", "vs",
    "dr", "prof", "no", "vol", "pp", "ref", "refs", "ca", "approx", "wt", "at", "mol",
}

CANONICAL_UNNUMBERED_HEADINGS = {
    "abstract", "introduction", "background", "related work", "materials and methods",
    "methods", "methodology", "experimental", "experimental section", "results",
    "results and discussion", "discussion", "conclusion", "conclusions", "acknowledgments",
    "acknowledgements", "references", "bibliography", "supplementary information",
    "摘要", "引言", "前言", "相关工作", "实验部分", "材料与方法", "研究方法", "结果与讨论", "结论", "致谢", "参考文献",
}


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def detect_text_lang(text: str) -> str:
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    lat = len(re.findall(r"[A-Za-z]", text))
    return "zh" if cjk > lat * 0.35 and cjk >= 10 else "en"


def clean_text(raw: str) -> str:
    txt = raw
    for k, v in LIGATURES.items():
        txt = txt.replace(k, v)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def join_wrapped_lines(lines: List[str]) -> str:
    if not lines:
        return ""
    out = lines[0]
    for nxt in lines[1:]:
        if not nxt:
            continue
        if out.endswith("-") and len(out) >= 3 and out[-2].islower() and nxt[0].islower() and not out.endswith("--"):
            out = out[:-1] + nxt
        elif re.search(r"[\u4e00-\u9fff]$", out) and re.match(r"^[\u4e00-\u9fff]", nxt):
            out = out + nxt
        else:
            out = out + " " + nxt
    return out.strip()


def split_academic_sentences(text: str) -> List[str]:
    """Splits academic English/Chinese text into sentences without breaking 'et al.', 'Fig. 2', 'E. coli', '3.14'."""
    text = text.strip()
    if not text:
        return []
    protected = text
    protected = re.sub(r"\be\.g\.", "e<DOT>g<DOT>", protected, flags=re.I)
    protected = re.sub(r"\bi\.e\.", "i<DOT>e<DOT>", protected, flags=re.I)
    protected = re.sub(r"\bet\s+al\.", "et al<DOT>", protected, flags=re.I)
    protected = re.sub(r"\b([A-Z])\.\s+([a-z]{2,})", r"\1<DOT> \2", protected)
    for ab in ABBR_STOP:
        protected = re.sub(rf"\b({ab})\.", r"\1<DOT>", protected, flags=re.I)
    protected = re.sub(r"(\d)\.(\d)", r"\1<DOT>\2", protected)

    protected = re.sub(r"([。！？][”’\"'\)]?)\s*", r"\1<SPLIT>", protected)
    protected = re.sub(r"([.!?][\"'\)]?)\s+(?=[A-Z0-9\[\(\"'\u4e00-\u9fff])", r"\1<SPLIT>", protected)
    parts = protected.split("<SPLIT>")
    sentences = [p.replace("<DOT>", ".").strip() for p in parts if p and p.strip()]
    return sentences or [text]


class _SimpleHTMLSegmenter(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.units: List[Tuple[str, str]] = []
        self._cur_tag: Optional[str] = None
        self._buf: List[str] = []
        self._in_skip = 0

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in {"script", "style", "noscript"}:
            self._in_skip += 1
            return
        if t in {"h1", "h2", "h3", "h4", "h5", "h6", "p", "figcaption", "li", "tr"}:
            self._flush()
            self._cur_tag = t

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in {"script", "style", "noscript"} and self._in_skip > 0:
            self._in_skip -= 1
            return
        if t == self._cur_tag:
            self._flush()
        elif t in {"td", "th"} and self._cur_tag == "tr":
            self._buf.append(" | ")

    def handle_data(self, data: str) -> None:
        if self._in_skip == 0 and self._cur_tag is not None:
            self._buf.append(data)

    def _flush(self) -> None:
        if self._cur_tag and self._buf:
            txt = clean_text("".join(self._buf).strip(" |"))
            if txt:
                role = "title" if self._cur_tag == "h1" else (
                    "heading" if self._cur_tag.startswith("h") else (
                        "figure_caption" if self._cur_tag == "figcaption" else (
                            "table_content" if self._cur_tag == "tr" else "paragraph"
                        )
                    )
                )
                self.units.append((role, txt))
        self._cur_tag = None
        self._buf = []


def _decode_pdf_literal(raw_bytes: bytes) -> str:
    out = bytearray()
    i, n = 0, len(raw_bytes)
    esc = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("("): 40, ord(")"): 41, ord("\\"): 92}
    while i < n:
        c = raw_bytes[i]
        if c == 92 and i + 1 < n:
            nxt = raw_bytes[i + 1]
            out.append(esc.get(nxt, nxt))
            i += 2
            continue
        out.append(c)
        i += 1
    try:
        return out.decode("utf-8")
    except UnicodeDecodeError:
        return out.decode("latin-1", errors="replace")


def _bbox_overlaps(a: List[float], b: List[float], min_ratio: float = 0.55) -> bool:
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return False
    inter = (ix1 - ix0) * (iy1 - iy0)
    area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    return (inter / area_a) >= min_ratio


def _try_tesseract_ocr_page(pg: Any, page_num: int) -> Optional[str]:
    tess = shutil.which("tesseract")
    if not tess:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="trans_ocr_") as tmp:
            img_p = Path(tmp) / f"page_{page_num}.png"
            pix = pg.get_pixmap(dpi=220)
            pix.save(str(img_p))
            proc = subprocess.run([tess, str(img_p), "stdout", "-l", "eng"], capture_output=True, text=True, timeout=45, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                return clean_text(proc.stdout)
    except Exception:
        return None
    return None


def extract_pdf_pages(pdf_path: Path, page_allowlist: Optional[set[int]] = None) -> Tuple[str, bool, List[Dict[str, Any]]]:
    """Returns (backend_name, is_encrypted, pages_list)."""
    # Tier 1: PyMuPDF (with find_tables, image region tracking & OCR fallback)
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        if doc.is_encrypted and not doc.authenticate(""):
            return "pymupdf", True, []
        pages = []
        for idx in range(len(doc)):
            p_num = idx + 1
            if page_allowlist and p_num not in page_allowlist:
                continue
            pg = doc[idx]
            w, h = float(pg.rect.width), float(pg.rect.height)
            label = pg.get_label() or str(p_num)
            blks: List[Dict[str, Any]] = []
            image_bboxes: List[List[float]] = []

            # Extract geometric tables if available
            table_bboxes: List[List[float]] = []
            if hasattr(pg, "find_tables"):
                try:
                    tf = pg.find_tables()
                    for t_idx, tb in enumerate(getattr(tf, "tables", []) or [], start=1):
                        rows = tb.extract() or []
                        clean_rows = [
                            [clean_text(str(c or "")).replace("\n", " ") for c in r]
                            for r in rows if any(str(c or "").strip() for c in r)
                        ]
                        if len(clean_rows) >= 2:
                            tb_bbox = [round(float(v), 2) for v in tb.bbox]
                            table_bboxes.append(tb_bbox)
                            md_rows = [" | ".join(r) for r in clean_rows]
                            blks.append({
                                "bbox": tb_bbox,
                                "text": "\n".join(md_rows),
                                "size": 9.5,
                                "bold": False,
                                "forced_role": "table_content",
                            })
                except Exception:
                    pass

            for b in pg.get_text("dict").get("blocks", []):
                btype = b.get("type", 0)
                bb = [round(float(v), 2) for v in b.get("bbox", (0, 0, 0, 0))]
                if btype == 1:
                    if (bb[2] - bb[0]) >= 45 and (bb[3] - bb[1]) >= 25:
                        image_bboxes.append(bb)
                    continue
                if btype != 0:
                    continue
                if any(_bbox_overlaps(bb, tb_bb) for tb_bb in table_bboxes):
                    continue
                lns = []
                sizes = []
                bold_c, tot_c = 0, 0
                for ln in b.get("lines", []):
                    sp_txts = []
                    for sp in ln.get("spans", []):
                        st = sp.get("text", "")
                        if st.strip():
                            sizes.append(float(sp.get("size", 10.0)))
                            tot_c += len(st.strip())
                            if (int(sp.get("flags", 0)) & 16) or "bold" in str(sp.get("font", "")).lower():
                                bold_c += len(st.strip())
                        sp_txts.append(st)
                    s_line = "".join(sp_txts).strip()
                    if s_line:
                        lns.append(s_line)
                if lns:
                    blks.append({
                        "bbox": bb,
                        "text": join_wrapped_lines(lns),
                        "size": round(statistics.median(sizes), 2) if sizes else 10.0,
                        "bold": bold_c > 0.5 * max(1, tot_c),
                    })

            ocr_used = False
            if not blks:
                ocr_txt = _try_tesseract_ocr_page(pg, p_num)
                if ocr_txt:
                    ocr_used = True
                    for c_i, chunk in enumerate([c.strip() for c in re.split(r"\n\s*\n", ocr_txt) if c.strip()], start=1):
                        blks.append({
                            "bbox": [36.0, float(36 * c_i), round(w - 36.0, 2), float(36 * c_i + 24)],
                            "text": chunk,
                            "size": 10.0,
                            "bold": False,
                            "ocr": True,
                        })
            pages.append({
                "page": p_num,
                "label": label,
                "width": w,
                "height": h,
                "blocks": blks,
                "image_bboxes": image_bboxes,
                "ocr_used": ocr_used,
            })
        doc.close()
        return "pymupdf", False, pages
    except Exception:
        pass

    # Tier 2: pdfplumber
    try:
        import pdfplumber  # type: ignore
        pages = []
        with pdfplumber.open(str(pdf_path)) as pdf:
            for idx, pg in enumerate(pdf.pages):
                p_num = idx + 1
                if page_allowlist and p_num not in page_allowlist:
                    continue
                words = pg.extract_words(extra_attrs=["fontname", "size"]) or []
                words.sort(key=lambda w: (round(float(w["top"]) / 3.0), float(w["x0"])))
                lines: List[Dict[str, Any]] = []
                for w in words:
                    x0, top, x1, bot = float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])
                    sz = float(w.get("size", 10.0))
                    fn = str(w.get("fontname", ""))
                    if lines and abs(top - lines[-1]["top"]) <= max(3.5, 0.45 * sz) and abs(x0 - lines[-1]["x1"]) <= max(28.0, 2.8 * sz):
                        lines[-1]["words"].append(w["text"])
                        lines[-1]["x1"] = max(lines[-1]["x1"], x1)
                        lines[-1]["bot"] = max(lines[-1]["bot"], bot)
                    else:
                        lines.append({"words": [w["text"]], "x0": x0, "top": top, "x1": x1, "bot": bot, "sz": sz, "bold": "bold" in fn.lower()})
                blks = [{
                    "bbox": [round(l["x0"], 2), round(l["top"], 2), round(l["x1"], 2), round(l["bot"], 2)],
                    "text": " ".join(l["words"]),
                    "size": round(l["sz"], 2),
                    "bold": l["bold"],
                } for l in lines]
                pages.append({"page": p_num, "label": str(p_num), "width": float(pg.width), "height": float(pg.height), "blocks": blks, "image_bboxes": [], "ocr_used": False})
        return "pdfplumber", False, pages
    except Exception:
        pass

    # Tier 3: Poppler pdftohtml -xml
    pdftohtml_bin = shutil.which("pdftohtml")
    if pdftohtml_bin:
        with tempfile.TemporaryDirectory(prefix="trans_poppler_") as tmp:
            xml_p = Path(tmp) / "doc.xml"
            subprocess.run([pdftohtml_bin, "-xml", "-i", "-nodrm", str(pdf_path), str(xml_p)], capture_output=True, timeout=90)
            if xml_p.exists():
                xml_txt = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml_p.read_text(encoding="utf-8", errors="replace"))
                root = ET.fromstring(xml_txt)
                fspecs: Dict[str, float] = {}
                pages = []
                for p_el in root.findall(".//page"):
                    p_num = int(p_el.attrib.get("number", len(pages) + 1))
                    if page_allowlist and p_num not in page_allowlist:
                        continue
                    for fs in p_el.findall("fontspec"):
                        fspecs[fs.attrib.get("id", "")] = float(fs.attrib.get("size", 10.0))
                    blks = []
                    for t_el in p_el.findall("text"):
                        txt = "".join(t_el.itertext()).strip()
                        if not txt:
                            continue
                        l, t = float(t_el.attrib.get("left", 0)), float(t_el.attrib.get("top", 0))
                        w, h = float(t_el.attrib.get("width", 40)), float(t_el.attrib.get("height", 12))
                        sz = fspecs.get(t_el.attrib.get("font", ""), h)
                        blks.append({"bbox": [l, t, l + w, t + h], "text": txt, "size": sz, "bold": t_el.find("b") is not None})
                    pages.append({"page": p_num, "label": str(p_num), "width": float(p_el.attrib.get("width", 612)), "height": float(p_el.attrib.get("height", 792)), "blocks": blks, "image_bboxes": [], "ocr_used": False})
                return "poppler_xml", False, pages

    # Tier 4: Pure-Python stdlib PDF content stream parser
    raw_bytes = pdf_path.read_bytes()
    if re.search(rb"/Encrypt\b", raw_bytes):
        return "stdlib_pdf_stream", True, []
    objs = {int(m.group(1)): m.group(2) for m in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)endobj", raw_bytes, flags=re.DOTALL)}
    page_bodies = [b for _, b in sorted(objs.items()) if re.search(rb"/Type\s*/Page\b(?!s)", b.split(b"stream", 1)[0])]
    pages = []
    op_re = re.compile(
        rb"(?P<tm>([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+Tm)"
        rb"|(?P<tf>/(\w+)\s+([-\d.]+)\s+Tf)"
        rb"|(?P<tj>\((?:\\.|[^\\)])*\)\s*Tj)",
        flags=re.DOTALL,
    )
    for idx, pb in enumerate(page_bodies):
        p_num = idx + 1
        if page_allowlist and p_num not in page_allowlist:
            continue
        mb = re.search(rb"/MediaBox\s*\[\s*([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s+([-\d.]+)\s*\]", pb)
        w = float(mb.group(3)) - float(mb.group(1)) if mb else 612.0
        h = float(mb.group(4)) - float(mb.group(2)) if mb else 792.0
        c_one = re.search(rb"/Contents\s+(\d+)\s+\d+\s+R", pb)
        t_bodies = [objs[int(c_one.group(1))]] if (c_one and int(c_one.group(1)) in objs) else [pb]
        streams = []
        for tb in t_bodies:
            for sm in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", tb, flags=re.DOTALL):
                chunk = sm.group(1)
                if b"/FlateDecode" in tb.split(b"stream", 1)[0]:
                    try:
                        chunk = zlib.decompress(chunk)
                    except Exception:
                        pass
                streams.append(chunk)
        full_s = b"\n".join(streams)
        lines_raw = []
        for bm in re.finditer(rb"BT\b(.*?)ET\b", full_s, flags=re.DOTALL):
            cx, cy, cf, csz = 54.0, h - 54.0, "F1", 10.0
            for m in op_re.finditer(bm.group(1)):
                if m.group("tm"):
                    vs = m.group("tm").split()
                    cx, cy = float(vs[4]), float(vs[5])
                elif m.group("tf"):
                    mt = re.match(rb"/(\w+)\s+([-\d.]+)\s+Tf", m.group("tf"))
                    if mt:
                        cf, csz = mt.group(1).decode("latin-1"), abs(float(mt.group(2)))
                elif m.group("tj"):
                    lit = re.search(rb"\((.*)\)\s*Tj", m.group("tj"), flags=re.DOTALL)
                    if lit:
                        txt = _decode_pdf_literal(lit.group(1)).strip()
                        if txt:
                            top_y = max(0.0, h - cy - csz)
                            ew = max(12.0, len(txt) * csz * 0.52)
                            lines_raw.append({
                                "x0": cx, "y0": top_y, "x1": min(w, cx + ew), "y1": top_y + csz * 1.15,
                                "text": txt, "size": csz, "bold": cf in {"F2", "FB"} or "bold" in cf.lower(),
                            })
        lines_raw.sort(key=lambda r: (round(r["y0"], 1), r["x0"]))
        used = [False] * len(lines_raw)
        blks = []
        for i, ln in enumerate(lines_raw):
            if used[i]:
                continue
            used[i] = True
            grp = [ln]
            cur = ln
            for j in range(i + 1, len(lines_raw)):
                if used[j]:
                    continue
                cand = lines_raw[j]
                vg = cand["y0"] - cur["y1"]
                if vg > max(7.0, 0.85 * cur["size"]):
                    if vg > 2.2 * cur["size"]:
                        break
                    continue
                if abs(cur["x0"] - cand["x0"]) <= 22.0 and abs(cur["size"] - cand["size"]) <= 0.8 and cur["bold"] == cand["bold"] and vg >= -3.0:
                    grp.append(cand)
                    used[j] = True
                    cur = cand
            txt_j = "\n".join(g["text"] for g in grp) if sum(1 for g in grp if "|" in g["text"]) >= 2 else join_wrapped_lines([g["text"] for g in grp])
            blks.append({
                "bbox": [round(min(g["x0"] for g in grp), 2), round(min(g["y0"] for g in grp), 2), round(max(g["x1"] for g in grp), 2), round(max(g["y1"] for g in grp), 2)],
                "text": txt_j,
                "size": round(statistics.median(g["size"] for g in grp), 2),
                "bold": any(g["bold"] for g in grp),
            })
        pages.append({"page": p_num, "label": str(p_num), "width": w, "height": h, "blocks": blks, "image_bboxes": [], "ocr_used": False})
    return "stdlib_pdf_stream", False, pages


def order_page_xycut(blocks: List[Dict[str, Any]], width: float, height: float, repeated_sigs: set[str]) -> List[Tuple[int, Dict[str, Any]]]:
    kept = []
    for b in blocks:
        txt = clean_text(b["text"])
        if not txt:
            continue
        sig = re.sub(r"\d+", "#", txt.lower())
        in_margin = b["bbox"][3] <= 0.088 * height or b["bbox"][1] >= 0.912 * height
        is_pagenum = bool(re.fullmatch(r"(?:page\s*)?\d{1,5}", txt, re.I))
        if in_margin and (sig in repeated_sigs or is_pagenum or ("vol." in txt.lower() and b["bbox"][3] <= 0.068 * height)):
            continue
        b_copy = dict(b)
        b_copy["text"] = txt
        kept.append(b_copy)

    if not kept:
        return []
    min_x = min(b["bbox"][0] for b in kept)
    max_x = max(b["bbox"][2] for b in kept)
    cw = max(120.0, max_x - min_x)
    narrow = [b for b in kept if (b["bbox"][2] - b["bbox"][0]) <= 0.56 * cw]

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
                zeros = [gs + i for i, c in enumerate(occ) if c == 0]
                gutter = float(statistics.median(zeros))

    if gutter is None:
        kept.sort(key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
        return [(1, b) for b in kept]

    y_sorted = sorted(kept, key=lambda b: (b["bbox"][1], b["bbox"][0]))
    out: List[Tuple[int, Dict[str, Any]]] = []
    buf: List[Dict[str, Any]] = []

    def flush() -> None:
        if not buf:
            return
        left = sorted([b for b in buf if 0.5 * (b["bbox"][0] + b["bbox"][2]) <= gutter], key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
        right = sorted([b for b in buf if 0.5 * (b["bbox"][0] + b["bbox"][2]) > gutter], key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))
        out.extend((1, b) for b in left)
        out.extend((2, b) for b in right)
        buf.clear()

    for b in y_sorted:
        if (b["bbox"][0] < gutter - 18 and b["bbox"][2] > gutter + 18) or (b["bbox"][2] - b["bbox"][0]) > 0.64 * cw:
            flush()
            out.append((0, b))
        else:
            buf.append(b)
    flush()
    return out


def extract_protected_tokens(text: str) -> Dict[str, List[str]]:
    pats = FIDELITY_RULES.get("protected_patterns", {})
    found: Dict[str, List[str]] = {}
    for key, pat in pats.items():
        hits = [m.group(0).strip() for m in re.finditer(pat, text)]
        if hits:
            found[key] = list(dict.fromkeys(hits))
    return found


def extract_term_candidates(segments: List[Dict[str, Any]], source_lang: str = "en") -> Dict[str, Any]:
    full_text = "\n".join(s["source_text"] for s in segments if s["role"] != "reference")

    # 1. Explicit abbreviation definitions: "Density Functional Theory (DFT)" or "密度泛函理论（DFT）"
    abbr_defs: List[Dict[str, str]] = []
    seen_abbrs: set[str] = set()
    for m in re.finditer(r"\b([A-Za-z][A-Za-z\-]+(?:\s+[A-Za-z][A-Za-z\-]+){1,5})\s*\(([A-Z][A-Z0-9\-]{1,8})\)", full_text):
        phrase, abbr = m.group(1).strip(), m.group(2).strip()
        words = [w for w in phrase.split() if w.lower() not in {"of", "in", "for", "and", "the", "with", "by"}]
        if len(words) >= max(2, len(re.sub(r"[^A-Z]", "", abbr)) - 1) and phrase[0].lower() == abbr[0].lower() and abbr not in seen_abbrs:
            seen_abbrs.add(abbr)
            abbr_defs.append({"full_term": phrase, "abbreviation": abbr})
    for m in re.finditer(r"([\u4e00-\u9fff]{3,16})[（\(]([A-Z][A-Z0-9\-]{1,8})[）\)]", full_text):
        phrase, abbr = m.group(1).strip(), m.group(2).strip()
        if abbr not in seen_abbrs:
            seen_abbrs.add(abbr)
            abbr_defs.append({"full_term": phrase, "abbreviation": abbr})

    # 2. Bidirectional seed glossary matches
    seed_hits: List[Dict[str, Any]] = []
    for entry in SEED_GLOSSARY.get("entries", []):
        if source_lang == "zh":
            st, tt = entry["target_term"], entry["source_term"]
            rx = re.compile(re.escape(st))
        else:
            st, tt = entry["source_term"], entry["target_term"]
            rx = re.compile(rf"(?<![A-Za-z0-9]){re.escape(st)}(?:s|es)?(?![A-Za-z0-9])", re.I)
        matched_segs = [s["seg_id"] for s in segments if s.get("translatable", True) and rx.search(s["source_text"])]
        if matched_segs:
            seed_hits.append({
                "source_term": st,
                "target_term": tt,
                "domain": entry.get("domain", "general"),
                "rationale": entry.get("rationale", ""),
                "occurrence_segments": matched_segs,
            })

    # 3. Frequent technical phrases in paper (>=2 occurrences across segments)
    ngram_segs: Dict[str, List[str]] = collections.defaultdict(list)
    stop = {"the", "and", "for", "with", "that", "this", "from", "were", "was", "are", "have", "has", "been", "into", "under", "over", "between", "within", "only", "when", "than", "more", "most", "such", "each", "both", "also", "table", "figure", "section"}
    for s in segments:
        if s["role"] == "reference":
            continue
        if source_lang == "zh":
            for cjk_m in re.findall(r"[\u4e00-\u9fff]{3,8}", s["source_text"]):
                if cjk_m not in ngram_segs or s["seg_id"] not in ngram_segs[cjk_m]:
                    ngram_segs[cjk_m].append(s["seg_id"])
        else:
            words = re.findall(r"\b[A-Za-z][a-z\-]{2,}\b", s["source_text"].lower())
            seen_in_seg: set[str] = set()
            for n in (2, 3):
                for i in range(len(words) - n + 1):
                    gram = words[i : i + n]
                    if gram[0] in stop or gram[-1] in stop or any(len(w) < 3 for w in gram):
                        continue
                    phrase = " ".join(gram)
                    if phrase not in seen_in_seg:
                        seen_in_seg.add(phrase)
                        ngram_segs[phrase].append(s["seg_id"])

    frequent_phrases = [
        {"phrase": ph, "count": len(sids), "occurrence_segments": sids}
        for ph, sids in sorted(ngram_segs.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        if len(sids) >= 2 and not any(ph.lower() == sh["source_term"].lower() for sh in seed_hits)
    ][:30]

    # 4. Polysemous / false-friend alerts present in document
    polysemy_alerts = []
    for ff in SEED_GLOSSARY.get("false_friends_notes", []):
        w = ff["word"]
        rx = re.compile(rf"\b{re.escape(w)}(?:s|es|ed|ing)?\b", re.I)
        sids = [s["seg_id"] for s in segments if rx.search(s["source_text"])]
        if sids:
            polysemy_alerts.append({
                "word": w,
                "academic_meaning_guide": ff["academic_meaning"],
                "pitfall_to_avoid": ff["pitfall"],
                "occurrence_segments": sids,
            })

    return {
        "detected_source_language": source_lang,
        "seed_glossary_matches": seed_hits,
        "paper_abbreviation_definitions": abbr_defs,
        "frequent_technical_phrases": frequent_phrases,
        "polysemy_and_false_friend_alerts": polysemy_alerts,
    }


def _flatten_json_doc(doc: Dict[str, Any], prefix: str = "") -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    p_tag = f"{prefix}:" if prefix else ""
    if isinstance(doc.get("title"), str) and doc["title"].strip():
        rows.append({"paragraph_id": f"{p_tag}title", "section": "Title", "role": "title", "text": doc["title"]})
    abs_v = doc.get("abstract")
    if isinstance(abs_v, str) and abs_v.strip():
        rows.append({"paragraph_id": f"{p_tag}abstract", "section": "Abstract", "role": "paragraph", "text": abs_v})
    elif isinstance(abs_v, list):
        for i, item in enumerate(abs_v, start=1):
            t = item.get("text") if isinstance(item, dict) else str(item)
            if t and str(t).strip():
                rows.append({"paragraph_id": f"{p_tag}abs_{i}", "section": "Abstract", "role": "paragraph", "text": str(t)})

    if isinstance(doc.get("paragraphs"), list):
        rows.extend(r if isinstance(r, dict) else {"text": str(r)} for r in doc["paragraphs"])
    elif isinstance(doc.get("passages"), list):
        rows.extend(r if isinstance(r, dict) else {"text": str(r)} for r in doc["passages"])
    elif isinstance(doc.get("sections"), list):
        for s_i, sec in enumerate(doc["sections"], start=1):
            if isinstance(sec, dict):
                stitle = str(sec.get("title") or sec.get("heading") or f"Section {s_i}")
                rows.append({"paragraph_id": str(sec.get("id") or f"{p_tag}sec_{s_i}_h"), "section": stitle, "role": "heading", "text": stitle})
                if isinstance(sec.get("text"), str) and sec["text"].strip():
                    rows.append({"paragraph_id": f"{p_tag}sec_{s_i}_p1", "section": stitle, "text": sec["text"]})
                for p_i, p_item in enumerate(sec.get("paragraphs", []), start=1):
                    if isinstance(p_item, dict):
                        rows.append({**p_item, "section": p_item.get("section") or stitle})
                    elif isinstance(p_item, str) and p_item.strip():
                        rows.append({"paragraph_id": f"{p_tag}sec_{s_i}_p{p_i}", "section": stitle, "text": p_item})
                for t_i, tb in enumerate(sec.get("tables", []), start=1):
                    if isinstance(tb, dict) and (tb.get("caption") or tb.get("text") or tb.get("rows")):
                        t_txt = str(tb.get("caption") or "") + ("\n" + "\n".join(" | ".join(map(str, r)) for r in tb["rows"]) if isinstance(tb.get("rows"), list) else f"\n{tb.get('text', '')}")
                        rows.append({"paragraph_id": str(tb.get("id") or f"{p_tag}tab_{s_i}_{t_i}"), "section": stitle, "role": "table_content", "text": t_txt.strip()})
    elif isinstance(doc.get("text"), str) and doc["text"].strip():
        for c_i, c in enumerate(re.split(r"\n\s*\n", doc["text"]), start=1):
            if c.strip():
                rows.append({"paragraph_id": f"{p_tag}p_{c_i:04d}", "section": "Document", "text": c.strip()})

    for t_i, tb in enumerate(doc.get("tables") or [], start=1):
        if isinstance(tb, dict):
            cap = str(tb.get("caption") or "").strip()
            if cap:
                rows.append({"paragraph_id": str(tb.get("id") or f"{p_tag}table_{t_i}_cap"), "section": "Tables", "role": "table_caption", "text": cap})
            if isinstance(tb.get("rows"), list) and tb["rows"]:
                rows.append({"paragraph_id": f"{p_tag}table_{t_i}_grid", "section": "Tables", "role": "table_content", "text": "\n".join(" | ".join(map(str, r)) for r in tb["rows"])})
            elif isinstance(tb.get("text"), str) and tb["text"].strip():
                rows.append({"paragraph_id": f"{p_tag}table_{t_i}_txt", "section": "Tables", "role": "table_content", "text": tb["text"]})

    for f_i, fg in enumerate(doc.get("figures") or doc.get("captions") or [], start=1):
        if isinstance(fg, dict) and (fg.get("caption") or fg.get("text")):
            rows.append({"paragraph_id": str(fg.get("id") or f"{p_tag}fig_{f_i}"), "section": "Figures", "role": "figure_caption", "text": str(fg.get("caption") or fg.get("text"))})
    return rows


def segment_source(source_path: Path, out_dir: Path, page_allowlist: Optional[set[int]] = None, batch_chars: int = 1800) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = source_path.suffix.lower()

    raw_units: List[Dict[str, Any]] = []
    backend_used = "plain_text"
    is_encrypted = False
    untranslatable_notices: List[Dict[str, Any]] = []

    if ext == ".pdf":
        backend_used, is_encrypted, pages = extract_pdf_pages(source_path, page_allowlist)
        if is_encrypted:
            payload = {
                "source_file": str(source_path),
                "backend_used": backend_used,
                "is_encrypted": True,
                "status": "unverifiable",
                "segments": [],
                "untranslatable_notices": [{"page": 1, "reason": "Encrypted PDF locked by password"}],
            }
            (out_dir / "source_segments.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return payload

        sig_counts: collections.Counter[str] = collections.Counter()
        for p in pages:
            h = max(1.0, p["height"])
            for b in p["blocks"]:
                if b["bbox"][3] <= 0.09 * h or b["bbox"][1] >= 0.91 * h:
                    sig_counts[re.sub(r"\d+", "#", b["text"].strip().lower())] += 1
        repeated_sigs = {k for k, c in sig_counts.items() if c >= 2 and len(pages) >= 2}

        all_sizes = [b["size"] for p in pages for b in p["blocks"] if len(b["text"]) >= 30]
        modal_sz = statistics.median(all_sizes) if all_sizes else 10.0

        sec_path = "Front Matter"
        title_done = False
        for p in pages:
            if p.get("ocr_used"):
                untranslatable_notices.append({"page": p["page"], "reason": "Page lacked text layer; extracted via Tesseract OCR (verify numbers/symbols)."})
            ordered = order_page_xycut(p["blocks"], p["width"], p["height"], repeated_sigs)
            if not ordered:
                untranslatable_notices.append({"page": p["page"], "reason": "Page contains no extractable text layer (scanned or image-only, OCR unavailable)."})
                continue
            for idx, (col, b) in enumerate(ordered, start=1):
                txt = b["text"]
                low_s = txt.strip().lower().rstrip(":：")
                role = b.get("forced_role") or "paragraph"
                if role != "table_content":
                    if p["page"] == 1 and not title_done and idx <= 2 and b["size"] >= modal_sz * 1.2:
                        role = "title"
                        sec_path = "Title"
                        title_done = True
                    elif low_s in CANONICAL_UNNUMBERED_HEADINGS and len(txt) <= 60 and (b["bold"] or b["size"] >= modal_sz * 1.0):
                        role = "heading"
                        sec_path = "References" if low_s in {"references", "bibliography", "参考文献"} else txt.strip()
                    elif re.match(r"^(?:\d+(?:\.\d+){0,2}|[IVX]+\.)\s+[A-Z\u4e00-\u9fff]", txt) and "\n" not in txt and len(txt) <= 110 and (b["bold"] or b["size"] >= modal_sz * 1.02):
                        role = "heading"
                        sec_path = "References" if re.search(r"\b(?:references|bibliography)\b|参考文献", txt, re.I) else txt
                    elif re.match(r"^(?:Fig\.?|Figure|图)\s*[S]?\d+", txt, re.I):
                        role = "figure_caption"
                    elif re.match(r"^(?:Table|Tab\.?|表|续表)\s*[S]?\d+", txt, re.I):
                        role = "table_caption"
                    elif "|" in txt and len(txt.splitlines()) >= 2:
                        role = "table_content"
                    elif sec_path == "References":
                        role = "reference"
                    elif re.search(r"\((?:Eq\.?\s*)?\d+[a-z]?\)\s*$", txt) and any(op in txt for op in ("=", "≤", "≥", "≈", "+", "-")):
                        role = "equation"
                    elif b["bbox"][1] >= 0.84 * p["height"] and b["size"] <= 0.93 * modal_sz and re.match(r"^[*†‡§\d]", txt):
                        role = "footnote"

                raw_units.append({
                    "page": p["page"],
                    "printed_page_label": p["label"],
                    "column": col,
                    "section_path": sec_path,
                    "role": role,
                    "block_id": f"p{p['page']:03d}_b{idx:03d}",
                    "bbox": b["bbox"],
                    "text": txt,
                })
    elif ext == ".json":
        backend_used = "structured_json"
        data = json.loads(source_path.read_text(encoding="utf-8", errors="replace"))
        rows: List[Dict[str, Any]] = []
        if isinstance(data, dict):
            multi = data.get("documents") or data.get("papers") or data.get("sources")
            if isinstance(multi, list) and multi and isinstance(multi[0], dict):
                for d_i, doc in enumerate(multi, start=1):
                    dsid = str(doc.get("source_id") or doc.get("id") or f"doc{d_i}")
                    rows.extend(_flatten_json_doc(doc, prefix=dsid))
            else:
                rows.extend(_flatten_json_doc(data))
        elif isinstance(data, list):
            rows = [r if isinstance(r, dict) else {"text": str(r)} for r in data]

        for idx, row in enumerate(rows, start=1):
            txt = clean_text(str(row.get("text") or row.get("content") or row.get("body") or ""))
            if not txt:
                continue
            pid = str(row.get("paragraph_id") or row.get("id") or f"p_{idx:04d}")
            sec = str(row.get("section") or row.get("section_path") or row.get("heading") or "Document")
            role = str(row.get("role") or (
                "figure_caption" if re.match(r"^(?:Fig\.?|Figure|图)\s*\d+", txt, re.I) else (
                    "table_caption" if re.match(r"^(?:Table|Tab\.?|表)\s*\d+", txt, re.I) else "paragraph"
                )
            ))
            raw_units.append({
                "page": row.get("page"),  # Stays None when JATS/JSON has no PDF page
                "printed_page_label": str(row["page"]) if row.get("page") is not None else pid,
                "column": 1,
                "section_path": sec,
                "role": role,
                "block_id": pid,
                "bbox": row.get("bbox"),
                "text": txt,
            })
    elif ext == ".docx":
        backend_used = "stdlib_docx"
        try:
            with zipfile.ZipFile(source_path, "r") as zf:
                root = ET.fromstring(zf.read("word/document.xml"))
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            w_ns = f"{{{ns['w']}}}"
            sec_path = "Document"
            idx = 0
            body_el = root.find("w:body", ns) or root
            for child in list(body_el):
                ctag = child.tag.split("}")[-1]
                if ctag == "p":
                    txt = clean_text("".join(t.text for t in child.findall(".//w:t", ns) if t.text))
                    if not txt:
                        continue
                    idx += 1
                    pstyle_el = child.find("./w:pPr/w:pStyle", ns)
                    pstyle = (pstyle_el.attrib.get(f"{w_ns}val", "") if pstyle_el is not None else "").lower()
                    if "title" in pstyle and "subtitle" not in pstyle:
                        role = "title"
                        sec_path = txt
                    elif "heading" in pstyle or txt.strip().lower() in CANONICAL_UNNUMBERED_HEADINGS:
                        role = "heading"
                        sec_path = "References" if re.search(r"^(?:references|bibliography|参考文献)$", txt.strip(), re.I) else txt
                    elif sec_path == "References":
                        role = "reference"
                    elif re.match(r"^(?:Table|Tab\.?|表)\s*\d+", txt, re.I):
                        role = "table_caption"
                    elif re.match(r"^(?:Fig\.?|Figure|图)\s*\d+", txt, re.I):
                        role = "figure_caption"
                    else:
                        role = "paragraph"
                    raw_units.append({
                        "page": None,
                        "printed_page_label": f"docx_p{idx:04d}",
                        "column": 1,
                        "section_path": sec_path,
                        "role": role,
                        "block_id": f"docx_p{idx:04d}",
                        "bbox": None,
                        "text": txt,
                    })
                elif ctag == "tbl":
                    t_rows = []
                    for tr in child.findall(".//w:tr", ns):
                        cells = [clean_text("".join(t.text for t in tc.findall(".//w:t", ns) if t.text)).replace("\n", " ") for tc in tr.findall("./w:tc", ns)]
                        if any(cells):
                            t_rows.append(" | ".join(cells))
                    if t_rows:
                        idx += 1
                        raw_units.append({
                            "page": None,
                            "printed_page_label": f"docx_tbl{idx:04d}",
                            "column": 1,
                            "section_path": sec_path,
                            "role": "table_content",
                            "block_id": f"docx_tbl{idx:04d}",
                            "bbox": None,
                            "text": "\n".join(t_rows),
                        })
        except Exception as exc:
            untranslatable_notices.append({"page": None, "reason": f"Failed to parse DOCX: {exc}"})
    elif ext == ".xml":
        backend_used = "stdlib_jats_xml"
        try:
            root = ET.fromstring(source_path.read_text(encoding="utf-8", errors="replace"))
            idx = 0

            def walk_xml(node: ET.Element, cur_sec: str, in_ref: bool = False) -> None:
                nonlocal idx
                tag = node.tag.split("}")[-1].lower()
                if tag in {"ref-list", "back"}:
                    in_ref = True
                if tag == "article-title" and not in_ref:
                    txt = clean_text("".join(node.itertext()))
                    if txt:
                        idx += 1
                        pid = node.attrib.get("id") or f"xml_title_{idx:04d}"
                        raw_units.append({"page": None, "printed_page_label": pid, "column": 1, "section_path": "Title", "role": "title", "block_id": pid, "bbox": None, "text": txt})
                    return
                if tag == "abstract":
                    cur_sec = "Abstract"
                elif tag == "sec":
                    t_el = node.find("title")
                    if t_el is not None:
                        htxt = clean_text("".join(t_el.itertext()))
                        if htxt:
                            cur_sec = htxt
                            idx += 1
                            pid = node.attrib.get("id") or f"xml_sec_{idx:04d}"
                            raw_units.append({"page": None, "printed_page_label": pid, "column": 1, "section_path": cur_sec, "role": "heading", "block_id": pid, "bbox": None, "text": htxt})
                elif tag == "table-wrap":
                    tid = node.attrib.get("id") or f"xml_tbl_{idx+1:04d}"
                    cap_el = node.find("caption")
                    if cap_el is not None:
                        ctxt = clean_text("".join(cap_el.itertext()))
                        if ctxt:
                            idx += 1
                            raw_units.append({"page": None, "printed_page_label": f"{tid}_cap", "column": 1, "section_path": cur_sec, "role": "table_caption", "block_id": f"{tid}_cap", "bbox": None, "text": ctxt})
                    rows_txt = []
                    for tr in node.iter():
                        if tr.tag.split("}")[-1].lower() == "tr":
                            cells = [clean_text("".join(c.itertext())).replace("\n", " ") for c in tr if c.tag.split("}")[-1].lower() in {"th", "td"}]
                            if any(cells):
                                rows_txt.append(" | ".join(cells))
                    if rows_txt:
                        idx += 1
                        raw_units.append({"page": None, "printed_page_label": tid, "column": 1, "section_path": cur_sec, "role": "table_content", "block_id": tid, "bbox": None, "text": "\n".join(rows_txt)})
                    return
                elif tag == "fig":
                    fid = node.attrib.get("id") or f"xml_fig_{idx+1:04d}"
                    cap_el = node.find("caption")
                    if cap_el is not None:
                        ctxt = clean_text("".join(cap_el.itertext()))
                        if ctxt:
                            idx += 1
                            raw_units.append({"page": None, "printed_page_label": fid, "column": 1, "section_path": cur_sec, "role": "figure_caption", "block_id": fid, "bbox": None, "text": ctxt})
                    return
                elif tag == "ref":
                    rtxt = clean_text(" ".join(node.itertext()))
                    if rtxt:
                        idx += 1
                        rid = node.attrib.get("id") or f"xml_ref_{idx:04d}"
                        raw_units.append({"page": None, "printed_page_label": rid, "column": 1, "section_path": "References", "role": "reference", "block_id": rid, "bbox": None, "text": rtxt})
                    return
                elif tag == "p" and not in_ref:
                    txt = clean_text("".join(node.itertext()))
                    if txt:
                        idx += 1
                        pid = node.attrib.get("id") or f"xml_p{idx:04d}"
                        raw_units.append({"page": None, "printed_page_label": pid, "column": 1, "section_path": cur_sec, "role": "paragraph", "block_id": pid, "bbox": None, "text": txt})
                    return

                for ch in list(node):
                    walk_xml(ch, cur_sec, in_ref)

            walk_xml(root, "Body", False)
        except Exception as exc:
            untranslatable_notices.append({"page": None, "reason": f"Failed to parse XML: {exc}"})
    elif ext in {".html", ".htm"}:
        backend_used = "stdlib_html"
        hp = _SimpleHTMLSegmenter()
        hp.feed(source_path.read_text(encoding="utf-8", errors="replace"))
        sec_path = "Document"
        for idx, (role, txt) in enumerate(hp.units, start=1):
            if role in {"title", "heading"}:
                sec_path = "References" if re.search(r"^(?:references|bibliography|参考文献)$", txt.strip(), re.I) else txt
            elif sec_path == "References":
                role = "reference"
            raw_units.append({
                "page": None,
                "printed_page_label": f"html_b{idx:04d}",
                "column": 1,
                "section_path": sec_path,
                "role": role,
                "block_id": f"html_b{idx:04d}",
                "bbox": None,
                "text": txt,
            })
    elif ext == ".tex":
        backend_used = "latex_source"
        raw_tex = source_path.read_text(encoding="utf-8", errors="replace")
        # Strip pure comment lines while keeping line provenance clean
        clean_lines = [ln for ln in raw_tex.splitlines() if not ln.lstrip().startswith("%")]
        tex_body = "\n".join(clean_lines)
        m_doc = re.search(r"\\begin\{document\}([\s\S]*?)\\end\{document\}", tex_body)
        preamble = tex_body[: m_doc.start()] if m_doc else ""
        content = m_doc.group(1) if m_doc else tex_body
        idx = 0
        m_title = re.search(r"\\title\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", preamble + "\n" + content)
        if m_title:
            idx += 1
            raw_units.append({"page": None, "printed_page_label": "tex_title", "column": 1, "section_path": "Title", "role": "title", "block_id": "tex_title", "bbox": None, "text": clean_text(m_title.group(1))})
        sec_path = "Front Matter"
        for chunk in [c.strip() for c in re.split(r"\n\s*\n", content) if c.strip()]:
            if re.fullmatch(r"\\(?:maketitle|tableofcontents|newpage|clearpage)", chunk):
                continue
            idx += 1
            m_sec = re.match(r"^\\(?:part|chapter|section|subsection|subsubsection)\*?\{([^}]+)\}", chunk)
            if m_sec:
                sec_path = m_sec.group(1).strip()
                raw_units.append({"page": None, "printed_page_label": f"tex_b{idx:04d}", "column": 1, "section_path": sec_path, "role": "heading", "block_id": f"tex_b{idx:04d}", "bbox": None, "text": sec_path})
                rest = chunk[m_sec.end():].strip()
                if rest:
                    idx += 1
                    raw_units.append({"page": None, "printed_page_label": f"tex_b{idx:04d}", "column": 1, "section_path": sec_path, "role": "paragraph", "block_id": f"tex_b{idx:04d}", "bbox": None, "text": clean_text(rest)})
                continue
            role = "table_content" if "\\begin{tabular" in chunk else (
                "equation" if re.search(r"\\begin\{(?:equation|align|gather)", chunk) else (
                    "reference" if "\\bibitem" in chunk or sec_path.lower() in {"references", "bibliography"} else "paragraph"
                )
            )
            raw_units.append({"page": None, "printed_page_label": f"tex_b{idx:04d}", "column": 1, "section_path": sec_path, "role": role, "block_id": f"tex_b{idx:04d}", "bbox": None, "text": clean_text(chunk)})
    else:
        # Markdown / Plain text segmentation (honest page=None, never fabricate page=1!)
        backend_used = "markdown_or_text"
        raw_text = source_path.read_text(encoding="utf-8", errors="replace")
        sec_path = "Document"
        chunks = [c.strip() for c in re.split(r"\n\s*\n", raw_text) if c.strip()]
        for idx, ch in enumerate(chunks, start=1):
            role = "paragraph"
            if ch.startswith("#"):
                role = "heading"
                sec_path = ch.lstrip("#").strip()
                if idx == 1 and ch.startswith("# "):
                    role = "title"
                elif re.search(r"^(?:references|bibliography|参考文献)$", sec_path, re.I):
                    sec_path = "References"
            elif sec_path == "References":
                role = "reference"
            elif "|" in ch and len(ch.splitlines()) >= 2:
                role = "table_content"
            elif re.match(r"^(?:Table|Tab\.?|表)\s*\d+", ch, re.I):
                role = "table_caption"
            elif re.match(r"^(?:Fig\.?|Figure|图)\s*\d+", ch, re.I):
                role = "figure_caption"
            raw_units.append({
                "page": None,
                "printed_page_label": f"txt_b{idx:04d}",
                "column": 1,
                "section_path": sec_path,
                "role": role,
                "block_id": f"txt_b{idx:04d}",
                "bbox": None,
                "text": clean_text(ch),
            })

    # Stitch cross-column / cross-page broken paragraphs (ONLY when numeric PDF pages exist!)
    stitched: List[Dict[str, Any]] = []
    for u in raw_units:
        prev = stitched[-1] if stitched else None
        can_stitch_pdf = (
            prev is not None
            and prev.get("page") is not None
            and u.get("page") is not None
            and prev["role"] == "paragraph"
            and u["role"] == "paragraph"
            and prev["section_path"] == u["section_path"]
            and (u["page"] > prev["page"] or u["column"] > prev["column"])
            and not re.search(r"[.!?。！？:：;；]$", prev["text"].strip())
            and bool(re.match(r"^[a-z(,]", u["text"].strip()))
        )
        if can_stitch_pdf and prev is not None:
            prev["text"] = join_wrapped_lines([prev["text"], u["text"]])
            prev["page_end"] = u["page"]
        else:
            u["page_end"] = u.get("page")
            stitched.append(u)

    segments: List[Dict[str, Any]] = []
    for i, u in enumerate(stitched, start=1):
        seg_id = f"S{i:04d}"
        sents = split_academic_sentences(u["text"])
        garbled = bool(re.search(r"\(cid:\d+\)|\ufffd", u["text"]))
        translatable = u["role"] != "reference" and not garbled
        segments.append({
            "seg_id": seg_id,
            "order": i,
            "role": u["role"],
            "translatable": translatable,
            "untranslatable_reason": "Garbled CID font glyphs in source" if garbled else ("Bibliography entry kept in original citation form" if u["role"] == "reference" else None),
            "page": u.get("page"),
            "page_end": u.get("page_end"),
            "printed_page_label": u.get("printed_page_label"),
            "column": u.get("column", 1),
            "section_path": u["section_path"],
            "block_id": u["block_id"],
            "bbox": u.get("bbox"),
            "source_text": u["text"],
            "source_sentences": [{"sent_id": f"{seg_id}.{k}", "text": st} for k, st in enumerate(sents, start=1)],
            "protected_tokens": extract_protected_tokens(u["text"]),
        })

    detected_src_lang = detect_text_lang("\n".join(s["source_text"] for s in segments[:40]))
    candidates = extract_term_candidates(segments, source_lang=detected_src_lang)

    # Build context-carrying translation batches (~1800 chars each, safe for 16K DeepSeek-Reasoner turns)
    batches: List[Dict[str, Any]] = []
    cur_batch: List[Dict[str, Any]] = []
    cur_len = 0
    prev_tail = ""
    for seg in segments:
        if not seg["translatable"]:
            continue
        s_len = len(seg["source_text"])
        if cur_batch and cur_len + s_len > batch_chars:
            batches.append({
                "batch_id": f"B{len(batches) + 1:03d}",
                "prev_context_tail": prev_tail,
                "segment_ids": [x["seg_id"] for x in cur_batch],
                "segments": cur_batch,
            })
            prev_tail = cur_batch[-1]["source_text"][-240:]
            cur_batch = []
            cur_len = 0
        cur_batch.append({
            "seg_id": seg["seg_id"],
            "role": seg["role"],
            "page": seg["page"],
            "block_id": seg["block_id"],
            "section_path": seg["section_path"],
            "source_text": seg["source_text"],
            "protected_tokens": seg["protected_tokens"],
        })
        cur_len += s_len
    if cur_batch:
        batches.append({
            "batch_id": f"B{len(batches) + 1:03d}",
            "prev_context_tail": prev_tail,
            "segment_ids": [x["seg_id"] for x in cur_batch],
            "segments": cur_batch,
        })

    seg_payload = {
        "source_file": str(source_path),
        "backend_used": backend_used,
        "detected_source_lang": detected_src_lang,
        "is_encrypted": False,
        "status": "success" if not untranslatable_notices else "partial",
        "total_segments": len(segments),
        "translatable_segments": sum(1 for s in segments if s["translatable"]),
        "untranslatable_notices": untranslatable_notices,
        "segments": segments,
    }
    (out_dir / "source_segments.json").write_text(json.dumps(seg_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "term_candidates.json").write_text(json.dumps(candidates, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "translation_batches.json").write_text(json.dumps({"batch_count": len(batches), "batches": batches}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return seg_payload


def parse_page_range(spec: Optional[str]) -> Optional[set[int]]:
    if not spec:
        return None
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-", 1)
            pages.update(range(int(a), int(b) + 1))
        elif part.isdigit():
            pages.add(int(part))
    return pages or None


def main() -> int:
    parser = argparse.ArgumentParser(description="Segment scientific document and extract protected tokens + term candidates.")
    parser.add_argument("--source", required=True, help="Path to source PDF/JSON/XML/DOCX/HTML/TEX/MD/TXT")
    parser.add_argument("--out-dir", required=True, help="Output directory (e.g., /app/work/segmented)")
    parser.add_argument("--pages", default=None, help="Optional page range e.g. '1-3,5'")
    parser.add_argument("--batch-chars", type=int, default=1800)
    args = parser.parse_args()

    res = segment_source(Path(args.source), Path(args.out_dir), parse_page_range(args.pages), args.batch_chars)
    print(json.dumps({
        "status": res["status"],
        "backend_used": res["backend_used"],
        "detected_source_lang": res.get("detected_source_lang"),
        "total_segments": res.get("total_segments", 0),
        "translatable_segments": res.get("translatable_segments", 0),
        "untranslatable_notices": res.get("untranslatable_notices", []),
        "out_dir": args.out_dir,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
