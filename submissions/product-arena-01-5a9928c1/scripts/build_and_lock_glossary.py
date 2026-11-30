#!/usr/bin/env python3
"""
build_and_lock_glossary.py — Bidirectional Terminology Consolidation, Conflict Resolution & Batch Term Injection

Merges terminology sources in strict priority order:
  Priority 1: Case/User-provided custom glossary (--custom-glossary, JSON/CSV/TSV/TXT/MD)
  Priority 2: Agent-curated paper-specific glossary (--agent-terms-json)
  Priority 3: Paper-defined abbreviations + Bidirectional Seed scientific glossary matches (EN<->ZH)

Maps every locked term across all segments (Title, Abstract, Headings, Body, Captions, Tables,
Conclusion) and writes BOTH:
  - /app/work/locked_glossary.json
  - /app/work/locked_translation_batches.json (embedding mandatory_terms and abbreviation_notes
    directly inside every segment of B001..BNNN so chunked LLM calls stay well within 16K tokens!)
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


SCRIPT_DIR = Path(__file__).resolve().parent
RESOURCES_DIR = SCRIPT_DIR.parent / "resources"
SEED_GLOSSARY = json.loads((RESOURCES_DIR / "seed_scientific_glossary.json").read_text(encoding="utf-8"))

METADATA_DICT_KEYS = {
    "version",
    "glossary_version",
    "description",
    "_schema_notice",
    "_template_notice",
    "_notice",
    "source_language",
    "target_language",
    "source_lang",
    "target_lang",
    "domain",
    "polysemy_domain_profile",
    "notes",
    "false_friends_notes",
    "polysemy_decisions",
}


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def compile_term_pattern(source_term: str) -> re.Pattern[str]:
    stem = source_term.strip()
    if has_cjk(stem):
        # CJK substring matching — ASCII \b fails between CJK characters!
        return re.compile(re.escape(stem))
    if stem.lower().endswith("y") and len(stem) > 3 and stem[-2].lower() not in "aeiou":
        pat = rf"(?<![A-Za-z0-9])(?:{re.escape(stem)}|{re.escape(stem[:-1])}ies)(?![A-Za-z0-9])"
    else:
        pat = rf"(?<![A-Za-z0-9]){re.escape(stem)}(?:s|es)?(?![A-Za-z0-9])"
    return re.compile(pat, re.I)


def _extract_pair_from_dict(item: Dict[str, Any], target_lang: str) -> Optional[Tuple[str, str]]:
    if item.get("source_term") and item.get("target_term"):
        st = str(item["source_term"]).strip()
        tt = str(item["target_term"]).strip()
        # Auto-flip if dictionary was authored EN->ZH while translating ZH->EN
        if target_lang == "en" and not has_cjk(st) and has_cjk(tt):
            return tt, st
        if target_lang == "zh" and has_cjk(st) and not has_cjk(tt):
            return tt, st
        return st, tt
    if target_lang == "en":
        s = item.get("source") or item.get("zh") or item.get("cn") or item.get("term")
        t = item.get("target") or item.get("en") or item.get("english") or item.get("translation")
    else:
        s = item.get("source") or item.get("en") or item.get("english") or item.get("term")
        t = item.get("target") or item.get("zh") or item.get("cn") or item.get("translation")
    if s and t:
        return str(s).strip(), str(t).strip()
    return None


def load_custom_glossary(path: Path, target_lang: str = "zh") -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    ext = path.suffix.lower()
    entries: List[Dict[str, Any]] = []
    if ext == ".json":
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            list_key = next((k for k in ("entries", "terms", "glossary", "items") if isinstance(data.get(k), list)), None)
            if list_key:
                for item in data[list_key]:
                    if isinstance(item, dict):
                        pair = _extract_pair_from_dict(item, target_lang)
                        if pair:
                            entries.append({
                                "source_term": pair[0],
                                "target_term": pair[1],
                                "rationale": str(item.get("rationale", "Provided by custom glossary")),
                                "drift_aliases": item.get("drift_aliases", []),
                            })
            else:
                for k, v in data.items():
                    if k.strip().lower() in METADATA_DICT_KEYS or k.startswith("_"):
                        continue
                    if isinstance(v, str) and v.strip():
                        st, tt = k.strip(), v.strip()
                        if target_lang == "en" and not has_cjk(st) and has_cjk(tt):
                            st, tt = tt, st
                        entries.append({
                            "source_term": st,
                            "target_term": tt,
                            "rationale": "Provided by case glossary",
                            "drift_aliases": [],
                        })
                    elif isinstance(v, dict):
                        pair = _extract_pair_from_dict({"source_term": k, **v}, target_lang)
                        if pair:
                            entries.append({
                                "source_term": pair[0],
                                "target_term": pair[1],
                                "rationale": str(v.get("rationale", "Provided by case glossary")),
                                "drift_aliases": v.get("drift_aliases", []),
                            })
        elif isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    pair = _extract_pair_from_dict(item, target_lang)
                    if pair:
                        entries.append({
                            "source_term": pair[0],
                            "target_term": pair[1],
                            "rationale": str(item.get("rationale", "Provided by custom glossary")),
                            "drift_aliases": item.get("drift_aliases", []),
                        })
    elif ext in {".csv", ".tsv"}:
        delim = "\t" if ext == ".tsv" else ","
        with path.open("r", encoding="utf-8", errors="replace") as f:
            reader = csv.reader(f, delimiter=delim)
            for idx, row in enumerate(reader):
                if len(row) < 2:
                    continue
                c0, c1 = row[0].strip(), row[1].strip()
                if idx == 0 and c0.lower() in {"source", "source_term", "en", "zh", "term", "english", "chinese", "原文", "源术语"}:
                    continue
                if not c0 or not c1:
                    continue
                if target_lang == "en" and not has_cjk(c0) and has_cjk(c1):
                    c0, c1 = c1, c0
                entries.append({
                    "source_term": c0,
                    "target_term": c1,
                    "rationale": row[2].strip() if len(row) >= 3 and row[2].strip() else "Provided by tabular glossary",
                    "drift_aliases": [],
                })
    elif ext in {".txt", ".md"}:
        for raw_ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
            ln = raw_ln.strip()
            if not ln or ln.startswith("#") or re.match(r"^\|[\s\-:|]+\|$", ln):
                continue
            if ln.startswith("|") and ln.endswith("|"):
                cols = [c.strip().strip("`*") for c in ln.strip("|").split("|")]
                if len(cols) >= 2 and cols[0].lower() not in {"source", "source_term", "term", "en", "原文", "术语"}:
                    st, tt = cols[0], cols[1]
                    if st and tt:
                        if target_lang == "en" and not has_cjk(st) and has_cjk(tt):
                            st, tt = tt, st
                        entries.append({"source_term": st, "target_term": tt, "rationale": "Provided by markdown glossary", "drift_aliases": []})
                continue
            for sep in ("\t", "->", "→", "=", ":", "："):
                if sep in ln:
                    a, b = ln.split(sep, 1)
                    st, tt = a.strip().lstrip("-* ").strip(), b.strip()
                    if st and tt:
                        if target_lang == "en" and not has_cjk(st) and has_cjk(tt):
                            st, tt = tt, st
                        entries.append({"source_term": st, "target_term": tt, "rationale": "Provided by text glossary", "drift_aliases": []})
                    break
    return entries


def find_segment_occurrences(source_term: str, segments: List[Dict[str, Any]]) -> Tuple[List[str], List[str]]:
    rx = compile_term_pattern(source_term)
    seg_ids: List[str] = []
    sections: List[str] = []
    for s in segments:
        if not s.get("translatable", True):
            continue
        if rx.search(s.get("source_text", "")):
            seg_ids.append(s["seg_id"])
            sp = s.get("section_path", "")
            if sp and sp not in sections:
                sections.append(sp)
    return seg_ids, sections


def resolve_target_lang(
    explicit_target_lang: Optional[str],
    segments_payload: Dict[str, Any],
    manifest_path: Optional[Path] = None,
) -> Tuple[str, str]:
    if explicit_target_lang and explicit_target_lang.lower() in {"zh", "en"}:
        tl = explicit_target_lang.lower()
        return ("zh" if tl == "en" else "en"), tl
    if manifest_path and manifest_path.is_file():
        try:
            m = json.loads(manifest_path.read_text(encoding="utf-8"))
            ts = m.get("translation_scope") or {}
            tl = str(ts.get("target_lang") or "").lower()
            sl = str(ts.get("source_lang") or "").lower()
            if tl in {"zh", "en"}:
                return (sl if sl in {"zh", "en"} else ("zh" if tl == "en" else "en")), tl
        except Exception:
            pass
    det_src = str(segments_payload.get("detected_source_lang") or "").lower()
    if det_src == "zh":
        return "zh", "en"
    return "en", "zh"


def build_locked_glossary(
    segments_payload: Dict[str, Any],
    candidates_payload: Dict[str, Any],
    custom_paths: List[Path],
    agent_terms_path: Optional[Path] = None,
    target_lang: str = "zh",
) -> Dict[str, Any]:
    source_lang = "zh" if target_lang == "en" else "en"
    segments = segments_payload.get("segments", [])
    merged_by_key: Dict[str, Dict[str, Any]] = {}
    conflicts_resolved: List[Dict[str, Any]] = []

    def upsert(item: Dict[str, Any], origin: str, priority: int) -> None:
        st = str(item.get("source_term", "")).strip()
        tt = str(item.get("target_term", "")).strip()
        if not st or not tt:
            return
        key = st if has_cjk(st) else st.lower()
        if key in merged_by_key:
            existing = merged_by_key[key]
            if existing["target_term"] != tt:
                conflicts_resolved.append({
                    "source_term": st,
                    "kept_target": existing["target_term"] if existing["priority"] <= priority else tt,
                    "discarded_target": tt if existing["priority"] <= priority else existing["target_term"],
                    "reason": f"Priority {min(existing['priority'], priority)} source overrides priority {max(existing['priority'], priority)}.",
                })
            if priority < existing["priority"]:
                existing.update({
                    "target_term": tt,
                    "origin": origin,
                    "priority": priority,
                    "drift_aliases": item.get("drift_aliases") or existing.get("drift_aliases", []),
                    "rationale": item.get("rationale", existing["rationale"]),
                })
            elif item.get("drift_aliases"):
                cur_aliases = list(existing.get("drift_aliases", []))
                for da in item["drift_aliases"]:
                    if da not in cur_aliases:
                        cur_aliases.append(da)
                existing["drift_aliases"] = cur_aliases
            return
        seg_ids, secs = find_segment_occurrences(st, segments)
        if not seg_ids and priority > 1:
            return
        merged_by_key[key] = {
            "source_term": st,
            "canonical_lower": key,
            "target_term": tt,
            "drift_aliases": item.get("drift_aliases", []),
            "origin": origin,
            "priority": priority,
            "locked": True,
            "occurrence_segments": seg_ids,
            "sections_present": secs,
            "rationale": item.get("rationale", ""),
        }

    # Priority 1: Custom / Case glossary
    for cp in custom_paths:
        for ent in load_custom_glossary(cp, target_lang=target_lang):
            upsert(ent, f"case_glossary:{cp.name}", 1)

    # Priority 2: Agent-curated domain terms
    polysemy_decisions: List[Dict[str, Any]] = []
    if agent_terms_path and agent_terms_path.is_file():
        adata = json.loads(agent_terms_path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(adata, dict) and isinstance(adata.get("polysemy_decisions"), list):
            polysemy_decisions = adata["polysemy_decisions"]
        for ent in load_custom_glossary(agent_terms_path, target_lang=target_lang):
            upsert(ent, "agent_curated_paper_terms", 2)

    # Priority 3a: Candidate seed matches from segmenter
    for sh in candidates_payload.get("seed_glossary_matches", []):
        st, tt = str(sh.get("source_term", "")), str(sh.get("target_term", ""))
        if target_lang == "en" and not has_cjk(st) and has_cjk(tt):
            st, tt = tt, st
        elif target_lang == "zh" and has_cjk(st) and not has_cjk(tt):
            st, tt = tt, st
        upsert(
            {"source_term": st, "target_term": tt, "rationale": sh.get("rationale", "")},
            "seed_scientific_glossary",
            3,
        )

    # Priority 3b: Direct bidirectional sweep over SEED_GLOSSARY (in case target_lang was overridden at lock time)
    for entry in SEED_GLOSSARY.get("entries", []):
        if target_lang == "en":
            st, tt = entry["target_term"], entry["source_term"]
        else:
            st, tt = entry["source_term"], entry["target_term"]
        upsert(
            {"source_term": st, "target_term": tt, "rationale": entry.get("rationale", "")},
            "seed_scientific_glossary",
            3,
        )

    entries_list = []
    for idx, (_, val) in enumerate(sorted(merged_by_key.items(), key=lambda kv: (kv[1]["priority"], kv[0])), start=1):
        val_clean = {k: v for k, v in val.items() if k != "priority"}
        val_clean["term_id"] = f"T{idx:03d}"
        entries_list.append(val_clean)

    return {
        "glossary_version": "1.1",
        "source_language": source_lang,
        "target_language": target_lang,
        "source_file": segments_payload.get("source_file"),
        "locked_term_count": len(entries_list),
        "entries": entries_list,
        "paper_abbreviations": candidates_payload.get("paper_abbreviation_definitions", []),
        "unassigned_frequent_phrases": [
            fp for fp in candidates_payload.get("frequent_technical_phrases", [])
            if (fp["phrase"] if has_cjk(fp["phrase"]) else fp["phrase"].lower()) not in merged_by_key
        ],
        "polysemy_alerts": candidates_payload.get("polysemy_and_false_friend_alerts", []),
        "polysemy_decisions": polysemy_decisions,
        "conflicts_resolved": conflicts_resolved,
    }


def build_locked_translation_batches(
    batches_payload: Dict[str, Any],
    locked_glossary: Dict[str, Any],
) -> Dict[str, Any]:
    """Embeds mandatory_terms and abbreviation_notes directly into every segment of every batch."""
    seg_to_terms: Dict[str, List[Dict[str, str]]] = {}
    for ent in locked_glossary.get("entries", []):
        mini = {
            "term_id": ent["term_id"],
            "source_term": ent["source_term"],
            "target_term": ent["target_term"],
        }
        for sid in ent.get("occurrence_segments", []):
            seg_to_terms.setdefault(sid, []).append(mini)

    abbrs = locked_glossary.get("paper_abbreviations", [])
    enriched_batches: List[Dict[str, Any]] = []
    for b in batches_payload.get("batches", []):
        batch_terms_map: Dict[str, Dict[str, str]] = {}
        enriched_segs: List[Dict[str, Any]] = []
        for s in b.get("segments", []):
            sid = s["seg_id"]
            src_txt = s.get("source_text", "")
            m_terms = seg_to_terms.get(sid, [])
            for mt in m_terms:
                batch_terms_map[mt["term_id"]] = mt
            seg_abbrs = [
                ab for ab in abbrs
                if ab.get("abbreviation") and re.search(rf"(?<![A-Za-z0-9]){re.escape(ab['abbreviation'])}(?![A-Za-z0-9])", src_txt)
            ]
            s_copy = dict(s)
            s_copy["mandatory_terms"] = m_terms
            s_copy["abbreviation_notes"] = seg_abbrs
            enriched_segs.append(s_copy)

        b_copy = dict(b)
        b_copy["target_language"] = locked_glossary.get("target_language", "zh")
        b_copy["batch_mandatory_glossary"] = list(batch_terms_map.values())
        b_copy["segments"] = enriched_segs
        enriched_batches.append(b_copy)

    return {
        "source_file": locked_glossary.get("source_file"),
        "source_language": locked_glossary.get("source_language", "en"),
        "target_language": locked_glossary.get("target_language", "zh"),
        "batch_count": len(enriched_batches),
        "batches": enriched_batches,
    }


def render_glossary_markdown(glossary: Dict[str, Any]) -> str:
    sl = str(glossary.get("source_language", "en")).upper()
    tl = str(glossary.get("target_language", "zh")).upper()
    lines = [
        "# Locked Scientific Terminology Table (强制锁定术语表)",
        "",
        f"| Term ID | Source Term ({sl}) | Locked Target Term ({tl}) | Sections Present | Segment Occurrences | Origin & Rationale |",
        "|---|---|---|---|---|---|",
    ]
    for e in glossary.get("entries", []):
        secs = ", ".join(e.get("sections_present", [])) or "-"
        segs = ", ".join(e.get("occurrence_segments", [])[:8])
        if len(e.get("occurrence_segments", [])) > 8:
            segs += f" (+{len(e['occurrence_segments']) - 8})"
        lines.append(
            f"| `{e['term_id']}` | `{e['source_term']}` | **{e['target_term']}** | {secs} | `{segs}` | {e.get('origin')}: {e.get('rationale', '')} |"
        )
    if glossary.get("paper_abbreviations"):
        lines.extend(["", "## Paper-Defined Abbreviations", ""])
        for ab in glossary["paper_abbreviations"]:
            lines.append(f"- **`{ab['abbreviation']}`**: {ab['full_term']}")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Build and lock scientific terminology glossary across segments and batches.")
    parser.add_argument("--segments-json", required=True)
    parser.add_argument("--candidates-json", required=True)
    parser.add_argument("--batches-json", default=None, help="Path to translation_batches.json (auto-discovered if in same folder).")
    parser.add_argument("--manifest-json", default=None, help="Optional path to case_manifest.json for language detection.")
    parser.add_argument("--target-lang", default="auto", choices=["auto", "zh", "en"])
    parser.add_argument("--custom-glossary", action="append", default=[])
    parser.add_argument("--agent-terms-json", default=None)
    parser.add_argument("--out-glossary", required=True)
    parser.add_argument("--out-locked-batches", default=None)
    parser.add_argument("--out-md", default=None)
    args = parser.parse_args()

    seg_path = Path(args.segments_json)
    seg_data = json.loads(seg_path.read_text(encoding="utf-8"))
    cand_data = json.loads(Path(args.candidates_json).read_text(encoding="utf-8"))
    custom_paths = [Path(p) for p in args.custom_glossary if p]
    agent_p = Path(args.agent_terms_json) if args.agent_terms_json else None

    out_p = Path(args.out_glossary)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    manifest_cands = [
        Path(args.manifest_json) if args.manifest_json else None,
        out_p.parent / "case_manifest.json",
        seg_path.parent.parent / "case_manifest.json",
    ]
    manifest_p = next((p for p in manifest_cands if p is not None and p.is_file()), None)
    _, target_lang = resolve_target_lang(None if args.target_lang == "auto" else args.target_lang, seg_data, manifest_p)

    locked = build_locked_glossary(seg_data, cand_data, custom_paths, agent_p, target_lang=target_lang)
    out_p.write_text(json.dumps(locked, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md_p = Path(args.out_md) if args.out_md else out_p.with_name("glossary_table.md")
    md_p.write_text(render_glossary_markdown(locked), encoding="utf-8")

    batches_p = Path(args.batches_json) if args.batches_json else (seg_path.parent / "translation_batches.json")
    locked_batches_out: Optional[Path] = None
    batch_count = 0
    if batches_p.is_file():
        batches_data = json.loads(batches_p.read_text(encoding="utf-8"))
        locked_batches = build_locked_translation_batches(batches_data, locked)
        locked_batches_out = Path(args.out_locked_batches) if args.out_locked_batches else (out_p.parent / "locked_translation_batches.json")
        locked_batches_out.parent.mkdir(parents=True, exist_ok=True)
        locked_batches_out.write_text(json.dumps(locked_batches, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        batch_count = locked_batches["batch_count"]

    print(json.dumps({
        "status": "ok",
        "source_language": locked["source_language"],
        "target_language": locked["target_language"],
        "locked_term_count": locked["locked_term_count"],
        "batch_count": batch_count,
        "unassigned_frequent_phrases": len(locked["unassigned_frequent_phrases"]),
        "polysemy_alerts": len(locked["polysemy_alerts"]),
        "out_glossary": str(out_p),
        "out_locked_batches": str(locked_batches_out) if locked_batches_out else None,
        "out_md": str(md_p),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
