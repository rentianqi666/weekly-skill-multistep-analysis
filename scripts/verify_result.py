# -*- coding: utf-8 -*-
"""Validate a result.json against the contract it claims to satisfy.

Run it after analyze.py when you want a yes/no answer before quoting the result:

    python scripts/verify_result.py --result /app/output/result.json

It checks the things a reviewer checks first:
  * result.json parses and carries a case_id and a known status;
  * a non-ok status explains itself in status_reason;
  * every field the case declared is present (top level or inside results) and
    is not an empty placeholder;
  * every artifact the result points at exists next to it;
  * every figure that claims to be valid actually parses.

Exit code 0 = no problems found (warnings may still be printed), 1 = problems.
The output is a small JSON object so it can be piped into another check.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validate a result.json")
    ap.add_argument("--result", required=True)
    ap.add_argument("--strict", action="store_true",
                    help="treat contract fallbacks and missing figures as errors")
    args = ap.parse_args(argv)

    problems, warnings = [], []
    if not os.path.exists(args.result):
        print(json.dumps({"ok": False, "problems": ["result.json not found: %s" % args.result]}, indent=1))
        return 1
    try:
        with open(args.result, encoding="utf-8") as fh:
            result = json.load(fh)
    except Exception as exc:
        print(json.dumps({"ok": False, "problems": ["result.json is not valid JSON: %s" % exc]}, indent=1))
        return 1

    base = os.path.dirname(os.path.abspath(args.result))

    if not result.get("case_id"):
        problems.append("case_id is missing or empty")
    status = result.get("status")
    if status not in ("ok", "partial", "failed"):
        problems.append("status is %r, expected ok/partial/failed" % status)
    if status in ("partial", "failed") and not result.get("status_reason"):
        problems.append("status is %s but status_reason is empty" % status)

    contract = result.get("contract") or {}
    declared = contract.get("filled_fields") or contract.get("fields") or []
    results_block = result.get("results") or {}

    def is_empty(value):
        return value is None or value == "" or value == [] or value == {}

    missing_fields = []
    for name in declared:
        if name in result and not is_empty(result[name]):
            continue
        if name in results_block and not is_empty(results_block[name]):
            continue
        missing_fields.append(name)
    if missing_fields:
        problems.append("declared contract fields missing or empty: %s" % ", ".join(missing_fields))
    if contract.get("fallback_used"):
        msg = "contract fields that received the generic results block: %s" % ", ".join(contract["fallback_used"])
        (problems if args.strict else warnings).append(msg)

    # artifacts the result points at
    referenced = []
    if isinstance(result.get("artifacts"), dict):
        art = result["artifacts"]
        if isinstance(art.get("report"), str):
            referenced.append(art["report"])
        for key in ("tables", "figures"):
            for item in art.get(key) or []:
                if isinstance(item, str):
                    referenced.append(item)
    for fig in result.get("figures") or []:
        if isinstance(fig, dict) and fig.get("path"):
            referenced.append(fig["path"])
    missing_files = []
    for rel in sorted(set(referenced)):
        if not os.path.exists(os.path.join(base, rel)):
            missing_files.append(rel)
    if missing_files:
        problems.append("artifacts referenced but not on disk: %s" % ", ".join(missing_files[:8]))

    figures = result.get("figures") or []
    if not figures and status == "ok":
        (problems if args.strict else warnings).append("status is ok but no figures were recorded")
    bad_figures = [f.get("path") for f in figures
                   if isinstance(f, dict) and f.get("svg_valid") is False]
    if bad_figures:
        problems.append("figures that did not parse: %s" % ", ".join(bad_figures))

    if status in ("partial", "failed") and not result.get("uncertainty") and not result.get("status_reason"):
        problems.append("a non-ok result must state uncertainty or a reason")

    payload = {
        "ok": not problems,
        "result": os.path.abspath(args.result),
        "case_id": result.get("case_id"),
        "status": status,
        "declared_fields": len(declared),
        "contract_coverage": contract.get("coverage"),
        "figures": len(figures),
        "problems": problems,
        "warnings": warnings,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=1))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
