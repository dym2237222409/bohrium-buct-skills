#!/usr/bin/env python3
"""
query_nanopubs.py — Downstream Nanopublication Query, Filter & Cross-Paper Synthesis CLI

Queries exported nanopublications.json / nanopublications.jsonl by subject, relation,
object, evidence_type, source_id, or DOI, and exports Markdown/JSON comparison views.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List


def load_nanopubs(path: Path) -> List[Dict[str, Any]]:
    if path.suffix.lower() == ".jsonl":
        return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else data.get("nanopublications", [])


def main() -> int:
    ap = argparse.ArgumentParser(description="Filter and query exported W3C Nanopublications.")
    ap.add_argument("--nanopubs", required=True, help="Path to nanopublications.json or nanopublications.jsonl")
    ap.add_argument("--subject", default=None)
    ap.add_argument("--relation", default=None)
    ap.add_argument("--object", default=None)
    ap.add_argument("--evidence-type", default=None)
    ap.add_argument("--source-id", default=None)
    ap.add_argument("--doi", default=None)
    ap.add_argument("--out-md", default=None)
    args = ap.parse_args()

    items = load_nanopubs(Path(args.nanopubs))
    hits: List[Dict[str, Any]] = []
    for n in items:
        a = n.get("assertion", {})
        p = n.get("provenance", {})
        pi = n.get("pubinfo", {})
        if args.subject and args.subject.lower() not in str(a.get("subject", "")).lower():
            continue
        if args.relation and args.relation.lower() != str(a.get("relation", "")).lower():
            continue
        if args.object and args.object.lower() not in str(a.get("object", "")).lower():
            continue
        if args.evidence_type and args.evidence_type.lower() != str(p.get("evidence_type", "")).lower():
            continue
        if args.source_id and args.source_id.lower() != str(p.get("source_id", "")).lower():
            continue
        if args.doi and args.doi.lower() not in str(pi.get("paper_doi_or_id", "")).lower():
            continue
        hits.append(n)

    if args.out_md:
        md = [
            "# Nanopublication Query Results",
            "",
            f"- **Matched Nanopublications**: `{len(hits)}` / `{len(items)}`",
            "",
            "| ID | Source | DOI | Subject | Relation | Object | Conditions | Evidence Quote |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for h in hits:
            a, p, pi = h["assertion"], h["provenance"], h["pubinfo"]
            q = str(p.get("minimal_evidence_quote", "")).replace("|", "\\|")[:120]
            md.append(f"| `{a['assertion_id']}` | `{p['source_id']}` | `{pi.get('paper_doi_or_id')}` | {a['subject']} | `{a['relation']}` | {a['object']} | {a['conditions_and_scope']} | {q} |")
        Path(args.out_md).write_text("\n".join(md) + "\n", encoding="utf-8")

    print(json.dumps({
        "total_loaded": len(items),
        "matched_count": len(hits),
        "matched_ids": [h["assertion"]["assertion_id"] for h in hits],
        "results": hits,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
