#!/usr/bin/env python3
"""
inspect_case.py — Harbor Case, Source Material & Glossary Discovery for Literature Translation

Reads /input/case.json, task.md, corpus-manifest.json, and environment/resources.yaml (when present),
discovers input papers (.pdf, .md, .txt, .tex, .html, .json, .docx, .xml) and any case-provided
glossaries without misclassifying domain papers (e.g. long-term-stability.pdf), auto-detects
source_lang/target_lang, probes PDF/OCR backends, writes /app/work/case_manifest.json, and
initializes an honest schema-preserving early checkpoint at /app/output/result.json.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


EXCLUDED_META_FILES = {
    "case.json",
    "resources.yaml",
    "task.toml",
    "task.md",
    "instruction.md",
    "corpus-manifest.json",
    "readme.md",
}

GLOSSARY_EXTS = {".json", ".csv", ".tsv", ".txt", ".md"}
SOURCE_EXTS = {".pdf", ".md", ".txt", ".tex", ".html", ".htm", ".json", ".docx", ".xml"}
GLOSSARY_NAME_RE = re.compile(
    r"(?:^|[_\-\s.])(?:glossary|terminology|terms|vocab|lexicon)(?:[_\-\s.]|$)|(?:术语|词表)",
    re.I,
)


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def default_value_for_spec(spec: Any) -> Any:
    if isinstance(spec, dict):
        if "default" in spec:
            return spec["default"]
        t = str(spec.get("type", "")).lower()
        if t == "array" or "items" in spec:
            return []
        if t == "object" or "properties" in spec:
            props = spec.get("properties")
            res: Dict[str, Any] = {}
            if isinstance(props, dict):
                res = {k: default_value_for_spec(v) for k, v in props.items()}
            if isinstance(spec.get("required"), list):
                for rk in spec["required"]:
                    if isinstance(rk, str):
                        res.setdefault(rk, None)
            return res
        return None
    if isinstance(spec, list):
        return []
    return None


def _resolve_candidate_path(raw_val: str, input_dir: Path) -> Optional[Path]:
    s = raw_val.strip()
    if not s:
        return None
    p = Path(s)
    if p.exists():
        return p
    if not p.is_absolute() and (input_dir / p).exists():
        return input_dir / p
    return None


def collect_explicit_paths(case_data: Dict[str, Any], input_dir: Path) -> Tuple[List[Path], Set[str]]:
    source_paths: List[Path] = []
    explicit_glossary_resolved: Set[str] = set()

    # Single-value source keys
    for k in ("pdf_path", "source_path", "input_file", "document", "paper_path", "material_path", "file_path"):
        v = case_data.get(k)
        if isinstance(v, str):
            rp = _resolve_candidate_path(v, input_dir)
            if rp:
                source_paths.append(rp)

    # Multi-value source keys
    for k in ("files", "sources", "materials", "documents", "input_files"):
        v = case_data.get(k)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str):
                    rp = _resolve_candidate_path(item, input_dir)
                    if rp:
                        source_paths.append(rp)
                elif isinstance(item, dict):
                    for subk in ("path", "file", "source_path", "pdf_path", "material_path", "uri"):
                        sv = item.get(subk)
                        if isinstance(sv, str):
                            rp = _resolve_candidate_path(sv, input_dir)
                            if rp:
                                source_paths.append(rp)
                                break
        elif isinstance(v, dict):
            for item in v.values():
                if isinstance(item, str):
                    rp = _resolve_candidate_path(item, input_dir)
                    if rp:
                        source_paths.append(rp)
                elif isinstance(item, dict):
                    for subk in ("path", "file", "source_path"):
                        sv = item.get(subk)
                        if isinstance(sv, str):
                            rp = _resolve_candidate_path(sv, input_dir)
                            if rp:
                                source_paths.append(rp)
                                break

    # Explicit glossary file keys in case.json
    for gk in ("glossary_path", "glossary_file", "terminology_path", "custom_glossary"):
        gv = case_data.get(gk)
        if isinstance(gv, str):
            rp = _resolve_candidate_path(gv, input_dir)
            if rp and rp.is_file():
                explicit_glossary_resolved.add(str(rp.resolve()))
                source_paths.append(rp)
        elif isinstance(gv, list):
            for item in gv:
                if isinstance(item, str):
                    rp = _resolve_candidate_path(item, input_dir)
                    if rp and rp.is_file():
                        explicit_glossary_resolved.add(str(rp.resolve()))
                        source_paths.append(rp)

    if isinstance(case_data.get("glossary_files"), list):
        for item in case_data["glossary_files"]:
            if isinstance(item, str):
                rp = _resolve_candidate_path(item, input_dir)
                if rp and rp.is_file():
                    explicit_glossary_resolved.add(str(rp.resolve()))
                    source_paths.append(rp)

    # Check corpus-manifest.json if present
    cm_path = input_dir / "corpus-manifest.json"
    if cm_path.is_file():
        try:
            cm = json.loads(cm_path.read_text(encoding="utf-8", errors="replace"))
            items: List[Any] = []
            if isinstance(cm, list):
                items = cm
            elif isinstance(cm, dict):
                for ck in ("sources", "papers", "documents", "corpus", "files", "items"):
                    if isinstance(cm.get(ck), list):
                        items.extend(cm[ck])
                if not items:
                    items = list(cm.values())
            for it in items:
                if isinstance(it, str):
                    rp = _resolve_candidate_path(it, input_dir)
                    if rp:
                        source_paths.append(rp)
                elif isinstance(it, dict):
                    for subk in ("path", "file", "file_path", "source_path", "local_path"):
                        sv = it.get(subk)
                        if isinstance(sv, str):
                            rp = _resolve_candidate_path(sv, input_dir)
                            if rp:
                                source_paths.append(rp)
                                break
        except Exception:
            pass

    return source_paths, explicit_glossary_resolved


def discover_inputs(roots: List[Path], explicit_glossaries: Set[str]) -> Dict[str, List[Dict[str, Any]]]:
    sources: List[Dict[str, Any]] = []
    glossaries: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for r in roots:
        if not r.exists():
            continue
        files = [r] if r.is_file() else sorted(r.rglob("*"))
        for p in files:
            if not p.is_file():
                continue
            rp = str(p.resolve())
            if rp in seen:
                continue
            seen.add(rp)
            low_name = p.name.lower()
            ext = p.suffix.lower()
            if rp not in explicit_glossaries and low_name in EXCLUDED_META_FILES:
                continue
            info = {
                "path": str(p),
                "name": p.name,
                "ext": ext,
                "size_bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            }
            if rp in explicit_glossaries:
                glossaries.append(info)
            elif ext in GLOSSARY_EXTS and GLOSSARY_NAME_RE.search(low_name):
                glossaries.append(info)
            elif ext in SOURCE_EXTS:
                sources.append(info)
    return {"source_candidates": sources, "glossary_files": glossaries}


def detect_languages(
    case_data: Dict[str, Any],
    task_md_text: str,
    source_candidates: List[Dict[str, Any]],
) -> Tuple[str, str]:
    src_explicit = str(case_data.get("source_language") or case_data.get("source_lang") or case_data.get("src_lang") or "").strip().lower()
    tgt_explicit = str(case_data.get("target_language") or case_data.get("target_lang") or case_data.get("tgt_lang") or "").strip().lower()

    def _norm(code: str) -> str:
        if code in {"zh", "zh-cn", "zh_cn", "chinese", "cn", "中文", "汉语"}:
            return "zh"
        if code in {"en", "en-us", "en_us", "en-gb", "english", "英文", "英语"}:
            return "en"
        return code

    src_explicit = _norm(src_explicit)
    tgt_explicit = _norm(tgt_explicit)
    if src_explicit and tgt_explicit:
        return src_explicit, tgt_explicit
    if tgt_explicit == "en" and not src_explicit:
        return "zh", "en"
    if tgt_explicit == "zh" and not src_explicit:
        return "en", "zh"
    if src_explicit == "zh" and not tgt_explicit:
        return "zh", "en"
    if src_explicit == "en" and not tgt_explicit:
        return "en", "zh"

    # Scan task.md and case_data instruction/prompt fields
    hint_parts = [task_md_text]
    for k in ("prompt", "instruction", "instructions", "task", "description", "direction"):
        if isinstance(case_data.get(k), str):
            hint_parts.append(case_data[k])
    hint_text = "\n".join(hint_parts)

    zh_to_en = bool(
        re.search(
            r"中译英|汉译英|中文译(?:为|成)?英文|translate\s+(?:from\s+chinese\s+)?(?:into|to)\s+english|chinese[\s\-]+to[\s\-]+english|\bzh\s*(?:->|→|to|2)\s*en\b",
            hint_text,
            re.I,
        )
    )
    en_to_zh = bool(
        re.search(
            r"英译中|英译汉|英文译(?:为|成)?中文|translate\s+(?:from\s+english\s+)?(?:into|to)\s+chinese|english[\s\-]+to[\s\-]+chinese|\ben\s*(?:->|→|to|2)\s*zh\b",
            hint_text,
            re.I,
        )
    )
    if zh_to_en and not en_to_zh:
        return "zh", "en"
    if en_to_zh and not zh_to_en:
        return "en", "zh"

    # Peek at first non-binary source candidate if direction still unspecified
    for sc in source_candidates:
        if sc["ext"] in {".md", ".txt", ".tex", ".html", ".htm", ".json", ".xml"}:
            try:
                sample = Path(sc["path"]).read_text(encoding="utf-8", errors="ignore")[:3000]
                cjk = len(re.findall(r"[\u4e00-\u9fff]", sample))
                lat = len(re.findall(r"[A-Za-z]", sample))
                if cjk > 40 and cjk > lat * 0.45:
                    return "zh", "en"
            except Exception:
                pass

    return "en", "zh"


def apply_output_contract_defaults(result: Dict[str, Any], contract: Any) -> None:
    if isinstance(contract, dict):
        has_schema_keys = False
        if isinstance(contract.get("properties"), dict):
            has_schema_keys = True
            for k, v in contract["properties"].items():
                result.setdefault(k, default_value_for_spec(v))
        if isinstance(contract.get("required"), list):
            has_schema_keys = True
            for k in contract["required"]:
                if isinstance(k, str):
                    result.setdefault(k, None)
        if isinstance(contract.get("required_fields"), list):
            has_schema_keys = True
            for k in contract["required_fields"]:
                if isinstance(k, str):
                    result.setdefault(k, None)
        if not has_schema_keys:
            for k, v in contract.items():
                if k not in {"type", "required", "$schema", "description", "title", "additionalProperties"}:
                    result.setdefault(k, default_value_for_spec(v))
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                result.setdefault(item, None)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                result.setdefault(item["name"], default_value_for_spec(item))


def build_initial_result(
    case_data: Dict[str, Any],
    case_json_path: Optional[Path],
    task_md_path: Optional[Path],
    discovered: Dict[str, List[Dict[str, Any]]],
    src_lang: str,
    tgt_lang: str,
) -> Dict[str, Any]:
    case_id = case_data.get("case_id") or case_data.get("id") or case_data.get("task_id") or "unknown_case"
    result: Dict[str, Any] = {"case_id": case_id}

    apply_output_contract_defaults(result, case_data.get("output_contract"))

    result["status"] = "partial"
    result["status_reason"] = (
        "Initial case discovery checkpoint created; segmentation, glossary locking, and translation pending."
    )
    result["input_identification"] = {
        "case_json_path": str(case_json_path) if case_json_path else None,
        "task_md_path": str(task_md_path) if task_md_path else None,
        "source_candidates": discovered["source_candidates"],
        "glossary_files": discovered["glossary_files"],
        "source_language": src_lang,
        "target_language": tgt_lang,
    }
    if result.get("results") is None:
        result["results"] = {}
    else:
        result.setdefault("results", {})
    if result.get("sources") is None:
        result["sources"] = []
    else:
        result.setdefault("sources", [])
    result["uncertainty"] = {
        "unreported_in_source": [],
        "unverifiable_or_untranslated_spans": ["Translation pipeline initialized; awaiting segment completion."],
        "ambiguous_expressions_for_human_review": [],
        "material_conflicts": [],
        "human_takeover_locations": [],
    }
    result["change_records"] = [
        {
            "step": "inspect_case_initial_checkpoint",
            "timestamp": utc_now_iso(),
            "summary": f"Initialized schema-preserving checkpoint for case_id={case_id} ({src_lang}->{tgt_lang}).",
        }
    ]
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect literature translation case and initialize early result.json.")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--case-json", default=None)
    parser.add_argument("--task-md", default=None)
    parser.add_argument("--work-dir", default="/app/work")
    parser.add_argument("--output-dir", default="/app/output")
    parser.add_argument("--no-init-output", action="store_true")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    work_dir = Path(args.work_dir)
    output_dir = Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    case_json_path = Path(args.case_json) if args.case_json else (input_dir / "case.json")
    if not case_json_path.is_file():
        case_json_path = None

    task_candidates = [
        Path(args.task_md) if args.task_md else None,
        input_dir / "task.md",
        input_dir / "instruction.md",
        Path("task.md"),
        Path("instruction.md"),
    ]
    task_md_path = next((p for p in task_candidates if p is not None and p.is_file()), None)
    task_md_text = task_md_path.read_text(encoding="utf-8", errors="replace") if task_md_path else ""

    case_data: Dict[str, Any] = {}
    if case_json_path:
        case_data = json.loads(case_json_path.read_text(encoding="utf-8", errors="replace"))

    explicit_paths, explicit_glossaries = collect_explicit_paths(case_data, input_dir)
    roots = [*explicit_paths, input_dir, Path("environment")]
    discovered = discover_inputs(roots, explicit_glossaries)

    src_lang, tgt_lang = detect_languages(case_data, task_md_text, discovered["source_candidates"])

    # Extract inline glossary from case.json if supplied
    inline_glossary = case_data.get("glossary") or case_data.get("terminology") or case_data.get("terms")
    inline_glossary_path: Optional[str] = None
    if inline_glossary and isinstance(inline_glossary, (dict, list)):
        ig_path = work_dir / "case_inline_glossary.json"
        ig_path.write_text(json.dumps(inline_glossary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        inline_glossary_path = str(ig_path)

    toolchain = {
        "pymupdf": importlib.util.find_spec("fitz") is not None,
        "pdfplumber": importlib.util.find_spec("pdfplumber") is not None,
        "pdftohtml": shutil.which("pdftohtml") is not None,
        "pdftoppm": shutil.which("pdftoppm") is not None,
        "tesseract": shutil.which("tesseract") is not None,
    }

    manifest = {
        "inspected_at": utc_now_iso(),
        "python_version": sys.version.split()[0],
        "case_id": case_data.get("case_id") or case_data.get("id") or case_data.get("task_id") or "unknown_case",
        "case_json_path": str(case_json_path) if case_json_path else None,
        "task_md_path": str(task_md_path) if task_md_path else None,
        "output_contract": case_data.get("output_contract"),
        "translation_scope": {
            "source_lang": src_lang,
            "target_lang": tgt_lang,
            "page_range": case_data.get("page_range") or case_data.get("pages"),
            "sections": case_data.get("sections") or case_data.get("target_sections"),
        },
        "inline_glossary_path": inline_glossary_path,
        "discovered_sources": discovered["source_candidates"],
        "discovered_glossary_files": discovered["glossary_files"],
        "task_md_preview": task_md_text[:3500],
        "toolchain": toolchain,
    }
    manifest_path = work_dir / "case_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    result_path = output_dir / "result.json"
    if not args.no_init_output and not result_path.exists():
        init_res = build_initial_result(case_data, case_json_path, task_md_path, discovered, src_lang, tgt_lang)
        result_path.write_text(json.dumps(init_res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        json.dumps(
            {
                "status": "ok",
                "case_id": manifest["case_id"],
                "source_lang": src_lang,
                "target_lang": tgt_lang,
                "manifest_path": str(manifest_path),
                "sources_found": [s["path"] for s in discovered["source_candidates"]],
                "glossaries_found": [g["path"] for g in discovered["glossary_files"]]
                + ([inline_glossary_path] if inline_glossary_path else []),
                "toolchain": toolchain,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
