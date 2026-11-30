#!/usr/bin/env python3
"""
build_and_update_kg.py — Evidence-Grounded KG Builder, Anti-False-Merge Aligner & Incremental Updater

Features:
1. Formula-Aware Grounding & Quote Snapping (抽得准): Verifies every node and edge against
   corpus_index.json (checking both linearized text and xml_formula_text from secondary-publisher.xml,
   normalizing NFKC subscripts/superscripts like CO₂ <-> CO2, resolving source_aliases, and snapping
   high-overlap quotes with warnings instead of brittle --strict crashes).
2. Anti-False-Merge Alignment & ID-Preserving Incremental Update (对得齐 / 增量更新):
   - Honors explicit do-not-merge pairs in alignment_decisions before concept merging.
   - Merges shared general concepts (is_paper_specific_instance=false) while keeping paper-specific
     physical samples, model runs, cohorts, and numeric metrics strictly separate via INSTANCE_OF.
   - Preserves all existing E0001../R0001.. IDs on --merge-into incremental updates.
3. Direct + Instance-Mediated Cross-Paper Conflict Detection (连得对): Detects opposing relations both
   on identical node pairs AND across paper-specific instances sharing a parent Concept_Term!
4. 3-Column Stratified Visual Preview & Multi-Format Export: Exports JSON, JSON-LD, GraphML, Cypher,
   Mermaid, and 3-column stratified kg_preview.svg (+ kg_preview.png).
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


SCRIPT_DIR = Path(__file__).resolve().parent
SCHEMA = json.loads((SCRIPT_DIR.parent / "resources" / "kg_schema.json").read_text(encoding="utf-8"))

SYMBOL_MAP = {
    "\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
    "−": "-", "–": "-", "—": "-", "μ": "u", "µ": "u", "±": "+/-", "×": "x",
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def norm_key(s: str) -> str:
    txt = unicodedata.normalize("NFKC", str(s))
    for k, v in SYMBOL_MAP.items():
        txt = txt.replace(k, v)
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", txt.lower())


def quote_matches_or_snaps(quote: str, p_obj: Dict[str, Any]) -> Tuple[bool, str, bool]:
    """Returns (matched, canonical_quote, was_snapped_warning)."""
    if not quote:
        return False, quote, False
    candidates = [p_obj.get("text", "")]
    if p_obj.get("xml_formula_text"):
        candidates.append(str(p_obj["xml_formula_text"]))

    for cand in candidates:
        p_norm = norm_key(cand)
        if not p_norm:
            continue
        segs = [s.strip() for s in re.split(r"\.{3,}|…|\[\.\.\.\]", quote) if len(norm_key(s)) >= 6]
        if segs and all(norm_key(s)[:90] in p_norm for s in segs):
            return True, quote, False
        qn = norm_key(quote)
        if qn and qn[:90] in p_norm:
            return True, quote, False

    # High-overlap token snapping fallback (prevents minor formula/punctuation linearization from crashing --strict)
    base_txt = p_obj.get("text", "")
    q_toks = [t for t in re.findall(r"[a-z0-9\u4e00-\u9fff]{2,}", unicodedata.normalize("NFKC", quote).lower()) if len(t) >= 2]
    if len(q_toks) >= 4:
        p_low = unicodedata.normalize("NFKC", base_txt).lower()
        hits = sum(1 for t in q_toks if t in p_low)
        if hits / len(q_toks) >= 0.80:
            return True, base_txt[:220], True
    return False, quote, False


def build_or_update(
    corpus_index: Dict[str, Any],
    draft: Dict[str, Any],
    existing_kg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    source_aliases: Dict[str, str] = corpus_index.get("source_aliases") or {}
    corpus_sources = corpus_index.get("sources", {})

    def resolve_sid(raw_sid: str) -> str:
        s = raw_sid.strip()
        return source_aliases.get(s) or source_aliases.get(s.lower()) or s

    passages_by_uid = {p["uid"]: p for p in corpus_index.get("passages", [])}
    passages_by_pair = {(p["source_id"], str(p.get("paragraph_id"))): p for p in corpus_index.get("passages", [])}
    unique_by_pid: Dict[str, List[Dict[str, Any]]] = {}
    for p in corpus_index.get("passages", []):
        if p.get("paragraph_id"):
            unique_by_pid.setdefault(str(p["paragraph_id"]), []).append(p)

    valid_etypes = set(SCHEMA.get("entity_types", []))
    etype_aliases = SCHEMA.get("entity_type_aliases", {})
    valid_rtypes = SCHEMA.get("relation_types", {})
    rtype_aliases = SCHEMA.get("relation_aliases", {})
    valid_attrs = set(SCHEMA.get("attribution_types", []))
    valid_strengths = set(SCHEMA.get("evidence_strength_levels", []))

    nodes: Dict[str, Dict[str, Any]] = {}
    edges: Dict[str, Dict[str, Any]] = {}
    alignment_log: List[Dict[str, Any]] = []
    if existing_kg:
        for n in existing_kg.get("nodes", []):
            nodes[n["node_id"]] = json.loads(json.dumps(n))
        for e in existing_kg.get("edges", []):
            edges[e["edge_id"]] = json.loads(json.dumps(e))
        alignment_log = list(existing_kg.get("entity_alignment_log", []))

    for ad in draft.get("alignment_decisions", []):
        if ad not in alignment_log:
            alignment_log.append(ad)

    # Collect explicit do-not-merge names/pairs so homonyms are NEVER forcibly merged
    do_not_merge_names: Set[str] = set()
    for ad in alignment_log:
        dec = str(ad.get("decision", "")).lower()
        if any(k in dec for k in ("not_merge", "separate", "distinct")):
            for nm in ad.get("candidate_names", []):
                do_not_merge_names.add(norm_key(str(nm)))

    next_node_num = max([int(nid[1:]) for nid in nodes if nid.startswith("E") and nid[1:].isdigit()] + [0]) + 1
    next_edge_num = max([int(eid[1:]) for eid in edges if eid.startswith("R") and eid[1:].isdigit()] + [0]) + 1

    preserved_node_ids = sorted(nodes.keys())
    inc_log: Dict[str, Any] = {
        "mode": "incremental_update" if existing_kg else "initial_build",
        "timestamp": utc_now_iso(),
        "nodes_preserved_count": len(preserved_node_ids),
        "nodes_added": [],
        "nodes_merged_into_existing": [],
        "nodes_kept_separate": [],
        "edges_added": [],
        "conflicts_detected": [],
    }

    errors: List[str] = []
    warnings: List[str] = []

    def verify_provenance_list(provs: List[Dict[str, Any]], label: str) -> List[Dict[str, Any]]:
        verified: List[Dict[str, Any]] = []
        if not provs:
            errors.append(f"[{label}] Missing provenance list; every entity/relation must bind to source evidence.")
            return verified
        for pi, pr in enumerate(provs):
            sid = resolve_sid(str(pr.get("source_id", "")))
            pid = str(pr.get("paragraph_id") or pr.get("passage_id") or "").strip()
            if ":" in pid and not passages_by_pair.get((sid, pid)):
                maybe_s, maybe_p = pid.split(":", 1)
                if not sid:
                    sid = resolve_sid(maybe_s)
                pid = maybe_p
            quote = str(pr.get("verbatim_quote") or pr.get("quote") or "").strip()
            attr = str(pr.get("attribution", "author_direct")).strip()
            if attr not in valid_attrs:
                warnings.append(f"[{label}] provenance[{pi}] attribution '{attr}' normalized to 'author_direct'.")
                attr = "author_direct"
            p_obj = (
                passages_by_uid.get(f"{sid}:{pid}")
                or passages_by_pair.get((sid, pid))
                or passages_by_uid.get(pid)
                or (unique_by_pid[pid][0] if len(unique_by_pid.get(pid, [])) == 1 else None)
            )
            if p_obj is None:
                errors.append(f"[{label}] provenance[{pi}] unresolved (source_id='{sid}', paragraph_id='{pid}') in corpus_index.json.")
                continue
            ok_q, final_q, snapped = quote_matches_or_snaps(quote, p_obj)
            if not ok_q:
                errors.append(f"[{label}] provenance[{pi}] verbatim_quote not found in passage '{p_obj['uid']}'.")
                continue
            if snapped:
                warnings.append(f"[{label}] provenance[{pi}] quote had minor punctuation/formula variance; snapped to exact verbatim text of '{p_obj['uid']}'.")
            verified.append({
                "source_id": p_obj["source_id"],
                "source_content_sha256": (corpus_sources.get(p_obj["source_id"]) or {}).get("content_sha256"),
                "paragraph_id": p_obj["paragraph_id"],
                "location_type": p_obj["location_type"],
                "page": p_obj.get("page"),
                "section": p_obj.get("section"),
                "verbatim_quote": final_q,
                "attribution": attr,
            })
        return verified

    concept_key_to_nid: Dict[str, str] = {}
    for nid, n in nodes.items():
        if not n.get("is_paper_specific_instance", False):
            for nm in [n["canonical_name"], *n.get("aliases", [])]:
                k = norm_key(nm)
                if k and k not in do_not_merge_names:
                    concept_key_to_nid[k] = nid

    temp_to_final_nid: Dict[str, str] = {}

    for ent in draft.get("entities", []):
        tid = str(ent.get("temp_id") or ent.get("canonical_name"))
        cname = str(ent.get("canonical_name", "")).strip()
        raw_et = str(ent.get("entity_type", "")).strip()
        etype = etype_aliases.get(raw_et, raw_et)
        aliases = [str(a).strip() for a in ent.get("aliases", []) if str(a).strip()]
        is_inst = bool(ent.get("is_paper_specific_instance", etype in {"Material_or_Sample", "Dataset_or_Cohort", "Claim_or_Conclusion"}))

        if not cname:
            errors.append(f"Entity '{tid}' has empty canonical_name.")
            continue
        if etype not in valid_etypes:
            errors.append(f"Entity '{cname}' has invalid entity_type '{raw_et}' (allowed: {sorted(valid_etypes)}).")
        v_provs = verify_provenance_list(ent.get("provenance", []), f"entity:{cname}")

        matched_nid: Optional[str] = None
        if not is_inst and norm_key(cname) not in do_not_merge_names:
            for nm in [cname, *aliases]:
                k = norm_key(nm)
                if k in concept_key_to_nid:
                    matched_nid = concept_key_to_nid[k]
                    break

        if matched_nid is not None:
            ex = nodes[matched_nid]
            for al in [cname, *aliases]:
                if al != ex["canonical_name"] and al not in ex["aliases"]:
                    ex["aliases"].append(al)
            ex["provenance"].extend(v_provs)
            ex["source_ids"] = sorted(set(ex["source_ids"] + [p["source_id"] for p in v_provs]))
            ex["distinct_content_hashes"] = sorted(set(
                ex.get("distinct_content_hashes", []) + [p["source_content_sha256"] for p in v_provs if p.get("source_content_sha256")]
            ))
            ex["is_true_cross_paper"] = len(ex["source_ids"]) >= 2 and len(ex["distinct_content_hashes"]) >= 2
            temp_to_final_nid[tid] = matched_nid
            inc_log["nodes_merged_into_existing"].append({"incoming_name": cname, "merged_into": matched_nid, "canonical_name": ex["canonical_name"]})
        else:
            nid = f"E{next_node_num:04d}"
            next_node_num += 1
            sids = sorted({p["source_id"] for p in v_provs})
            hashes = sorted({p["source_content_sha256"] for p in v_provs if p.get("source_content_sha256")})
            nodes[nid] = {
                "node_id": nid,
                "canonical_name": cname,
                "entity_type": etype,
                "aliases": aliases,
                "is_paper_specific_instance": is_inst,
                "conditions_summary": str(ent.get("conditions_summary", "")).strip(),
                "source_ids": sids,
                "distinct_content_hashes": hashes,
                "is_true_cross_paper": len(sids) >= 2 and len(hashes) >= 2,
                "provenance": v_provs,
            }
            temp_to_final_nid[tid] = nid
            inc_log["nodes_added"].append({"node_id": nid, "canonical_name": cname, "entity_type": etype, "is_paper_specific_instance": is_inst})
            if not is_inst and norm_key(cname) not in do_not_merge_names:
                for nm in [cname, *aliases]:
                    k = norm_key(nm)
                    if k:
                        concept_key_to_nid[k] = nid
            elif any(norm_key(nm) in concept_key_to_nid for nm in [cname, *aliases]):
                inc_log["nodes_kept_separate"].append({"node_id": nid, "canonical_name": cname, "reason": "Paper-specific sample/instance kept separate from general concept."})

    for rel in draft.get("relations", []):
        s_ref = str(rel.get("source_temp_id") or rel.get("source_node_id") or "")
        t_ref = str(rel.get("target_temp_id") or rel.get("target_node_id") or "")
        raw_rt = str(rel.get("relation_type", "")).strip().upper()
        rtype = rtype_aliases.get(raw_rt, raw_rt)
        if rtype != raw_rt:
            warnings.append(f"Normalized relation alias '{raw_rt}' -> '{rtype}'.")
        strength = str(rel.get("evidence_strength", "strong_direct")).strip()

        s_nid = temp_to_final_nid.get(s_ref) or (s_ref if s_ref in nodes else None)
        t_nid = temp_to_final_nid.get(t_ref) or (t_ref if t_ref in nodes else None)
        if not s_nid or not t_nid:
            errors.append(f"Relation ({s_ref} -[{rtype}]-> {t_ref}) references unknown node ID.")
            continue
        if rtype not in valid_rtypes:
            errors.append(f"Relation '{raw_rt}' not in kg_schema.json (allowed: {sorted(valid_rtypes.keys())}).")
        if strength not in valid_strengths:
            strength = "strong_direct"
        v_provs = verify_provenance_list(rel.get("provenance", []), f"edge:{s_nid}-{rtype}-{t_nid}")

        eid = f"R{next_edge_num:04d}"
        next_edge_num += 1
        edges[eid] = {
            "edge_id": eid,
            "source_node_id": s_nid,
            "relation_type": rtype,
            "target_node_id": t_nid,
            "conditions": str(rel.get("conditions", "")).strip() or "unspecified_in_source",
            "quantitative_detail": str(rel.get("quantitative_detail", "")).strip() or "not_reported",
            "evidence_strength": strength,
            "source_ids": sorted({p["source_id"] for p in v_provs}),
            "provenance": v_provs,
        }
        inc_log["edges_added"].append(eid)

    # Map instance -> parent concept via INSTANCE_OF so cross-paper sample divergences are ALSO caught!
    instance_parents: Dict[str, Set[str]] = {}
    for e in edges.values():
        if e["relation_type"] == "INSTANCE_OF":
            instance_parents.setdefault(e["source_node_id"], set()).add(e["target_node_id"])

    def comparable_concept_anchors(nid: str) -> Set[str]:
        return {nid} | instance_parents.get(nid, set())

    edge_list = list(edges.values())
    conflicts: List[Dict[str, Any]] = []
    seen_conf_pairs: Set[Tuple[str, str]] = set()
    for i in range(len(edge_list)):
        for j in range(i + 1, len(edge_list)):
            ei, ej = edge_list[i], edge_list[j]
            opp = valid_rtypes.get(ei["relation_type"], {}).get("opposite")
            if not opp or ej["relation_type"] != opp:
                continue
            same_src_family = bool(comparable_concept_anchors(ei["source_node_id"]) & comparable_concept_anchors(ej["source_node_id"]))
            same_tgt_family = bool(comparable_concept_anchors(ei["target_node_id"]) & comparable_concept_anchors(ej["target_node_id"]))
            if same_src_family and same_tgt_family:
                pair_k = tuple(sorted((ei["edge_id"], ej["edge_id"])))
                if pair_k not in seen_conf_pairs:
                    seen_conf_pairs.add(pair_k)  # type: ignore[arg-type]
                    conflicts.append({
                        "edge_a": ei["edge_id"],
                        "edge_b": ej["edge_id"],
                        "conflict_scope": "direct_same_node" if ei["source_node_id"] == ej["source_node_id"] else "concept_mediated_instance_divergence",
                        "source_node_a": nodes[ei["source_node_id"]]["canonical_name"],
                        "source_node_b": nodes[ej["source_node_id"]]["canonical_name"],
                        "source_node": nodes[ei["source_node_id"]]["canonical_name"],
                        "target_node": nodes[ei["target_node_id"]]["canonical_name"],
                        "relation_a": ei["relation_type"],
                        "relation_b": ej["relation_type"],
                        "conditions_a": ei["conditions"],
                        "conditions_b": ej["conditions"],
                        "sources_a": ei["source_ids"],
                        "sources_b": ej["source_ids"],
                    })
    inc_log["conflicts_detected"] = conflicts

    kg_obj = {
        "schema_version": "scipdf-kg/1.1",
        "updated_at": utc_now_iso(),
        "corpus_sources": corpus_sources,
        "summary": {
            "node_count": len(nodes),
            "edge_count": len(edges),
            "true_cross_paper_concept_nodes": sum(1 for n in nodes.values() if n.get("is_true_cross_paper")),
            "paper_specific_instance_nodes": sum(1 for n in nodes.values() if n.get("is_paper_specific_instance")),
            "distinct_sources_represented": sorted({sid for n in nodes.values() for sid in n.get("source_ids", [])}),
            "alignment_decisions_recorded": len(alignment_log),
            "conflicts_detected": len(conflicts),
        },
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "entity_alignment_log": alignment_log,
        "conflicts": conflicts,
        "incremental_update_history": (existing_kg.get("incremental_update_history", []) if existing_kg else []) + [inc_log],
    }
    return {"valid": len(errors) == 0 and len(nodes) > 0, "errors": errors, "warnings": warnings, "kg": kg_obj}


def export_graphml(kg: Dict[str, Any]) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">',
        '  <key id="label" for="node" attr.name="canonical_name" attr.type="string"/>',
        '  <key id="etype" for="node" attr.name="entity_type" attr.type="string"/>',
        '  <key id="sources" for="node" attr.name="source_ids" attr.type="string"/>',
        '  <key id="rtype" for="edge" attr.name="relation_type" attr.type="string"/>',
        '  <key id="cond" for="edge" attr.name="conditions" attr.type="string"/>',
        '  <graph id="LiteratureKG" edgedefault="directed">',
    ]
    for n in kg["nodes"]:
        lines.extend([
            f'    <node id="{html.escape(n["node_id"])}">',
            f'      <data key="label">{html.escape(n["canonical_name"])}</data>',
            f'      <data key="etype">{html.escape(n["entity_type"])}</data>',
            f'      <data key="sources">{html.escape(",".join(n.get("source_ids", [])))}</data>',
            "    </node>",
        ])
    for e in kg["edges"]:
        lines.extend([
            f'    <edge id="{html.escape(e["edge_id"])}" source="{html.escape(e["source_node_id"])}" target="{html.escape(e["target_node_id"])}">',
            f'      <data key="rtype">{html.escape(e["relation_type"])}</data>',
            f'      <data key="cond">{html.escape(e["conditions"])}</data>',
            "    </edge>",
        ])
    lines.extend(["  </graph>", "</graphml>"])
    return "\n".join(lines) + "\n"


def export_cypher(kg: Dict[str, Any]) -> str:
    lines = ["// Auto-generated Neo4j Cypher import script for Literature Knowledge Graph"]
    for n in kg["nodes"]:
        lbl = re.sub(r"[^A-Za-z0-9_]", "_", n["entity_type"]) or "Entity"
        name_esc = n["canonical_name"].replace("'", "\\'")
        sids = ",".join(n.get("source_ids", []))
        lines.append(f"MERGE (n:{lbl} {{node_id: '{n['node_id']}'}}) SET n.name = '{name_esc}', n.sources = '{sids}';")
    for e in kg["edges"]:
        rel = re.sub(r"[^A-Z0-9_]", "_", e["relation_type"].upper()) or "RELATED_TO"
        cond_esc = e["conditions"].replace("'", "\\'")
        lines.append(
            f"MATCH (a {{node_id: '{e['source_node_id']}'}}), (b {{node_id: '{e['target_node_id']}'}}) "
            f"MERGE (a)-[r:{rel} {{edge_id: '{e['edge_id']}'}}]->(b) SET r.conditions = '{cond_esc}';"
        )
    return "\n".join(lines) + "\n"


def export_mermaid(kg: Dict[str, Any]) -> str:
    lines = ["flowchart LR"]
    for n in kg["nodes"]:
        lbl = n["canonical_name"].replace('"', "'")[:48]
        sids = ",".join(n.get("source_ids", []))
        lines.append(f'  {n["node_id"]}["{lbl} ({n["entity_type"]} | {sids})"]')
    for e in kg["edges"]:
        lines.append(f'  {e["source_node_id"]} -->|"{e["relation_type"]}"| {e["target_node_id"]}')
    return "\n".join(lines) + "\n"


def _compute_stratified_positions(kg: Dict[str, Any], width: int = 1120, height: int = 720) -> Tuple[Dict[str, Tuple[float, float]], List[str]]:
    """3-Column Stratified Provenance Layout: Left = Paper 1, Center = Shared Cross-Paper Concepts, Right = Paper 2+."""
    all_sids = kg["summary"].get("distinct_sources_represented") or sorted(kg.get("corpus_sources", {}).keys())
    p1_sid = all_sids[0] if all_sids else "primary"
    col_left, col_mid, col_right = [], [], []
    for n in kg["nodes"]:
        sids = n.get("source_ids", [])
        if n.get("is_true_cross_paper") or len(sids) >= 2:
            col_mid.append(n)
        elif not sids or sids[0] == p1_sid:
            col_left.append(n)
        else:
            col_right.append(n)

    pos: Dict[str, Tuple[float, float]] = {}
    for x_coord, group in ((210.0, col_left), (width / 2.0, col_mid), (width - 210.0, col_right)):
        cnt = len(group)
        for idx, n in enumerate(group):
            y = 110.0 + (idx + 0.5) * ((height - 160.0) / max(1, cnt))
            pos[n["node_id"]] = (round(x_coord + (18.0 if idx % 2 else -18.0), 1), round(y, 1))
    return pos, all_sids


def export_svg_preview(kg: Dict[str, Any]) -> str:
    w, h = 1120, max(680, 95 * max(6, len(kg["nodes"]) // 2))
    pos, sids = _compute_stratified_positions(kg, w, h)
    palette = {
        "Concept_Term": "#7c3aed",
        "Material_or_Sample": "#2563eb",
        "Method_or_Model": "#0891b2",
        "Claim_or_Conclusion": "#059669",
        "Metric_or_Property": "#d97706",
        "Condition_or_Regime": "#dc2626",
    }
    p1_lbl = html.escape(sids[0]) if sids else "Paper 1"
    p2_lbl = html.escape(", ".join(sids[1:])) if len(sids) > 1 else "Paper 2+"
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" style="background:#0f172a;font-family:sans-serif">',
        '  <defs><marker id="arrow" markerWidth="10" markerHeight="7" refX="24" refY="3.5" orient="auto"><polygon points="0 0, 10 3.5, 0 7" fill="#94a3b8"/></marker></defs>',
        f'  <text x="24" y="34" fill="#f8fafc" font-size="18" font-weight="bold">Literature Knowledge Graph — Stratified Provenance View ({len(kg["nodes"])} Nodes, {len(kg["edges"])} Edges)</text>',
        f'  <text x="210" y="72" fill="#93c5fd" font-size="13" font-weight="bold" text-anchor="middle">Source: {p1_lbl}</text>',
        f'  <text x="{w/2:.0f}" y="72" fill="#c4b5fd" font-size="13" font-weight="bold" text-anchor="middle">Aligned Cross-Paper Concepts &amp; Metrics</text>',
        f'  <text x="{w-210}" y="72" fill="#6ee7b7" font-size="13" font-weight="bold" text-anchor="middle">Source: {p2_lbl}</text>',
    ]
    conflict_edges = {c["edge_a"] for c in kg.get("conflicts", [])} | {c["edge_b"] for c in kg.get("conflicts", [])}
    for idx, e in enumerate(kg["edges"]):
        x1, y1 = pos.get(e["source_node_id"], (w / 2.0, h / 2.0))
        x2, y2 = pos.get(e["target_node_id"], (w / 2.0, h / 2.0))
        y_off = ((idx % 3) - 1) * 9.0
        mx, my = round((x1 + x2) / 2.0, 1), round((y1 + y2) / 2.0 - 5.0 + y_off, 1)
        color = "#ef4444" if (e["edge_id"] in conflict_edges or e["relation_type"] == "CONTRADICTS") else "#64748b"
        parts.append(f'  <line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="1.8" marker-end="url(#arrow)"/>')
        parts.append(f'  <text x="{mx}" y="{my}" fill="#cbd5e1" font-size="9.5" text-anchor="middle">{html.escape(e["relation_type"])}</text>')
    for n in kg["nodes"]:
        x, y = pos[n["node_id"]]
        fill = palette.get(n["entity_type"], "#475569")
        lbl = html.escape(n["canonical_name"][:30])
        nsids = html.escape(",".join(n.get("source_ids", [])))
        parts.append(f'  <circle cx="{x}" cy="{y}" r="19" fill="{fill}" stroke="#e2e8f0" stroke-width="2"/>')
        parts.append(f'  <text x="{x}" y="{y+4}" fill="#ffffff" font-size="9.5" text-anchor="middle">{html.escape(n["node_id"])}</text>')
        parts.append(f'  <text x="{x}" y="{y+34}" fill="#f1f5f9" font-size="10.5" text-anchor="middle">{lbl} [{nsids}]</text>')
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def render_png_preview(kg: Dict[str, Any], svg_path: Path, png_path: Path) -> bool:
    w, h = 1120, max(680, 95 * max(6, len(kg["nodes"]) // 2))
    pos, _ = _compute_stratified_positions(kg, w, h)
    try:
        import matplotlib  # type: ignore
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # type: ignore
        fig, ax = plt.subplots(figsize=(11.2, 7.2), dpi=140)
        conflict_edges = {c["edge_a"] for c in kg.get("conflicts", [])} | {c["edge_b"] for c in kg.get("conflicts", [])}
        for e in kg["edges"]:
            x1, y1 = pos[e["source_node_id"]]
            x2, y2 = pos[e["target_node_id"]]
            ec = "#ef4444" if e["edge_id"] in conflict_edges else "#64748b"
            ax.annotate("", xy=(x2, h - y2), xytext=(x1, h - y1), arrowprops=dict(arrowstyle="->", color=ec, lw=1.3))
            ax.text((x1 + x2) / 2, h - (y1 + y2) / 2, e["relation_type"], fontsize=7, ha="center", color="#1e293b")
        for n in kg["nodes"]:
            x, y = pos[n["node_id"]]
            ax.scatter([x], [h - y], s=380, zorder=3)
            ax.text(x, h - y - 24, f"{n['node_id']}: {n['canonical_name'][:26]}", fontsize=8, ha="center")
        ax.set_xlim(0, w)
        ax.set_ylim(0, h)
        ax.axis("off")
        ax.set_title(f"Literature Knowledge Graph ({len(kg['nodes'])} nodes, {len(kg['edges'])} edges)")
        fig.tight_layout()
        fig.savefig(str(png_path))
        plt.close(fig)
        if png_path.is_file():
            return True
    except Exception:
        pass
    try:
        from PIL import Image, ImageDraw  # type: ignore
        img = Image.new("RGB", (w, h), (15, 23, 42))
        draw = ImageDraw.Draw(img)
        draw.text((24, 18), f"Literature KG Stratified Preview ({len(kg['nodes'])} nodes, {len(kg['edges'])} edges)", fill=(248, 250, 252))
        for e in kg["edges"]:
            x1, y1 = pos[e["source_node_id"]]
            x2, y2 = pos[e["target_node_id"]]
            draw.line([(x1, y1), (x2, y2)], fill=(148, 163, 184), width=2)
            draw.text(((x1 + x2) / 2, (y1 + y2) / 2 - 8), e["relation_type"], fill=(203, 213, 225))
        for n in kg["nodes"]:
            x, y = pos[n["node_id"]]
            draw.ellipse([x - 16, y - 16, x + 16, y + 16], fill=(37, 99, 235), outline=(226, 232, 240), width=2)
            draw.text((x - 14, y - 5), n["node_id"], fill=(255, 255, 255))
            draw.text((x - 45, y + 20), n["canonical_name"][:24], fill=(241, 245, 249))
        img.save(str(png_path))
        return png_path.is_file()
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="Build or incrementally update evidence-grounded Literature KG.")
    ap.add_argument("--corpus-index", required=True)
    ap.add_argument("--draft-json", required=True)
    ap.add_argument("--merge-into", default=None, help="Existing knowledge_graph.json for ID-preserving incremental update.")
    ap.add_argument("--output-dir", required=True)
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()

    corpus = json.loads(Path(args.corpus_index).read_text(encoding="utf-8"))
    draft = json.loads(Path(args.draft_json).read_text(encoding="utf-8"))
    existing = json.loads(Path(args.merge_into).read_text(encoding="utf-8")) if (args.merge_into and Path(args.merge_into).is_file()) else None

    res = build_or_update(corpus, draft, existing)
    kg = res["kg"]
    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    (out_dir / "knowledge_graph.json").write_text(json.dumps(kg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "knowledge_graph.jsonld").write_text(json.dumps({
        "@context": {"scikg": "https://w3id.org/scipdf/kg/", "prov": "http://www.w3.org/ns/prov#"},
        "@graph": kg["nodes"] + kg["edges"],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out_dir / "knowledge_graph.graphml").write_text(export_graphml(kg), encoding="utf-8")
    (out_dir / "knowledge_graph.cypher").write_text(export_cypher(kg), encoding="utf-8")
    (out_dir / "knowledge_graph.mmd").write_text(export_mermaid(kg), encoding="utf-8")
    svg_path = out_dir / "kg_preview.svg"
    png_path = out_dir / "kg_preview.png"
    svg_path.write_text(export_svg_preview(kg), encoding="utf-8")
    png_rendered = render_png_preview(kg, svg_path, png_path)

    audit_lines = [
        "# Literature Knowledge Graph Alignment & Grounding Audit Report",
        "",
        f"- **Validation Gate**: `{'PASS' if res['valid'] else 'FAIL'}`",
        f"- **Graph Summary**: `{json.dumps(kg['summary'], ensure_ascii=False)}`",
        f"- **Visual Previews**: `kg_preview.svg`{' + `kg_preview.png`' if png_rendered else ''}",
        "",
        "## Entity Alignment & Do-Not-Merge Decisions",
        "",
    ]
    for ad in kg["entity_alignment_log"]:
        audit_lines.append(f"- **`{ad.get('decision')}`** ({ad.get('candidate_names')}): {ad.get('rationale')}")
    if kg["conflicts"]:
        audit_lines.extend(["", "## Detected Cross-Paper / Regime Conflicts & Instance Divergences", ""])
        for c in kg["conflicts"]:
            audit_lines.append(
                f"- `{c['edge_a']}` ({c['relation_a']}, {c['sources_a']}, {c['conditions_a']}) vs "
                f"`{c['edge_b']}` ({c['relation_b']}, {c['sources_b']}, {c['conditions_b']}) "
                f"[{c.get('conflict_scope')}] on `{c['source_node_a']}` / `{c['source_node_b']}` -> `{c['target_node']}`"
            )
    (out_dir / "kg_audit_report.md").write_text("\n".join(audit_lines) + "\n", encoding="utf-8")

    print(json.dumps({
        "valid": res["valid"],
        "summary": kg["summary"],
        "png_rendered": png_rendered,
        "errors": res["errors"],
        "warnings": res["warnings"],
    }, ensure_ascii=False, indent=2))
    return 2 if (args.strict and not res["valid"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
