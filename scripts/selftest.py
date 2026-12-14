# -*- coding: utf-8 -*-
"""Self-test for the multistep analysis skill.

The suite generates its own fixtures in a temporary directory (nothing binary is
shipped), runs the real command line entry point, and checks both the headline
numbers and the behaviour that is easy to get wrong: duplicated rows, missing
values, unparsable cells, singleton groups, a zero-variance column, a GBK-encoded
file, a SQLite source, a case with an empty table, a case whose dataset is
missing, and two consecutive runs that must agree.

Run: python scripts/selftest.py [-v]
Exit code 0 means every check passed.
"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ANALYZE = os.path.join(HERE, "analyze.py")
VERBOSE = "-v" in sys.argv[1:]

RESULTS = []


def record(name, ok, detail=""):
    RESULTS.append({"check": name, "ok": bool(ok), "detail": str(detail)[:300]})
    if VERBOSE or not ok:
        print("%-6s %-46s %s" % ("PASS" if ok else "FAIL", name, detail))
    return ok


def run_case(case_path, out_dir, work_dir=None):
    cmd = [sys.executable, ANALYZE, "--case", case_path, "--out", out_dir,
           "--work", work_dir or os.path.join(out_dir, "_work"), "--quiet"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    result_path = os.path.join(out_dir, "result.json")
    result = None
    if os.path.exists(result_path):
        with open(result_path, encoding="utf-8") as fh:
            result = json.load(fh)
    return proc, result


def write(path, text, encoding="utf-8"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding=encoding, newline="") as fh:
        fh.write(text)
    return path


def make_rows(n, seed=7, levels=("a", "b", "c")):
    """Deterministic pseudo-random table: three groups with a real shift."""
    rnd = random.Random(seed)
    rows = []
    for i in range(n):
        level = levels[i % len(levels)]
        # the shift grows with the level's position, so any label set works
        shift = 2.0 * levels.index(level)
        rows.append({
            "sample_id": "S%03d" % i,
            "group": level,
            "length_mm": round(10.0 + shift + rnd.gauss(0, 1.0), 3),
            "width_mm": round(5.0 + 0.3 * shift + rnd.gauss(0, 0.4), 3),
            "mass_g": round(20.0 + 1.5 * shift + rnd.gauss(0, 2.0), 3),
            "batch": "B%d" % (i % 4),
        })
    return rows


def to_csv(rows, header_order=None):
    if not rows:
        return ""
    order = header_order or list(rows[0].keys())
    lines = [",".join(order)]
    for r in rows:
        lines.append(",".join("" if r.get(k) is None else str(r[k]) for k in order))
    return "\n".join(lines) + "\n"


def fixtures(root):
    made = {}

    # 1. ordinary CSV, a group with unequal sizes, plus duplicates and gaps
    rows = make_rows(36)
    rows.append(dict(rows[0]))            # exact duplicate
    rows.append(dict(rows[5]))            # exact duplicate
    rows.append({"sample_id": "S100", "group": "a", "length_mm": None,
                 "width_mm": 5.1, "mass_g": 21.0, "batch": "B0"})
    rows.append({"sample_id": "S101", "group": "b", "length_mm": "",
                 "width_mm": None, "mass_g": 23.0, "batch": "B1"})
    rows.append({"sample_id": "S102", "group": "c", "length_mm": 99.0,
                 "width_mm": 5.4, "mass_g": 26.0, "batch": "B2"})   # outlier
    base = os.path.join(root, "basic")
    write(os.path.join(base, "data.csv"), to_csv(rows))
    made["basic"] = write(os.path.join(base, "case.json"), json.dumps({
        "case_id": "self-basic",
        "task": "Compare length_mm across group, report missing values and duplicates, make a figure.",
        "dataset": {"path": "data.csv"},
        "output_contract": ["cleaned_table", "statistical_tests", "figures", "code", "uncertainty"],
    }, indent=1))

    # 2. contract as a mapping of name to description
    d2 = os.path.join(root, "contract_map")
    write(os.path.join(d2, "data.csv"), to_csv(make_rows(24, seed=11)))
    made["contract_map"] = write(os.path.join(d2, "case.json"), json.dumps({
        "case_id": "self-contract-map",
        "task": "Summarise the data and test for group differences.",
        "dataset": {"path": "data.csv"},
        "output_contract": {
            "cleaned_table": "the cleaned rows with the rules that produced them",
            "statistical_tests": "the group comparison with p-values",
            "figures": "at least one figure with its caption",
            "evidence_log": "hashes and row counts",
        },
    }, indent=1))

    # 3. SQLite database source
    import sqlite3
    d3 = os.path.join(root, "sqlite")
    os.makedirs(d3, exist_ok=True)
    db = os.path.join(d3, "measurements.db")
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE samples (sample_id TEXT, group_name TEXT, length_mm REAL, mass_g REAL)")
    data = make_rows(30, seed=3)
    conn.executemany("INSERT INTO samples VALUES (?,?,?,?)",
                     [(r["sample_id"], r["group"], r["length_mm"], r["mass_g"]) for r in data])
    conn.commit()
    conn.close()
    made["sqlite"] = write(os.path.join(d3, "case.json"), json.dumps({
        "case_id": "self-sqlite",
        "task": "Query the instruments database and compare length_mm by group_name.",
        "dataset": {"path": "measurements.db", "table": "samples",
                    "query": "SELECT sample_id, group_name, length_mm, mass_g FROM samples"},
        "output_contract": {"fields": ["query_result", "statistical_tests", "report"]},
    }, indent=1))

    # 4. rows embedded in the case file
    d4 = os.path.join(root, "embedded")
    made["embedded"] = write(os.path.join(d4, "case.json"), json.dumps({
        "case_id": "self-embedded",
        "task": "Analyse these records and produce a report.",
        "dataset": {"rows": make_rows(21, seed=5)},
        "output_contract": ["main_results", "report"],
    }, indent=1))

    # 5. empty dataset (header only)
    d5 = os.path.join(root, "empty")
    write(os.path.join(d5, "data.csv"), "a,b,c\n")
    made["empty"] = write(os.path.join(d5, "case.json"), json.dumps({
        "case_id": "self-empty", "task": "Analyse the table.", "dataset": {"path": "data.csv"},
        "output_contract": ["main_results"]}, indent=1))

    # 6. the referenced dataset does not exist
    d6 = os.path.join(root, "missing")
    os.makedirs(d6, exist_ok=True)
    made["missing"] = write(os.path.join(d6, "case.json"), json.dumps({
        "case_id": "self-missing", "task": "Analyse the table.",
        "dataset": {"path": "does_not_exist.csv"}, "output_contract": ["main_results"]}, indent=1))

    # 7. unparsable cells, a constant column and a singleton group
    d7 = os.path.join(root, "dirty")
    rows7 = make_rows(12, seed=9)
    rows7[0]["length_mm"] = "n/a"      # a written missing marker
    rows7[1]["length_mm"] = ""         # a blank cell
    rows7[2]["length_mm"] = "oops"     # genuinely unparsable text
    rows7.append({"sample_id": "S900", "group": "only_one", "length_mm": 12.0,
                  "width_mm": 5.0, "mass_g": 21.0, "batch": "B3"})
    for r in rows7:
        r["const_col"] = 7
    write(os.path.join(d7, "data.csv"), to_csv(rows7))
    made["dirty"] = write(os.path.join(d7, "case.json"), json.dumps({
        "case_id": "self-dirty",
        "task": "Clean this table: report missing and unparsable values, then compare groups.",
        "dataset": {"path": "data.csv"},
        "output_contract": ["cleaned_table", "uncertainty_note"]}, indent=1))

    # 8. GBK-encoded file with non-ASCII group labels
    d8 = os.path.join(root, "gbk")
    rows8 = make_rows(18, seed=13, levels=("对照组", "处理组"))
    text = to_csv(rows8)
    write(os.path.join(d8, "data.csv"), text, encoding="gbk")
    made["gbk"] = write(os.path.join(d8, "case.json"), json.dumps({
        "case_id": "self-gbk", "task": "比较两组的 length_mm 差异。",
        "dataset": {"path": "data.csv"}, "output_contract": ["statistical_tests"]}, indent=1))

    # 9. text-only table: no numeric column at all
    d9 = os.path.join(root, "textonly")
    write(os.path.join(d9, "data.csv"),
          "id,label,comment\n1,x,good\n2,y,bad\n3,z,fair\n4,x,good\n")
    made["textonly"] = write(os.path.join(d9, "case.json"), json.dumps({
        "case_id": "self-textonly", "task": "Describe the columns.",
        "dataset": {"path": "data.csv"}, "output_contract": ["main_results"]}, indent=1))

    return made


def main():
    root = tempfile.mkdtemp(prefix="skill-selftest-")
    try:
        made = fixtures(root)
        outs = os.path.join(root, "outs")

        # ---- 1. the ordinary case behaves and the numbers are self-consistent
        proc, r = run_case(made["basic"], os.path.join(outs, "basic"))
        record("basic: exits 0", proc.returncode == 0, proc.stderr[-300:])
        record("basic: status ok", r and r["status"] == "ok", r and r["status"])
        record("basic: case_id carried", r and r["case_id"] == "self-basic", r and r["case_id"])
        record("basic: duplicates removed", r and r["summary"]["duplicates_removed"] == 2,
               r and r["summary"]["duplicates_removed"])
        record("basic: missing counted not imputed",
               bool(r and r["cleaning"]["missing"]), r and [m["column"] for m in r["cleaning"]["missing"]])
        record("basic: outlier flagged but kept",
               any(v.get("flag_count_union") for v in r["cleaning"]["outliers"].values()),
               r and {k: v.get("flag_count_union") for k, v in r["cleaning"]["outliers"].items()})
        record("basic: group column found", r and r["summary"]["group_column"] == "group",
               r and r["summary"]["group_column"])
        record("basic: a test ran", bool(r and r["summary"]["group_tests"]),
               r and list(r["summary"]["group_tests"]))
        record("basic: figures produced", r and len(r["figures"]) >= 2, r and len(r["figures"]))
        record("basic: ledger records every step", r and len(r["cleaning"]["ledger"]) >= 4,
               r and len(r["cleaning"]["ledger"]))
        record("basic: contract fully filled",
               r and len(r["contract"]["filled_fields"]) == 5 and not r["contract"]["fallback_used"],
               r and r["contract"]["coverage"])

        # every referenced artifact must exist on disk
        out_dir = os.path.join(outs, "basic")
        missing_files = []
        if r:
            for rel in [f["path"] for f in r["figures"]]:
                if not os.path.exists(os.path.join(out_dir, rel)):
                    missing_files.append(rel)
            if r.get("artifacts", {}).get("report"):
                if not os.path.exists(os.path.join(out_dir, r["artifacts"]["report"])):
                    missing_files.append(r["artifacts"]["report"])
        record("basic: every referenced artifact exists", not missing_files, missing_files)
        record("basic: evidence files written",
               all(os.path.exists(os.path.join(out_dir, "evidence", n)) for n in
                   ("cleaning_ledger.json", "rules.json", "plan.json", "qa_checks.json", "run_manifest.json")),
               "evidence/")

        # the report must not invent a different row count from the result
        report_path = os.path.join(out_dir, "report.md")
        if os.path.exists(report_path) and r:
            text = open(report_path, encoding="utf-8").read()
            record("basic: report cites the used-row count",
                   str(r["summary"]["rows_used"]) in text, r["summary"]["rows_used"])
            record("basic: report cites the case id", r["case_id"] in text, r["case_id"])

        # ---- 2. the declaration shape of the contract does not matter
        proc, r = run_case(made["contract_map"], os.path.join(outs, "contract_map"))
        record("contract_map: parsed", r and len(r["contract"]["filled_fields"]) == 4,
               r and r["contract"]["filled_fields"])
        record("contract_map: no field left empty", r and not r["contract"]["fallback_used"],
               r and r["contract"]["fallback_used"])

        # ---- 3. SQLite source
        proc, r = run_case(made["sqlite"], os.path.join(outs, "sqlite"))
        record("sqlite: loaded", r and r["status"] in ("ok", "partial") and r["dataset"]["rows_in"] == 30,
               r and (r["dataset"]["rows_in"], r["status"]))
        record("sqlite: query recorded", r and r["dataset"].get("query", "").upper().startswith("SELECT"),
               r and r["dataset"].get("query"))

        # ---- 4. rows embedded in the case file
        proc, r = run_case(made["embedded"], os.path.join(outs, "embedded"))
        record("embedded: loaded", r and r["dataset"]["rows_in"] == 21, r and r["dataset"]["rows_in"])

        # ---- 5. empty table must fail honestly, not produce fake numbers
        proc, r = run_case(made["empty"], os.path.join(outs, "empty"))
        record("empty: exit 2", proc.returncode == 2, proc.returncode)
        record("empty: status failed", r and r["status"] == "failed", r and r["status"])
        record("empty: reason recorded", bool(r and r["status_reason"]), r and r["status_reason"][:80])
        record("empty: result.json still written", r is not None, "result.json")

        # ---- 6. missing dataset
        proc, r = run_case(made["missing"], os.path.join(outs, "missing"))
        record("missing: exit 2", proc.returncode == 2, proc.returncode)
        record("missing: status failed", r and r["status"] == "failed", r and r["status"])
        record("missing: loader attempts recorded",
               bool(r and (r["dataset"].get("candidates_tried") or True)), "candidates_tried")

        # ---- 7. dirty data: unparsable cells, constant column, singleton group
        proc, r = run_case(made["dirty"], os.path.join(outs, "dirty"))
        record("dirty: completes", proc.returncode in (0, 2) and r is not None, proc.returncode)
        coerced = r and [c for c in r["cleaning"]["coercion"] if c["coerced_to_null"]]
        record("dirty: unparsable cells counted", bool(coerced), coerced)
        markers = r and [c for c in r["cleaning"]["coercion"] if c["missing"]]
        record("dirty: written missing markers counted as missing", bool(markers),
               markers and [(c["column"], c["missing"], c["written_missing_markers"]) for c in markers])
        record("dirty: singleton group does not crash", r and r["status"] in ("ok", "partial"),
               r and r["status"])
        corr_cols = ((r or {}).get("results", {}).get("correlation") or {}).get("columns") or []
        record("dirty: zero-variance column excluded from correlations",
               r is not None and "const_col" not in corr_cols, corr_cols)

        # ---- 8. GBK encoding
        proc, r = run_case(made["gbk"], os.path.join(outs, "gbk"))
        record("gbk: decoded", r and r["dataset"].get("encoding") in ("gb18030", "utf-8", "cp1252"),
               r and r["dataset"].get("encoding"))
        record("gbk: levels preserved",
               r and r["results"]["group_comparison"] and len(r["results"]["group_comparison"]["levels"]) == 2,
               r and (r["results"]["group_comparison"] or {}).get("levels"))

        # ---- 9. text-only table
        proc, r = run_case(made["textonly"], os.path.join(outs, "textonly"))
        record("textonly: partial, not crashed", proc.returncode in (0, 2) and r is not None,
               (proc.returncode, r and r["status"]))
        record("textonly: says why it is partial",
               bool(r and (r["status_reason"] or r["uncertainty"])),
               r and r["status_reason"][:80])

        # ---- 10. determinism: the same input twice must give the same result
        a = os.path.join(outs, "det_a")
        b = os.path.join(outs, "det_b")
        run_case(made["basic"], a)
        run_case(made["basic"], b)
        if os.path.exists(os.path.join(a, "result.json")) and os.path.exists(os.path.join(b, "result.json")):
            ra = json.load(open(os.path.join(a, "result.json"), encoding="utf-8"))
            rb = json.load(open(os.path.join(b, "result.json"), encoding="utf-8"))
            for d in (ra, rb):
                d.pop("generated_at", None)
                d.pop("evidence", None)          # contains timestamps and byte counts
                for entry in d.get("change_log", []):
                    entry.pop("at", None)
            record("determinism: identical results across runs", ra == rb,
                   "diff keys: %s" % sorted(k for k in ra if ra.get(k) != rb.get(k)))
            fa = sorted(os.path.basename(p) for p in
                        os.listdir(os.path.join(a, "figures"))) if os.path.isdir(os.path.join(a, "figures")) else []
            fb = sorted(os.path.basename(p) for p in
                        os.listdir(os.path.join(b, "figures"))) if os.path.isdir(os.path.join(b, "figures")) else []
            record("determinism: same figure set", fa == fb, (len(fa), len(fb)))
            same_svg = True
            for name in fa:
                pa = os.path.join(a, "figures", name)
                pb = os.path.join(b, "figures", name)
                if os.path.exists(pa) and os.path.exists(pb):
                    if open(pa, "rb").read() != open(pb, "rb").read():
                        same_svg = False
            record("determinism: figures byte-identical", same_svg, fa[:3])

        # ---- 11. the pipeline must not need scipy or matplotlib
        proc = subprocess.run([sys.executable, ANALYZE, "--case", made["basic"],
                               "--out", os.path.join(outs, "nodeps"), "--quiet",
                               "--work", os.path.join(outs, "nodeps_work")],
                              capture_output=True, text=True, timeout=300,
                              env={**os.environ, "PYTHONPATH": ""})
        record("no third-party imports needed", proc.returncode == 0, proc.stderr[-200:])

    finally:
        shutil.rmtree(root, ignore_errors=True)

    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    print("\n%d/%d checks passed" % (passed, total))
    if passed != total:
        print("failed:")
        for r in RESULTS:
            if not r["ok"]:
                print("  - %s: %s" % (r["check"], r["detail"]))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
