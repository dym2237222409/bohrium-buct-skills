#!/usr/bin/env python3
"""End-to-end synthetic self-test for scipdf-latex-builder-auditor.
SYNTHETIC TEST FIXTURE ONLY — NOT A FORMAL BENCHMARK CASE.
Tests:
  1. 79-char wrapped TeX .log unwrapping + multi-error root-cause vs cascade classification.
  2. Active \\input graph isolation (unused broken backup.tex ignored), \\documentclass[UTF8]{ctexart} -> xelatex detection,
     verbatim/lstlisting environment immunity, and siunitx S[table-format=2.3] + \\newcolumntype column counting!
  3. Repaired build + JSON-Schema output_contract preservation + custom result.json field retention.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_ROOT / "scripts"))

from compile_and_audit_latex import parse_compile_logs  # noqa: E402
from inspect_latex_project import count_tabular_columns  # noqa: E402

INSPECT_SCRIPT = SKILL_ROOT / "scripts" / "inspect_latex_project.py"
COMPILE_SCRIPT = SKILL_ROOT / "scripts" / "compile_and_audit_latex.py"


def run_py(script: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-B", str(script), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


BROKEN_TEX = r"""\documentclass[UTF8,twocolumn]{ctexart}
\usepackage{amsmath}
\usepackage{booktabs}
\usepackage{siunitx}
\usepackage{cleveref}
\usepackage{hyperref}
\title{Synthetic Catalyst Optimization Study}
\author{Test Author}
\begin{document}
\maketitle
\section{方法与模型}
As shown in \ref{eq:missing} and \cite{ghost2025}, our loss is:
\begin{equation}
  L = \alpha x + \beta
  \label{eq:loss}
% Intentionally unclosed equation above!
\begin{equation}
  J = L^2
  \label{eq:loss}
\end{equation}
\begin{table}[htbp]
\centering
\begin{tabular}{l S[table-format=2.3] c}
\toprule
Method & {MAE} & R2 \\
\midrule
Ours & 0.125 & 0.96 & 99.9 \\
\bottomrule
\end{tabular}
\end{table}
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""

FIXED_TEX = r"""\documentclass[UTF8,twocolumn]{ctexart}
\usepackage{amsmath}
\usepackage{booktabs}
\usepackage{siunitx}
\usepackage{listings}
\usepackage{hyperref}
\usepackage{cleveref}
\newcolumntype{Y}{>{\centering\arraybackslash}p{2cm}}
\title{Synthetic Catalyst Optimization Study}
\author{Test Author}
\begin{document}
\maketitle
\section{方法与模型}
As shown in \eqref{eq:loss} and \cite{smith2024cat}, our loss is:
\begin{equation}
  L = \alpha x + \beta
  \label{eq:loss}
\end{equation}
\begin{equation}
  J = L^2
  \label{eq:obj}
\end{equation}
\begin{lstlisting}
% Unbalanced \begin{foo} inside lstlisting must be ignored by check_environments!
\begin{unclosed_inside_code}
\end{lstlisting}
\begin{table}[htbp]
\centering
\begin{tabular}{l S[table-format=2.3] Y}
\toprule
Method & {MAE} & Metric ($a & b$) \\
\midrule
Ours & 0.125 & $x & y$ \\
\bottomrule
\end{tabular}
\end{table}
\bibliographystyle{plain}
\bibliography{refs}
\end{document}
"""

REFS_BIB = r"""@article{smith2024cat,
  author = {Smith, Jane},
  title = {Synthetic catalyst screening},
  journal = {Journal of Catalysis},
  year = {2024}
}
"""

# Includes a 79-char hard-wrapped LaTeX Warning line!
SYNTHETIC_LOG = (
    "This is pdfTeX, Version 3.141592653\n"
    "./main.tex:12: Undefined control sequence.\n"
    "./main.tex:25: Extra alignment tab has been changed to \\cr.\n"
    "LaTeX Warning: Citation `very_long_citation_key_wrapped_at_79_columns_2025' on \n"
    "page 1 undefined on input line 10.\n"
    "LaTeX Warning: Reference `eq:missing' on page 1 undefined on input line 10.\n"
    "Overfull \\hbox (18.42pt too wide) in paragraph at lines 20--28\n"
    "LaTeX Warning: Label(s) may have changed. Rerun to get cross-references right.\n"
)


def main() -> int:
    # Unit test: siunitx S[table-format=2.3] must count as 1 column (NOT 3!)
    assert count_tabular_columns("l S[table-format=2.3] Y", {"Y": "p{2cm}"}) == 3

    # 1. Test 79-char unwrapped multi-error log parser
    taxonomy = json.loads((SKILL_ROOT / "resources" / "latex_error_taxonomy.json").read_text(encoding="utf-8"))
    parsed_log = parse_compile_logs(SYNTHETIC_LOG, 'Warning--I didn\'t find a database entry for "ghost2025"\n', taxonomy)
    assert parsed_log["fatal_error_count"] == 2, f"Expected 2 fatal errors, got {parsed_log['fatal_error_count']}"
    assert parsed_log["unresolved_citations"] == 1, f"Expected wrapped citation warning to be unwrapped! Got {parsed_log}"
    assert parsed_log["unresolved_references"] == 1
    assert parsed_log["overfull_hbox_over_10pt"] == 1
    assert parsed_log["rerun_needed"] is True

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        in_dir = root / "input"
        work_proj = root / "work_proj"
        out_dir = root / "output"
        in_dir.mkdir()

        (in_dir / "case.json").write_text(
            json.dumps(
                {
                    "case_id": "synthetic-latex-test-01",
                    "output_contract": {
                        "$schema": "https://json-schema.org/draft/2020-12/schema",
                        "type": "object",
                        "required": ["case_id", "status", "deliverables", "latex_source", "custom_note"],
                        "properties": {
                            "case_id": {"type": "string"},
                            "latex_source": {"type": "string"},
                            "custom_note": {"type": "string"},
                        },
                    },
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        (in_dir / "main.tex").write_text(BROKEN_TEX, encoding="utf-8")
        # Unused broken backup file — must NOT pollute active_tex_files when repairing main.tex!
        (in_dir / "old_backup.tex").write_text(r"\begin{equation} unclosed", encoding="utf-8")
        (in_dir / "refs.bib").write_text(REFS_BIB, encoding="utf-8")

        # 2. Negative static audit on broken project (+ early checkpoint)
        insp_path = root / "inspection.json"
        p1 = run_py(INSPECT_SCRIPT, "--input-dir", str(in_dir), "--out", str(insp_path), "--early-output-dir", str(out_dir))
        assert p1.returncode == 0, f"inspect failed: {p1.stderr}"
        assert (out_dir / "result.json").exists(), "Expected early checkpoint result.json"
        insp = json.loads(insp_path.read_text(encoding="utf-8"))
        assert insp["project"]["recommended_engine"] == "xelatex", f"Expected xelatex for [UTF8] ctexart, got {insp['project']['recommended_engine']}"
        assert insp["project"]["active_tex_files"] == ["main.tex"], f"Expected only main.tex active, got {insp['project']['active_tex_files']}"
        issue_cats = {it["category"] for it in insp["project"]["static_issues"]}
        for exp_cat in (
            "package_order_conflict",
            "environment_mismatch",
            "table_column_or_overflow",
            "citation_or_bib_error",
            "undefined_reference_or_duplicate_label",
        ):
            assert exp_cat in issue_cats, f"Missed {exp_cat}: {issue_cats}"

        # 3. Positive repair + custom result.json field retention + compile/audit pass
        shutil.copytree(in_dir, work_proj)
        (work_proj / "main.tex").write_text(FIXED_TEX, encoding="utf-8")
        # Simulate Agent pre-populating a custom contract field in result.json
        pre_res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        pre_res["custom_note"] = "preserved_agent_note"
        (out_dir / "result.json").write_text(json.dumps(pre_res), encoding="utf-8")

        p2 = run_py(
            COMPILE_SCRIPT,
            "--input-dir", str(in_dir),
            "--work-project", str(work_proj),
            "--inspection", str(insp_path),
            "--output-dir", str(out_dir),
            "--engine", "auto",
        )
        assert p2.returncode == 0, f"repaired audit failed: {p2.stdout} {p2.stderr}"
        res = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        assert "$schema" not in res and "properties" not in res
        assert res["custom_note"] == "preserved_agent_note", "Custom field in result.json was overwritten!"
        assert "\\documentclass" in res["latex_source"]
        assert not (out_dir / "case.json").exists(), "case.json should not be copied into /app/output!"
        assert res["summary"]["static_errors"] == 0
        assert res["summary"]["compile_fatal_errors"] == 0
        assert (out_dir / "main.tex").exists()
        assert (out_dir / "changes.diff").exists()
        assert (out_dir / "build_manifest.json").exists()
        assert (out_dir / "reproduce_build.sh").exists()
        assert (out_dir / "audit_report.md").exists()
        if res["summary"]["engine_used"] is None:
            assert res["status"] == "partial"
            assert res["deliverables"]["compiled_pdf"] is None

    print(json.dumps({
        "self_test": "PASSED",
        "skill": "scipdf-latex-builder-auditor",
        "notice": "SYNTHETIC TEST FIXTURE ONLY",
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
