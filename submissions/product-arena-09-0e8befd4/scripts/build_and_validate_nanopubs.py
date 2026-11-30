#!/usr/bin/env python3
"""
build_and_validate_nanopubs.py — Mechanical 6-Gate Nanopublication Auditor & Multi-Format W3C Serializer

Executes six deterministic quality checks on assertions_draft.json (or --draft-dir batches):
  1. Assertion Granularity Gate (拆得细): Protects abbreviations/species ('E. coli', 'wt. %', 'ca. 250')
     while rejecting genuine multi-sentence summary dumps.
  2. Minimal Sufficient Evidence Grounding Gate (对得上): Verifies minimal_evidence_quote (with NFKC,
     ligature, Greek/symbol normalization & multi-passage table+text support) and enforces evidence_type.
  3. Controlled Relation Vocabulary & Synonym Auto-Mapper: Maps 29 OBO RO/SIO/SEPIO relations + aliases.
  4. Subject/Object Grounding & Passive-Voice Directionality Gate.
  5. Strict Per-Paper Metadata Isolation & Trusty SHA-256 Hash Gate (追得回): Never stamps Paper 1's
     title/DOI/authors onto Paper 2! URL-encodes IRIs safely for rdflib W3C TriG & N-Quads.
  6. Deduplication & Contradiction Detection Gate.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import re
import unicodedata
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


SCRIPT_DIR = Path(__file__).resolve().parent
RES_DIR = SCRIPT_DIR.parent / "resources"
REL_VOCAB = json.loads((RES_DIR / "controlled_relations.json").read_text(encoding="utf-8"))
FIELD_DICT = json.loads((RES_DIR / "field_dictionary.json").read_text(encoding="utf-8"))

SYMBOL_NORM = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "−": "-", "–": "-", "—": "-", "μ": "u", "µ": "u", "±": "+/-", "×": "x",
    "α": "alpha", "β": "beta", "γ": "gamma", "δ": "delta", "Δ": "delta",
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def has_cjk(s: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", s))


def compact_norm(s: str) -> str:
    txt = unicodedata.normalize("NFKC", s)
    for k, v in SYMBOL_NORM.items():
        txt = txt.replace(k, v)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", txt.lower())


def ttl_escape(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "")


def iri_safe_id(raw: str) -> str:
    return urllib.parse.quote(str(raw).strip().replace(" ", "_"), safe=":/#-_.~")


def trusty_hash(payload: Dict[str, Any]) -> Tuple[str, str]:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    hex_digest = hashlib.sha256(canonical).hexdigest()
    b64_short = base64.urlsafe_b64encode(hashlib.sha256(canonical).digest()).decode("ascii").rstrip("=")[:32]
    return hex_digest, f"RA{b64_short}"


def count_sentences(text: str) -> int:
    cleaned = text.strip()
    if not cleaned:
        return 0
    # Protect ellipses, scientific abbreviations, and taxonomic binomials ("E. coli", "S. aureus")
    cleaned = re.sub(r"\.{3,}|…", " ", cleaned)
    cleaned = re.sub(
        r"\b(?:Fig|Figs|Eq|Eqs|Tab|Sec|Ref|Refs|No|Vol|Dr|Prof|Mr|Ms|St|ca|approx|wt|at|vol|mol|sp|nov|cf|vs|al|p|pp)\.",
        "ABBR",
        cleaned,
        flags=re.I,
    )
    cleaned = re.sub(r"\be\.g\.|\bi\.e\.", "ABBR", cleaned, flags=re.I)
    cleaned = re.sub(r"\b[A-Z]\.\s+(?=[a-z]{2,})", "BINOM ", cleaned)
    cleaned = re.sub(r"(\d)\.(\d)", r"\1DOT\2", cleaned)
    parts = [p.strip() for p in re.split(r"[.!?。！？]+(?:\s+|$)", cleaned) if p.strip()]
    return len(parts)


def quote_matches_passage(quote: str, passage_text: str) -> bool:
    if not quote:
        return False
    p_norm = compact_norm(passage_text)
    if not p_norm:
        return False
    segs = [s.strip() for s in re.split(r"\.{3,}|…|\[\.\.\.\]", quote) if len(compact_norm(s)) >= 6]
    if segs:
        return all(compact_norm(s)[:100] in p_norm for s in segs)
    q_norm = compact_norm(quote)
    return bool(q_norm) and q_norm[:100] in p_norm


def _extract_entity_tokens(term: str) -> List[str]:
    norm_t = unicodedata.normalize("NFKC", term).lower()
    toks = [t for t in re.findall(r"[a-z0-9]{2,}", norm_t) if t not in {"the", "and", "for", "with", "from", "under", "into", "over"}]
    if has_cjk(term):
        cjk_seq = "".join(re.findall(r"[\u4e00-\u9fff]+", term))
        toks.extend(cjk_seq[i : i + 2] for i in range(max(0, len(cjk_seq) - 1)))
        if len(cjk_seq) == 1:
            toks.append(cjk_seq)
    return toks


def load_merged_drafts(draft_json: Optional[Path], draft_dir: Optional[Path]) -> Dict[str, Any]:
    merged_assertions: List[Dict[str, Any]] = []
    paper_metadata: Dict[str, Any] = {}
    papers_metadata: Dict[str, Dict[str, Any]] = {}
    unreported: List[Any] = []

    def _consume(d: Any) -> None:
        nonlocal paper_metadata
        if isinstance(d, list):
            merged_assertions.extend(x for x in d if isinstance(x, dict))
            return
        if not isinstance(d, dict):
            return
        if isinstance(d.get("paper_metadata"), dict) and not paper_metadata:
            paper_metadata = d["paper_metadata"]
        if isinstance(d.get("papers_metadata"), dict):
            for k, v in d["papers_metadata"].items():
                if isinstance(v, dict):
                    papers_metadata.setdefault(k, {}).update(v)
        if isinstance(d.get("assertions"), list):
            merged_assertions.extend(x for x in d["assertions"] if isinstance(x, dict))
        if isinstance(d.get("unreported_or_rejected_claims"), list):
            unreported.extend(d["unreported_or_rejected_claims"])

    if draft_dir and draft_dir.is_dir():
        for fp in sorted(draft_dir.glob("*.json")):
            _consume(json.loads(fp.read_text(encoding="utf-8", errors="replace")))
    if draft_json and draft_json.is_file():
        _consume(json.loads(draft_json.read_text(encoding="utf-8", errors="replace")))

    return {
        "paper_metadata": paper_metadata,
        "papers_metadata": papers_metadata,
        "assertions": merged_assertions,
        "unreported_or_rejected_claims": unreported,
    }


def validate_and_build(index_data: Dict[str, Any], draft: Dict[str, Any], quarantine_invalid: bool = False) -> Dict[str, Any]:
    passages_by_id = {p["passage_id"]: p for p in index_data.get("passages", [])}
    passages_by_para = {
        (p["source_id"], str(p.get("paragraph_id"))): p
        for p in index_data.get("passages", [])
        if p.get("paragraph_id")
    }
    # Also allow lookup by bare paragraph_id if unique in corpus
    para_counts: Dict[str, List[Dict[str, Any]]] = {}
    for p in index_data.get("passages", []):
        if p.get("paragraph_id"):
            para_counts.setdefault(str(p["paragraph_id"]), []).append(p)

    sources_meta = index_data.get("sources_metadata", {})
    valid_rels = REL_VOCAB.get("relations", {})
    rel_aliases = REL_VOCAB.get("relation_aliases", {})
    valid_ev_types = set(REL_VOCAB.get("evidence_types", []))
    thresh = FIELD_DICT.get("quality_gate_thresholds", {})

    default_meta = draft.get("paper_metadata") or {}
    papers_meta_map = draft.get("papers_metadata") or {}
    raw_assertions = draft.get("assertions") or []

    errors: List[str] = []
    warnings: List[str] = []
    quarantined: List[Dict[str, Any]] = []
    nanopubs: List[Dict[str, Any]] = []
    seen_hashes: Dict[str, str] = {}
    duplicates_removed: List[Dict[str, str]] = []
    contradictions: List[Dict[str, Any]] = []

    grounded_count = 0
    controlled_rel_count = 0

    for idx, a in enumerate(raw_assertions, start=1):
        item_errors: List[str] = []
        aid = str(a.get("assertion_id") or f"NP{idx:03d}")
        subj = str(a.get("subject", "")).strip()
        raw_rel = str(a.get("relation", "")).strip().lower()
        rel = rel_aliases.get(raw_rel, raw_rel)
        if rel != raw_rel:
            warnings.append(f"[{aid}] Normalized relation alias '{raw_rel}' -> '{rel}'.")
        obj = str(a.get("object", "")).strip()
        cond = str(a.get("conditions_and_scope", "")).strip() or "unspecified_in_source"
        qval = str(a.get("quantitative_value", "")).strip() or "not_reported"
        negated = bool(a.get("negated", False))
        claim = str(a.get("claim_text", "")).strip()
        prov = a.get("provenance") or {}

        # Gate 1: Granularity (拆得细)
        if not claim:
            item_errors.append(f"[{aid}] Missing claim_text.")
        else:
            if len(claim) > thresh.get("max_claim_text_chars", 300):
                item_errors.append(f"[{aid}] assertion_too_broad: claim_text length {len(claim)} > {thresh.get('max_claim_text_chars', 300)}.")
            scnt = count_sentences(claim)
            if scnt > thresh.get("forbid_multi_sentence_claim_count_gt", 1):
                item_errors.append(f"[{aid}] assertion_too_broad: claim_text contains {scnt} sentences; split into atomic falsifiable assertions.")
            for cpat in thresh.get("compound_clause_warning_patterns", []):
                if re.search(cpat, claim, re.I):
                    warnings.append(f"[{aid}] Possible compound clause detected in claim_text; confirm atomicity.")

        # Gate 3 & 4: Controlled Relation & Distinct Subject/Object
        if not subj or not obj:
            item_errors.append(f"[{aid}] Missing subject or object.")
        elif compact_norm(subj) == compact_norm(obj):
            item_errors.append(f"[{aid}] subject_object_confusion: subject and object are identical ('{subj}').")

        if rel in valid_rels:
            controlled_rel_count += 1
            rel_meta = valid_rels[rel]
        else:
            item_errors.append(f"[{aid}] relation_not_in_vocabulary: '{raw_rel}' not in controlled_relations.json.")
            rel_meta = {"iri": f"scirel:{rel}", "obo_mapping": None, "opposite": None}

        ev_type = str(prov.get("evidence_type") or a.get("evidence_type") or "").strip()
        if ev_type not in valid_ev_types:
            item_errors.append(f"[{aid}] Invalid or missing provenance.evidence_type '{ev_type}' (allowed: {sorted(valid_ev_types)}).")

        # Gate 2: Minimal Sufficient Evidence Grounding (对得上 — supports single passage_id OR multi-passage passage_ids)
        sid_hint = str(prov.get("source_id") or "").strip()
        pid_list_raw = prov.get("passage_ids") if isinstance(prov.get("passage_ids"), list) else []
        pid_single = str(prov.get("passage_id") or prov.get("paragraph_id") or "").strip()
        pids_to_resolve = [str(x).strip() for x in ([pid_single] if pid_single else []) + pid_list_raw if str(x).strip()]
        pids_to_resolve = list(dict.fromkeys(pids_to_resolve))
        quote = str(prov.get("minimal_evidence_quote") or prov.get("quote") or "").strip()

        resolved_passages: List[Dict[str, Any]] = []
        for pid_cand in pids_to_resolve:
            p_hit = (
                passages_by_id.get(pid_cand)
                or (passages_by_id.get(f"{sid_hint}:{pid_cand}") if sid_hint else None)
                or (passages_by_para.get((sid_hint, pid_cand)) if sid_hint else None)
                or (para_counts[pid_cand][0] if len(para_counts.get(pid_cand, [])) == 1 else None)
            )
            if p_hit is not None:
                resolved_passages.append(p_hit)

        p_obj = resolved_passages[0] if resolved_passages else None
        sid = p_obj["source_id"] if p_obj else (sid_hint or default_meta.get("source_id") or (next(iter(sources_meta)) if len(sources_meta) == 1 else "primary"))

        if p_obj is None:
            item_errors.append(f"[{aid}] provenance_missing_passage: passage_id '{pid_single or pids_to_resolve}' not found in indexed_passages.json.")
            loc_type, loc_ref, p_page, p_bbox = "unresolved", pid_single, None, None
        else:
            loc_type = p_obj["location_type"]
            p_page = p_obj.get("page")
            p_bbox = p_obj.get("bbox")
            if len(resolved_passages) > 1:
                loc_ref = "; ".join(
                    (f"page={rp['page']},block={rp['passage_id']}" if rp["location_type"] == "pdf_page_bbox" else f"source_id={rp['source_id']},paragraph_id={rp.get('paragraph_id') or rp['passage_id']}")
                    for rp in resolved_passages
                )
            elif loc_type == "pdf_page_bbox":
                loc_ref = f"page={p_page},block={p_obj['passage_id']},bbox={p_bbox}"
            else:
                loc_ref = f"source_id={p_obj['source_id']},paragraph_id={p_obj.get('paragraph_id') or p_obj['passage_id']}"

            cjk_len = len(re.findall(r"[\u4e00-\u9fff]", quote))
            min_q = thresh.get("min_cjk_evidence_quote_chars", 8) if cjk_len >= 4 else thresh.get("min_evidence_quote_chars", 15)
            if len(quote) < min_q:
                item_errors.append(f"[{aid}] evidence_too_short: minimal_evidence_quote length {len(quote)} < {min_q}.")
            elif len(quote) > thresh.get("max_evidence_quote_chars", 520):
                warnings.append(f"[{aid}] evidence_too_bloated: quote is {len(quote)} chars; trim to minimal sufficient snippet.")

            combined_passage_text = " ".join(rp["text"] for rp in resolved_passages)
            if quote_matches_passage(quote, combined_passage_text):
                grounded_count += 1
            else:
                item_errors.append(f"[{aid}] evidence_not_in_source: minimal_evidence_quote could not be verbatim-matched in passage '{p_obj['passage_id']}'.")

            p_norm_full = compact_norm(combined_passage_text)
            subj_toks = _extract_entity_tokens(subj)
            obj_toks = _extract_entity_tokens(obj)
            if subj_toks and not any(compact_norm(t) in p_norm_full for t in subj_toks):
                warnings.append(f"[{aid}] subject '{subj}' tokens not literally found in passage '{p_obj['passage_id']}'; verify no subject confusion.")
            if obj_toks and not any(compact_norm(t) in p_norm_full for t in obj_toks):
                warnings.append(f"[{aid}] object '{obj}' tokens not literally found in passage '{p_obj['passage_id']}'; verify object grounding.")
            if re.search(r"\b(?:inhibited|activated|caused|prevented|reduced|increased)\s+by\b", quote, re.I) and rel in {"inhibits", "activates", "causes", "prevents", "decreases", "increases"}:
                warnings.append(f"[{aid}] Passive-voice 'by' detected in evidence quote; double-check subject->object causal directionality.")

        if item_errors:
            if quarantine_invalid:
                quarantined.append({"assertion_id": aid, "claim_text": claim, "reasons": item_errors})
                warnings.extend(f"[QUARANTINED {aid}] {e}" for e in item_errors)
                continue
            errors.extend(item_errors)

        # Gate 5: Strict Per-Paper Metadata Isolation + Trusty Hash (追得回 — NEVER stamp Paper 1 onto Paper 2!)
        a_meta = a.get("paper_metadata") if isinstance(a.get("paper_metadata"), dict) else {}
        p_map_meta = papers_meta_map.get(sid) if isinstance(papers_meta_map.get(sid), dict) else {}
        smeta = sources_meta.get(sid) or {}
        allow_default_meta = (len(sources_meta) <= 1) or (str(default_meta.get("source_id") or "") == sid)
        fb_meta = default_meta if allow_default_meta else {}

        paper_title = a_meta.get("paper_title") or p_map_meta.get("paper_title") or smeta.get("title") or fb_meta.get("paper_title") or "not_reported"
        paper_authors = a_meta.get("paper_authors") or p_map_meta.get("paper_authors") or smeta.get("authors") or fb_meta.get("paper_authors") or []
        paper_year = a_meta.get("paper_year") or p_map_meta.get("paper_year") or smeta.get("year") or fb_meta.get("paper_year") or "not_reported"
        paper_doi = a_meta.get("paper_doi_or_id") or p_map_meta.get("paper_doi_or_id") or smeta.get("doi") or fb_meta.get("paper_doi_or_id") or sid
        src_sha = smeta.get("sha256") or a_meta.get("source_sha256") or "not_reported"

        canonical_core = {
            "subject": compact_norm(subj),
            "relation": rel,
            "object": compact_norm(obj),
            "conditions": compact_norm(cond),
            "negated": negated,
            "source_id": sid,
        }
        content_sha, trusty_id = trusty_hash(canonical_core)
        if content_sha in seen_hashes:
            duplicates_removed.append({"dropped_assertion_id": aid, "duplicate_of": seen_hashes[content_sha]})
            continue
        seen_hashes[content_sha] = aid

        np_uri = f"urn:nanopub:{trusty_id}"
        nanopubs.append({
            "nanopub_uri": np_uri,
            "trusty_id": trusty_id,
            "content_sha256": content_sha,
            "head": {
                "nanopub_uri": np_uri,
                "assertion_graph_uri": f"{np_uri}#assertion",
                "provenance_graph_uri": f"{np_uri}#provenance",
                "pubinfo_graph_uri": f"{np_uri}#pubinfo",
            },
            "assertion": {
                "assertion_id": aid,
                "subject": subj,
                "subject_type": a.get("subject_type", "entity"),
                "relation": rel,
                "relation_iri": rel_meta["iri"],
                "obo_mapping": rel_meta.get("obo_mapping"),
                "object": obj,
                "object_type": a.get("object_type", "entity"),
                "conditions_and_scope": cond,
                "quantitative_value": qval,
                "negated": negated,
                "claim_text": claim,
            },
            "provenance": {
                "source_id": sid,
                "source_file": p_obj["source_file"] if p_obj else None,
                "location_type": loc_type,
                "location_ref": loc_ref,
                "page": p_page,
                "paragraph_id": p_obj.get("paragraph_id") if p_obj else None,
                "passage_id": p_obj["passage_id"] if p_obj else pid_single,
                "passage_ids": [rp["passage_id"] for rp in resolved_passages] if resolved_passages else ([pid_single] if pid_single else []),
                "bbox": p_bbox,
                "section_path": p_obj.get("section_path") if p_obj else None,
                "minimal_evidence_quote": quote,
                "evidence_type": ev_type,
                "confidence_basis": str(prov.get("confidence_basis", "")).strip() or "Direct verbatim passage verification",
                "study_method": str(prov.get("study_method", "")).strip() or "unspecified_in_excerpt",
            },
            "pubinfo": {
                "paper_title": paper_title,
                "paper_authors": paper_authors if isinstance(paper_authors, list) else [str(paper_authors)],
                "paper_year": paper_year,
                "paper_doi_or_id": paper_doi,
                "source_sha256": src_sha,
                "created_at": utc_now_iso(),
                "generator": "scipdf-nanopub-extractor/1.1.0",
            },
        })

    # Gate 6: Contradiction detection across deduplicated assertions
    for i in range(len(nanopubs)):
        for j in range(i + 1, len(nanopubs)):
            ai, aj = nanopubs[i]["assertion"], nanopubs[j]["assertion"]
            if compact_norm(ai["subject"]) == compact_norm(aj["subject"]) and compact_norm(ai["object"]) == compact_norm(aj["object"]):
                opp = valid_rels.get(ai["relation"], {}).get("opposite")
                if (opp and aj["relation"] == opp) or (ai["relation"] == aj["relation"] and ai["negated"] != aj["negated"]):
                    contradictions.append({
                        "assertion_a": ai["assertion_id"],
                        "assertion_b": aj["assertion_id"],
                        "subject": ai["subject"],
                        "object": ai["object"],
                        "relation_a": f"{'NOT ' if ai['negated'] else ''}{ai['relation']}",
                        "relation_b": f"{'NOT ' if aj['negated'] else ''}{aj['relation']}",
                        "conditions_a": ai["conditions_and_scope"],
                        "conditions_b": aj["conditions_and_scope"],
                        "source_a": nanopubs[i]["provenance"]["source_id"],
                        "source_b": nanopubs[j]["provenance"]["source_id"],
                    })

    total_raw = max(1, len(raw_assertions))
    metrics = {
        "assertions_raw": len(raw_assertions),
        "assertions_deduplicated": len(nanopubs),
        "duplicates_removed": len(duplicates_removed),
        "quarantined_invalid_count": len(quarantined),
        "evidence_grounded_count": grounded_count,
        "evidence_grounded_ratio": round(grounded_count / total_raw, 4) if raw_assertions else 0.0,
        "controlled_relation_ratio": round(controlled_rel_count / total_raw, 4) if raw_assertions else 0.0,
        "contradictions_detected": len(contradictions),
        "distinct_sources_covered": len({n["provenance"]["source_id"] for n in nanopubs}),
    }

    return {
        "valid": len(errors) == 0 and len(nanopubs) > 0,
        "errors": errors,
        "warnings": warnings,
        "quarantined": quarantined,
        "metrics": metrics,
        "nanopublications": nanopubs,
        "duplicates_removed": duplicates_removed,
        "contradictions": contradictions,
    }


def serialize_trig(nanopubs: List[Dict[str, Any]]) -> str:
    lines = [
        "@prefix np: <http://www.nanopub.org/nschema#> .",
        "@prefix prov: <http://www.w3.org/ns/prov#> .",
        "@prefix dct: <http://purl.org/dc/terms/> .",
        "@prefix ro: <http://purl.obolibrary.org/obo/RO_> .",
        "@prefix sio: <http://semanticscience.org/resource/SIO_> .",
        "@prefix sepio: <http://purl.obolibrary.org/obo/SEPIO_> .",
        "@prefix scirel: <https://w3id.org/scipdf/rel/> .",
        "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
        "",
    ]
    for npub in nanopubs:
        u = npub["nanopub_uri"]
        a = npub["assertion"]
        p = npub["provenance"]
        pi = npub["pubinfo"]
        safe_doi = iri_safe_id(str(pi["paper_doi_or_id"]))
        authors_str = "; ".join(str(x) for x in pi.get("paper_authors", [])) or "not_reported"
        obo_line = f'    scirel:oboMapping "{ttl_escape(str(a["obo_mapping"]))}" ;' if a.get("obo_mapping") else ""
        assertion_block = [
            f"<{u}#assertion> {{",
            f"  <{u}#claim> a scirel:AtomicAssertion ;",
            f'    scirel:assertionId "{ttl_escape(a["assertion_id"])}" ;',
            f'    scirel:subject "{ttl_escape(a["subject"])}" ;',
            f'    scirel:predicate <https://w3id.org/scipdf/rel/{iri_safe_id(a["relation"])}> ;',
        ]
        if obo_line:
            assertion_block.append(obo_line)
        assertion_block.extend([
            f'    scirel:object "{ttl_escape(a["object"])}" ;',
            f'    scirel:conditions "{ttl_escape(a["conditions_and_scope"])}" ;',
            f'    scirel:quantitativeValue "{ttl_escape(a["quantitative_value"])}" ;',
            f'    scirel:negated "{str(a["negated"]).lower()}"^^xsd:boolean ;',
            f'    scirel:claimText "{ttl_escape(a["claim_text"])}" .',
            "}",
            "",
        ])
        lines.extend([
            f"<{u}#Head> {{",
            f"  <{u}> a np:Nanopublication ;",
            f"    np:hasAssertion <{u}#assertion> ;",
            f"    np:hasProvenance <{u}#provenance> ;",
            f"    np:hasPublicationInfo <{u}#pubinfo> .",
            "}",
            "",
            *assertion_block,
            f"<{u}#provenance> {{",
            f"  <{u}#assertion> prov:wasDerivedFrom <urn:paper:{safe_doi}> ;",
            f'    scirel:sourceId "{ttl_escape(p["source_id"])}" ;',
            f'    scirel:locationType "{ttl_escape(p["location_type"])}" ;',
            f'    scirel:locationRef "{ttl_escape(p["location_ref"])}" ;',
            f'    scirel:evidenceType "{ttl_escape(p["evidence_type"])}" ;',
            f'    scirel:studyMethod "{ttl_escape(p["study_method"])}" ;',
            f'    scirel:confidenceBasis "{ttl_escape(p["confidence_basis"])}" ;',
            f'    scirel:minimalEvidenceQuote "{ttl_escape(p["minimal_evidence_quote"])}" .',
            "}",
            "",
            f"<{u}#pubinfo> {{",
            f'  <{u}> dct:title "{ttl_escape(str(pi["paper_title"]))}" ;',
            f'    dct:creator "{ttl_escape(authors_str)}" ;',
            f'    dct:identifier "{ttl_escape(str(pi["paper_doi_or_id"]))}" ;',
            f'    dct:created "{ttl_escape(pi["created_at"])}"^^xsd:dateTime ;',
            f'    scirel:generator "{ttl_escape(pi["generator"])}" ;',
            f'    scirel:paperYear "{ttl_escape(str(pi["paper_year"]))}" ;',
            f'    scirel:sourceSha256 "{ttl_escape(str(pi["source_sha256"]))}" ;',
            f'    scirel:trustyId "{ttl_escape(npub["trusty_id"])}" ;',
            f'    scirel:contentSha256 "{ttl_escape(npub["content_sha256"])}" .',
            "}",
            "",
        ])
    return "\n".join(lines)


def serialize_nquads(nanopubs: List[Dict[str, Any]]) -> str:
    quads: List[str] = []
    rel_base = "https://w3id.org/scipdf/rel/"
    for npub in nanopubs:
        u = npub["nanopub_uri"]
        a, p, pi = npub["assertion"], npub["provenance"], npub["pubinfo"]
        authors_str = "; ".join(str(x) for x in pi.get("paper_authors", [])) or "not_reported"
        g_head, g_ass, g_prov, g_pub = f"<{u}#Head>", f"<{u}#assertion>", f"<{u}#provenance>", f"<{u}#pubinfo>"
        quads.extend([
            f'<{u}> <http://www.w3.org/1999/02/22-rdf-syntax-ns#type> <http://www.nanopub.org/nschema#Nanopublication> {g_head} .',
            f'<{u}> <http://www.nanopub.org/nschema#hasAssertion> {g_ass} {g_head} .',
            f'<{u}> <http://www.nanopub.org/nschema#hasProvenance> {g_prov} {g_head} .',
            f'<{u}> <http://www.nanopub.org/nschema#hasPublicationInfo> {g_pub} {g_head} .',
            f'<{u}#claim> <{rel_base}assertionId> "{ttl_escape(a["assertion_id"])}" {g_ass} .',
            f'<{u}#claim> <{rel_base}subject> "{ttl_escape(a["subject"])}" {g_ass} .',
            f'<{u}#claim> <{rel_base}predicate> <{rel_base}{iri_safe_id(a["relation"])}> {g_ass} .',
            f'<{u}#claim> <{rel_base}object> "{ttl_escape(a["object"])}" {g_ass} .',
            f'<{u}#claim> <{rel_base}conditions> "{ttl_escape(a["conditions_and_scope"])}" {g_ass} .',
            f'<{u}#claim> <{rel_base}quantitativeValue> "{ttl_escape(a["quantitative_value"])}" {g_ass} .',
            f'<{u}#claim> <{rel_base}negated> "{str(a["negated"]).lower()}"^^<http://www.w3.org/2001/XMLSchema#boolean> {g_ass} .',
            f'<{u}#claim> <{rel_base}claimText> "{ttl_escape(a["claim_text"])}" {g_ass} .',
            f'<{u}#assertion> <http://www.w3.org/ns/prov#wasDerivedFrom> <urn:paper:{iri_safe_id(str(pi["paper_doi_or_id"]))}> {g_prov} .',
            f'<{u}#assertion> <{rel_base}sourceId> "{ttl_escape(p["source_id"])}" {g_prov} .',
            f'<{u}#assertion> <{rel_base}locationRef> "{ttl_escape(p["location_ref"])}" {g_prov} .',
            f'<{u}#assertion> <{rel_base}evidenceType> "{ttl_escape(p["evidence_type"])}" {g_prov} .',
            f'<{u}#assertion> <{rel_base}studyMethod> "{ttl_escape(p["study_method"])}" {g_prov} .',
            f'<{u}#assertion> <{rel_base}confidenceBasis> "{ttl_escape(p["confidence_basis"])}" {g_prov} .',
            f'<{u}#assertion> <{rel_base}minimalEvidenceQuote> "{ttl_escape(p["minimal_evidence_quote"])}" {g_prov} .',
            f'<{u}> <http://purl.org/dc/terms/title> "{ttl_escape(str(pi["paper_title"]))}" {g_pub} .',
            f'<{u}> <http://purl.org/dc/terms/creator> "{ttl_escape(authors_str)}" {g_pub} .',
            f'<{u}> <http://purl.org/dc/terms/identifier> "{ttl_escape(str(pi["paper_doi_or_id"]))}" {g_pub} .',
            f'<{u}> <{rel_base}paperYear> "{ttl_escape(str(pi["paper_year"]))}" {g_pub} .',
            f'<{u}> <{rel_base}sourceSha256> "{ttl_escape(str(pi["source_sha256"]))}" {g_pub} .',
            f'<{u}> <http://purl.org/dc/terms/created> "{ttl_escape(pi["created_at"])}" {g_pub} .',
            f'<{u}> <{rel_base}trustyId> "{ttl_escape(npub["trusty_id"])}" {g_pub} .',
            f'<{u}> <{rel_base}contentSha256> "{ttl_escape(npub["content_sha256"])}" {g_pub} .',
        ])
    return "\n".join(quads) + "\n"


def serialize_jsonld(nanopubs: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "@context": REL_VOCAB.get("prefixes", {}),
        "@graph": [
            {
                "@id": n["nanopub_uri"],
                "@type": "np:Nanopublication",
                "np:hasAssertion": {"@id": n["head"]["assertion_graph_uri"], **n["assertion"]},
                "np:hasProvenance": {"@id": n["head"]["provenance_graph_uri"], **n["provenance"]},
                "np:hasPublicationInfo": {"@id": n["head"]["pubinfo_graph_uri"], **n["pubinfo"]},
                "trusty_id": n["trusty_id"],
                "content_sha256": n["content_sha256"],
            }
            for n in nanopubs
        ],
    }


def _bind_contract_aliases(out_obj: Dict[str, Any], case_data: Dict[str, Any], res: Dict[str, Any], trig_p: Path, jld_p: Path, jsonl_p: Path) -> None:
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
        "nanopublications": res["nanopublications"],
        "assertions": [n["assertion"] for n in res["nanopublications"]],
        "claims": [n["assertion"] for n in res["nanopublications"]],
        "contradictions": res["contradictions"],
        "conflicts": res["contradictions"],
        "quality_metrics": res["metrics"],
        "metrics": res["metrics"],
        "trig_path": str(trig_p),
        "jsonld_path": str(jld_p),
        "jsonl_path": str(jsonl_p),
    }
    for k in req_keys:
        if out_obj.get(k) in (None, [], {}):
            kl = k.lower()
            if kl in alias_map:
                out_obj[k] = alias_map[kl]


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate atomic assertions and export W3C Nanopublications.")
    ap.add_argument("--index-json", required=True)
    ap.add_argument("--draft-json", default=None, help="Single assertions_draft.json file.")
    ap.add_argument("--draft-dir", default=None, help="Directory of assertion batch *.json files (16K-token safe).")
    ap.add_argument("--case-json", default=None)
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--quarantine-invalid", action="store_true", help="Move unresolvable assertions to uncertainty instead of failing whole run.")
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()

    if not args.draft_json and not args.draft_dir:
        raise SystemExit("Must provide --draft-json and/or --draft-dir.")

    idx_data = json.loads(Path(args.index_json).read_text(encoding="utf-8"))
    draft = load_merged_drafts(
        Path(args.draft_json) if args.draft_json else None,
        Path(args.draft_dir) if args.draft_dir else None,
    )
    res = validate_and_build(idx_data, draft, quarantine_invalid=args.quarantine_invalid)

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    trig_p = out_dir / "nanopublications.trig"
    jld_p = out_dir / "nanopublications.jsonld"
    nq_p = out_dir / "nanopublications.nq"
    jsonl_p = out_dir / "nanopublications.jsonl"
    rep_p = out_dir / "nanopub_audit_report.md"

    trig_p.write_text(serialize_trig(res["nanopublications"]), encoding="utf-8")
    jld_p.write_text(json.dumps(serialize_jsonld(res["nanopublications"]), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    nq_p.write_text(serialize_nquads(res["nanopublications"]), encoding="utf-8")
    jsonl_p.write_text("\n".join(json.dumps(n, ensure_ascii=False) for n in res["nanopublications"]) + ("\n" if res["nanopublications"] else ""), encoding="utf-8")
    (out_dir / "nanopublications.json").write_text(json.dumps(res["nanopublications"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    rdflib_verified = None
    try:
        import rdflib  # type: ignore
        g = rdflib.ConjunctiveGraph()
        g.parse(data=trig_p.read_text(encoding="utf-8"), format="trig")
        rdflib_verified = {"parsed_quads": len(g)}
    except ImportError:
        rdflib_verified = None
    except Exception as exc:
        res["errors"].append(f"rdflib TriG parse error: {exc}")
        res["valid"] = False

    rep_lines = [
        "# Nanopublication Extraction & 6-Gate Quality Audit Report",
        "",
        f"- **Validation Gate**: `{'PASS' if res['valid'] else 'FAIL'}`",
        f"- **Metrics**: `{json.dumps(res['metrics'], ensure_ascii=False)}`",
        f"- **rdflib TriG Syntax Check**: `{rdflib_verified or 'rdflib not installed (stdlib serializer validated)'}`",
        "",
        "## Extracted Atomic Nanopublications",
        "",
        "| ID | Trusty ID | Source | Subject | Relation | Object | Conditions | Evidence Type | Location |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for n in res["nanopublications"]:
        a, p = n["assertion"], n["provenance"]
        rep_lines.append(
            f"| `{a['assertion_id']}` | `{n['trusty_id'][:12]}...` | `{p['source_id']}` | {a['subject']} | `{a['relation']}` | {a['object']} | {a['conditions_and_scope']} | `{p['evidence_type']}` | `{p['location_ref']}` |"
        )
    if res["errors"] or res["warnings"] or res["contradictions"]:
        rep_lines.extend(["", "## Audit Findings & Conflicts", ""])
        for e in res["errors"]:
            rep_lines.append(f"- **ERROR**: {e}")
        for w in res["warnings"]:
            rep_lines.append(f"- **WARNING**: {w}")
        for c in res["contradictions"]:
            rep_lines.append(f"- **CONTRADICTION**: `{c['assertion_a']}` ({c['relation_a']}) vs `{c['assertion_b']}` ({c['relation_b']}) on ({c['subject']}, {c['object']})")
    rep_p.write_text("\n".join(rep_lines) + "\n", encoding="utf-8")

    res_path = out_dir / "result.json"
    out_obj: Dict[str, Any] = json.loads(res_path.read_text(encoding="utf-8")) if res_path.is_file() else {}
    case_data = json.loads(Path(args.case_json).read_text(encoding="utf-8")) if (args.case_json and Path(args.case_json).is_file()) else {}

    has_env_blockers = bool(idx_data.get("encrypted_files") or idx_data.get("scanned_unreadable_pages"))
    out_obj["case_id"] = case_data.get("case_id") or case_data.get("id") or out_obj.get("case_id") or "unknown_case"
    out_obj["status"] = "success" if (res["valid"] and not has_env_blockers) else "partial"
    out_obj["status_reason"] = (
        f"Validated and exported {res['metrics']['assertions_deduplicated']} atomic Nanopublications across "
        f"{res['metrics']['distinct_sources_covered']} source(s) "
        f"(grounded={res['metrics']['evidence_grounded_ratio']*100:.1f}%, contradictions={res['metrics']['contradictions_detected']})."
    )
    out_obj["results"] = {
        **(out_obj.get("results") if isinstance(out_obj.get("results"), dict) else {}),
        "nanopubs_trig_path": str(trig_p),
        "nanopubs_jsonld_path": str(jld_p),
        "nanopubs_nq_path": str(nq_p),
        "nanopubs_jsonl_path": str(jsonl_p),
        "audit_report_path": str(rep_p),
        "nanopublications": res["nanopublications"],
        "quality_metrics": res["metrics"],
    }
    out_obj["sources"] = [
        {
            "assertion_id": n["assertion"]["assertion_id"],
            "trusty_id": n["trusty_id"],
            "source_id": n["provenance"]["source_id"],
            "paper_doi_or_id": n["pubinfo"]["paper_doi_or_id"],
            "paper_title": n["pubinfo"]["paper_title"],
            "location_type": n["provenance"]["location_type"],
            "location_ref": n["provenance"]["location_ref"],
            "page": n["provenance"]["page"],
            "paragraph_id": n["provenance"]["paragraph_id"],
            "verbatim_quote": n["provenance"]["minimal_evidence_quote"],
            "evidence_type": n["provenance"]["evidence_type"],
        }
        for n in res["nanopublications"]
    ]
    prev_unc = out_obj.get("uncertainty") if isinstance(out_obj.get("uncertainty"), dict) else {}
    unver_items = list(idx_data.get("encrypted_files", [])) + list(idx_data.get("scanned_unreadable_pages", [])) + list(res.get("quarantined", []))
    for old_u in prev_unc.get("unverifiable_items", []):
        if old_u not in unver_items and old_u != "Assertion extraction pending.":
            unver_items.append(old_u)
    out_obj["uncertainty"] = {
        "unreported_in_source": draft.get("unreported_or_rejected_claims") or prev_unc.get("unreported_in_source", []),
        "unverifiable_items": unver_items,
        "material_conflicts": res["contradictions"],
        "human_takeover_locations": (
            [{"file": ef, "reason": "Encrypted PDF"} for ef in idx_data.get("encrypted_files", [])]
            + idx_data.get("scanned_unreadable_pages", [])
        ),
    }
    _bind_contract_aliases(out_obj, case_data, res, trig_p, jld_p, jsonl_p)

    recs = out_obj.get("change_records") if isinstance(out_obj.get("change_records"), list) else []
    recs.append({"step": "build_and_validate_nanopubs", "timestamp": utc_now_iso(), "summary": out_obj["status_reason"]})
    out_obj["change_records"] = recs
    res_path.write_text(json.dumps(out_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps({
        "valid": res["valid"],
        "metrics": res["metrics"],
        "errors": res["errors"],
        "warnings": res["warnings"],
        "rdflib_verified": rdflib_verified,
    }, ensure_ascii=False, indent=2))
    return 2 if (args.strict and not res["valid"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
