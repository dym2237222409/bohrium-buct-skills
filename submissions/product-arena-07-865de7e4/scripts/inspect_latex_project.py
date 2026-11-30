#!/usr/bin/env python3
"""Inspect LaTeX project tree, follow active \\input/\\include graph, probe TeX toolchain,
inventory non-TeX source drafts for template migration, and run high-precision static audit.

Pure Python stdlib (Python 3.8+).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

SKILL_ROOT = Path(__file__).resolve().parent.parent

JSON_SCHEMA_META_KEYS = {
    "$schema", "$id", "title", "description", "type", "properties",
    "required", "additionalProperties", "items", "defs", "$defs", "examples"
}

VERBATIM_ENVS = {"verbatim", "verbatim*", "lstlisting", "minted", "comment", "filecontents", "filecontents*"}


def safe_read_text(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return path.read_text(encoding=enc)
        except Exception:
            continue
    return ""


def strip_tex_comments(line: str) -> str:
    """Remove unescaped % comments from a single TeX line."""
    i = 0
    while i < len(line):
        if line[i] == "%":
            bs = 0
            j = i - 1
            while j >= 0 and line[j] == "\\":
                bs += 1
                j -= 1
            if bs % 2 == 0:
                return line[:i]
        i += 1
    return line


def clean_tex(text: str) -> str:
    """Strip % comments while preserving verbatim/lstlisting/minted blocks."""
    out: List[str] = []
    in_verb: Optional[str] = None
    for ln in text.splitlines():
        if in_verb is not None:
            out.append("")
            if f"\\end{{{in_verb}}}" in ln:
                in_verb = None
            continue
        m_open = re.search(r"\\begin\{(verbatim\*?|lstlisting|minted|comment)\}", strip_tex_comments(ln))
        if m_open:
            env = m_open.group(1)
            if f"\\end{{{env}}}" not in ln:
                in_verb = env
            out.append("")
            continue
        out.append(strip_tex_comments(ln))
    return "\n".join(out)


def probe_tool(cmd: str) -> Dict[str, Any]:
    exe = shutil.which(cmd)
    if not exe:
        return {"available": False, "path": None, "version": None}
    ver = None
    for flag in ("--version", "-version", "-v"):
        try:
            proc = subprocess.run([exe, flag], capture_output=True, text=True, timeout=5, check=False)
            out = (proc.stdout or proc.stderr or "").strip()
            if out:
                ver = out.splitlines()[0][:140]
                break
        except Exception:
            continue
    return {"available": True, "path": exe, "version": ver}


def probe_environment() -> Dict[str, Any]:
    tools = {}
    for name in ("pdflatex", "xelatex", "lualatex", "bibtex", "biber", "latexmk", "kpsewhich", "pdftoppm", "gs", "pdftotext"):
        tools[name] = probe_tool(name)
    fitz_ok = False
    try:
        import fitz  # type: ignore  # noqa: F401
        fitz_ok = True
    except Exception:
        pass
    tools["pymupdf_fitz"] = {"available": fitz_ok, "path": "python-module" if fitz_ok else None, "version": None}
    return tools


def parse_bib_keys(bib_text: str) -> Set[str]:
    keys: Set[str] = set()
    for m in re.finditer(r"@([A-Za-z]+)\s*\{\s*([^,\s\}]+)\s*,", bib_text):
        if m.group(1).lower() not in {"comment", "preamble", "string"}:
            keys.add(m.group(2).strip())
    return keys


def extract_newcolumntypes(cleaned_texts: List[str]) -> Dict[str, str]:
    """Extract \\newcolumntype{Y}{...} macros from project preambles."""
    coltypes: Dict[str, str] = {}
    pat = re.compile(r"\\newcolumntype\{([A-Za-z])\}\s*(?:\[\d+\])?\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}")
    for txt in cleaned_texts:
        for m in pat.finditer(txt):
            coltypes[m.group(1)] = m.group(2)
    return coltypes


def count_tabular_columns(spec: str, custom_coltypes: Optional[Dict[str, str]] = None) -> Optional[int]:
    """Parse a LaTeX tabular column specification into exact column count (handling siunitx S[...] & custom types)."""
    s = spec.strip()
    if custom_coltypes:
        for _ in range(3):
            changed = False
            for cname, crepl in custom_coltypes.items():
                if cname in s:
                    s = s.replace(cname, crepl)
                    changed = True
            if not changed:
                break

    # Expand *{N}{sub} iteratively
    for _ in range(5):
        m = re.search(r"\*\{(\d+)\}\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", s)
        if not m:
            break
        s = s[: m.start()] + (m.group(2) * int(m.group(1))) + s[m.end() :]

    # Strip @{...}, !{...}, >{...}, <{...}, and bracket options [...] (such as S[table-format=2.3]!)
    out: List[str] = []
    i = 0
    while i < len(s):
        if s[i] in "@!><" and i + 1 < len(s) and s[i + 1] == "{":
            i += 2
            depth = 1
            while i < len(s) and depth > 0:
                if s[i] == "{":
                    depth += 1
                elif s[i] == "}":
                    depth -= 1
                i += 1
            continue
        if s[i] == "[":
            i += 1
            depth = 1
            while i < len(s) and depth > 0:
                if s[i] == "[":
                    depth += 1
                elif s[i] == "]":
                    depth -= 1
                i += 1
            continue
        out.append(s[i])
        i += 1

    s_clean = "".join(out)
    cols = 0
    i = 0
    while i < len(s_clean):
        ch = s_clean[i]
        if ch in "lcrXSLCRJ":
            cols += 1
            i += 1
        elif ch == "D" and i + 1 < len(s_clean) and s_clean[i + 1] == "{":
            # dcolumn D{sep}{sep}{places} -> 1 column
            cols += 1
            i += 1
            for _ in range(3):
                if i < len(s_clean) and s_clean[i] == "{":
                    i += 1
                    d = 1
                    while i < len(s_clean) and d > 0:
                        if s_clean[i] == "{":
                            d += 1
                        elif s_clean[i] == "}":
                            d -= 1
                        i += 1
        elif ch in "pmb" and i + 1 < len(s_clean) and s_clean[i + 1] == "{":
            cols += 1
            i += 2
            depth = 1
            while i < len(s_clean) and depth > 0:
                if s_clean[i] == "{":
                    depth += 1
                elif s_clean[i] == "}":
                    depth -= 1
                i += 1
        else:
            i += 1
    return cols if cols > 0 else None


def check_environments(lines: List[str], rel_path: str) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    stack: List[Tuple[str, int]] = []
    token_re = re.compile(r"\\(begin|end)\{([^}]+)\}")
    in_verbatim: Optional[str] = None
    iffalse_depth = 0

    for lineno, raw in enumerate(lines, start=1):
        if in_verbatim is not None:
            if f"\\end{{{in_verbatim}}}" in raw:
                in_verbatim = None
            continue

        line = strip_tex_comments(raw)
        if re.match(r"^\s*\\iffalse\b", line):
            iffalse_depth += 1
            continue
        if iffalse_depth > 0:
            if re.match(r"^\s*\\fi\b", line):
                iffalse_depth -= 1
            continue

        for m in token_re.finditer(line):
            kind, env = m.group(1), m.group(2).strip()
            if kind == "begin":
                if env in VERBATIM_ENVS:
                    if f"\\end{{{env}}}" not in line[m.end() :]:
                        in_verbatim = env
                    break
                stack.append((env, lineno))
            else:
                if not stack:
                    issues.append({
                        "category": "environment_mismatch",
                        "severity": "error",
                        "file": rel_path,
                        "line": lineno,
                        "message": f"Unexpected \\end{{{env}}} with no matching \\begin{{{env}}}.",
                    })
                elif stack[-1][0] == env:
                    stack.pop()
                else:
                    matched_idx = None
                    for idx in range(len(stack) - 1, -1, -1):
                        if stack[idx][0] == env:
                            matched_idx = idx
                            break
                    if matched_idx is not None:
                        for unclosed_env, unclosed_line in reversed(stack[matched_idx + 1 :]):
                            issues.append({
                                "category": "environment_mismatch",
                                "severity": "error",
                                "file": rel_path,
                                "line": unclosed_line,
                                "message": f"Unclosed \\begin{{{unclosed_env}}} (ended prematurely by \\end{{{env}}} on line {lineno}).",
                            })
                        stack = stack[:matched_idx]
                    else:
                        top_env, top_line = stack[-1]
                        issues.append({
                            "category": "environment_mismatch",
                            "severity": "error",
                            "file": rel_path,
                            "line": lineno,
                            "message": f"\\begin{{{top_env}}} on line {top_line} ended by mismatched \\end{{{env}}}.",
                        })
    for env, lineno in stack:
        issues.append({
            "category": "environment_mismatch",
            "severity": "error",
            "file": rel_path,
            "line": lineno,
            "message": f"Unclosed \\begin{{{env}}} reaching end of file.",
        })
    return issues


def mask_math_and_nested_matrices(cell_row: str) -> str:
    """Mask inline math $...$ and nested matrix/aligned environments so inner & don't skew tabular column count."""
    s = re.sub(
        r"\\begin\{(?:aligned|matrix|pmatrix|bmatrix|vmatrix|Bmatrix|cases|smallmatrix|array|subarray)\}[\s\S]*?\\end\{(?:aligned|matrix|pmatrix|bmatrix|vmatrix|Bmatrix|cases|smallmatrix|array|subarray)\}",
        " MATHENV ",
        cell_row,
    )
    s = re.sub(r"(?<!\\)\$[^$]+?(?<!\\)\$", " MATH ", s)
    return s


def check_tabular_columns(
    raw_text: str,
    rel_path: str,
    custom_coltypes: Dict[str, str],
) -> List[Dict[str, Any]]:
    issues: List[Dict[str, Any]] = []
    cleaned_doc = "\n".join(strip_tex_comments(ln) for ln in raw_text.splitlines())
    tab_re = re.compile(
        r"\\begin\{(tabular\*?|tabularx|longtable)\}(?:\[[^\]]*\])?(?:\{[^}]*\})?\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}",
        re.MULTILINE,
    )
    for m in tab_re.finditer(cleaned_doc):
        env_name = m.group(1)
        spec = m.group(2)
        expected_cols = count_tabular_columns(spec, custom_coltypes)
        if not expected_cols:
            continue
        end_pat = re.compile(r"\\end\{" + re.escape(env_name) + r"\}")
        end_m = end_pat.search(cleaned_doc, m.end())
        if not end_m:
            continue
        body = cleaned_doc[m.end() : end_m.start()]
        # Skip if nested tabular exists inside body
        if "\\begin{tabular" in body:
            continue
        start_line = cleaned_doc[: m.end()].count("\n") + 1
        # Mask nested matrices before splitting on \\ so \\ inside aligned/matrix isn't treated as a table row break
        body_masked = mask_math_and_nested_matrices(body)
        raw_rows = re.split(r"\\\\(?:\s*\*?(?:\[[^\]]*\])?)?", body_masked)
        cur_line = start_line
        for idx_r, r in enumerate(raw_rows):
            stripped = re.sub(
                r"\\(?:toprule|midrule|bottomrule|hline|cline\{[^}]*\}|cmidrule(?:\([^)]*\))?\{[^}]*\}|endhead|endfirsthead|endfoot|endlastfoot|caption(?:\[[^\]]*\])?\{[^}]*\}|label\{[^}]*\}|noalign\{[^}]*\})",
                "",
                r,
            ).strip()
            # Trailing fragment after the final \\ before \end{tabular} is empty/rules-only
            if stripped and ("&" in stripped or "\\multicolumn" in stripped):
                amps = len(re.findall(r"(?<!\\)&", stripped))
                extra_span = 0
                for mc in re.finditer(r"\\multicolumn\{(\d+)\}", stripped):
                    span = int(mc.group(1))
                    if span > 1:
                        extra_span += span - 1
                actual_cols = amps + 1 + extra_span
                if actual_cols != expected_cols:
                    issues.append({
                        "category": "table_column_or_overflow",
                        "severity": "error",
                        "file": rel_path,
                        "line": cur_line,
                        "message": f"Tabular '{env_name}' expects {expected_cols} columns ('{spec}'), but row has {actual_cols} columns.",
                    })
            cur_line += r.count("\n")
    return issues


def check_packages_and_rules(text: str, rel_path: str, rules: Dict[str, Any]) -> Tuple[List[str], List[Dict[str, Any]]]:
    cleaned = clean_tex(text)
    pkg_positions: Dict[str, Tuple[int, int]] = {}
    ordered_pkgs: List[str] = []
    for lineno, line in enumerate(cleaned.splitlines(), start=1):
        for m in re.finditer(r"\\(?:usepackage|RequirePackage)(?:\[[^\]]*\])?\{([^}]+)\}", line):
            for p in m.group(1).split(","):
                pname = p.strip()
                if pname:
                    ordered_pkgs.append(pname)
                    pkg_positions.setdefault(pname, (len(ordered_pkgs), lineno))

    issues: List[Dict[str, Any]] = []
    for rule in rules.get("package_order_rules", []):
        first, second = rule["first"], rule["second"]
        if first in pkg_positions and second in pkg_positions:
            pos1, _ = pkg_positions[first]
            pos2, line2 = pkg_positions[second]
            if pos1 > pos2:
                issues.append({
                    "category": "package_order_conflict",
                    "severity": rule.get("severity", "warning"),
                    "file": rel_path,
                    "line": line2,
                    "message": f"Package order rule '{rule['rule_id']}': '{first}' loaded after '{second}'. {rule['reason']}",
                })
    for hack in rules.get("discouraged_table_hacks", []):
        if hack in cleaned:
            issues.append({
                "category": "table_column_or_overflow",
                "severity": "warning",
                "file": rel_path,
                "line": 1,
                "message": f"Discouraged table scaling hack '{hack}' found; prefer tabularx/p{{...}}/booktabs.",
            })
    return ordered_pkgs, issues


def resolve_reachable_tex_files(main_tex: Path, project_dir: Path, all_tex_files: List[Path]) -> List[Path]:
    """Follow \\input, \\include, \\subfile, \\import from main_tex so unused backup/sample .tex files don't pollute audits."""
    visited: List[Path] = []
    seen: Set[Path] = set()
    include_re = re.compile(r"\\(?:input|include|subfile)\{([^}]+)\}|\\(?:import|subimport)\{([^}]+)\}\{([^}]+)\}")

    def dfs(curr: Path) -> None:
        rc = curr.resolve()
        if rc in seen or not curr.exists():
            return
        seen.add(rc)
        visited.append(curr)
        txt = clean_tex(safe_read_text(curr))
        for m in include_re.finditer(txt):
            if m.group(1):
                raw_ref = m.group(1).strip()
                cands = [curr.parent / raw_ref, project_dir / raw_ref]
                if not Path(raw_ref).suffix:
                    cands = [curr.parent / f"{raw_ref}.tex", project_dir / f"{raw_ref}.tex"] + cands
            else:
                d_part, f_part = m.group(2).strip(), m.group(3).strip()
                joined = Path(d_part) / f_part
                cands = [curr.parent / joined, project_dir / joined]
                if not joined.suffix:
                    cands = [curr.parent / f"{joined}.tex", project_dir / f"{joined}.tex"] + cands
            for c in cands:
                if c.exists() and c.is_file():
                    dfs(c)
                    break

    dfs(main_tex)
    return visited if visited else all_tex_files


def detect_magic_program(raw_tex: str) -> Optional[str]:
    for ln in raw_tex.splitlines()[:20]:
        m = re.match(r"^\s*%\s*!TEX\s+(?:TS-)?program\s*=\s*(pdflatex|xelatex|lualatex)\b", ln, re.IGNORECASE)
        if m:
            return m.group(1).lower()
    return None


def detect_engine_and_bib(cleaned_texts: List[str], magic_engine: Optional[str], has_cjk: bool, has_bib_files: bool) -> Tuple[str, Optional[str]]:
    joined = "\n".join(cleaned_texts)
    needs_lualatex = bool(re.search(r"\\usepackage(?:\[[^\]]*\])?\{(?:luacode|luatexja|luamplib)\}|\\directlua\b", joined))
    needs_xelatex = bool(
        re.search(
            r"\\documentclass(?:\[[^\]]*\])?\{(?:ctexart|ctexbook|ctexrep|ctexbeamer)\}"
            r"|\\usepackage(?:\[[^\]]*\])?\{(?:ctex|xeCJK|fontspec|unicode-math|polyglossia|ucharclasses)\}"
            r"|\\(?:setCJKmainfont|setmainfont|setsansfont|setmonofont)\b",
            joined,
        )
    )
    needs_biber = bool(
        re.search(r"\\usepackage(?:\[[^\]]*\])?\{biblatex\}|\\addbibresource\b|\\printbibliography\b", joined)
    )
    uses_bibtex = bool(re.search(r"\\bibliography\{[^}]+\}", joined))

    if magic_engine:
        engine = magic_engine
    elif needs_lualatex:
        engine = "lualatex"
    elif needs_xelatex or has_cjk:
        engine = "xelatex"
    else:
        engine = "pdflatex"

    bib_tool: Optional[str] = None
    if needs_biber:
        bib_tool = "biber"
    elif uses_bibtex or has_bib_files:
        bib_tool = "bibtex"
    return engine, bib_tool


def run_static_audit(project_dir: Path, rules: Dict[str, Any], case_data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    tex_files = sorted(project_dir.rglob("*.tex"))
    bib_files = sorted(project_dir.rglob("*.bib"))
    bbl_files = sorted(project_dir.rglob("*.bbl"))
    cls_files = sorted(project_dir.rglob("*.cls"))
    sty_files = sorted(project_dir.rglob("*.sty"))
    migration_drafts = [
        p.relative_to(project_dir).as_posix()
        for p in sorted(project_dir.rglob("*"))
        if p.is_file()
        and p.suffix.lower() in {".md", ".docx", ".txt", ".csv", ".tsv"}
        and p.name.lower() not in {"task.md", "readme.md"}
    ]

    bib_keys: Set[str] = set()
    for bf in bib_files:
        bib_keys.update(parse_bib_keys(safe_read_text(bf)))

    case_hint_tex = str((case_data or {}).get("main_tex") or (case_data or {}).get("entry_tex") or "").strip()

    main_tex: Optional[Path] = None
    best_score = -1
    for tf in tex_files:
        raw_t = safe_read_text(tf)
        txt = clean_tex(raw_t)
        score = 0
        rel_s = tf.relative_to(project_dir).as_posix()
        if case_hint_tex and (rel_s == case_hint_tex or tf.name == case_hint_tex):
            score += 50
        if "\\documentclass" in txt:
            score += 10
        if "\\begin{document}" in txt:
            score += 10
        if tf.name.lower() in {"main.tex", "paper.tex", "manuscript.tex", "article.tex", "thesis.tex"}:
            score += 4
        if any(bad in tf.name.lower() for bad in ("backup", "old", "sample_unused", "template_example")):
            score -= 5
        if score > best_score:
            best_score = score
            main_tex = tf

    active_tex_files = resolve_reachable_tex_files(main_tex, project_dir, tex_files) if main_tex else tex_files

    # Collect custom \newcolumntype from active .tex + local .cls/.sty
    aux_style_texts = [clean_tex(safe_read_text(p)) for p in (cls_files + sty_files)]
    active_cleaned_texts: List[str] = []
    magic_engine: Optional[str] = detect_magic_program(safe_read_text(main_tex)) if main_tex else None

    for tf in active_tex_files:
        active_cleaned_texts.append(clean_tex(safe_read_text(tf)))

    custom_coltypes = extract_newcolumntypes(aux_style_texts + active_cleaned_texts)

    all_issues: List[Dict[str, Any]] = []
    all_labels: List[Tuple[str, str, int]] = []
    all_refs: List[Tuple[str, str, int]] = []
    all_cites: List[Tuple[str, str, int]] = []
    all_graphics: List[Tuple[str, str, int]] = []
    all_packages: List[str] = []
    has_cjk = False

    for tf in active_tex_files:
        rel = tf.relative_to(project_dir).as_posix()
        raw = safe_read_text(tf)
        cleaned = clean_tex(raw)
        lines = raw.splitlines()

        if re.search(r"[\u4e00-\u9fff]", cleaned):
            has_cjk = True

        all_issues.extend(check_environments(lines, rel))
        all_issues.extend(check_tabular_columns(raw, rel, custom_coltypes))
        pkgs, pkg_issues = check_packages_and_rules(raw, rel, rules)
        all_packages.extend(pkgs)
        all_issues.extend(pkg_issues)

        for lineno, cline in enumerate(cleaned.splitlines(), start=1):
            for m in re.finditer(r"\\label\{([^}]+)\}|\blabel\s*=\s*\{?([A-Za-z0-9_:.-]+)\}?", cline):
                lbl_val = (m.group(1) or m.group(2) or "").strip()
                if lbl_val:
                    all_labels.append((lbl_val, rel, lineno))
            for m in re.finditer(r"\\(?:eq|page|auto|c|C|name)?ref\*?\{([^}]+)\}", cline):
                for rkey in m.group(1).split(","):
                    if rkey.strip():
                        all_refs.append((rkey.strip(), rel, lineno))
            for m in re.finditer(r"\\(?:[a-zA-Z]*cite[a-zA-Z*]*)(?:\[[^\]]*\])*\{([^}]+)\}", cline):
                for ckey in m.group(1).split(","):
                    ck = ckey.strip()
                    if ck and ck != "*":
                        all_cites.append((ck, rel, lineno))
            for m in re.finditer(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", cline):
                all_graphics.append((m.group(1).strip(), rel, lineno))

    # Duplicate labels
    label_counts = Counter(lbl for lbl, _, _ in all_labels)
    defined_labels = set(label_counts.keys())
    for lbl, cnt in label_counts.items():
        if cnt > 1:
            locs = [f"{f}:{ln}" for l2, f, ln in all_labels if l2 == lbl]
            all_issues.append({
                "category": "undefined_reference_or_duplicate_label",
                "severity": "error",
                "file": locs[0].split(":")[0],
                "line": int(locs[0].split(":")[1]),
                "message": f"Duplicate \\label{{{lbl}}} defined {cnt} times at {', '.join(locs)}.",
            })

    # Undefined refs
    for rkey, rel, lineno in all_refs:
        if rkey not in defined_labels:
            all_issues.append({
                "category": "undefined_reference_or_duplicate_label",
                "severity": "error",
                "file": rel,
                "line": lineno,
                "message": f"Undefined reference '\\ref{{{rkey}}}' has no matching \\label.",
            })

    # Undefined citations (across .bib, active .tex \bibitem, and pre-supplied .bbl)
    bibitem_keys: Set[str] = set()
    for p in list(active_tex_files) + list(bbl_files):
        for m in re.finditer(r"\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}", clean_tex(safe_read_text(p))):
            bibitem_keys.add(m.group(1).strip())
    known_cite_keys = bib_keys | bibitem_keys
    for ckey, rel, lineno in all_cites:
        if known_cite_keys and ckey not in known_cite_keys:
            all_issues.append({
                "category": "citation_or_bib_error",
                "severity": "error",
                "file": rel,
                "line": lineno,
                "message": f"Undefined citation key '{ckey}' not found in .bib or \\bibitem entries.",
            })

    # Missing graphic assets
    for gpath, rel, lineno in all_graphics:
        candidates = [project_dir / gpath]
        if not Path(gpath).suffix:
            for ext in (".pdf", ".png", ".jpg", ".jpeg", ".eps"):
                candidates.append(project_dir / f"{gpath}{ext}")
        if not any(c.exists() for c in candidates):
            stem = Path(gpath).name
            if not any(p.name == stem or p.stem == stem for p in project_dir.rglob("*") if p.is_file()):
                all_issues.append({
                    "category": "missing_figure_asset",
                    "severity": "warning",
                    "file": rel,
                    "line": lineno,
                    "message": f"Graphic asset '{gpath}' referenced by \\includegraphics was not found in project directory.",
                })

    recommended_engine, recommended_bib = detect_engine_and_bib(
        aux_style_texts + active_cleaned_texts,
        magic_engine,
        has_cjk,
        bool(bib_files),
    )

    return {
        "main_tex": main_tex.relative_to(project_dir).as_posix() if main_tex else None,
        "active_tex_files": [p.relative_to(project_dir).as_posix() for p in active_tex_files],
        "tex_files": [p.relative_to(project_dir).as_posix() for p in tex_files],
        "bib_files": [p.relative_to(project_dir).as_posix() for p in bib_files],
        "cls_files": [p.relative_to(project_dir).as_posix() for p in cls_files],
        "sty_files": [p.relative_to(project_dir).as_posix() for p in sty_files],
        "migration_draft_files": migration_drafts,
        "packages_loaded": sorted(set(all_packages)),
        "has_cjk": has_cjk,
        "recommended_engine": recommended_engine,
        "recommended_bib_tool": recommended_bib,
        "bib_key_count": len(known_cite_keys),
        "label_count": len(defined_labels),
        "static_issues": all_issues,
        "static_error_count": sum(1 for i in all_issues if i["severity"] == "error"),
        "static_warning_count": sum(1 for i in all_issues if i["severity"] == "warning"),
    }


def extract_contract_keys(contract: Any) -> Tuple[List[str], Dict[str, Any]]:
    req_keys: List[str] = []
    literals: Dict[str, Any] = {}
    if isinstance(contract, list):
        req_keys = [str(k) for k in contract if isinstance(k, str)]
    elif isinstance(contract, dict):
        if isinstance(contract.get("required_fields"), list):
            req_keys.extend(str(k) for k in contract["required_fields"] if isinstance(k, str))
        is_schema = isinstance(contract.get("properties"), dict) or "$schema" in contract
        if is_schema:
            for k in (contract.get("required") or []):
                if isinstance(k, str) and k not in req_keys:
                    req_keys.append(k)
            for k in (contract.get("properties") or {}).keys():
                if isinstance(k, str) and k not in req_keys:
                    req_keys.append(k)
        else:
            for k, v in contract.items():
                if k in JSON_SCHEMA_META_KEYS or k == "required_fields":
                    continue
                if k not in req_keys:
                    req_keys.append(str(k))
                literals[str(k)] = v
    return req_keys, literals


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect LaTeX project, probe toolchain, and run static audit.")
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--early-output-dir", default=None, help="Optional /app/output directory to save early partial result.json")
    args = parser.parse_args()

    input_dir = Path(args.input_dir)
    if not input_dir.exists():
        print(f"ERROR: input directory not found: {input_dir}", file=sys.stderr)
        return 2

    rules = json.loads((SKILL_ROOT / "resources" / "template_and_package_rules.json").read_text(encoding="utf-8"))
    case_data: Dict[str, Any] = {}
    if (input_dir / "case.json").exists():
        try:
            case_data = json.loads(safe_read_text(input_dir / "case.json"))
        except Exception:
            pass

    env_tools = probe_environment()
    static_audit = run_static_audit(input_dir, rules, case_data)
    req_keys, lit_defaults = extract_contract_keys(case_data.get("output_contract") or {})

    report = {
        "case_id": str(case_data.get("case_id") or case_data.get("id") or "unknown-case"),
        "output_contract": case_data.get("output_contract") or {},
        "output_contract_required_keys": req_keys,
        "output_contract_literal_defaults": lit_defaults,
        "environment": env_tools,
        "project": static_audit,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.early_output_dir:
        e_dir = Path(args.early_output_dir)
        e_dir.mkdir(parents=True, exist_ok=True)
        early_res: Dict[str, Any] = dict(lit_defaults)
        early_res.update({
            "case_id": report["case_id"],
            "status": "partial",
            "skill_name": "scipdf-latex-builder-auditor",
            "deliverables": {"main_tex": static_audit["main_tex"], "compiled_pdf": None},
            "sources": [{"source_file": f} for f in static_audit["active_tex_files"] + static_audit["bib_files"]],
            "uncertainty": [{"item": "Project inspected; edits and compilation pending.", "action_needed": "Run compile_and_audit_latex.py"}],
            "change_records": [],
        })
        (e_dir / "result.json").write_text(json.dumps(early_res, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "status": "ok",
                "case_id": report["case_id"],
                "main_tex": static_audit["main_tex"],
                "active_tex_count": len(static_audit["active_tex_files"]),
                "recommended_engine": static_audit["recommended_engine"],
                "recommended_bib_tool": static_audit["recommended_bib_tool"],
                "static_errors": static_audit["static_error_count"],
                "static_warnings": static_audit["static_warning_count"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
