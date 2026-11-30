#!/usr/bin/env python3
"""Domain-adaptive 7-gate deterministic auditor and multi-artifact compiler for Methods & Experiments.

Supports computational/ML, wet-lab chemistry/catalysis/materials, and DFT/MD simulation workflows,
with decoupled --manuscript / --manuscript-tex support and LaTeX-safe escaping.
Pure Python stdlib (Python 3.8+).
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from extract_experiment_facts import (
    NUMBER_TOKEN_RE,
    SCANNABLE_EXTS,
    extract_contract_keys,
    extract_docx_text,
    extract_ipynb_text,
    extract_pdf_text,
    normalize_value,
    safe_read_text,
)


SKILL_ROOT = Path(__file__).resolve().parent.parent

COMPARISON_CLAUSE_RE = re.compile(
    r"(?:baseline|ablat|default|override|overrid|unlike|whereas|compared\s+(?:to|with)|versus|\bvs\.?\b|"
    r"sweep|grid\s+search|prior\s+work|literature|rejected|"
    r"基线|对照|参比|空白|消融|默认|覆盖|相比|对比|不同于|文献|筛选范围|梯度实验)",
    re.IGNORECASE,
)

COMMON_UNIT_WORDS = {
    "samples", "sample", "epochs", "epoch", "steps", "step", "runs", "run", "seeds",
    "h", "hr", "hrs", "min", "mins", "s", "sec", "ms", "ns", "ps", "fs",
    "k", "c", "rpm", "bar", "mpa", "kpa", "pa", "g", "mg", "kg", "ml", "l",
    "mol", "mmol", "m", "ev", "mev", "nm", "um", "mm", "cm", "ma", "v", "mv", "w",
    "gb", "mb", "tb", "wt", "vol", "ar", "cp",
}


def load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_num(val: str) -> str:
    return normalize_value(val)


def extract_standalone_numbers(text: str) -> List[str]:
    cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", str(text))
    return [m.group(0) for m in NUMBER_TOKEN_RE.finditer(cleaned)]


def is_missing_marker(val: str, markers: List[str]) -> bool:
    s = str(val or "").strip()
    if not s:
        return True
    upper = s.upper()
    return any(m.upper() in upper for m in markers)


def get_datasets_list(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    return plan.get("datasets_or_materials") or plan.get("datasets") or []


def get_baselines_list(plan: Dict[str, Any]) -> List[Dict[str, Any]]:
    return plan.get("baselines_or_controls") or plan.get("baselines") or []


def get_prose_slot(prose: Dict[str, Any], slot: str) -> str:
    aliases = {
        "method_steps": ("method_steps", "synthesis_and_procedure", "procedure"),
        "experimental_setup": ("experimental_setup", "characterization_and_evaluation", "setup"),
        "datasets_and_splits": ("datasets_and_splits", "datasets_or_materials", "materials_and_reagents"),
        "baselines_and_evaluation": ("baselines_and_evaluation", "baselines_or_controls", "controls_and_metrics"),
        "reproducibility_and_limitations": ("reproducibility_and_limitations", "limitations_and_reproducibility"),
    }
    for key in aliases.get(slot, (slot,)):
        val = str(prose.get(key, "")).strip()
        if val:
            return val
    return ""


def load_corpus_text_low(facts: Dict[str, Any]) -> str:
    chunks: List[str] = []
    in_dir_str = facts.get("input_dir")
    if in_dir_str:
        in_dir = Path(in_dir_str)
        if in_dir.exists() and in_dir.is_dir():
            for p in sorted(in_dir.rglob("*")):
                if not p.is_file() or p.suffix.lower() not in SCANNABLE_EXTS:
                    continue
                ext = p.suffix.lower()
                if ext == ".ipynb":
                    chunks.append(extract_ipynb_text(p))
                elif ext == ".docx":
                    chunks.append(extract_docx_text(p))
                elif ext == ".pdf":
                    chunks.append(extract_pdf_text(p))
                else:
                    chunks.append(safe_read_text(p))
    for cat_items in (facts.get("environment_and_hardware") or {}).values():
        for it in cat_items:
            chunks.append(str(it.get("value", "")))
    return "\n".join(chunks).lower()


def strip_tables_from_prose(text: str) -> str:
    no_tex_tab = re.sub(
        r"\\begin\{(?:tabular\*?|tabularx|longtable)\}.*?\\end\{(?:tabular\*?|tabularx|longtable)\}",
        " ",
        text,
        flags=re.DOTALL,
    )
    lines = [ln for ln in no_tex_tab.splitlines() if not (ln.strip().startswith("|") and ln.strip().endswith("|"))]
    return "\n".join(lines)


def is_value_grounded(
    pval: str,
    ck: str,
    fact_values_by_key: Dict[str, Set[str]],
    all_fact_raw_values: Set[str],
    allowed_nums: Set[str],
    allowed_text_tokens: Set[str],
    corpus_text_low: str,
) -> bool:
    norm_v = normalize_num(pval)
    pval_low = pval.strip().lower()
    key_pool = fact_values_by_key.get(ck, set())

    # 1. Exact or normalized match in extracted parameter_facts
    if norm_v in key_pool or pval_low in key_pool or norm_v in all_fact_raw_values or pval_low in all_fact_raw_values:
        return True

    # 2. Verbatim boundary match in full input corpus
    if corpus_text_low and pval_low:
        if re.search(r"[\u4e00-\u9fa5]", pval_low):
            if pval_low in corpus_text_low:
                return True
        else:
            pat = r"(?<![A-Za-z0-9_])" + re.escape(pval_low) + r"(?![A-Za-z0-9_])"
            if re.search(pat, corpus_text_low):
                return True

    # 3. Token-level grounding: EVERY standalone number must exist in allowed_nums,
    #    and EVERY non-unit identifier/CJK token must exist in allowed_text_tokens or corpus_text_low
    nums_in_val = [normalize_num(n) for n in extract_standalone_numbers(pval)]
    if nums_in_val and not all(n in allowed_nums for n in nums_in_val):
        return False

    # Extract non-pure-numeric identifier tokens (e.g., AdamW, fp16, ResNet-50, N2, DMF, XRD)
    residual = NUMBER_TOKEN_RE.sub(" ", re.sub(r"(?<=\d),(?=\d{3}\b)", "", pval_low))
    id_tokens = [
        t for t in re.findall(r"[a-z0-9]+(?:[-_./+][a-z0-9]+)*", residual)
        if not t.isdigit() and t not in COMMON_UNIT_WORDS
    ]
    cjk_tokens = re.findall(r"[\u4e00-\u9fa5]{2,24}", residual)

    if not nums_in_val and not id_tokens and not cjk_tokens:
        return False

    for tok in id_tokens:
        if tok not in allowed_text_tokens and (not corpus_text_low or tok not in corpus_text_low):
            return False
    for ctok in cjk_tokens:
        if (
            ctok not in allowed_text_tokens
            and not any(ctok in full_t for full_t in allowed_text_tokens)
            and (not corpus_text_low or ctok not in corpus_text_low)
        ):
            return False

    return True


def run_audit(
    facts: Dict[str, Any],
    plan: Dict[str, Any],
    checklist: Dict[str, Any],
    external_manuscript_text: Optional[str] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    issues: List[Dict[str, Any]] = []
    gates: Dict[str, Dict[str, Any]] = {}
    missing_markers = checklist.get("missing_markers", [])

    # Build lookup of grounded values from experiment_facts
    fact_values_by_key: Dict[str, Set[str]] = {}
    all_fact_raw_values: Set[str] = set()
    for f in facts.get("parameter_facts", []):
        ck = str(f.get("canonical_key", "")).lower()
        nv = str(f.get("normalized_value", ""))
        rv = str(f.get("value", "")).lower()
        fact_values_by_key.setdefault(ck, set()).update({nv, rv})
        for n in extract_standalone_numbers(rv):
            fact_values_by_key[ck].add(normalize_num(n))
        all_fact_raw_values.update({nv, rv})

    allowed_nums: Set[str] = set(facts.get("all_numeric_tokens", []))
    allowed_text_tokens: Set[str] = {str(t).lower() for t in facts.get("all_text_tokens", [])}
    corpus_text_low = load_corpus_text_low(facts)

    prose = plan.get("prose_sections") or {}
    inline_prose_blob = "\n\n".join(str(v) for v in prose.values() if v)
    full_prose = (external_manuscript_text or "") + ("\n\n" + inline_prose_blob if inline_prose_blob else "")
    author_questions = plan.get("author_questions") or []
    datasets_list = get_datasets_list(plan)
    baselines_list = get_baselines_list(plan)

    # --- Gate 1: Six-Element Completeness ---
    g1_errors: List[str] = []
    if external_manuscript_text is not None:
        if len(external_manuscript_text.strip()) < 80:
            g1_errors.append("External --manuscript draft is empty or shorter than 80 characters.")
    else:
        for sec in (
            "method_steps",
            "experimental_setup",
            "datasets_and_splits",
            "baselines_and_evaluation",
            "reproducibility_and_limitations",
        ):
            if len(get_prose_slot(prose, sec)) < 20:
                g1_errors.append(f"Prose section '{sec}' is missing or too short (or pass --manuscript externally).")

    if not plan.get("method_steps"):
        g1_errors.append("method_steps list is empty.")
    if not plan.get("parameter_table"):
        g1_errors.append("parameter_table is empty.")
    if not datasets_list:
        g1_errors.append("datasets_or_materials (or datasets) list is empty.")
    if not baselines_list:
        g1_errors.append("baselines_or_controls (or baselines) list is empty.")
    if not plan.get("limitations"):
        g1_errors.append("limitations list is empty.")
    gates["gate1_six_element_coverage"] = {"passed": not g1_errors, "errors": g1_errors}
    for e in g1_errors:
        issues.append({"gate": "gate1_six_element_coverage", "severity": "error", "message": e})

    # --- Gate 2: Parameter <-> Source Grounding ---
    g2_errors: List[str] = []
    g2_warnings: List[str] = []
    grounded_count = 0
    for p in plan.get("parameter_table", []):
        pname = str(p.get("name", "?"))
        ck = str(p.get("canonical_key", pname)).lower()
        pval = str(p.get("value", "")).strip()
        vstatus = str(p.get("verification_status", "verified"))
        loc = str(p.get("source_locator", "")).strip()

        if vstatus == "needs_author_confirmation" or is_missing_marker(pval, missing_markers):
            if not any(pname.lower() in str(q).lower() or ck in str(q).lower() for q in author_questions):
                g2_warnings.append(f"Unconfirmed parameter '{pname}' should also be listed in author_questions.")
            continue

        if not loc:
            g2_errors.append(f"Verified parameter '{pname}' is missing source_locator.")
            continue

        if is_value_grounded(
            pval,
            ck,
            fact_values_by_key,
            all_fact_raw_values,
            allowed_nums,
            allowed_text_tokens,
            corpus_text_low,
        ):
            grounded_count += 1
        else:
            g2_errors.append(
                f"Parameter '{pname}' value '{pval}' (status={vstatus}) not found in extracted facts/configs/logs/corpus (possible fabrication)."
            )
    gates["gate2_parameter_source_grounding"] = {
        "passed": not g2_errors,
        "grounded_count": grounded_count,
        "total_params": len(plan.get("parameter_table", [])),
        "errors": g2_errors,
        "warnings": g2_warnings,
    }
    for e in g2_errors:
        issues.append({"gate": "gate2_parameter_source_grounding", "severity": "error", "message": e})
    for w in g2_warnings:
        issues.append({"gate": "gate2_parameter_source_grounding", "severity": "warning", "message": w})

    # --- Gate 3: Prose <-> Table Numeric Consistency ---
    g3_errors: List[str] = []
    prose_no_tables = strip_tables_from_prose(full_prose)
    sentences = [s.strip() for s in re.split(r"[。！？!?\n；;]+|(?<!\d)\.(?!\d)", prose_no_tables) if s.strip()]

    for p in plan.get("parameter_table", []):
        if p.get("verification_status") == "needs_author_confirmation":
            continue
        pname = str(p.get("name", "")).strip()
        ck = str(p.get("canonical_key", "")).strip()
        pval = str(p.get("value", "")).strip()
        table_nums = {normalize_num(n) for n in extract_standalone_numbers(pval)}
        if not table_nums:
            continue

        resolved_vals = {
            normalize_num(cv)
            for cr in plan.get("conflict_resolutions", [])
            if str(cr.get("canonical_key", "")).lower() == ck.lower()
            for cv in cr.get("conflicting_values", [])
        }

        candidate_aliases = {pname, ck, ck.replace("_", " ")}
        valid_aliases = []
        for a in candidate_aliases:
            a_s = a.strip()
            if not a_s:
                continue
            has_cjk = bool(re.search(r"[\u4e00-\u9fa5]", a_s))
            if (has_cjk and len(a_s) >= 2) or (not has_cjk and len(a_s) >= 3) or a_s.lower() == "ph":
                valid_aliases.append(a_s)

        for alias in valid_aliases:
            prefix_b = r"(?<![A-Za-z0-9_-])" if re.match(r"^[A-Za-z0-9_]", alias) else ""
            suffix_b = r"(?![A-Za-z0-9_-])" if re.search(r"[A-Za-z0-9_]$", alias) else ""
            # Require explicit assignment/linking operator (NEVER optional '?')
            pat = re.compile(
                prefix_b
                + re.escape(alias)
                + suffix_b
                + r"\s*(?:=|:|：|\bis\b|\bwas\b|\bare\b|\bwere\b|\bset\s+to\b|\bfixed\s+at\b|设为|取为|设定为|固定为|定为|采用|为)\s*"
                + r"(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
                re.IGNORECASE,
            )
            for sent in sentences:
                if COMPARISON_CLAUSE_RE.search(sent):
                    continue
                for m in pat.finditer(sent):
                    prose_num = normalize_num(m.group(1))
                    if prose_num not in table_nums and prose_num not in resolved_vals:
                        err_msg = (
                            f"Prose-table mismatch for '{pname}': prose states '{m.group(1)}' "
                            f"in '{sent[:80]}' but parameter_table specifies '{pval}'."
                        )
                        if err_msg not in g3_errors:
                            g3_errors.append(err_msg)

    gates["gate3_prose_table_consistency"] = {"passed": not g3_errors, "errors": g3_errors}
    for e in g3_errors:
        issues.append({"gate": "gate3_prose_table_consistency", "severity": "error", "message": e})

    # --- Gate 4: Cross-File Conflict Disclosure ---
    g4_errors: List[str] = []
    detected_conflicts = facts.get("cross_file_conflicts", [])
    resolved_keys = {str(c.get("canonical_key", "")).lower() for c in plan.get("conflict_resolutions", [])}
    question_blob = json.dumps(author_questions, ensure_ascii=False).lower()
    disclosed = 0
    for conf in detected_conflicts:
        ck = str(conf.get("canonical_key", "")).lower()
        if ck in resolved_keys or ck in question_blob:
            disclosed += 1
        else:
            g4_errors.append(
                f"Cross-file conflict on '{ck}' was detected across primary configs/logs but NOT disclosed in conflict_resolutions or author_questions."
            )
    gates["gate4_cross_file_conflict_disclosure"] = {
        "passed": not g4_errors,
        "detected": len(detected_conflicts),
        "disclosed": disclosed,
        "errors": g4_errors,
    }
    for e in g4_errors:
        issues.append({"gate": "gate4_cross_file_conflict_disclosure", "severity": "error", "message": e})

    # --- Gate 5: Stage Isolation (ML Train/Val/Test OR Wet-Lab Prep/Reaction/Characterization) & Control Fairness ---
    g5_errors: List[str] = []
    setup = plan.get("experimental_setup") or {}
    ml_stages_ok = all(bool(str(setup.get(ph, "")).strip()) for ph in ("training", "validation", "testing"))
    wetlab_stages_ok = all(
        bool(str(setup.get(ph, "")).strip())
        for ph in ("preparation_or_synthesis", "execution_or_reaction", "characterization_or_evaluation")
    )
    if not (ml_stages_ok or wetlab_stages_ok):
        g5_errors.append(
            "experimental_setup must specify EITHER (training, validation, testing) for ML/computation "
            "OR (preparation_or_synthesis, execution_or_reaction, characterization_or_evaluation) for wet-lab/simulation."
        )
    for bl in baselines_list:
        bname = bl.get("name", "?")
        metrics_val = str(bl.get("metrics") or bl.get("evaluation_metrics") or "").strip()
        cond_val = str(
            bl.get("same_budget_verified")
            or bl.get("control_condition_verified")
            or bl.get("same_conditions_verified")
            or ""
        ).strip()
        if not metrics_val:
            g5_errors.append(f"Baseline/control '{bname}' is missing evaluation metrics.")
        if not cond_val:
            g5_errors.append(
                f"Baseline/control '{bname}' must explicitly state same_budget_verified or control_condition_verified (true/false/unknown)."
            )
    gates["gate5_isolation_and_control_fairness"] = {"passed": not g5_errors, "errors": g5_errors}
    for e in g5_errors:
        issues.append({"gate": "gate5_isolation_and_control_fairness", "severity": "error", "message": e})

    # --- Gate 6: Step Executability & Domain-Adaptive Reproducibility Checklist ---
    g6_errors: List[str] = []
    for st in plan.get("method_steps", []):
        sid = st.get("step_id", "?")
        for req_f in ("inputs", "operation", "outputs"):
            if not str(st.get(req_f, "")).strip():
                g6_errors.append(f"Method step '{sid}' missing '{req_f}'.")
    rep = plan.get("reproducibility_checklist") or {}
    field_pairs = [
        ("code_version", "protocol_or_code_version"),
        ("environment", "environment_or_instruments"),
        ("seeds", "seeds_or_repeats"),
        ("data_access", "data_or_reagent_access"),
    ]
    for f_primary, f_alt in field_pairs:
        if not (str(rep.get(f_primary, "")).strip() or str(rep.get(f_alt, "")).strip()):
            g6_errors.append(
                f"reproducibility_checklist.{f_primary} (or {f_alt}) is empty (use [MISSING_FROM_MATERIALS] if absent)."
            )
    cmds = rep.get("commands") or rep.get("commands_or_key_conditions")
    if not cmds:
        g6_errors.append(
            "reproducibility_checklist.commands (or commands_or_key_conditions) is empty (include command/condition or explicit missing marker)."
        )
    gates["gate6_executability_and_reproducibility"] = {"passed": not g6_errors, "errors": g6_errors}
    for e in g6_errors:
        issues.append({"gate": "gate6_executability_and_reproducibility", "severity": "error", "message": e})

    # --- Gate 7: Concrete Limitation Lint ---
    g7_errors: List[str] = []
    for lim in plan.get("limitations", []):
        regime = str(lim.get("failure_regime", "")).strip()
        trigger = str(lim.get("trigger_condition", "")).strip()
        scope = str(lim.get("applicable_scope", "")).strip()
        if not regime or not trigger or not scope:
            g7_errors.append("Each limitation must specify failure_regime, trigger_condition, and applicable_scope.")
        combined_lim = f"{regime} {trigger} {scope}"
        for lang_k in ("zh", "en"):
            for pat in checklist.get("boilerplate_limitation_patterns", {}).get(lang_k, []):
                m = re.search(pat, combined_lim, re.IGNORECASE)
                if m:
                    g7_errors.append(f"Generic boilerplate limitation detected: '{m.group(0)}'.")
    lim_prose = get_prose_slot(prose, "reproducibility_and_limitations") or (external_manuscript_text or "")
    for lang_k in ("zh", "en"):
        for pat in checklist.get("boilerplate_limitation_patterns", {}).get(lang_k, []):
            m = re.search(pat, lim_prose, re.IGNORECASE)
            if m:
                g7_errors.append(f"Generic boilerplate phrase in limitations prose: '{m.group(0)}'.")
    gates["gate7_concrete_limitation_lint"] = {"passed": not g7_errors, "errors": g7_errors}
    for e in g7_errors:
        issues.append({"gate": "gate7_concrete_limitation_lint", "severity": "error", "message": e})

    overall_pass = all(g["passed"] for g in gates.values())
    return {
        "overall_pass": overall_pass,
        "gates": gates,
        "grounded_count": grounded_count,
        "conflicts_detected": len(detected_conflicts),
        "conflicts_disclosed": disclosed,
    }, issues


def render_inline_md_parameter_table(plan: Dict[str, Any], lang: str) -> str:
    if lang == "zh":
        lines = [
            "| 参数名称 | 规范键名 | 取值 | 单位 | 作用对象 | 来源定位 (`file:line`) | 核验状态 |",
            "|---|---|---|---|---|---|---|",
        ]
    else:
        lines = [
            "| Parameter | Canonical Key | Value | Unit | Target Component | Source (`file:line`) | Verification Status |",
            "|---|---|---|---|---|---|---|",
        ]
    for p in plan.get("parameter_table", []):
        row = [
            str(p.get("name", "")),
            str(p.get("canonical_key", "")),
            str(p.get("value", "")),
            str(p.get("unit", "-")),
            str(p.get("target_component", "")),
            str(p.get("source_locator", "")),
            str(p.get("verification_status", "")),
        ]
        lines.append("| " + " | ".join(c.replace("|", "/") for c in row) + " |")
    return "\n".join(lines)


def resolve_default_headings(domain_profile: str, lang: str) -> Dict[str, str]:
    if domain_profile == "wetlab_chemistry_materials":
        if lang == "zh":
            return {
                "chapter_title": "# 实验部分",
                "datasets_and_splits": "## 1. 试剂与实验材料",
                "method_steps": "## 2. 催化剂/材料制备与实验步骤",
                "experimental_setup": "## 3. 结构表征与活性评价条件",
                "parameter_table": "### 3.1 关键工艺与实验参数对照表",
                "baselines_and_evaluation": "## 4. 对照实验与评价指标",
                "reproducibility_and_limitations": "## 5. 复现要点与适用范围边界",
            }
        return {
            "chapter_title": "# Experimental Section",
            "datasets_and_splits": "## 1. Chemicals and Materials",
            "method_steps": "## 2. Synthesis and Experimental Procedures",
            "experimental_setup": "## 3. Characterization and Catalytic/Material Evaluation",
            "parameter_table": "### 3.1 Summary of Experimental Parameters and Provenance",
            "baselines_and_evaluation": "## 4. Control Experiments and Evaluation Metrics",
            "reproducibility_and_limitations": "## 5. Reproducibility Notes and Applicable Scope",
        }
    if domain_profile == "simulation_dft_md":
        if lang == "zh":
            return {
                "chapter_title": "# 计算方法与模拟细节",
                "method_steps": "## 1. 建模与计算流程",
                "experimental_setup": "## 2. 第一性原理/分子动力学模拟设置",
                "parameter_table": "### 2.1 关键计算参数与来源对照表",
                "datasets_and_splits": "## 3. 初始构型与体系规模",
                "baselines_and_evaluation": "## 4. 参比体系与收敛/误差评价",
                "reproducibility_and_limitations": "## 5. 可复现性与方法适用边界",
            }
        return {
            "chapter_title": "# Computational Methods and Simulation Details",
            "method_steps": "## 1. Modeling and Simulation Workflow",
            "experimental_setup": "## 2. Computational Setup and Convergence Criteria",
            "parameter_table": "### 2.1 Summary of Simulation Parameters and Provenance",
            "datasets_and_splits": "## 3. Structural Models and System Configurations",
            "baselines_and_evaluation": "## 4. Reference Systems and Validation Protocol",
            "reproducibility_and_limitations": "## 5. Reproducibility and Methodological Scope",
        }
    if lang == "zh":
        return {
            "chapter_title": "# 方法与实验",
            "method_steps": "## 1. 方法步骤",
            "experimental_setup": "## 2. 实验设置与运行环境",
            "parameter_table": "### 2.1 关键实验参数与来源对照表",
            "datasets_and_splits": "## 3. 数据集与划分策略",
            "baselines_and_evaluation": "## 4. 对照实验与评价指标",
            "reproducibility_and_limitations": "## 5. 可复现性与限制条件",
        }
    return {
        "chapter_title": "# Methods and Experiments",
        "method_steps": "## 1. Method Pipeline",
        "experimental_setup": "## 2. Experimental Setup and Environment",
        "parameter_table": "### 2.1 Key Parameters and Source Provenance",
        "datasets_and_splits": "## 3. Datasets and Splits",
        "baselines_and_evaluation": "## 4. Baselines and Evaluation Protocol",
        "reproducibility_and_limitations": "## 5. Reproducibility and Limitations",
    }


def compile_manuscript(plan: Dict[str, Any], domain_profile: str, lang: str) -> str:
    prose = plan.get("prose_sections") or {}
    headings = resolve_default_headings(domain_profile, lang)
    custom_headings = plan.get("section_headings") or {}
    if isinstance(custom_headings, dict):
        for k, v in custom_headings.items():
            if isinstance(v, str) and v.strip():
                headings[k] = v.strip()

    md_table = render_inline_md_parameter_table(plan, lang)

    if domain_profile == "wetlab_chemistry_materials":
        order = [
            ("datasets_and_splits", get_prose_slot(prose, "datasets_and_splits")),
            ("method_steps", get_prose_slot(prose, "method_steps")),
            ("experimental_setup", get_prose_slot(prose, "experimental_setup")),
            ("parameter_table", md_table),
            ("baselines_and_evaluation", get_prose_slot(prose, "baselines_and_evaluation")),
            ("reproducibility_and_limitations", get_prose_slot(prose, "reproducibility_and_limitations")),
        ]
    else:
        order = [
            ("method_steps", get_prose_slot(prose, "method_steps")),
            ("experimental_setup", get_prose_slot(prose, "experimental_setup")),
            ("parameter_table", md_table),
            ("datasets_and_splits", get_prose_slot(prose, "datasets_and_splits")),
            ("baselines_and_evaluation", get_prose_slot(prose, "baselines_and_evaluation")),
            ("reproducibility_and_limitations", get_prose_slot(prose, "reproducibility_and_limitations")),
        ]

    sections: List[str] = [headings["chapter_title"], ""]
    for slot_key, body in order:
        if body:
            sections.extend([headings[slot_key], "", body, ""])
    return "\n".join(sections)


def compile_parameter_table(plan: Dict[str, Any], lang: str) -> str:
    title = "# 实验参数与来源溯源表" if lang == "zh" else "# Parameter Table with Source Provenance"
    return f"{title}\n\n{render_inline_md_parameter_table(plan, lang)}\n"


def tex_escape_plain(s: str) -> str:
    """Escape all 10 LaTeX special characters in plain non-math text."""
    out: List[str] = []
    for ch in str(s):
        if ch == "\\":
            out.append("\\textbackslash{}")
        elif ch == "{":
            out.append("\\{")
        elif ch == "}":
            out.append("\\}")
        elif ch == "$":
            out.append("\\$")
        elif ch == "&":
            out.append("\\&")
        elif ch == "#":
            out.append("\\#")
        elif ch == "_":
            out.append("\\_")
        elif ch == "%":
            out.append("\\%")
        elif ch == "~":
            out.append("\\textasciitilde{}")
        elif ch == "^":
            out.append("\\textasciicircum{}")
        else:
            out.append(ch)
    return "".join(out)


def markdown_to_latex_safe(text: str) -> str:
    """Convert Markdown inline markup (`code`, **bold**) and escape LaTeX specials outside $...$ math spans."""
    parts = re.split(r"(\$[^$\n]+\$)", str(text))
    rendered: List[str] = []
    inline_re = re.compile(r"`([^`\n]+)`|\*\*([^*\n]+)\*\*")

    for idx, seg in enumerate(parts):
        # Odd segments are $...$ inline math spans — preserve valid math intact
        if idx % 2 == 1 and seg.startswith("$") and seg.endswith("$"):
            rendered.append(seg)
            continue

        pos = 0
        buf: List[str] = []
        for m in inline_re.finditer(seg):
            if m.start() > pos:
                buf.append(tex_escape_plain(seg[pos : m.start()]))
            if m.group(1) is not None:
                buf.append(f"\\texttt{{{tex_escape_plain(m.group(1))}}}")
            else:
                buf.append(f"\\textbf{{{tex_escape_plain(m.group(2))}}}")
            pos = m.end()
        if pos < len(seg):
            buf.append(tex_escape_plain(seg[pos:]))
        rendered.append("".join(buf))
    return "".join(rendered)


def build_latex_parameter_table(plan: Dict[str, Any], lang: str) -> str:
    caption = "实验与模型关键参数及来源对照表" if lang == "zh" else "Experimental Parameters and Source Provenance"
    header = (
        "参数名称 & 取值 & 单位 & 作用对象 & 来源定位 \\\\"
        if lang == "zh"
        else "Parameter & Value & Unit & Target & Source \\\\"
    )
    tex_tbl = [
        "% Auto-generated booktabs parameter table from scipdf-methods-experiments-writer",
        "\\begin{table}[htbp]",
        "\\centering",
        f"\\caption{{{tex_escape_plain(caption)}}}",
        "\\begin{tabular}{lllll}",
        "\\toprule",
        header,
        "\\midrule",
    ]
    for p in plan.get("parameter_table", []):
        tex_tbl.append(
            f"{markdown_to_latex_safe(p.get('name', ''))} & "
            f"{markdown_to_latex_safe(p.get('value', ''))} & "
            f"{markdown_to_latex_safe(p.get('unit', '-'))} & "
            f"{markdown_to_latex_safe(p.get('target_component', ''))} & "
            f"{markdown_to_latex_safe(p.get('source_locator', ''))} \\\\"
        )
    tex_tbl.extend(["\\bottomrule", "\\end{tabular}", "\\end{table}", ""])
    return "\n".join(tex_tbl)


def markdown_doc_to_latex(md_text: str, lang: str) -> str:
    """Convert a Markdown manuscript draft into clean, LaTeX-safe sections."""
    out_lines = ["% Auto-compiled editable LaTeX draft from scipdf-methods-experiments-writer"]
    in_table = False
    for line in md_text.splitlines():
        s = line.strip()
        if s.startswith("|") and s.endswith("|"):
            if not in_table:
                out_lines.append("\\input{parameter_table.tex}")
                in_table = True
            continue
        in_table = False
        if s.startswith("### "):
            title = re.sub(r"^\d+(?:\.\d+)*\s*", "", s[4:].strip())
            out_lines.append(f"\\subsubsection{{{markdown_to_latex_safe(title)}}}")
        elif s.startswith("## "):
            title = re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", s[3:].strip())
            out_lines.append(f"\\subsection{{{markdown_to_latex_safe(title)}}}")
        elif s.startswith("# "):
            title = re.sub(r"^\d+(?:\.\d+)*\.?\s*", "", s[2:].strip())
            out_lines.append(f"\\section{{{markdown_to_latex_safe(title)}}}")
        elif s.startswith("- "):
            out_lines.append(f"\\noindent\\textbullet\\ {markdown_to_latex_safe(s[2:].strip())}\\\\")
        else:
            out_lines.append(markdown_to_latex_safe(line))
    out_lines.append("")
    return "\n".join(out_lines)


def compile_repro_and_questions(plan: Dict[str, Any], audit: Dict[str, Any], lang: str) -> str:
    rep = plan.get("reproducibility_checklist") or {}
    code_ver = rep.get("code_version") or rep.get("protocol_or_code_version") or ""
    env_spec = rep.get("environment") or rep.get("environment_or_instruments") or ""
    seeds_spec = rep.get("seeds") or rep.get("seeds_or_repeats") or ""
    data_acc = rep.get("data_access") or rep.get("data_or_reagent_access") or ""
    cmds = rep.get("commands") or rep.get("commands_or_key_conditions") or []
    if isinstance(cmds, str):
        cmds = [cmds]

    if lang == "zh":
        lines = [
            "# 可复现性核查清单、冲突披露与作者确认问题单",
            "",
            f"- **7 道门禁总评**: `{'PASS' if audit['overall_pass'] else 'FAIL'}`",
            "",
            "## 1. 可复现性核查清单",
            f"- **代码/实验规程版本**: {code_ver}",
            f"- **软硬件环境/表征仪器**: {env_spec}",
            f"- **随机种子/平行重复次数**: {seeds_spec}",
            f"- **数据获取/试剂来源规格**: {data_acc}",
            "- **执行命令/关键控制条件**:",
        ]
    else:
        lines = [
            "# Reproducibility Checklist, Conflicts & Author Confirmation Questions",
            "",
            f"- **Overall 7-Gate Audit**: `{'PASS' if audit['overall_pass'] else 'FAIL'}`",
            "",
            "## 1. Reproducibility Checklist",
            f"- **Code / Protocol Version**: {code_ver}",
            f"- **Environment / Instruments**: {env_spec}",
            f"- **Random Seeds / Repeats**: {seeds_spec}",
            f"- **Data / Reagent Access**: {data_acc}",
            "- **Commands / Key Conditions**:",
        ]
    for cmd in cmds:
        lines.append(f"  - `{cmd}`")

    sec2 = "## 2. 跨文件参数冲突披露与处置" if lang == "zh" else "## 2. Cross-File Conflicts Disclosed"
    lines.extend(["", sec2])
    if plan.get("conflict_resolutions"):
        for c in plan["conflict_resolutions"]:
            lines.append(
                f"- **`{c.get('canonical_key')}`**: conflicting values `{c.get('conflicting_values')}` -> adopted `{c.get('adopted_value')}` ({c.get('resolution')})"
            )
    else:
        lines.append("- 未检测到主配置/代码/日志间的跨文件冲突。" if lang == "zh" else "- No cross-file conflicts recorded.")

    sec3 = "## 3. 待作者确认问题清单" if lang == "zh" else "## 3. Author Confirmation Questions"
    lines.extend(["", sec3])
    if plan.get("author_questions"):
        for idx, q in enumerate(plan["author_questions"], 1):
            lines.append(f"{idx}. **[{q.get('element')}]** ({q.get('gap_or_conflict')}): {q.get('question')}")
    else:
        lines.append("- 无。" if lang == "zh" else "- None.")

    sec4 = "## 4. 7 道确定性门禁审计明细" if lang == "zh" else "## 4. 7-Gate Audit Summary"
    lines.extend(["", sec4, "", "| Gate | Status | Details |", "|---|---|---|"])
    for gname, ginfo in audit["gates"].items():
        st = "PASS" if ginfo["passed"] else "FAIL"
        msgs = (ginfo.get("errors") or []) + (ginfo.get("warnings") or [])
        lines.append(f"| `{gname}` | **{st}** | {('; '.join(msgs) if msgs else 'OK').replace('|', '/')} |")
    lines.append("")
    return "\n".join(lines)


def sync_custom_contract_files(
    contract: Any,
    out_dir: Path,
    manuscript_md_path: Path,
    manuscript_tex_path: Optional[Path],
) -> List[str]:
    copied: List[str] = []
    if not isinstance(contract, dict):
        return copied
    candidate_names: List[str] = []
    for key in ("output_file", "target_file", "manuscript_file", "markdown_file", "tex_file"):
        v = contract.get(key)
        if isinstance(v, str) and v.strip():
            candidate_names.append(Path(v.strip()).name)
    for list_key in ("files", "output_files", "expected_files"):
        v = contract.get(list_key)
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str) and item.strip():
                    candidate_names.append(Path(item.strip()).name)
    for fname in dict.fromkeys(candidate_names):
        dest = out_dir / fname
        if dest.exists():
            continue
        if fname.endswith(".md"):
            shutil.copy2(manuscript_md_path, dest)
            copied.append(fname)
        elif fname.endswith(".tex") and manuscript_tex_path and manuscript_tex_path.exists():
            shutil.copy2(manuscript_tex_path, dest)
            copied.append(fname)
    return copied


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit Methods & Experiments plan and compile deliverables.")
    parser.add_argument("--facts", required=True)
    parser.add_argument("--plan", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--manuscript", required=False, default=None, help="Optional full Markdown manuscript draft path")
    parser.add_argument("--manuscript-tex", required=False, default=None, help="Optional full LaTeX manuscript draft path")
    args = parser.parse_args()

    facts = load_json(Path(args.facts))
    plan = load_json(Path(args.plan))
    checklist = load_json(SKILL_ROOT / "resources" / "six_elements_checklist.json")

    lang = str(plan.get("language") or facts.get("language") or "zh")
    domain_profile = str(plan.get("domain_profile") or facts.get("detected_domain_profile") or "computational_ml")

    external_md_text: Optional[str] = None
    manuscript_arg = args.manuscript or plan.get("manuscript_path")
    if manuscript_arg and Path(manuscript_arg).exists():
        external_md_text = safe_read_text(Path(manuscript_arg))
        inline_tbl = render_inline_md_parameter_table(plan, lang)
        if "{{PARAMETER_TABLE}}" in external_md_text:
            external_md_text = external_md_text.replace("{{PARAMETER_TABLE}}", inline_tbl)

    external_tex_text: Optional[str] = None
    if args.manuscript_tex and Path(args.manuscript_tex).exists():
        external_tex_text = safe_read_text(Path(args.manuscript_tex))

    audit_text = external_md_text if external_md_text is not None else external_tex_text
    audit, issues = run_audit(facts, plan, checklist, external_manuscript_text=audit_text)

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    manuscript_md = external_md_text if external_md_text is not None else compile_manuscript(plan, domain_profile, lang)
    param_md = compile_parameter_table(plan, lang)
    repro_md = compile_repro_and_questions(plan, audit, lang)
    param_tex = build_latex_parameter_table(plan, lang)

    md_out_path = out_dir / "methods_and_experiments.md"
    md_out_path.write_text(manuscript_md, encoding="utf-8")
    (out_dir / "parameter_table.md").write_text(param_md, encoding="utf-8")
    (out_dir / "reproducibility_and_questions.md").write_text(repro_md, encoding="utf-8")
    (out_dir / "parameter_table.tex").write_text(param_tex, encoding="utf-8")

    tex_name: Optional[str] = None
    tex_out_path: Optional[Path] = None
    tex_content: Optional[str] = None
    if external_tex_text is not None or plan.get("target_format") in {"latex", "both"}:
        tex_name = "methods_and_experiments.tex"
        tex_out_path = out_dir / tex_name
        tex_content = external_tex_text if external_tex_text is not None else markdown_doc_to_latex(manuscript_md, lang)
        tex_out_path.write_text(tex_content, encoding="utf-8")

    provenance = {
        "case_id": facts.get("case_id", plan.get("case_id", "unknown-case")),
        "domain_profile": domain_profile,
        "method_steps": plan.get("method_steps", []),
        "parameter_table": plan.get("parameter_table", []),
        "datasets_or_materials": get_datasets_list(plan),
        "baselines_or_controls": get_baselines_list(plan),
        "conflict_resolutions": plan.get("conflict_resolutions", []),
        "contextual_value_mentions": facts.get("contextual_value_mentions", []),
        "limitations": plan.get("limitations", []),
    }
    (out_dir / "fact_provenance.json").write_text(json.dumps(provenance, ensure_ascii=False, indent=2), encoding="utf-8")

    contract = facts.get("output_contract") or {}
    extra_copied = sync_custom_contract_files(contract, out_dir, md_out_path, tex_out_path)

    has_unresolved_gaps = bool(plan.get("author_questions"))
    status = "completed" if audit["overall_pass"] else "partial"

    uncertainty = [
        {"item": f"{q.get('element')}: {q.get('gap_or_conflict')}", "action_needed": q.get("question", "")}
        for q in plan.get("author_questions", [])
    ]
    for it in issues:
        if it["severity"] == "error":
            uncertainty.append({"item": it["message"], "action_needed": f"Fix {it['gate']}"})

    sources = [
        {"source_file": f["path"], "ext": f["ext"], "source_role": f.get("source_role", "")}
        for f in facts.get("files_indexed", [])
    ]

    # Load any existing result.json first so Agent-populated custom fields are preserved
    existing_result: Dict[str, Any] = {}
    res_file = out_dir / "result.json"
    if res_file.exists():
        try:
            existing_result = json.loads(safe_read_text(res_file))
        except Exception:
            existing_result = {}

    result: Dict[str, Any] = dict(existing_result)
    result.update(
        {
            "case_id": facts.get("case_id", plan.get("case_id", "unknown-case")),
            "status": status,
            "skill_name": "scipdf-methods-experiments-writer",
            "domain_profile": domain_profile,
            "deliverables": {
                "manuscript_md": "methods_and_experiments.md",
                "manuscript_tex": tex_name,
                "parameter_table_md": "parameter_table.md",
                "parameter_table_tex": "parameter_table.tex",
                "reproducibility_and_questions_md": "reproducibility_and_questions.md",
                "fact_provenance_json": "fact_provenance.json",
                "custom_contract_files": extra_copied,
            },
            "manuscript": manuscript_md,
            "summary": {
                "method_steps_count": len(plan.get("method_steps", [])),
                "parameters_grounded": audit["grounded_count"],
                "conflicts_detected": audit["conflicts_detected"],
                "conflicts_disclosed": audit["conflicts_disclosed"],
                "author_questions_count": len(plan.get("author_questions", [])),
                "has_author_confirmation_items": has_unresolved_gaps,
                "audit_passed": audit["overall_pass"],
            },
            "sources": sources,
            "uncertainty": uncertainty,
            "change_records": plan.get("change_records") or existing_result.get("change_records", []),
            "audit_gates": audit["gates"],
        }
    )

    auto_fallbacks: Dict[str, Any] = {
        "content": manuscript_md,
        "markdown": manuscript_md,
        "draft": manuscript_md,
        "methods_section": manuscript_md,
        "text": manuscript_md,
        "latex": tex_content,
        "latex_source": tex_content,
        "tex_content": tex_content,
        "parameter_table": plan.get("parameter_table", []),
        "parameters": plan.get("parameter_table", []),
        "author_questions": plan.get("author_questions", []),
        "questions": plan.get("author_questions", []),
        "conflicts": plan.get("conflict_resolutions", []),
        "conflict_resolutions": plan.get("conflict_resolutions", []),
        "reproducibility_checklist": plan.get("reproducibility_checklist", {}),
        "limitations": plan.get("limitations", []),
    }
    for field in extract_contract_keys(contract):
        if field not in result or result[field] is None:
            if plan.get(field) is not None:
                result[field] = plan.get(field)
            elif existing_result.get(field) is not None:
                result[field] = existing_result[field]
            else:
                result[field] = auto_fallbacks.get(field)

    res_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": status,
                "domain_profile": domain_profile,
                "overall_pass": audit["overall_pass"],
                "error_count": sum(1 for i in issues if i["severity"] == "error"),
                "output_dir": str(out_dir),
            },
            ensure_ascii=False,
        )
    )
    return 0 if audit["overall_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
