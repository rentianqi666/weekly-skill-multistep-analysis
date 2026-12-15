---
name: weekly-skill
description: "Run a complete, auditable multistep scientific data analysis from a raw research table to a reviewable result. Use this whenever a task supplies a data file or a case description (CSV/TSV/JSON/SQLite/XLSX, or rows embedded in a case file) and asks for data cleaning, missing-value or duplicate handling, descriptive statistics, group comparison, correlation, regression, figures, a report, or a result.json with declared output fields. Triggers on: 'analyse this dataset', 'compare these groups', 'is there a significant difference', 'clean this experimental table', 'make a figure for the group meeting', 'summarise these measurements', '/input/case.json', 'result.json', 'output_contract', '科研数据分析', '数据清洗', '统计分析', '出图', '组会报告'. Not for: fitting a bespoke physical model, image or signal processing, or any task whose method is not a standard tabular analysis."
---

# Multistep scientific data analysis

One command takes a case from raw input to an inspectable result: load → profile →
clean (with a ledger) → statistics (with assumption checks) → figures → report →
`result.json` with every declared contract field filled.

The point is not the p-values. The point is that **every number can be walked back
to a row and a rule**, and that nothing is silently changed, imputed, or invented.

## Run this first

```bash
python scripts/analyze.py --case /input/case.json --out /app/output --work /app/work
```

If `python` is not on the path, use `python3`. If the relative path does not
resolve (the shell is not in the skill directory), use the installed location:

```bash
python3 /skills/weekly-skill/scripts/analyze.py --case /input/case.json --out /app/output --work /app/work
```

Nothing else is required, and nothing else needs to be computed by hand. The
script prints a small JSON summary (a few hundred bytes) so you do not have to
read the full result. Works with the Python standard library alone; `scipy` and
`matplotlib` are used only to cross-check and to add PNG figures when present.

If the command fails outright, run it once more with `python3` before concluding
the skill is broken, and report the exit code with the message.

If the dataset is a SQLite database and the request needs a particular query, pass
it explicitly — the query that actually ran is recorded in `result.json`
(`input.query`, `results.query`), so the reviewer can re-run it:

```bash
python3 scripts/analyze.py --case /input/case.json --out /app/output --work /app/work \
    --sql "SELECT group_name, AVG(length_mm) AS mean_length FROM samples GROUP BY group_name" \
    --table samples
```

`--table` selects the table when no query is given; both default to whatever the
case file says, and a case file query always wins over nothing.

Then:

1. Read the printed summary. If `"status": "ok"` or `"partial"`, continue.
2. `cat /app/output/report.md` and check it against the request in `task.md`.
3. If `result.json` lacks a field the task asked for, add it from
   `/app/output/tables/` or `evidence/` — never invent a value.
4. Quote the numbers from `result.json`, not from the prose.

If the script exits non-zero, `result.json` is still written with
`"status": "failed"` and a `status_reason`. Report that reason; do not paper over it.

## What it produces under `--out`

| path | content |
|------|---------|
| `result.json` | the contract-bearing result: `case_id`, `status`, `findings` (one checkable sentence per result, each with the field it came from), plan, cleaning ledger, descriptives with 95% CIs, tests with CIs and effect sizes, correlations, regression, figures, evidence, artefacts, uncertainty, `qa_checks`, `change_log`, plus every field the case declared |
| `report.md` | the narrative, rendered from the same dict that fills `result.json` |
| `tables/*.csv` | `descriptives`, `missing_and_coercion`, `outliers_flagged`, `group_tests`, `correlations`, `regression_coefficients` |
| `figures/*.svg` | dependency-free vector charts (always produced) |
| `figures/*.png` | the same charts through matplotlib, when it is installed |
| `figures/index.json` | machine-readable figure list: path, kind, variable, n, caption |
| `evidence/cleaning_ledger.json` | every cleaning step with rows before/after and the rule that fired |
| `evidence/rules.json` | the exact decision rules used (dedup, missing policy, outlier method, α, correction) |
| `evidence/plan.json` | which analysis steps ran and *why* (derived from the request text) |
| `evidence/qa_checks.json` | the self-checks and their pass/warn/fail state |
| `evidence/scipy_crosscheck.json` | max deviation against scipy, when scipy exists |
| `evidence/run_manifest.json` | sha256 of the input, the script and every output; duration; versions |
| `code/analyze.py` | a copy of the exact script that ran |

## Decision rules (fixed, and written into `evidence/rules.json`)

- **Duplicates** — identical on every column: first occurrence kept, the rest
  dropped, each dropped row index recorded in the ledger.
- **Missing values** — counted per column and **left in place**. No imputation
  happens unless the case explicitly sets `missing_policy` to `drop_rows`. A
  written marker (`NA`, `n/a`, `null`, `-`, `?`) is treated as missing, not as a
  category and not as text.
- **Outliers** — IQR × 1.5 and modified z > 3.5 **flag** the row; values are kept
  and the count is reported per column. Nothing is deleted.
- **Normality** — Jarque–Bera per group. Rejected → rank-based test (Mann–Whitney
  or Kruskal–Wallis). Not rejected → Welch t / Welch ANOVA (variance-safe, so
  unequal variances need no separate gate). Under 8 values per group normality is
  not assessable and the rank-based test is used, with the choice recorded.
- **Multiple comparisons** — Holm–Bonferroni over all omnibus tests and again
  over all post-hoc pairs; both raw and adjusted p are reported.
- **Effect size** — always reported: η², ε², Cohen's d or rank-biserial.
- **Target and group columns** — chosen by name in the request text first, then by
  semantic token, then by structure; the reason is stored next to the result
  (`group_reason`, `target_reason`). Treat those two heuristics as the weakest
  link and say so when quoting a finding.

## Contract handling

The case file may declare required output fields as a list of names, a
name→description map, a JSON-schema `properties` block, or a list of
`{name, required}` records. All four shapes are parsed. Each field is answered
with the matching content (figures → figures, cleaning → ledger, tests →
results, …); a field whose name carries no recognisable meaning still receives
the complete results block and is listed in `contract.fallback_used`.
`contract.coverage` states how many declared fields were filled. **No field is
left as a stub and none is filled with a guess.**

## Failure handling

| situation | behaviour |
|-----------|-----------|
| `case.json` absent or invalid JSON | `status: failed`, reason recorded, `result.json` still written |
| dataset path wrong | every candidate is tried, then a directory scan; the attempts are listed in `dataset.candidates_tried` |
| header-only / zero-row table | `status: failed`, "zero data rows" — no fabricated statistics |
| no numeric column | `status: partial`, categorical profile only, reason stated |
| unparsable cells | coerced to null and **counted per column with the reason**, never dropped silently |
| single-member group | excluded from that test, not from the table; recorded |
| zero-variance column | excluded from correlations (r undefined), still described |
| constant response in regression | reported as "singular / R² undefined", not as 0 |
| non-UTF-8 file | utf-8-sig → utf-8 → gb18030 → cp1252 → latin-1, the one used is recorded |
| SQLite unreadable / no tables | explicit error, not an empty table |
| matplotlib absent | SVG is still written; the PNG key is simply absent |

## Boundaries

In scope: one table (or one query result) with numeric and categorical columns;
descriptive statistics; 2+ group comparisons; correlations; OLS on complete
cases; charts; a reproducible report.

Not in scope, and it will say so rather than guess: multi-table joins beyond the
single query the case supplies, mixed-effects or repeated-measures models,
survival analysis, time-series decomposition, causal inference, image or signal
data, and any question about how the data were collected (independence cannot be
assumed from a file).

## Verify before trusting

```bash
python scripts/selftest.py              # 40 behavioural checks, generates its own fixtures
python scripts/verify_distributions.py  # 41 checks against published critical values
python scripts/verify_result.py --result /app/output/result.json   # contract + artifact self-check
```

`selftest.py` covers the ordinary path, both contract shapes, SQLite, embedded
rows, an empty table, a missing dataset, dirty cells, a constant column, a
singleton group, GBK input, a text-only table, byte-identical repeat runs, and
runs with no third-party packages on `PYTHONPATH`.

See `docs/CONTRACT.md` for the full `result.json` schema and the field-by-field
mapping, `docs/LIMITATIONS.md` for what the numbers do not support, and
`examples/` for a worked run with its inputs and outputs.
