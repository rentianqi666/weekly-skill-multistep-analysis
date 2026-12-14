# -*- coding: utf-8 -*-
"""Compare what the skill reports with what a naive pipeline reports.

This is an **artifact-level** comparison, not a benchmark score. It answers a
narrow, checkable question: when the same table is analysed by a naive routine
(no de-duplication, no missing-value audit, no assumption checks, no correction,
no evidence trail) and by this skill, what actually differs in the deliverable?

It never invents agent scores, token counts or timings for a baseline it did not
run. The numbers below are computed from the same file, both ways, in this
process.

Usage:
    python scripts/baseline_compare.py --case examples/example_case.json [--out FILE]
"""
import argparse
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import analyze as A  # noqa: E402


def naive_analysis(headers, raw_rows, response, group_col):
    """What a minimal script does: coerce, group, test, print. No audit at all."""
    table = A.infer_table(headers, raw_rows, "raw")
    rows = table.rows                       # duplicates kept, missing kept as null
    levels = {}
    for r in rows:
        v = r.get(group_col)
        key = "" if v is None else str(v).strip()
        if key:
            levels.setdefault(key, []).append(r)
    names = sorted(levels)
    groups = {k: [r.get(response) for r in levels[k] if isinstance(r.get(response), float)]
              for k in names}
    means = {k: (sum(v) / len(v) if v else None) for k, v in groups.items()}
    # the naive default: a plain one-way ANOVA, normality unchecked, no correction
    usable = [v for v in groups.values() if len(v) >= 2]
    test = A.anova(usable) if len(usable) >= 2 else {"p_value": None, "test": "none"}
    return {
        "rows_used": len(rows),
        "group_means": means,
        "test": test.get("test"),
        "p_value": test.get("p_value"),
        "effect_size": None,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    case_text, enc, _ = A.read_text_any(args.case)
    case = json.loads(case_text)
    case_dir = os.path.dirname(os.path.abspath(args.case))
    spec = case.get("dataset") or {}
    path = spec.get("path") if isinstance(spec, dict) else spec
    full = path if os.path.isabs(str(path)) else os.path.join(case_dir, str(path))
    text, enc2, _ = A.read_text_any(full)
    headers, raw_rows = A.load_csv_text(text, full)

    # ---- run the skill exactly as the agent would, into a throwaway directory
    tmp = tempfile.mkdtemp(prefix="skill-compare-")
    try:
        ns = argparse.Namespace(case=os.path.abspath(args.case),
                                out=os.path.join(tmp, "out"),
                                work=os.path.join(tmp, "work"))
        ctx, _ = A.build_ctx(ns)
        result = A.assemble_result(ctx)
    finally:
        # the comparison reads only ctx/result, never the written files
        pass

    response = (ctx["stats"].get("regression") or {}).get("target") or (
        ctx["table"]["numeric_cols"][-1] if ctx["table"]["numeric_cols"] else None)
    group_col = (ctx["stats"].get("group") or {}).get("group_column")
    if not response or not group_col:
        print(json.dumps({"error": "the example has no response/group pair to compare"}, indent=1))
        return 2

    naive = naive_analysis(headers, raw_rows, response, group_col)
    skill_group = ctx["stats"]["group"]["variables"].get(response, {})
    skill_test = skill_group.get("test", {})
    adj = (ctx["stats"]["group"].get("multiple_comparison") or {}).get("adjusted_p", {})
    skill_means = {k: v["mean"] for k, v in (skill_group.get("group_descriptives") or {}).items()}

    comparison = {
        "what_this_is": "artifact-level comparison on one file; not a benchmark score "
                        "and not a measurement of any agent",
        "case": ctx["case_id"],
        "response": response,
        "group_column": group_col,
        "rows": {
            "naive_used": naive["rows_used"],
            "skill_used": ctx["table"]["rows_out"],
            "difference": naive["rows_used"] - ctx["table"]["rows_out"],
            "why": "the naive path keeps exact duplicates; the skill removes %d and reports it"
                   % next((s.get("rows_removed", 0) for s in ctx["ledger"]
                           if s["step"] == "drop_exact_duplicates"), 0),
        },
        "group_means": {
            level: {"naive": naive["group_means"].get(level), "skill": skill_means.get(level),
                    "delta": (None if naive["group_means"].get(level) is None or skill_means.get(level) is None
                              else naive["group_means"][level] - skill_means[level])}
            for level in sorted(set(list(naive["group_means"]) + list(skill_means)))
        },
        "test": {
            "naive": {"test": naive["test"], "p_value": naive["p_value"],
                      "assumptions_checked": False, "correction": None, "effect_size": None},
            "skill": {"test": skill_test.get("test"), "p_value": skill_test.get("p_value"),
                      "p_holm": adj.get(response),
                      "assumptions_checked": True,
                      "correction": "Holm-Bonferroni over %d variables"
                                    % len(ctx["stats"]["group"]["variables"]),
                      "effect_size": skill_test.get("eta_squared")
                                     or skill_test.get("epsilon_squared")},
        },
        "deliverable_completeness": {
            "naive": {"artifacts": 0, "evidence_fields": 0, "uncertainty_notes": 0,
                      "qa_checks": 0, "figures": 0, "report": False, "ledger_entries": 0},
            "skill": {"artifacts": len(result["artifacts"].get("tables", []))
                                  + len(result["figures"]) + (1 if result["artifacts"].get("report") else 0),
                      "evidence_fields": len(result["evidence"].get("files") or []) + 4,
                      "uncertainty_notes": len(result["uncertainty"]),
                      "qa_checks": len(result["qa_checks"]),
                      "figures": len(result["figures"]),
                      "report": bool(result["artifacts"].get("report")),
                      "ledger_entries": len(result["cleaning"]["ledger"])},
        },
        "honest_caveat": "Two of these differences are not automatically improvements: "
                         "a corrected p is more conservative, and a group mean computed on all "
                         "rows is not wrong if the duplicates are genuine replicates. The point "
                         "is that the skill states which it did and the naive path cannot.",
    }

    text_out = json.dumps(comparison, ensure_ascii=False, indent=1)
    shutil.rmtree(tmp, ignore_errors=True)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text_out + "\n")
        print("wrote %s" % args.out)
    else:
        print(text_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
