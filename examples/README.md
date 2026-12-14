# Worked example

A complete run: the inputs in this directory, the one command, and every output
it produced. Nothing here is an official case.

**The data are synthetic.** `make_example.py` generates a 98-row table shaped like
a concrete-compressive-strength study (eight mixture/age predictors,
`compressive_strength_mpa` as the response, `mix_family` as a three-level factor),
with two exact duplicate rows, blank cells, a written `n/a` marker and a
long right tail. It is labelled as synthetic in its `case_id`
(`example-concrete-mix`), in its `title` field and in its `note` field. No number
in it says anything about real concrete.

## Reproduce

```bash
python examples/make_example.py                 # writes example_data.csv + example_case.json
python scripts/analyze.py \
    --case examples/example_case.json \
    --out  examples/example_output \
    --work examples/_work                       # _work is scratch, not part of the example
python scripts/baseline_compare.py \
    --case examples/example_case.json \
    --out  examples/baseline_comparison.json
```

The data generator uses a fixed seed, so the CSV, the result and the figures are
byte-identical on every run. `scripts/selftest.py` asserts that property.

## What the request asked for

> Check the records for duplicated rows and missing values, report how many rows
> each rule removes, describe the numeric columns, test whether
> `compressive_strength_mpa` differs between `mix_family`, report the strongest
> correlation and fit a linear model … produce the figures and a short report
> suitable for a group meeting.

Each clause maps to a visible output:

| request clause | where it is answered |
|----------------|----------------------|
| duplicated rows, rows removed per rule | `example_output/report.md` §3, `evidence/cleaning_ledger.json` |
| missing values | §3 of the report, `tables/missing_and_coercion.csv` |
| describe the numeric columns | §4, `tables/descriptives.csv` |
| does the response differ by family | §5 (Welch ANOVA, Holm-corrected), `tables/group_tests.csv` |
| strongest correlation | §6, `tables/correlations.csv`, the scatter and the heatmap |
| linear model | §7, `tables/regression_coefficients.csv` |
| figures | `example_output/figures/*.svg` |
| a report for a group meeting | `example_output/report.md` |

## Files

| file | what it is |
|------|-----------|
| `make_example.py` | deterministic generator for the two input files |
| `example_data.csv` | the 98-row synthetic table |
| `example_case.json` | the case file: request, dataset pointer, a six-field contract |
| `example_output/result.json` | the full result, contract fields filled (6/6) |
| `example_output/report.md` | the rendered report |
| `example_output/tables/*.csv` | the numbers behind every table in the report |
| `example_output/figures/*.svg` | six charts, viewable in any browser |
| `example_output/evidence/` | ledger, rules, plan, QA checks, run manifest with sha256 |
| `example_output/code/analyze.py` | the exact script that produced this output |
| `baseline_comparison.json` | naive path vs this skill on the same file (artefact-level, not a score) |

## What to look at first

1. `example_output/report.md` §3 — the ledger is the part most analysis reports
   omit: rows before and after each rule, and what was flagged rather than
   removed.
2. `example_output/result.json` → `contract` — how six declared fields were
   answered, with `fallback_used: []` because every name was recognised.
3. `example_output/evidence/run_manifest.json` — sha256 of the input, the script
   and every output, so the run can be shown to be the run.
4. `baseline_comparison.json` → `honest_caveat` — the differences that are *not*
   automatically improvements.
