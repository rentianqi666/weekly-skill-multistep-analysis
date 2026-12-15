# weekly-skill — multistep scientific data analysis

A self-contained analysis pipeline for research tables: one command takes a case
from a raw file to `result.json`, a report, tables, charts and a hash-stamped
evidence trail, with every cleaning decision recorded and nothing imputed
silently.

```
python scripts/analyze.py --case /input/case.json --out /app/output --work /app/work
```

Standard library only (Python 3.8+). No pip install step, no pandas, no numpy,
no scipy, no matplotlib required; scipy and matplotlib are used when present, to
cross-check the statistics and to add PNG versions of the charts.

## Why another analysis script

Because the failure this skill exists to prevent is not "the number is slightly
off". It is: *the number is wrong and nobody can tell where it came from.*

A report can carry a correct-looking figure and a wrong mean because a column was
retyped, a category was silently dropped, or an `n/a` was averaged as text. Those
failures are invisible in the output and obvious in the provenance. So this skill
makes provenance a first-class product:

- every cleaning step writes a ledger entry with rows before/after and the rule
  that fired (`evidence/cleaning_ledger.json`);
- missing values are counted per column and left in place;
- outliers are flagged with their bounds, never deleted;
- every test records the assumption checks that chose it;
- every number in the report is interpolated from the same dict that fills
  `result.json`;
- every run writes the sha256 of its input, its script and its outputs.

## Install

Copy this directory to the skills directory of the harness, or point the agent at
it. It must keep `scripts/` next to `SKILL.md`:

```
<skills>/weekly-skill/
  SKILL.md
  scripts/analyze.py
  scripts/selftest.py
  scripts/verify_distributions.py
  scripts/verify_result.py
  docs/      examples/
```

Nothing is written outside `--out` and `--work`, and no network access is used.

## Use

```bash
# the normal path: a case file that names (or embeds) its dataset
python scripts/analyze.py --case /input/case.json --out /app/output --work /app/work

# a SQLite case that needs a particular query (recorded in result.json)
python scripts/analyze.py --case /input/case.json --out /app/output --work /app/work \
    --sql "SELECT grp, AVG(x) FROM t GROUP BY grp" --table t

# check the result against its own contract before quoting it
python scripts/verify_result.py --result /app/output/result.json
```

`--quiet` suppresses the summary JSON. Exit code is 0 for `ok`/`partial` and 2
when no usable result exists; `result.json` is written in both cases.

### Input

`case.json` is read leniently, because case files in the wild differ:

| thing | accepted |
|-------|----------|
| dataset | `dataset` / `data` / `input` / `inputs` / `table` / `source` / `file` / `files` / `csv` / `sqlite` / `database`; a path relative to the case file, an absolute path, a SQLite table+query, an embedded `rows`/`records` array, or a JSON object/list |
| formats | CSV, TSV, `|` or `;` delimited text, JSON, JSONL, SQLite, XLSX (with openpyxl), rows embedded in the case |
| case id | `case_id` / `caseId` / `id` / `task_id` / `name`, else the file stem |
| request | `task` / `instruction` / `instructions` / `prompt` / `question` / `request` / `description`, else `task.md` beside the case |
| contract | `output_contract` (and ten synonyms) in any of four shapes |

### Output

See `docs/CONTRACT.md` for the schema and the field dictionary.

## What it computes

Load → profile types → clean (dedup, missing audit, coercion audit, outlier
screen) → describe → group comparison with assumption checks, post-hoc and
Holm correction → correlation (Pearson + Spearman) → OLS → charts → report.

Test selection, effect sizes, the exact formulas and the fallbacks are in
`docs/METHODS.md`.

## Verify it yourself

```bash
python scripts/selftest.py               # 40 behavioural checks, self-generated fixtures
python scripts/verify_distributions.py   # 41 numerical checks vs published critical values
```

Both run in a few seconds and need no third-party package. `selftest.py` covers
the ordinary case, both contract shapes, SQLite, embedded rows, an empty table, a
missing dataset, dirty cells, a constant column, a singleton group, GBK input, a
text-only table, byte-identical repeat runs, and a run with an empty `PYTHONPATH`.

The distribution functions are checked against unrounded critical values
(t, F, χ², normal) and by identity (Welch ANOVA on two groups must equal Welch's
t squared; one-way ANOVA on two equal-variance groups must equal the pooled t
squared; Spearman is invariant under monotone transforms).

## Files

| path | role |
|------|------|
| `SKILL.md` | the skill entry point the agent reads |
| `scripts/analyze.py` | the pipeline (single file, standard library only) |
| `scripts/selftest.py` | behavioural self-test |
| `scripts/verify_distributions.py` | numerical validation of the statistics |
| `scripts/verify_result.py` | validates a result.json against its contract and artifacts |
| `docs/CONTRACT.md` | `result.json` schema, contract resolution, field dictionary |
| `docs/METHODS.md` | statistical choices, formulas, fallbacks |
| `docs/LIMITATIONS.md` | what the numbers do not support |
| `examples/` | a worked run: inputs, command, outputs |
| `RUBRIC_MAP.md` | scoring item → the artifact that answers it |
| `CHANGELOG.md` | version history of the skill itself |

## Known limits, stated up front

Column roles (group, target) are inferred; the reason is always recorded, and
using a different grouping changes the tests. Normality screening is
Jarque–Bera and is not assessable below 8 values per group. Regression is OLS on
complete cases with screening diagnostics (residual normality, Breusch-Pagan,
VIF, Durbin-Watson) reported beside the fit. Independence of observations cannot
be read off a file. `docs/LIMITATIONS.md` has the full list.
