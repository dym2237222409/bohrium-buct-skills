#!/usr/bin/env python3
"""Extract line-anchored experimental facts, domain profile, and cross-file parameter conflicts.

Supports computational/ML configs & logs, BUCT wet-lab chemistry/catalysis/materials notes & tables,
and DFT/MD simulation inputs. Pure Python stdlib (Python 3.8+).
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
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple


SKILL_ROOT = Path(__file__).resolve().parent.parent
SCANNABLE_EXTS = {
    ".yaml", ".yml", ".json", ".jsonl", ".toml", ".ini", ".cfg",
    ".py", ".sh", ".bash", ".log", ".out", ".txt", ".md", ".tex", ".csv", ".tsv",
    ".ipynb", ".docx", ".pdf",
}

PRIMARY_CONFLICT_ROLES = {"structured_config", "cli_or_code", "runtime_log"}

UNIT_SUFFIX_LOOKAHEAD = (
    r"(?:[°℃%]|"
    r"(?:K|C|h|hr|hrs|min|s|ms|ns|ps|fs|g|mg|kg|ug|mL|ml|L|mol|mmol|M|rpm|bar|MPa|kPa|Pa|"
    r"eV|meV|kJ|kcal|nm|um|mm|cm|mA|A|V|mV|W|Hz|kHz|MHz|GB|MB|TB|wt%)\b|"
    r"[^A-Za-z0-9_]|$)"
)
NUMBER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?=" + UNIT_SUFFIX_LOOKAHEAD + r")")


def classify_source_role(ext: str) -> str:
    ext_low = ext.lower()
    if ext_low in {".log", ".out"}:
        return "runtime_log"
    if ext_low in {".sh", ".bash", ".py"}:
        return "cli_or_code"
    if ext_low in {".yaml", ".yml", ".json", ".jsonl", ".toml", ".ini", ".cfg", ".csv", ".tsv"}:
        return "structured_config"
    return "prose_or_notebook"


def safe_read_text(path: Path) -> str:
    for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except Exception:
            continue
    return ""


def extract_ipynb_text(path: Path) -> str:
    try:
        nb = json.loads(safe_read_text(path))
        chunks: List[str] = []
        for cell in nb.get("cells", []):
            src = cell.get("source", [])
            chunks.append("".join(src) if isinstance(src, list) else str(src))
            for out in cell.get("outputs", []):
                if "text" in out:
                    t = out["text"]
                    chunks.append("".join(t) if isinstance(t, list) else str(t))
        return "\n".join(chunks)
    except Exception:
        return ""


def extract_docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            xml_bytes = zf.read("word/document.xml")
        root = ET.fromstring(xml_bytes)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        paragraphs = [
            "".join(t.text for t in p.findall(".//w:t", ns) if t.text).strip()
            for p in root.findall(".//w:p", ns)
        ]
        return "\n".join(p for p in paragraphs if p)
    except Exception:
        return ""


def extract_pdf_text(path: Path) -> str:
    try:
        import fitz  # type: ignore

        doc = fitz.open(str(path))
        txt = "\n".join(pg.get_text("text") for pg in doc)
        doc.close()
        return txt
    except Exception:
        pass
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(path))
        return "\n".join(p.extract_text() or "" for p in reader.pages)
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
            if proc.returncode == 0:
                return proc.stdout
        except Exception:
            pass
    return ""


def normalize_value(val: str) -> str:
    s = str(val).strip().strip("'\"` ,;)")
    s_nocomma = re.sub(r"(?<=\d),(?=\d{3}\b)", "", s)
    try:
        if re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", s_nocomma):
            num = float(s_nocomma)
            if num.is_integer() and "e" not in s_nocomma.lower() and "." not in s_nocomma:
                return str(int(num))
            return f"{num:.10g}"
    except Exception:
        pass
    return re.sub(r"\s+", " ", s).lower()


def strip_header_unit(key_text: str) -> Tuple[str, str]:
    """Split '焙烧温度 (℃)' or 'Calcination Temp [°C]' into ('焙烧温度', '℃')."""
    s = key_text.strip()
    m = re.match(r"^(.+?)\s*[\(（\[]([^\)）\]]{1,20})[\)）\]]\s*$", s)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    if "/" in s and not re.search(r"[A-Za-z]/[A-Za-z]", s):
        parts = s.rsplit("/", 1)
        if len(parts[1].strip()) <= 10:
            return parts[0].strip(), parts[1].strip()
    return s, ""


def normalize_key_for_lookup(raw_key: str) -> str:
    base, _ = strip_header_unit(raw_key)
    base = base.strip().strip("*_`\"'")
    base = base.split(".")[-1]
    base_clean = re.sub(r"[\s\-]+", "_", base.lower())
    return base_clean


def build_alias_lookup(patterns_cfg: Dict[str, Any]) -> Dict[str, str]:
    lookup: Dict[str, str] = {}
    for canonical, aliases in patterns_cfg.get("canonical_parameter_aliases", {}).items():
        lookup[canonical.lower()] = canonical
        lookup[re.sub(r"[\s\-]+", "_", canonical.lower())] = canonical
        for a in aliases:
            alow = a.strip().lower()
            lookup[alow] = canonical
            lookup[re.sub(r"[\s\-]+", "_", alow)] = canonical
    return lookup


def collect_grounding_tokens(text: str, numeric_out: Set[str], text_out: Set[str]) -> None:
    cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    for m in NUMBER_TOKEN_RE.finditer(cleaned):
        nm = m.group(0)
        numeric_out.add(nm)
        numeric_out.add(normalize_value(nm))
    # Collect ASCII/scientific identifiers (AdamW, fp16, ResNet-50, N2, Pt/CeO2, 1:2, NH3-TPD, CAS)
    for tok in re.findall(r"[A-Za-z0-9]+(?:[-_./:+][A-Za-z0-9%]+)*", text):
        if len(tok) <= 64 and not tok.isdigit():
            text_out.add(tok.lower())
            for sub in re.split(r"[-_./:+]", tok.lower()):
                if sub and not sub.isdigit():
                    text_out.add(sub)
    # Collect CJK runs (up to 24 chars) for reagent/solvent/instrument grounding
    for cjk in re.findall(r"[\u4e00-\u9fa5]{2,24}", text):
        text_out.add(cjk)


def make_fact(
    raw_key: str,
    canonical_key: str,
    value: str,
    rel_path: str,
    source_role: str,
    line: Optional[int] = None,
    locator_suffix: Optional[str] = None,
    unit: str = "",
    is_step_trace: bool = False,
    is_multi_row_table: bool = False,
) -> Dict[str, Any]:
    loc = f"{rel_path}:{locator_suffix}" if locator_suffix else (f"{rel_path}:{line}" if line else rel_path)
    return {
        "raw_key": raw_key,
        "canonical_key": canonical_key,
        "value": str(value).strip(),
        "unit": unit,
        "normalized_value": normalize_value(str(value)),
        "source_file": rel_path,
        "source_role": source_role,
        "line": line,
        "locator": loc,
        "is_step_trace": is_step_trace,
        "is_multi_row_table": is_multi_row_table,
    }


def extract_json_kv(
    obj: Any,
    rel_path: str,
    source_role: str,
    alias_lookup: Dict[str, str],
    facts: List[Dict[str, Any]],
    prefix: str = "",
) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            k_str = str(k)
            full_k = f"{prefix}.{k_str}" if prefix else k_str
            klook = normalize_key_for_lookup(k_str)
            if isinstance(v, (str, int, float, bool)) and v is not None:
                val_s = str(v).strip()
                if not val_s or len(val_s) > 120:
                    continue
                canonical = alias_lookup.get(klook, klook)
                facts.append(make_fact(full_k, canonical, val_s, rel_path, source_role, locator_suffix=full_k))
            elif isinstance(v, list) and v and all(isinstance(x, (str, int, float)) for x in v) and len(v) <= 20:
                val_str = ", ".join(str(x) for x in v)
                canonical = alias_lookup.get(klook, klook)
                if canonical in set(alias_lookup.values()):
                    facts.append(make_fact(full_k, canonical, val_str, rel_path, source_role, locator_suffix=full_k))
            else:
                extract_json_kv(v, rel_path, source_role, alias_lookup, facts, full_k)
    elif isinstance(obj, list):
        is_multi = len(obj) > 1 and all(isinstance(it, dict) for it in obj[:10])
        for idx, item in enumerate(obj[:100]):
            sub_facts: List[Dict[str, Any]] = []
            extract_json_kv(item, rel_path, source_role, alias_lookup, sub_facts, f"{prefix}[{idx}]")
            if is_multi:
                for sf in sub_facts:
                    sf["is_multi_row_table"] = True
            facts.extend(sub_facts)


def extract_python_code_facts(
    text: str,
    rel_path: str,
    source_role: str,
    alias_lookup: Dict[str, str],
) -> List[Dict[str, Any]]:
    facts: List[Dict[str, Any]] = []
    # 1. argparse add_argument("--lr", "--learning-rate", type=float, default=1e-4)
    arg_re = re.compile(r"\.add_argument\s*\(((?:[^()]+|\([^()]*\))*)\)", re.DOTALL)
    for m in arg_re.finditer(text):
        body = m.group(1)
        flags = re.findall(r"['\"](--?[A-Za-z0-9][A-Za-z0-9_-]*)['\"]", body)
        def_m = re.search(r"\bdefault\s*=\s*([^,\n)]+)", body)
        if not flags or not def_m:
            continue
        raw_def = def_m.group(1).strip().strip("'\"")
        if raw_def in {"None", "True", "False", ""}:
            continue
        long_flags = [fl for fl in flags if fl.startswith("--")]
        chosen_flag = long_flags[0] if long_flags else flags[0]
        clean_flag = chosen_flag.lstrip("-").replace("-", "_").lower()
        canonical = alias_lookup.get(clean_flag, clean_flag)
        lineno = text[: m.start()].count("\n") + 1
        facts.append(make_fact(chosen_flag, canonical, raw_def, rel_path, source_role, line=lineno))

    # 2. Python dataclass / typed config fields: learning_rate: float = 1e-4
    dc_re = re.compile(
        r"^[ \t]*([A-Za-z_][A-Za-z0-9_]{1,36})\s*:\s*(?:Optional\[)?(?:float|int|str|bool|List|Tuple| Sequence)[^\n=]*=\s*([^#\n]+)",
        re.MULTILINE,
    )
    for m in dc_re.finditer(text):
        raw_k = m.group(1).strip()
        raw_v = m.group(2).strip().rstrip(",")
        if raw_v.startswith("field("):
            dm = re.search(r"\bdefault\s*=\s*([^,\n)]+)", raw_v)
            if not dm:
                continue
            raw_v = dm.group(1).strip()
        raw_v = raw_v.strip("'\"")
        if not raw_v or raw_v in {"None", "()"} or len(raw_v) > 60:
            continue
        klook = raw_k.lower()
        if klook in alias_lookup:
            lineno = text[: m.start()].count("\n") + 1
            facts.append(make_fact(raw_k, alias_lookup[klook], raw_v, rel_path, source_role, line=lineno))
    return facts


def _process_parsed_table_rows(
    rows: List[List[str]],
    start_line: int,
    rel_path: str,
    source_role: str,
    alias_lookup: Dict[str, str],
) -> List[Dict[str, Any]]:
    facts: List[Dict[str, Any]] = []
    clean_rows = [[c.strip() for c in r] for r in rows if any(c.strip() for c in r)]
    if len(clean_rows) < 2:
        return facts

    header = clean_rows[0]
    data_rows = clean_rows[1:]
    kv_col0_names = {
        "parameter", "parameters", "param", "name", "key", "hyperparameter", "setting", "variable", "item", "condition",
        "参数", "参数名", "参数名称", "超参数", "名称", "项目", "指标", "条件", "实验条件", "反应条件", "工艺参数",
    }
    kv_col1_names = {
        "value", "values", "val", "default", "setting", "adopted", "range",
        "数值", "取值", "设定值", "参数值", "采用值", "默认值", "条件值", "结果",
    }
    h0_base, _ = strip_header_unit(header[0])
    h1_base = strip_header_unit(header[1])[0] if len(header) > 1 else ""

    # Mode A: Vertical Key-Value table (Parameter | Value | [Unit])
    if len(header) >= 2 and h0_base.lower() in kv_col0_names and h1_base.lower() in kv_col1_names:
        unit_col_idx = None
        for idx, hcell in enumerate(header[2:], start=2):
            if hcell.strip().lower() in {"unit", "units", "单位"}:
                unit_col_idx = idx
                break
        seen_keys_in_table = defaultdict(int)
        for r_offset, r in enumerate(data_rows, start=1):
            if len(r) < 2 or not r[0] or not r[1]:
                continue
            k_base, k_unit = strip_header_unit(r[0])
            klook = normalize_key_for_lookup(k_base)
            canonical = alias_lookup.get(klook, alias_lookup.get(k_base.lower(), klook))
            unit = r[unit_col_idx] if (unit_col_idx is not None and len(r) > unit_col_idx) else k_unit
            seen_keys_in_table[canonical] += 1
            facts.append(
                make_fact(
                    r[0],
                    canonical,
                    r[1],
                    rel_path,
                    source_role,
                    line=start_line + r_offset,
                    unit=unit,
                )
            )
        # If the same key appeared multiple times with different values in the vertical table, mark as multi-row
        for f in facts:
            if seen_keys_in_table[f["canonical_key"]] > 1:
                f["is_multi_row_table"] = True
        return facts

    # Mode B: Columnar table (Header columns are parameter names)
    is_multi = len(data_rows) > 1
    for col_idx, hcell in enumerate(header):
        if not hcell:
            continue
        k_base, k_unit = strip_header_unit(hcell)
        klook = normalize_key_for_lookup(k_base)
        canonical = alias_lookup.get(klook, alias_lookup.get(k_base.lower()))
        if not canonical:
            continue
        for r_offset, r in enumerate(data_rows, start=1):
            if col_idx < len(r) and r[col_idx]:
                facts.append(
                    make_fact(
                        hcell,
                        canonical,
                        r[col_idx],
                        rel_path,
                        source_role,
                        line=start_line + r_offset,
                        unit=k_unit,
                        is_multi_row_table=is_multi,
                    )
                )
    return facts


def extract_delimited_table_facts(
    text: str,
    rel_path: str,
    ext: str,
    source_role: str,
    alias_lookup: Dict[str, str],
) -> List[Dict[str, Any]]:
    delim = "\t" if ext.lower() == ".tsv" else ","
    try:
        rows = list(csv.reader(io.StringIO(text), delimiter=delim))
        return _process_parsed_table_rows(rows, 1, rel_path, source_role, alias_lookup)
    except Exception:
        return []


def extract_markdown_table_facts(
    text: str,
    rel_path: str,
    source_role: str,
    alias_lookup: Dict[str, str],
) -> List[Dict[str, Any]]:
    facts: List[Dict[str, Any]] = []
    lines = text.splitlines()
    block: List[List[str]] = []
    block_start = 1
    sep_re = re.compile(r"^\s*\|[\s:\-|]+\|\s*$")

    def flush(blk: List[List[str]], sline: int) -> None:
        if len(blk) >= 2:
            facts.extend(_process_parsed_table_rows(blk, sline, rel_path, source_role, alias_lookup))

    for lineno, line in enumerate(lines, start=1):
        s = line.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 2:
            if sep_re.match(s):
                continue
            if not block:
                block_start = lineno
            cells = [re.sub(r"[`*_]", "", c).strip() for c in s.strip("|").split("|")]
            block.append(cells)
        else:
            if block:
                flush(block, block_start)
                block = []
    if block:
        flush(block, block_start)
    return facts


def extract_latex_table_facts(
    text: str,
    rel_path: str,
    source_role: str,
    alias_lookup: Dict[str, str],
) -> List[Dict[str, Any]]:
    facts: List[Dict[str, Any]] = []
    tab_re = re.compile(
        r"\\begin\{(?:tabular\*?|tabularx|longtable)\}(?:\[[^\]]*\])?(?:\{[^}]*\})?\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}(.*?)\\end\{(?:tabular\*?|tabularx|longtable)\}",
        re.DOTALL,
    )
    for m in tab_re.finditer(text):
        body = m.group(1)
        sline = text[: m.start()].count("\n") + 1
        raw_rows = re.split(r"\\\\(?:\s*\[[^\]]*\])?", body)
        parsed_rows: List[List[str]] = []
        for rr in raw_rows:
            cleaned = re.sub(r"%.*", "", rr)
            cleaned = re.sub(
                r"\\(?:toprule|midrule|bottomrule|hline|cline\{[^}]*\}|cmidrule(?:\([^)]*\))?\{[^}]*\})",
                "",
                cleaned,
            ).strip()
            if not cleaned or "&" not in cleaned:
                continue
            cells = []
            for cell in re.split(r"(?<!\\)&", cleaned):
                c_txt = re.sub(r"\\(?:textbf|textit|texttt|mathrm|mathbf)\{([^}]*)\}", r"\1", cell)
                c_txt = c_txt.replace("\\_", "_").replace("\\%", "%").replace("\\&", "&").replace("$", "").strip()
                cells.append(c_txt)
            parsed_rows.append(cells)
        if len(parsed_rows) >= 2:
            facts.extend(_process_parsed_table_rows(parsed_rows, sline, rel_path, source_role, alias_lookup))
    return facts


def extract_line_kv(
    text: str,
    rel_path: str,
    source_role: str,
    alias_lookup: Dict[str, str],
) -> List[Dict[str, Any]]:
    facts: List[Dict[str, Any]] = []
    ext_low = Path(rel_path).suffix.lower()
    is_config_file = ext_low in {".yaml", ".yml", ".ini", ".cfg", ".toml"}

    # 1. CLI flags: --lr 3e-4 or --batch_size=32 or --seeds 42,43,44
    cli_re = re.compile(r"--([A-Za-z][A-Za-z0-9_-]{1,36})(?:\s+|=)([A-Za-z0-9_.,:+/\-]+)")
    # 2. ASCII key: value or key = value
    kv_ascii_re = re.compile(
        r"(?:^|[\s,(\[])([A-Za-z_][A-Za-z0-9_.-]{1,36})\s*(?::|=)\s*"
        r"([A-Za-z0-9_.+:/\-eE]+(?:\s*(?:wt%|%|°C|℃|K|bar|MPa|kPa|Pa|mL/min|L/min|mL/\(g·h\)|rpm|r/min|ms|s|min|h|g|mg|M|mol/L|eV|GB|MB))?)"
    )
    # 3. Chinese & mixed scientific key-value pairs: 反应温度: 350 ℃, 焙烧时间 = 4 h, 摩尔比：1:2, 溶剂: DMF
    kv_cjk_re = re.compile(
        r"(?:^|[\s，,；;（(•\-*])([\u4e00-\u9fa5A-Za-z0-9_]{2,18}(?:\s*[\(（][^\)）]{1,12}[\)）])?)\s*(?::|：|=)\s*"
        r"([^\n；;，,。|]{1,42})"
    )
    step_trace_re = re.compile(
        r"\b(?:epoch|step|iter|iteration)\b\s*(?:[:=\[\(/]|\d+\s*/\s*\d+).*\b(?:loss|acc|accuracy|mae|rmse|val_|ppl|f1)\b",
        re.IGNORECASE,
    )

    known_aliases = set(alias_lookup.keys())
    in_argparse_call = False

    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("//"):
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            continue
        if ".add_argument(" in stripped:
            in_argparse_call = ")" not in stripped.split(".add_argument(", 1)[1]
            continue
        if in_argparse_call:
            if ")" in stripped:
                in_argparse_call = False
            continue

        is_step_line = bool(source_role == "runtime_log" and "--" not in line and step_trace_re.search(line))
        matched_spans: List[Tuple[int, int]] = []

        # 1. CLI flags (always global execution overrides, never step trace)
        for m in cli_re.finditer(line):
            raw_k = m.group(1).replace("-", "_")
            raw_v = m.group(2).strip().rstrip(",;)")
            if raw_k.lower() in known_aliases:
                canonical = alias_lookup[raw_k.lower()]
                facts.append(make_fact(f"--{m.group(1)}", canonical, raw_v, rel_path, source_role, line=lineno))
                matched_spans.append(m.span())

        # 2. ASCII key-value pairs
        if ext_low == ".py" and re.match(r"^\s*[A-Za-z_][A-Za-z0-9_]*\s*:\s*[A-Za-z_][A-Za-z0-9_\[\], ]*\s*=", line):
            # Handled by extract_python_code_facts dataclass parser
            continue

        for m in kv_ascii_re.finditer(line):
            if any(not (m.end() <= s or m.start() >= e) for s, e in matched_spans):
                continue
            raw_k = m.group(1).strip()
            raw_v = m.group(2).strip().rstrip(",;)")
            if raw_v.lower() in {"true", "false", "none", "null"} and not is_config_file:
                continue
            key_low = normalize_key_for_lookup(raw_k)
            if key_low in {"default", "type", "help", "action", "required", "choices"} and ext_low == ".py":
                continue
            if key_low in known_aliases or (is_config_file and len(raw_v) <= 48 and not raw_v.startswith("http")):
                canonical = alias_lookup.get(key_low, key_low)
                facts.append(
                    make_fact(raw_k, canonical, raw_v, rel_path, source_role, line=lineno, is_step_trace=is_step_line)
                )
                matched_spans.append(m.span())

        # 3. CJK / mixed scientific key-value pairs
        if re.search(r"[\u4e00-\u9fa5]|：", line):
            for m in kv_cjk_re.finditer(line):
                if any(not (m.end() <= s or m.start() >= e) for s, e in matched_spans):
                    continue
                raw_k = m.group(1).strip()
                raw_v = m.group(2).strip().strip("'\"` ").rstrip("。；;，,)")
                if not raw_v or raw_v.startswith("http"):
                    continue
                k_base, k_unit = strip_header_unit(raw_k)
                klook = normalize_key_for_lookup(k_base)
                canonical = alias_lookup.get(klook, alias_lookup.get(k_base.lower()))
                if canonical:
                    facts.append(
                        make_fact(
                            raw_k,
                            canonical,
                            raw_v,
                            rel_path,
                            source_role,
                            line=lineno,
                            unit=k_unit,
                            is_step_trace=is_step_line,
                        )
                    )
    return facts


def extract_env_and_cli(text: str, rel_path: str, env_patterns: Dict[str, List[str]]) -> Dict[str, List[Dict[str, str]]]:
    found: Dict[str, List[Dict[str, str]]] = {k: [] for k in env_patterns.keys()}
    for cat, pats in env_patterns.items():
        seen = set()
        for pat in pats:
            for m in re.finditer(pat, text, re.IGNORECASE):
                val = m.group(0).strip()
                if val and val not in seen:
                    seen.add(val)
                    found[cat].append({"value": val, "source_file": rel_path})
    return found


def detect_conflicts(
    facts: List[Dict[str, Any]],
    canonical_keys_of_interest: Set[str],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Separate genuine cross-file global config/code/log conflicts from contextual multi-value mentions."""
    primary_grouped: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    all_grouped: Dict[str, Dict[str, List[Dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))

    for f in facts:
        ck = f["canonical_key"]
        if ck not in canonical_keys_of_interest:
            continue
        all_grouped[ck][f["normalized_value"]].append(f)
        if (
            f.get("source_role") in PRIMARY_CONFLICT_ROLES
            and not f.get("is_step_trace")
            and not f.get("is_multi_row_table")
        ):
            primary_grouped[ck][f["normalized_value"]].append(f)

    conflicts: List[Dict[str, Any]] = []
    conflict_keys: Set[str] = set()

    for ck, val_buckets in sorted(primary_grouped.items()):
        if len(val_buckets) < 2:
            continue
        distinct_files = {it["source_file"] for items in val_buckets.values() for it in items}
        # Must involve at least TWO DIFFERENT primary files disagreeing
        if len(distinct_files) < 2:
            continue
        # Verify there actually exist two different files holding different values
        file_val_pairs = {(it["source_file"], nv) for nv, items in val_buckets.items() for it in items}
        has_true_cross_file_disagreement = any(
            f1 != f2 and v1 != v2 for (f1, v1) in file_val_pairs for (f2, v2) in file_val_pairs
        )
        if not has_true_cross_file_disagreement:
            continue

        entries = []
        for norm_v, items in sorted(val_buckets.items()):
            entries.append(
                {
                    "normalized_value": norm_v,
                    "raw_values": sorted({it["value"] for it in items}),
                    "source_files": sorted({it["source_file"] for it in items}),
                    "source_roles": sorted({it["source_role"] for it in items}),
                    "locators": sorted({it["locator"] for it in items})[:15],
                }
            )
        conflicts.append(
            {
                "canonical_key": ck,
                "distinct_value_count": len(val_buckets),
                "distinct_file_count": len(distinct_files),
                "entries": entries,
            }
        )
        conflict_keys.add(ck)

    contextual_mentions: List[Dict[str, Any]] = []
    for ck, val_buckets in sorted(all_grouped.items()):
        if ck in conflict_keys or len(val_buckets) < 2:
            continue
        sample_entries = []
        for norm_v, items in list(sorted(val_buckets.items()))[:10]:
            sample_entries.append(
                {
                    "normalized_value": norm_v,
                    "raw_values": sorted({it["value"] for it in items})[:5],
                    "locators": sorted({it["locator"] for it in items})[:5],
                    "roles": sorted({it.get("source_role", "") for it in items}),
                }
            )
        contextual_mentions.append(
            {
                "canonical_key": ck,
                "distinct_value_count": len(val_buckets),
                "note": "Multiple values observed in prose/reference literature, multi-stage synthesis, or table sweeps (informational, not a hard config conflict).",
                "entries": sample_entries,
            }
        )

    return conflicts, contextual_mentions


def detect_language(case_data: Dict[str, Any], task_md: str, corpus_texts: List[str]) -> str:
    explicit_lang = str(case_data.get("language") or "").strip().lower()
    if explicit_lang in {"zh", "en", "bilingual"}:
        return "zh" if explicit_lang == "zh" else ("en" if explicit_lang == "en" else "bilingual")

    # Strip Harbor boilerplate contract footer before checking task.md
    clean_task = re.split(r"##\s*Harbor技术提交约定|#\s*Runtime contract", task_md)[0]
    probe_header = f"{clean_task}\n{json.dumps(case_data, ensure_ascii=False)}"

    if re.search(r"双语|bilingual", probe_header, re.IGNORECASE):
        return "bilingual"
    if re.search(
        r"(?:write|draft|output|respond|manuscript)\s+in\s+english|英文(?:撰写|写作|输出|成稿|章节)|使用英文|用英文",
        probe_header,
        re.IGNORECASE,
    ):
        return "en"
    if re.search(
        r"(?:write|draft|output|respond|manuscript)\s+in\s+chinese|中文(?:撰写|写作|输出|成稿|章节)|使用中文|用中文",
        probe_header,
        re.IGNORECASE,
    ):
        return "zh"

    combined = clean_task if clean_task.strip() else "\n".join(corpus_texts[:5])
    zh_n = len(re.findall(r"[\u4e00-\u9fa5]", combined))
    en_n = len(re.findall(r"\b[A-Za-z]{3,}\b", combined))
    if zh_n == 0 and en_n == 0 and corpus_texts:
        sample_mat = "\n".join(corpus_texts[:5])
        zh_n = len(re.findall(r"[\u4e00-\u9fa5]", sample_mat))
        en_n = len(re.findall(r"\b[A-Za-z]{3,}\b", sample_mat))
    return "zh" if zh_n >= en_n and zh_n > 0 else "en"


def detect_domain_profile(
    found_keys: Set[str],
    env_agg: Dict[str, List[Dict[str, str]]],
    patterns_cfg: Dict[str, Any],
) -> str:
    groups = patterns_cfg.get("domain_key_groups", {})
    ml_hits = len(found_keys & set(groups.get("computational_ml", [])))
    wet_hits = len(found_keys & set(groups.get("wetlab_chemistry_materials", [])))
    sim_hits = len(found_keys & set(groups.get("simulation_dft_md", [])))
    if env_agg.get("instruments"):
        wet_hits += 2
    if sim_hits >= 2 and sim_hits >= ml_hits and sim_hits >= wet_hits:
        return "simulation_dft_md"
    if wet_hits >= 2 and wet_hits > ml_hits:
        return "wetlab_chemistry_materials"
    if ml_hits >= 1:
        return "computational_ml"
    return "general_scientific"


def build_missing_hints(
    domain_profile: str,
    found_keys: Set[str],
    env_agg: Dict[str, List[Dict[str, str]]],
) -> List[str]:
    hints: List[str] = []
    if domain_profile == "wetlab_chemistry_materials":
        if "purity" not in found_keys:
            hints.append("reagent purity / CAS / supplier not explicitly detected -> verify or query author")
        if not env_agg.get("instruments") and "instrument" not in found_keys:
            hints.append("characterization / analytical instrument model not detected -> verify or query author")
        if "repeat_count" not in found_keys:
            hints.append("parallel experiment repeat count / error bar basis not detected -> verify or query author")
    elif domain_profile == "simulation_dft_md":
        if not env_agg.get("software"):
            hints.append("simulation package & version (e.g., VASP/Gaussian/GROMACS/LAMMPS) not detected -> query author")
        if "ediff" not in found_keys and "timestep" not in found_keys:
            hints.append("convergence criterion or MD timestep not detected -> verify or query author")
    else:
        if "seed" not in found_keys:
            hints.append("random_seed not detected in configs/logs -> verify or query author")
        if not env_agg.get("hardware"):
            hints.append("hardware (GPU/CPU) spec not detected -> verify or query author")
        if not env_agg.get("software"):
            hints.append("software/framework versions not detected -> verify or query author")
        if not env_agg.get("dataset_version"):
            hints.append("explicit dataset version tag not detected -> verify or query author")
        if not env_agg.get("cli_command"):
            hints.append("runnable CLI command not detected -> verify or query author")
    return hints


def extract_contract_keys(contract: Any) -> List[str]:
    if not isinstance(contract, dict):
        return []
    keys: List[str] = []
    if isinstance(contract.get("required_fields"), list):
        keys.extend(k for k in contract["required_fields"] if isinstance(k, str))
    if isinstance(contract.get("required"), list):
        keys.extend(k for k in contract["required"] if isinstance(k, str))
    if isinstance(contract.get("properties"), dict):
        keys.extend(k for k in contract["properties"].keys() if isinstance(k, str))
    meta_skip = {
        "required_fields", "required", "properties", "type", "$schema", "title",
        "description", "additionalProperties", "files", "output_files", "deliverables_spec",
    }
    if not keys:
        keys.extend(k for k in contract.keys() if isinstance(k, str) and k not in meta_skip)
    return list(dict.fromkeys(keys))


def write_early_partial_result(out_dir: Path, facts_output: Dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    res_path = out_dir / "result.json"
    existing: Dict[str, Any] = {}
    if res_path.exists():
        try:
            existing = json.loads(safe_read_text(res_path))
        except Exception:
            existing = {}

    result: Dict[str, Any] = dict(existing)
    result.update(
        {
            "case_id": facts_output["case_id"],
            "status": "partial",
            "skill_name": "scipdf-methods-experiments-writer",
            "domain_profile": facts_output["detected_domain_profile"],
            "sources": [{"source_file": f["path"], "ext": f["ext"]} for f in facts_output["files_indexed"]],
            "uncertainty": [
                {
                    "item": "Initial fact extraction completed; manuscript compilation and 7-gate audit pending.",
                    "action_needed": "Author methods_plan.json (and optional manuscript_draft.md) then run audit_and_compile_methods.py.",
                }
            ],
            "change_records": existing.get("change_records", []),
        }
    )
    for k in extract_contract_keys(facts_output.get("output_contract")):
        result.setdefault(k, None)
    res_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract experimental facts & cross-file conflicts from /input.")
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--output-dir", required=False, default=None, help="Optional /app/output dir for early partial result.json")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    if not input_dir.exists():
        print(f"ERROR: input directory not found: {input_dir}", file=sys.stderr)
        return 2

    patterns_cfg = json.loads((SKILL_ROOT / "resources" / "config_extraction_patterns.json").read_text(encoding="utf-8"))
    alias_lookup = build_alias_lookup(patterns_cfg)
    canonical_set = set(alias_lookup.values())

    case_data: Dict[str, Any] = {}
    task_md = ""
    warnings: List[str] = []
    all_numeric_tokens: Set[str] = set()
    all_text_tokens: Set[str] = set()
    corpus_texts: List[str] = []

    if (input_dir / "case.json").exists():
        raw_case = safe_read_text(input_dir / "case.json")
        collect_grounding_tokens(raw_case, all_numeric_tokens, all_text_tokens)
        try:
            case_data = json.loads(raw_case)
        except Exception as exc:
            warnings.append(f"Failed to parse case.json: {exc}")
    else:
        warnings.append("case.json not found; using fallback defaults.")

    if (input_dir / "task.md").exists():
        task_md = safe_read_text(input_dir / "task.md")
        collect_grounding_tokens(task_md, all_numeric_tokens, all_text_tokens)

    files_indexed: List[Dict[str, Any]] = []
    all_facts: List[Dict[str, Any]] = []
    env_agg: Dict[str, List[Dict[str, str]]] = {k: [] for k in patterns_cfg.get("environment_patterns", {}).keys()}

    for path in sorted(input_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(input_dir).as_posix()
        ext = path.suffix.lower()
        source_role = classify_source_role(ext)
        files_indexed.append({"path": rel, "ext": ext, "size_bytes": path.stat().st_size, "source_role": source_role})
        if ext not in SCANNABLE_EXTS:
            continue
        if path.name in {"case.json", "task.md"}:
            continue

        if ext == ".ipynb":
            text = extract_ipynb_text(path)
        elif ext == ".docx":
            text = extract_docx_text(path)
        elif ext == ".pdf":
            text = extract_pdf_text(path)
            if not text.strip():
                warnings.append(f"PDF text extraction unavailable or empty for {rel}.")
        else:
            text = safe_read_text(path)

        if text:
            corpus_texts.append(text)
            collect_grounding_tokens(text, all_numeric_tokens, all_text_tokens)

        if ext == ".json":
            try:
                extract_json_kv(json.loads(text), rel, source_role, alias_lookup, all_facts)
            except Exception as exc:
                warnings.append(f"JSON parse failed for {rel}: {exc}")
        elif ext == ".jsonl":
            for line in text.splitlines():
                if line.strip():
                    try:
                        extract_json_kv(json.loads(line), rel, source_role, alias_lookup, all_facts)
                    except Exception:
                        pass
        elif ext in {".csv", ".tsv"}:
            all_facts.extend(extract_delimited_table_facts(text, rel, ext, source_role, alias_lookup))
        else:
            if ext == ".py":
                all_facts.extend(extract_python_code_facts(text, rel, source_role, alias_lookup))
            if ext in {".md", ".txt", ".ipynb"}:
                all_facts.extend(extract_markdown_table_facts(text, rel, source_role, alias_lookup))
            if ext == ".tex":
                all_facts.extend(extract_latex_table_facts(text, rel, source_role, alias_lookup))
            all_facts.extend(extract_line_kv(text, rel, source_role, alias_lookup))

        env_found = extract_env_and_cli(text, rel, patterns_cfg.get("environment_patterns", {}))
        for cat, items in env_found.items():
            env_agg[cat].extend(items)

    conflicts, contextual_mentions = detect_conflicts(all_facts, canonical_set)
    found_keys = {f["canonical_key"] for f in all_facts}
    domain_profile = detect_domain_profile(found_keys, env_agg, patterns_cfg)
    missing_hints = build_missing_hints(domain_profile, found_keys, env_agg)
    lang = detect_language(case_data, task_md, corpus_texts)

    output = {
        "case_id": str(case_data.get("case_id") or case_data.get("id") or "unknown-case"),
        "input_dir": str(input_dir.resolve()),
        "language": lang,
        "detected_domain_profile": domain_profile,
        "output_contract": case_data.get("output_contract") or {},
        "files_indexed": files_indexed,
        "parameter_facts": all_facts,
        "cross_file_conflicts": conflicts,
        "contextual_value_mentions": contextual_mentions,
        "environment_and_hardware": env_agg,
        "missing_element_hints": missing_hints,
        "all_numeric_tokens": sorted(all_numeric_tokens),
        "all_text_tokens": sorted(all_text_tokens),
        "input_warnings": warnings,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.output_dir:
        write_early_partial_result(Path(args.output_dir), output)

    print(
        json.dumps(
            {
                "status": "ok",
                "case_id": output["case_id"],
                "language": lang,
                "detected_domain_profile": domain_profile,
                "files_indexed": len(files_indexed),
                "parameter_facts": len(all_facts),
                "cross_file_conflicts": len(conflicts),
                "contextual_value_mentions": len(contextual_mentions),
                "numeric_tokens_grounded": len(all_numeric_tokens),
                "missing_hints": len(missing_hints),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
