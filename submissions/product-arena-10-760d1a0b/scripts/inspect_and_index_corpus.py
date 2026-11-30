#!/usr/bin/env python3
"""
inspect_and_index_corpus.py — Multi-Paper Corpus Inspector, Manifest Reconciler & Formula-Aware Indexer

Designed specifically for multi-document Literature Knowledge Graph construction:
1. Reconciles corpus-manifest.json + primary-material.json + secondary-material.json +
   material.json + JATS XML (secondary-publisher.xml) + PDF/MD/TXT without double-counting
   passages or creating ghost sources.
2. Maps every paper file and role alias ('primary', 'secondary', filenames, DOIs) to its exact
   manifest source_id while exporting source_aliases for downstream tolerance.
3. Strictly isolates per-paper metadata (root case.json DOI/title/authors apply ONLY as fallback
   to Paper 1, NEVER copied onto Paper 2).
4. Preserves exact JATS paragraph_id locations (location_type="jats_paragraph_id", page=null)
   and attaches xml_formula_text from JATS XML (preserving <sub/>, <sup/>, <tex-math/>).
5. Computes content_sha256 over NFKC-normalized alphanumeric/CJK text so same-paper .json + .md
   formats yield identical hashes (never mistaken for cross-paper corroboration).
6. Emits /app/work/corpus_digest.md and saves an early honest partial /app/output/result.json.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


SKIP_JSON_NAMES = {
    "case.json",
    "corpus-manifest.json",
    "manifest.json",
    "metadata.json",
    "constraints.json",
    "output_contract.json",
    "schema.json",
}

SKIP_DOC_NAMES = {
    "task.md",
    "instruction.md",
    "instructions.md",
    "readme.md",
    "skill.md",
    "style_guide.md",
    "license.md",
    "license.txt",
}

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "were", "was", "are", "have", "has",
    "had", "not", "but", "into", "under", "over", "between", "through", "during", "after",
    "before", "using", "used", "study", "paper", "results", "methods", "table", "figure",
    "fig", "sec", "section", "data", "showed", "shown", "shows", "observed", "based", "both",
    "each", "more", "less", "than", "high", "low", "new", "two", "one", "three", "also",
    "can", "may", "our", "their", "these", "those", "which", "while", "where", "when", "such",
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def norm_for_content_hash(text: str) -> str:
    nfkc = unicodedata.normalize("NFKC", text)
    nfkc = nfkc.replace("−", "-").replace("μ", "u").replace("µ", "u")
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", nfkc.lower())


def default_value_for_spec(spec: Any, field_name: str = "") -> Any:
    if isinstance(spec, dict):
        if "default" in spec:
            return spec["default"]
        t = spec.get("type")
        if isinstance(t, list):
            t = next((x for x in t if x != "null"), t[0] if t else "")
        t_str = str(t or "").lower()
        if t_str == "array" or "items" in spec:
            return []
        if t_str == "object" or "properties" in spec:
            props = spec.get("properties")
            return {k: default_value_for_spec(v, k) for k, v in props.items()} if isinstance(props, dict) else {}
        if t_str == "boolean":
            return False
        if t_str in {"integer", "number"}:
            return 0
        if t_str == "string":
            return ""
        return None
    if isinstance(spec, list):
        return []
    fn = field_name.lower()
    if any(fn.endswith(sfx) for sfx in ("s", "_list", "_log", "_history", "nodes", "edges", "queries", "sources", "conflicts")):
        return []
    if any(k in fn for k in ("graph", "summary", "results", "uncertainty", "identification")):
        return {}
    return None


def local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def render_xml_formula_text(el: ET.Element) -> Tuple[str, bool]:
    """Recursively serialize JATS XML element preserving <sub/>, <sup/>, and <tex-math/>."""
    has_formula = False

    def _walk(node: ET.Element) -> str:
        nonlocal has_formula
        tname = local_tag(node.tag).lower()
        if tname in {"tex-math", "latex"}:
            has_formula = True
            inner = "".join(node.itertext()).strip()
            return f" ${inner}$ " if inner and not inner.startswith("$") else f" {inner} "
        if tname in {"inline-formula", "disp-formula"}:
            has_formula = True
            tex_nodes = [c for c in node.iter() if local_tag(c.tag).lower() in {"tex-math", "latex"}]
            if tex_nodes:
                tex_str = " ".join("".join(tn.itertext()).strip() for tn in tex_nodes if "".join(tn.itertext()).strip())
                plain_other = clean_ws("".join(
                    t for c in node.iter()
                    if local_tag(c.tag).lower() not in {"tex-math", "latex"}
                    for t in ([c.text or ""] if c is node else [c.text or "", c.tail or ""])
                ))
                if tex_str and plain_other and tex_str not in plain_other:
                    return f" {tex_str} ({plain_other}) "
                if tex_str:
                    return f" {tex_str} "
        chunks: List[str] = []
        if node.text:
            chunks.append(node.text)
        for child in list(node):
            ctag = local_tag(child.tag).lower()
            c_inner = _walk(child)
            if ctag == "sub":
                has_formula = True
                chunks.append(f"_{{{c_inner.strip()}}}")
            elif ctag == "sup":
                has_formula = True
                chunks.append(f"^{{{c_inner.strip()}}}")
            else:
                chunks.append(c_inner)
            if child.tail:
                chunks.append(child.tail)
        return "".join(chunks)

    rendered = clean_ws(_walk(el))
    return rendered, has_formula


def extract_xml_metadata_and_passages(xml_path: Path, fallback_sid: str) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    tree = ET.parse(str(xml_path))
    root = tree.getroot()
    meta: Dict[str, Any] = {"xml_file": str(xml_path)}

    for aid in root.iter():
        if local_tag(aid.tag).lower() == "article-id":
            ptype = (aid.attrib.get("pub-id-type") or "").lower()
            val = clean_ws("".join(aid.itertext()))
            if ptype == "doi" and val:
                meta["doi"] = val
            elif val and "id" not in meta:
                meta["article_id"] = val
        elif local_tag(aid.tag).lower() == "article-title" and "title" not in meta:
            tval = clean_ws("".join(aid.itertext()))
            if tval:
                meta["title"] = tval

    passages: List[Dict[str, Any]] = []
    idx = 0

    def _xml_id(elem: ET.Element, prefix: str, n: int) -> str:
        return (
            elem.attrib.get("id")
            or elem.attrib.get("{http://www.w3.org/XML/1998/namespace}id")
            or elem.attrib.get("rid")
            or f"{prefix}{n:04d}"
        )

    # Track parent section titles
    parent_sec: Dict[ET.Element, str] = {}
    for sec in root.iter():
        if local_tag(sec.tag).lower() in {"sec", "abstract"}:
            stitle = "Abstract" if local_tag(sec.tag).lower() == "abstract" else "JATS Section"
            for ch in list(sec):
                if local_tag(ch.tag).lower() in {"title", "label"}:
                    txt_t = clean_ws("".join(ch.itertext()))
                    if txt_t:
                        stitle = txt_t
                        break
            for desc in sec.iter():
                if desc is not sec:
                    parent_sec[desc] = stitle

    for el in root.iter():
        lt = local_tag(el.tag).lower()
        if lt in {"p", "table-wrap", "disp-formula"}:
            # Skip nested <p> inside <table-wrap> or caption if we also index or vice versa:
            # Prefer <p> anywhere and <table-wrap> caption+table text when id is on table-wrap
            if lt == "table-wrap" and not (el.attrib.get("id") or el.attrib.get("{http://www.w3.org/XML/1998/namespace}id")):
                continue
            if lt == "disp-formula" and not (el.attrib.get("id") or el.attrib.get("{http://www.w3.org/XML/1998/namespace}id")):
                continue
            plain = clean_ws("".join(el.itertext()))
            if len(plain) < 4:
                continue
            formula_txt, has_f = render_xml_formula_text(el)
            idx += 1
            prefix = "xml_tbl" if lt == "table-wrap" else ("xml_eq" if lt == "disp-formula" else "xml_p")
            pid = _xml_id(el, prefix, idx)
            p_entry: Dict[str, Any] = {
                "uid": f"{fallback_sid}:{pid}",
                "source_id": fallback_sid,
                "paragraph_id": pid,
                "location_type": "jats_paragraph_id",
                "page": None,
                "section": parent_sec.get(el, "JATS XML"),
                "source_file": str(xml_path),
                "text": plain,
            }
            if has_f or formula_txt != plain:
                p_entry["xml_formula_text"] = formula_txt
                p_entry["has_xml_formula"] = True
            passages.append(p_entry)

    return meta, passages


def parse_manifest(manifest_path: Path) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str], List[str]]:
    """
    Parse corpus-manifest.json in any layout:
      - list of dicts
      - dict with sources/papers/documents/corpus/materials/files list
      - role-keyed dict {"primary": {...}, "secondary": {...}}
    Returns (sources_meta, alias_to_canonical_sid, ordered_sids).
    """
    mdata = json.loads(manifest_path.read_text(encoding="utf-8-sig", errors="replace"))
    sources_meta: Dict[str, Dict[str, Any]] = {}
    aliases: Dict[str, str] = {}
    ordered_sids: List[str] = []

    raw_entries: List[Tuple[Optional[str], Dict[str, Any]]] = []
    if isinstance(mdata, list):
        for ent in mdata:
            if isinstance(ent, dict):
                raw_entries.append((None, ent))
    elif isinstance(mdata, dict):
        list_found = None
        for k in ("sources", "papers", "documents", "corpus", "materials", "files", "items"):
            if isinstance(mdata.get(k), list):
                list_found = mdata[k]
                break
        if list_found is not None:
            for ent in list_found:
                if isinstance(ent, dict):
                    raw_entries.append((None, ent))
        else:
            # Role-keyed dict e.g. {"primary": {...}, "secondary": {...}}
            for rk, rv in mdata.items():
                if isinstance(rv, dict) and any(f in rv for f in ("doi", "title", "source_id", "id", "file", "path", "authors", "sha256")):
                    raw_entries.append((str(rk), rv))

    def _reg_alias(alias: Optional[str], canonical: str) -> None:
        if not alias:
            return
        a = str(alias).strip()
        if not a:
            return
        aliases.setdefault(a, canonical)
        aliases.setdefault(a.lower(), canonical)

    for idx, (role_key, ent) in enumerate(raw_entries):
        sid = str(
            ent.get("source_id")
            or ent.get("id")
            or ent.get("paper_id")
            or ent.get("doc_id")
            or role_key
            or f"paper_{idx + 1}"
        ).strip()
        rec = dict(ent)
        rec["source_id"] = sid
        if role_key and "role" not in rec:
            rec["role"] = role_key
        sources_meta[sid] = rec
        if sid not in ordered_sids:
            ordered_sids.append(sid)

        _reg_alias(sid, sid)
        _reg_alias(role_key, sid)
        _reg_alias(ent.get("id"), sid)
        _reg_alias(ent.get("role"), sid)
        if ent.get("doi"):
            _reg_alias(str(ent["doi"]), sid)

        for fk in ("file", "path", "json_file", "material_file", "xml_file", "publisher_xml", "source_file"):
            fv = ent.get(fk)
            if isinstance(fv, str) and fv.strip():
                fp = Path(fv.strip())
                _reg_alias(fp.name, sid)
                _reg_alias(fp.stem, sid)
        if isinstance(ent.get("files"), list):
            for fv in ent["files"]:
                if isinstance(fv, str) and fv.strip():
                    fp = Path(fv.strip())
                    _reg_alias(fp.name, sid)
                    _reg_alias(fp.stem, sid)

    # Guarantee 'primary' and 'secondary' role aliases map cleanly to Paper 1 & Paper 2
    if ordered_sids:
        p1_sid = aliases.get("primary") or ordered_sids[0]
        _reg_alias("primary", p1_sid)
        _reg_alias("primary-material", p1_sid)
        _reg_alias("primary-material.json", p1_sid)
        _reg_alias("primary-publisher", p1_sid)
        _reg_alias("primary-publisher.xml", p1_sid)
        if len(ordered_sids) >= 2:
            p2_candidates = [s for s in ordered_sids if s != p1_sid]
            p2_sid = aliases.get("secondary") or (p2_candidates[0] if p2_candidates else ordered_sids[1])
            _reg_alias("secondary", p2_sid)
            _reg_alias("secondary-material", p2_sid)
            _reg_alias("secondary-material.json", p2_sid)
            _reg_alias("secondary-publisher", p2_sid)
            _reg_alias("secondary-publisher.xml", p2_sid)

    return sources_meta, aliases, ordered_sids


def extract_doc_passages(
    doc: Dict[str, Any],
    sid: str,
    source_file: str,
) -> List[Dict[str, Any]]:
    """Extract passages from any single-paper JSON structure (flat paragraphs, nested sections, abstract, body, tables)."""
    out: List[Dict[str, Any]] = []
    seen_local_pids: Set[str] = set()
    auto_idx = 0

    def _add(pid: Optional[str], text: str, section: str) -> None:
        nonlocal auto_idx
        t = clean_ws(text)
        if not t:
            return
        auto_idx += 1
        final_pid = str(pid or f"p_{auto_idx:04d}").strip()
        if final_pid in seen_local_pids:
            # Keep first or append if genuinely distinct? If exact same pid & same text, skip
            return
        seen_local_pids.add(final_pid)
        out.append({
            "uid": f"{sid}:{final_pid}",
            "source_id": sid,
            "paragraph_id": final_pid,
            "location_type": "jats_paragraph_id",
            "page": None,
            "section": section or "Body",
            "source_file": source_file,
            "text": t,
        })

    def _walk_rows(rows: Any, default_sec: str) -> None:
        if isinstance(rows, str):
            _add(None, rows, default_sec)
            return
        if not isinstance(rows, list):
            return
        for row in rows:
            if isinstance(row, dict):
                # Could be a paragraph dict or a nested section dict
                if any(k in row for k in ("paragraphs", "passages", "subsections", "children")) and not (row.get("text") or row.get("content")):
                    sec_name = str(row.get("section") or row.get("title") or row.get("heading") or default_sec)
                    _walk_section(row, sec_name)
                    continue
                pid = row.get("paragraph_id") or row.get("id") or row.get("para_id") or row.get("xml_id")
                txt = str(row.get("text") or row.get("content") or row.get("body") or row.get("value") or "")
                sec = str(row.get("section") or row.get("section_path") or row.get("heading") or default_sec)
                _add(str(pid) if pid else None, txt, sec)
            elif isinstance(row, str):
                _add(None, row, default_sec)

    def _walk_section(sec_obj: Dict[str, Any], parent_heading: str = "") -> None:
        heading = str(sec_obj.get("title") or sec_obj.get("heading") or sec_obj.get("section") or sec_obj.get("name") or parent_heading or "Body").strip()
        if parent_heading and heading != parent_heading and not heading.startswith(parent_heading):
            sec_label = f"{parent_heading} > {heading}"
        else:
            sec_label = heading
        if any(k in sec_obj for k in ("paragraphs", "passages", "items", "chunks")):
            _walk_rows(sec_obj.get("paragraphs") or sec_obj.get("passages") or sec_obj.get("items") or sec_obj.get("chunks"), sec_label)
        elif isinstance(sec_obj.get("text") or sec_obj.get("content") or sec_obj.get("body"), (str, list)):
            val = sec_obj.get("text") or sec_obj.get("content") or sec_obj.get("body")
            if isinstance(val, str):
                spid = sec_obj.get("paragraph_id") or sec_obj.get("section_id") or sec_obj.get("id")
                _add(str(spid) if spid else None, val, sec_label)
            else:
                _walk_rows(val, sec_label)
        for sub_k in ("subsections", "sections", "children"):
            if isinstance(sec_obj.get(sub_k), list):
                for child in sec_obj[sub_k]:
                    if isinstance(child, dict):
                        _walk_section(child, sec_label)

    # 1. Abstract (if present and not already inside paragraphs)
    abs_val = doc.get("abstract")
    if isinstance(abs_val, str) and clean_ws(abs_val):
        # Check if paragraphs already carry abstract with explicit ID
        flat_p = doc.get("paragraphs") or doc.get("passages") or []
        already_has_abs = any(
            isinstance(r, dict) and clean_ws(str(r.get("text") or r.get("content") or "")) == clean_ws(abs_val)
            for r in (flat_p if isinstance(flat_p, list) else [])
        )
        if not already_has_abs:
            _add(doc.get("abstract_id") or "abstract", abs_val, "Abstract")
    elif isinstance(abs_val, list):
        _walk_rows(abs_val, "Abstract")
    elif isinstance(abs_val, dict):
        _walk_section(abs_val, "Abstract")

    # 2. Flat paragraphs / passages / items / chunks
    for flat_key in ("paragraphs", "passages", "items", "chunks"):
        if isinstance(doc.get(flat_key), list):
            _walk_rows(doc[flat_key], "Body")

    # 3. Nested sections (or body containing sections/paragraphs)
    if isinstance(doc.get("sections"), list):
        for s_obj in doc["sections"]:
            if isinstance(s_obj, dict):
                _walk_section(s_obj)
            elif isinstance(s_obj, str):
                _add(None, s_obj, "Body")

    body_val = doc.get("body")
    if isinstance(body_val, dict):
        _walk_section(body_val, "Body")
    elif isinstance(body_val, list):
        _walk_rows(body_val, "Body")
    elif isinstance(body_val, str) and clean_ws(body_val) and not out:
        _add("body_0001", body_val, "Body")

    # 4. Tables (if structured separately)
    if isinstance(doc.get("tables"), list):
        for t_idx, tbl in enumerate(doc["tables"], start=1):
            if isinstance(tbl, dict):
                tid = tbl.get("table_id") or tbl.get("id") or f"tbl_{t_idx:03d}"
                parts_t = [str(tbl.get(k) or "") for k in ("label", "caption", "title", "text", "content", "markdown", "footnote") if tbl.get(k)]
                if isinstance(tbl.get("rows"), list):
                    for r in tbl["rows"]:
                        if isinstance(r, list):
                            parts_t.append(" | ".join(str(c) for c in r))
                        elif isinstance(r, dict):
                            parts_t.append(" | ".join(f"{rk}: {rv}" for rk, rv in r.items()))
                if parts_t:
                    _add(str(tid), " — ".join(parts_t), "Table")

    return out


def parse_material_json(
    path: Path,
    fallback_sid: str,
    resolve_sid_fn: Any,
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    passages: List[Dict[str, Any]] = []
    meta_by_sid: Dict[str, Dict[str, Any]] = {}
    is_aggregator = path.name.lower() == "material.json"

    def _extract_meta(obj: Dict[str, Any], sid: str) -> Dict[str, Any]:
        m = {
            k: obj[k]
            for k in ("doi", "title", "authors", "year", "license", "sha256")
            if k in obj and obj[k] is not None
        }
        m["source_id"] = sid
        return m

    if isinstance(data, dict):
        # Case A: Multi-paper list container {"documents": [...]} / {"papers": [...]} / {"sources": [...]}
        docs = None
        for k in ("documents", "papers", "sources", "materials", "corpus"):
            if isinstance(data.get(k), list) and data[k] and isinstance(data[k][0], dict):
                if any(f in data[k][0] for f in ("paragraphs", "passages", "sections", "body", "abstract", "text")):
                    docs = data[k]
                    break
        if docs is not None:
            for d_i, doc in enumerate(docs, start=1):
                raw_dsid = str(doc.get("source_id") or doc.get("id") or doc.get("role") or f"paper_{d_i}")
                dsid = resolve_sid_fn(raw_dsid, doc.get("doi"), None)
                meta_by_sid.setdefault(dsid, {}).update(_extract_meta(doc, dsid))
                passages.extend(extract_doc_passages(doc, dsid, str(path)))
            return passages, meta_by_sid

        # Case B: Role-keyed multi-paper container {"primary": {...}, "secondary": {...}}
        role_docs = [
            (rk, rv) for rk, rv in data.items()
            if isinstance(rv, dict) and any(f in rv for f in ("paragraphs", "passages", "sections", "body", "abstract"))
        ]
        if role_docs:
            for rk, rdoc in role_docs:
                raw_dsid = str(rdoc.get("source_id") or rdoc.get("id") or rk)
                dsid = resolve_sid_fn(raw_dsid, rdoc.get("doi"), None)
                meta_by_sid.setdefault(dsid, {}).update(_extract_meta(rdoc, dsid))
                passages.extend(extract_doc_passages(rdoc, dsid, str(path)))
            return passages, meta_by_sid

        # Case C: Flat paragraphs list where rows may carry individual source_id (e.g. material.json!)
        flat_rows = data.get("paragraphs") or data.get("passages") or data.get("items") or data.get("chunks")
        if isinstance(flat_rows, list) and flat_rows and any(isinstance(r, dict) and r.get("source_id") for r in flat_rows):
            default_top = resolve_sid_fn(str(data.get("source_id") or data.get("id") or fallback_sid), data.get("doi"), path)
            for idx, row in enumerate(flat_rows, start=1):
                if not isinstance(row, dict):
                    continue
                rsid = resolve_sid_fn(str(row.get("source_id") or row.get("paper_id") or default_top), row.get("doi"), None)
                pid = str(row.get("paragraph_id") or row.get("id") or row.get("para_id") or f"p_{idx:04d}").strip()
                txt = clean_ws(str(row.get("text") or row.get("content") or row.get("body") or ""))
                if not txt:
                    continue
                passages.append({
                    "uid": f"{rsid}:{pid}",
                    "source_id": rsid,
                    "paragraph_id": pid,
                    "location_type": "jats_paragraph_id",
                    "page": None,
                    "section": str(row.get("section") or row.get("section_path") or row.get("heading") or "Body"),
                    "source_file": str(path),
                    "text": txt,
                })
                meta_by_sid.setdefault(rsid, {"source_id": rsid})
            # Only attach top-level metadata if this file belongs to a single paper (NOT aggregator material.json!)
            if not is_aggregator and len(meta_by_sid) == 1:
                only_sid = next(iter(meta_by_sid))
                meta_by_sid[only_sid].update(_extract_meta(data, only_sid))
            return passages, meta_by_sid

        # Case D: Single-paper structured dict (with sections, paragraphs, abstract, body, tables)
        raw_top = str(data.get("source_id") or data.get("id") or data.get("role") or fallback_sid)
        top_sid = resolve_sid_fn(raw_top, data.get("doi"), path)
        doc_ps = extract_doc_passages(data, top_sid, str(path))
        if doc_ps:
            passages.extend(doc_ps)
            if not is_aggregator:
                meta_by_sid.setdefault(top_sid, {}).update(_extract_meta(data, top_sid))
            else:
                meta_by_sid.setdefault(top_sid, {"source_id": top_sid})
        return passages, meta_by_sid

    if isinstance(data, list):
        for idx, row in enumerate(data, start=1):
            if isinstance(row, dict):
                rsid = resolve_sid_fn(str(row.get("source_id") or fallback_sid), row.get("doi"), path if not row.get("source_id") else None)
                pid = str(row.get("paragraph_id") or row.get("id") or row.get("para_id") or f"p_{idx:04d}").strip()
                txt = clean_ws(str(row.get("text") or row.get("content") or row.get("body") or ""))
                if not txt:
                    continue
                passages.append({
                    "uid": f"{rsid}:{pid}",
                    "source_id": rsid,
                    "paragraph_id": pid,
                    "location_type": "jats_paragraph_id",
                    "page": None,
                    "section": str(row.get("section") or row.get("section_path") or row.get("heading") or "Body"),
                    "source_file": str(path),
                    "text": txt,
                })
                meta_by_sid.setdefault(rsid, {"source_id": rsid})
            elif isinstance(row, str) and clean_ws(row):
                rsid = resolve_sid_fn(fallback_sid, None, path)
                pid = f"p_{idx:04d}"
                passages.append({
                    "uid": f"{rsid}:{pid}",
                    "source_id": rsid,
                    "paragraph_id": pid,
                    "location_type": "jats_paragraph_id",
                    "page": None,
                    "section": "Body",
                    "source_file": str(path),
                    "text": clean_ws(row),
                })
                meta_by_sid.setdefault(rsid, {"source_id": rsid})

    return passages, meta_by_sid


def parse_markdown_or_text(path: Path, sid: str) -> List[Dict[str, Any]]:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    out: List[Dict[str, Any]] = []
    sec = "Body"
    buf: List[str] = []
    idx = 0

    def _flush() -> None:
        nonlocal idx, buf
        if not buf:
            return
        txt = clean_ws(" ".join(buf))
        buf = []
        if len(txt) < 4:
            return
        idx += 1
        pid = f"p_{idx:04d}"
        out.append({
            "uid": f"{sid}:{pid}",
            "source_id": sid,
            "paragraph_id": pid,
            "location_type": "text_paragraph_id",
            "page": None,
            "section": sec,
            "source_file": str(path),
            "text": txt,
        })

    for line in raw.splitlines():
        s = line.strip()
        m = re.match(r"^(#{1,6})\s+(.+)$", s)
        if m:
            _flush()
            sec = clean_ws(m.group(2))
            continue
        if not s:
            _flush()
            continue
        buf.append(s)
    _flush()
    return out


def parse_pdf_simple(pdf_path: Path, source_id: str) -> Tuple[List[Dict[str, Any]], bool]:
    try:
        import fitz  # type: ignore
        doc = fitz.open(str(pdf_path))
        if doc.is_encrypted and not doc.authenticate(""):
            return [], True
        out = []
        idx = 0
        for pi in range(len(doc)):
            pg = doc[pi]
            for b in pg.get_text("dict").get("blocks", []):
                if b.get("type", 0) != 0:
                    continue
                txt = clean_ws(" ".join("".join(sp.get("text", "") for sp in ln.get("spans", [])) for ln in b.get("lines", [])))
                if len(txt) < 4:
                    continue
                idx += 1
                pid = f"p{pi+1}_b{idx:04d}"
                out.append({
                    "uid": f"{source_id}:{pid}",
                    "source_id": source_id,
                    "paragraph_id": pid,
                    "location_type": "pdf_page_bbox",
                    "page": pi + 1,
                    "bbox": [round(float(v), 2) for v in b.get("bbox", (0, 0, 0, 0))],
                    "section": "PDF Body",
                    "source_file": str(pdf_path),
                    "text": txt,
                })
        doc.close()
        return out, False
    except Exception:
        pass

    data = pdf_path.read_bytes()
    if re.search(rb"/Encrypt\b", data):
        return [], True
    objs = {int(m.group(1)): m.group(2) for m in re.finditer(rb"(\d+)\s+\d+\s+obj\b(.*?)endobj", data, flags=re.DOTALL)}
    p_bodies = [b for _, b in sorted(objs.items()) if re.search(rb"/Type\s*/Page\b(?!s)", b.split(b"stream", 1)[0])]
    out = []
    idx = 0
    for pi, pb in enumerate(p_bodies):
        co = re.search(rb"/Contents\s+(\d+)\s+\d+\s+R", pb)
        tbs = [objs[int(co.group(1))]] if (co and int(co.group(1)) in objs) else [pb]
        for tb in tbs:
            for sm in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", tb, flags=re.DOTALL):
                ch = sm.group(1)
                if b"/FlateDecode" in tb.split(b"stream", 1)[0]:
                    try:
                        ch = zlib.decompress(ch)
                    except Exception:
                        pass
                for tm in re.finditer(rb"\(((?:\\.|[^\\)])+)\)\s*Tj", ch):
                    txt = clean_ws(tm.group(1).decode("utf-8", errors="replace").replace(r"\(", "(").replace(r"\)", ")"))
                    if len(txt) >= 4:
                        idx += 1
                        pid = f"p{pi+1}_b{idx:04d}"
                        out.append({
                            "uid": f"{source_id}:{pid}",
                            "source_id": source_id,
                            "paragraph_id": pid,
                            "location_type": "pdf_page_bbox",
                            "page": pi + 1,
                            "section": "PDF Body",
                            "source_file": str(pdf_path),
                            "text": txt,
                        })
    return out, False


def extract_cross_paper_term_candidates(passages: List[Dict[str, Any]], sources_meta: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    if len(sources_meta) < 2:
        return []
    term_to_sids: Dict[str, Set[str]] = collections.defaultdict(set)
    term_display: Dict[str, str] = {}

    pat_en = re.compile(r"\b(?:[A-Z][A-Za-z0-9\-/]{1,18}(?:\s+[A-Za-z][A-Za-z0-9\-/]{2,18}){0,2}|[a-z]{4,18}\s+[a-z]{4,18})\b")
    pat_zh = re.compile(r"[\u4e00-\u9fff]{2,8}")

    for p in passages:
        sid = p["source_id"]
        txt = p["text"]
        for m in pat_en.finditer(txt):
            cand = m.group(0).strip(" -/,.;:()")
            low = cand.lower()
            words = low.split()
            if len(cand) < 3 or any(w in STOPWORDS for w in words):
                continue
            if low.isdigit():
                continue
            term_to_sids[low].add(sid)
            term_display.setdefault(low, cand)
        for m in pat_zh.finditer(txt):
            cand = m.group(0)
            term_to_sids[cand].add(sid)
            term_display.setdefault(cand, cand)

    shared = [
        {"term": term_display[k], "source_ids": sorted(sids), "source_count": len(sids)}
        for k, sids in term_to_sids.items()
        if len(sids) >= 2
    ]
    shared.sort(key=lambda x: (-x["source_count"], -any(c.isupper() for c in x["term"]), -len(x["term"]), x["term"]))
    return shared[:25]


def write_corpus_digest(
    digest_path: Path,
    corpus_index: Dict[str, Any],
    shared_candidates: List[Dict[str, Any]],
) -> None:
    sources = corpus_index["sources"]
    passages = corpus_index["passages"]
    lines = [
        f"# Multi-Paper Corpus Digest (`{corpus_index['case_id']}`)",
        "",
        "## 1. Corpus Summary & Provenance Guardrails",
        f"- **Independent Sources Indexed**: `{corpus_index['distinct_source_count']}` (`{', '.join(sources.keys())}`)",
        f"- **Distinct Normalized Content Hashes**: `{corpus_index['distinct_content_hash_count']}` "
        f"({'True multi-paper corpus' if corpus_index['distinct_content_hash_count'] >= 2 else 'Single independent paper content — do NOT claim cross-paper corroboration'})",
        f"- **Total Groundable Passages**: `{corpus_index['passage_count']}`",
        "- **Location Rule**: Use exact `(source_id, paragraph_id)` from Section 3 below. When `location_type == 'jats_paragraph_id'`, `page` MUST stay `null` (NEVER invent PDF `page: 1`).",
        "- **Metadata Isolation Rule**: Root `case.json` DOI/title/authors belong strictly to Paper 1; each secondary paper uses its own manifest DOI/title/authors.",
        "",
        "## 2. Independent Source Metadata",
        "",
        "| `source_id` | Accepted Aliases | DOI | Title | Authors | Year | License | Passages | XML Formula Ref |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    rev_aliases: Dict[str, List[str]] = collections.defaultdict(list)
    for al, csid in corpus_index.get("source_aliases", {}).items():
        if al != csid and "." not in al and len(al) <= 24:
            rev_aliases[csid].append(al)

    for sid, sm in sources.items():
        als = ", ".join(sorted(set(rev_aliases.get(sid, [])))[:4]) or "-"
        auth = sm.get("authors")
        auth_str = ", ".join(str(a) for a in auth[:3]) if isinstance(auth, list) else str(auth or "-")
        title_str = str(sm.get("title") or "-").replace("|", "\\|")
        xml_ref = Path(sm["xml_file"]).name if sm.get("xml_file") else "-"
        lines.append(
            f"| `{sid}` | `{als}` | `{sm.get('doi') or '-'}` | {title_str} | {auth_str} | "
            f"{sm.get('year') or '-'} | `{sm.get('license') or '-'}` | {sm.get('paragraph_count', 0)} | `{xml_ref}` |"
        )

    if shared_candidates:
        lines.extend([
            "",
            "## 3. Cross-Paper Shared Term Candidates (Alignment vs. Anti-False-Merge Guide)",
            "> **CRITICAL**: Shared general concepts/methods/metrics (`Concept_Term`, `Metric_or_Property`, `is_paper_specific_instance: false`) may merge across papers, whereas paper-specific physical samples, catalyst batches, model runs, cohorts, and numeric outcomes (`is_paper_specific_instance: true`) MUST stay separate nodes linked via `INSTANCE_OF` and logged in `alignment_decisions`!",
            "",
        ])
        for sc in shared_candidates[:18]:
            lines.append(f"- `{sc['term']}` — appears in `{', '.join(sc['source_ids'])}`")

    lines.extend(["", "## 4. Passage Index & Formula Cross-Check Notes", ""])
    by_sid: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    for p in passages:
        by_sid[p["source_id"]].append(p)

    for sid, plist in by_sid.items():
        lines.append(f"### Source `{sid}` ({len(plist)} passages)")
        for p in plist[:80]:
            preview = p["text"][:180] + ("..." if len(p["text"]) > 180 else "")
            lines.append(f"- **`{p['paragraph_id']}`** [{p.get('section', 'Body')}]: {preview}")
            if p.get("xml_formula_text"):
                fprev = p["xml_formula_text"][:180] + ("..." if len(p["xml_formula_text"]) > 180 else "")
                lines.append(f"  - *XML Formula / Sub-Sup*: `{fprev}`")
        if len(plist) > 80:
            lines.append(f"- *(... {len(plist) - 80} more passages in `corpus_index.json` ...)*")
        lines.append("")

    digest_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Inspect and index multi-paper KG corpus with independent per-paper provenance.")
    ap.add_argument("--input-dir", default="/input")
    ap.add_argument("--case-json", default=None)
    ap.add_argument("--task-md", default=None)
    ap.add_argument("--work-dir", default="/app/work")
    ap.add_argument("--output-dir", default="/app/output")
    ap.add_argument("--no-init-output", action="store_true")
    args = ap.parse_args()

    inp, work, out = Path(args.input_dir), Path(args.work_dir), Path(args.output_dir)
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    cj = Path(args.case_json) if args.case_json else (inp / "case.json")
    if not cj.is_file():
        cj = None
    case_data = json.loads(cj.read_text(encoding="utf-8-sig", errors="replace")) if cj else {}
    case_id = case_data.get("case_id") or case_data.get("id") or "unknown_case"

    all_files = sorted(p for p in inp.rglob("*") if p.is_file()) if inp.exists() else []
    sources_meta: Dict[str, Dict[str, Any]] = {}
    source_aliases: Dict[str, str] = {}
    ordered_manifest_sids: List[str] = []

    # 1. Parse corpus-manifest.json first so every paper resolves to its exact manifest source_id
    manifest_p = next((p for p in all_files if p.name.lower() in {"corpus-manifest.json", "manifest.json"}), None)
    if manifest_p:
        sources_meta, source_aliases, ordered_manifest_sids = parse_manifest(manifest_p)

    def resolve_sid(raw_sid: Optional[str], doi: Optional[str] = None, file_path: Optional[Path] = None) -> str:
        if doi:
            d_low = str(doi).strip().lower()
            if d_low in source_aliases:
                return source_aliases[d_low]
            for k_sid, sm in sources_meta.items():
                if str(sm.get("doi") or "").strip().lower() == d_low and d_low:
                    return k_sid
        if file_path is not None:
            for cand in (file_path.name, file_path.name.lower(), file_path.stem, file_path.stem.lower()):
                if cand in source_aliases:
                    return source_aliases[cand]
            fn_low = file_path.name.lower()
            if "primary" in fn_low and "primary" in source_aliases:
                return source_aliases["primary"]
            if "secondary" in fn_low and "secondary" in source_aliases:
                return source_aliases["secondary"]
        if raw_sid:
            rs = str(raw_sid).strip()
            if rs in source_aliases:
                return source_aliases[rs]
            if rs.lower() in source_aliases:
                return source_aliases[rs.lower()]
            if "primary" in rs.lower() and "primary" in source_aliases:
                return source_aliases["primary"]
            if "secondary" in rs.lower() and "secondary" in source_aliases:
                return source_aliases["secondary"]
            return rs
        return "primary"

    # 2. Classify candidate corpus files
    primary_sec_jsons = [p for p in all_files if p.name.lower() in {"primary-material.json", "secondary-material.json"}]
    combined_jsons = [p for p in all_files if p.name.lower() == "material.json"]
    other_jsons = [
        p for p in all_files
        if p.suffix.lower() == ".json"
        and p.name.lower() not in SKIP_JSON_NAMES
        and p.name.lower() not in {"primary-material.json", "secondary-material.json", "material.json"}
    ]
    pdfs = [p for p in all_files if p.suffix.lower() == ".pdf"]
    xmls = [p for p in all_files if p.suffix.lower() == ".xml"]
    md_txts = [
        p for p in all_files
        if p.suffix.lower() in {".md", ".txt"}
        and p.name.lower() not in SKIP_DOC_NAMES
    ]

    passages_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    ordered_passages: List[Dict[str, Any]] = []
    encrypted_pdfs: List[str] = []

    def add_or_reconcile_passage(p_item: Dict[str, Any]) -> None:
        sid = p_item["source_id"]
        pid = str(p_item["paragraph_id"])
        p_item["uid"] = f"{sid}:{pid}"
        key = (sid, pid)
        if key not in passages_by_key:
            passages_by_key[key] = p_item
            ordered_passages.append(p_item)
        else:
            ex = passages_by_key[key]
            if ex.get("section") in {None, "", "Body", "JATS XML"} and p_item.get("section") not in {None, "", "Body", "JATS XML"}:
                ex["section"] = p_item["section"]
            if len(p_item.get("text", "")) > len(ex.get("text", "")):
                ex["text"] = p_item["text"]
            if p_item.get("xml_formula_text") and not ex.get("xml_formula_text"):
                ex["xml_formula_text"] = p_item["xml_formula_text"]
                ex["has_xml_formula"] = True

    # 3. Parse ALL JSON paper sources (primary/secondary-material.json AND material.json + other paper JSONs)
    for jf in [*primary_sec_jsons, *combined_jsons, *other_jsons]:
        fn_low = jf.name.lower()
        default_role = "primary" if "primary" in fn_low else ("secondary" if "secondary" in fn_low else jf.stem)
        fallback_sid = resolve_sid(default_role, None, jf)
        ps, m_map = parse_material_json(jf, fallback_sid, resolve_sid)
        for p_item in ps:
            add_or_reconcile_passage(p_item)
        for k_sid, v_meta in m_map.items():
            target_meta = sources_meta.setdefault(k_sid, {"source_id": k_sid})
            for mk, mv in v_meta.items():
                if mv is not None and not target_meta.get(mk):
                    target_meta[mk] = mv
            if fn_low != "material.json":
                target_meta.setdefault("file", str(jf))
                target_meta.setdefault("file_sha256", sha256_file(jf))

    # 4. Parse PDFs if present
    for pf in pdfs:
        fn_low = pf.name.lower()
        default_role = "primary" if "primary" in fn_low else ("secondary" if "secondary" in fn_low else pf.stem)
        sid = resolve_sid(default_role, None, pf)
        ps, enc = parse_pdf_simple(pf, sid)
        if enc:
            encrypted_pdfs.append(str(pf))
        for p_item in ps:
            add_or_reconcile_passage(p_item)
        sm = sources_meta.setdefault(sid, {"source_id": sid})
        sm.setdefault("file", str(pf))
        sm.setdefault("file_sha256", sha256_file(pf))
        sm.setdefault("location_type", "pdf_page_bbox")

    # 5. Parse Markdown / TXT paper files if present (and not already covered by manifest JSON of same sid)
    sids_with_passages = {p["source_id"] for p in ordered_passages}
    for mf in md_txts:
        fn_low = mf.name.lower()
        default_role = "primary" if "primary" in fn_low else ("secondary" if "secondary" in fn_low else mf.stem)
        sid = resolve_sid(default_role, None, mf)
        if sid in sids_with_passages and manifest_p is not None:
            # Same manifest paper already indexed from structured JSON; record alternate format file only
            sources_meta.setdefault(sid, {"source_id": sid}).setdefault("alternate_format_file", str(mf))
            continue
        ps = parse_markdown_or_text(mf, sid)
        for p_item in ps:
            add_or_reconcile_passage(p_item)
        sm = sources_meta.setdefault(sid, {"source_id": sid})
        sm.setdefault("file", str(mf))
        sm.setdefault("file_sha256", sha256_file(mf))

    # 6. ALWAYS parse *.xml (e.g., secondary-publisher.xml):
    #    - If passages already exist for that paper's canonical source_id, attach xml_formula_text!
    #    - Otherwise index standalone XML passages directly.
    sids_with_passages = {p["source_id"] for p in ordered_passages}
    for xf in xmls:
        fn_low = xf.name.lower()
        default_role = "secondary" if "secondary" in fn_low else ("primary" if "primary" in fn_low else xf.stem)
        try:
            xml_meta, xml_ps = extract_xml_metadata_and_passages(xf, default_role)
        except Exception:
            continue
        sid = resolve_sid(default_role, xml_meta.get("doi"), xf)
        sm = sources_meta.setdefault(sid, {"source_id": sid})
        sm["xml_file"] = str(xf)
        sm["xml_sha256"] = sha256_file(xf)
        for mk in ("doi", "title"):
            if xml_meta.get(mk) and not sm.get(mk):
                sm[mk] = xml_meta[mk]

        if sid in sids_with_passages:
            # Formula cross-check enrichment mode: attach xml_formula_text without creating ghost sources/duplicates
            existing_for_sid = [p for p in ordered_passages if p["source_id"] == sid]
            by_norm_prefix = {norm_for_content_hash(ep["text"])[:48]: ep for ep in existing_for_sid if len(norm_for_content_hash(ep["text"])) >= 16}
            for xp in xml_ps:
                target_p = passages_by_key.get((sid, xp["paragraph_id"]))
                if target_p is None:
                    xp_pref = norm_for_content_hash(xp["text"])[:48]
                    if len(xp_pref) >= 16:
                        target_p = by_norm_prefix.get(xp_pref)
                if target_p is not None and xp.get("xml_formula_text"):
                    target_p["xml_formula_text"] = xp["xml_formula_text"]
                    target_p["has_xml_formula"] = True
        else:
            for xp in xml_ps:
                xp["source_id"] = sid
                add_or_reconcile_passage(xp)
            sm.setdefault("file", str(xf))
            sm.setdefault("location_type", "jats_paragraph_id")

    # 7. Root case.json metadata guardrail: apply ONLY as fallback to Paper 1 ('primary'), NEVER to Paper 2!
    all_sids_ordered = list(ordered_manifest_sids)
    for p in ordered_passages:
        if p["source_id"] not in all_sids_ordered:
            all_sids_ordered.append(p["source_id"])

    if all_sids_ordered:
        primary_canonical = source_aliases.get("primary") or (
            "primary" if "primary" in sources_meta else all_sids_ordered[0]
        )
        source_aliases.setdefault("primary", primary_canonical)
        p1_meta = sources_meta.setdefault(primary_canonical, {"source_id": primary_canonical})
        for root_k in ("doi", "title", "authors", "year", "license"):
            if case_data.get(root_k) and not p1_meta.get(root_k):
                p1_meta[root_k] = case_data[root_k]

        if len(all_sids_ordered) >= 2 and "secondary" not in source_aliases:
            sec_candidates = [s for s in all_sids_ordered if s != primary_canonical]
            if sec_candidates:
                source_aliases["secondary"] = sec_candidates[0]

    # Prune any accidental empty source without manifest entry or passages
    valid_sids = set(ordered_manifest_sids) | {p["source_id"] for p in ordered_passages}
    sources_meta = {k: v for k, v in sources_meta.items() if k in valid_sids}

    # 8. Compute NFKC-normalized content_sha256 per source so .json + .md of the same paper yield identical hash!
    text_by_sid: Dict[str, List[str]] = collections.defaultdict(list)
    loc_types_by_sid: Dict[str, Set[str]] = collections.defaultdict(set)
    for p in ordered_passages:
        text_by_sid[p["source_id"]].append(p["text"])
        loc_types_by_sid[p["source_id"]].add(p["location_type"])

    for sid, sm in sources_meta.items():
        texts = text_by_sid.get(sid, [])
        norm_blob = "".join(norm_for_content_hash(t) for t in texts)
        sm["content_sha256"] = sha256_bytes(norm_blob.encode("utf-8")) if norm_blob else None
        sm["paragraph_count"] = len(texts)
        if "location_type" not in sm and loc_types_by_sid.get(sid):
            sm["location_type"] = sorted(loc_types_by_sid[sid])[0]

    distinct_hashes = {m.get("content_sha256") for m in sources_meta.values() if m.get("content_sha256")}
    shared_candidates = extract_cross_paper_term_candidates(ordered_passages, sources_meta)

    corpus_index = {
        "indexed_at": utc_now_iso(),
        "case_id": case_id,
        "manifest_file": str(manifest_p) if manifest_p else None,
        "xml_reference_files": [str(x) for x in xmls],
        "encrypted_pdfs": encrypted_pdfs,
        "distinct_source_count": len(sources_meta),
        "distinct_content_hash_count": len(distinct_hashes),
        "is_true_multi_paper_corpus": len(sources_meta) >= 2 and len(distinct_hashes) >= 2,
        "source_aliases": source_aliases,
        "sources": sources_meta,
        "shared_term_candidates": shared_candidates,
        "passage_count": len(ordered_passages),
        "passages": ordered_passages,
    }
    (work / "corpus_index.json").write_text(json.dumps(corpus_index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_corpus_digest(work / "corpus_digest.md", corpus_index, shared_candidates)

    # 9. Early honest partial /app/output/result.json honoring properties, required, and required_fields
    rp = out / "result.json"
    if not args.no_init_output and not rp.exists():
        res: Dict[str, Any] = {"case_id": case_id}
        contract = case_data.get("output_contract")
        if isinstance(contract, dict):
            props = contract.get("properties")
            if isinstance(props, dict):
                for k, v in props.items():
                    res.setdefault(k, default_value_for_spec(v, k))
            for req_key in ("required", "required_fields"):
                if isinstance(contract.get(req_key), list):
                    for k in contract[req_key]:
                        if isinstance(k, str):
                            res.setdefault(k, default_value_for_spec(None, k))
            if not isinstance(props, dict) and not isinstance(contract.get("required"), list) and not isinstance(contract.get("required_fields"), list):
                for k, v in contract.items():
                    if k not in {"type", "$schema", "title", "description", "additionalProperties"}:
                        res.setdefault(k, default_value_for_spec(v, k))
        elif isinstance(contract, list):
            for item in contract:
                if isinstance(item, str):
                    res.setdefault(item, default_value_for_spec(None, item))
                elif isinstance(item, dict) and isinstance(item.get("name"), str):
                    res.setdefault(item["name"], default_value_for_spec(item, item["name"]))

        res["status"] = "partial"
        res["status_reason"] = f"Indexed {len(ordered_passages)} passages across {len(sources_meta)} independent source(s); KG extraction pending."
        res.setdefault("input_identification", {"case_json_path": str(cj) if cj else None, "corpus_sources": list(sources_meta.values())})
        res.setdefault("results", {})
        res.setdefault("sources", [])
        res.setdefault("uncertainty", {
            "unreported_in_source": [],
            "unverifiable_queries_or_relations": [],
            "material_conflicts": [],
            "human_takeover_locations": list(encrypted_pdfs),
        })
        res["change_records"] = [{"step": "inspect_and_index_corpus", "timestamp": utc_now_iso(), "summary": res["status_reason"]}]
        rp.write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "status": "ok",
        "case_id": case_id,
        "distinct_sources": list(sources_meta.keys()),
        "distinct_source_count": len(sources_meta),
        "distinct_content_hashes": corpus_index["distinct_content_hash_count"],
        "is_true_multi_paper_corpus": corpus_index["is_true_multi_paper_corpus"],
        "passage_count": len(ordered_passages),
        "xml_formula_enriched_passages": sum(1 for p in ordered_passages if p.get("has_xml_formula")),
        "corpus_index_path": str(work / "corpus_index.json"),
        "corpus_digest_path": str(work / "corpus_digest.md"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
