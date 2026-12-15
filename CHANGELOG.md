# CHANGELOG — `weekly-skill`

Version history of the skill itself. The bugs listed here were found while
building and testing it; they are kept because "what we got wrong and how we
found out" is the part of a change log that helps the next person.

## 1.4.0

**Database queries, identifier-aware grouping, and a result validator.**

- `--sql` and `--table` command-line options for SQLite datasets, so the calling
  agent can run the query the request needs; the case file remains the default.
  The query that actually ran is recorded in `input.query` and `results.query`
  and is re-runnable.
- `pick_group_column` skips identifier-like columns (`*_id`, `id`,
  `unnamed_0`, or a column whose values are all distinct): testing one group per
  specimen would produce a large p-value for nothing. The skipped names are
  recorded in the `group_reason` string.
- `scripts/verify_result.py`: standalone validator — parses result.json, checks
  `case_id`, a known `status`, a non-empty `status_reason` when not ok, that
  every declared contract field is present and non-empty, that every referenced
  artifact exists, and that no figure is marked invalid. Exit 0/1, JSON output.
- `SKILL.md` documents the SQL options and the validator; the test-count claims
  in README/RUBRIC_MAP were brought up to date (41 numerical checks).

## 1.3.0

**Figures and captions** — charts that say what they show, in the file and in the report.

- Histogram: dashed reference lines for the mean and the median, with their values.
- Box plot: the group comparison result (test, p, Holm-adjusted p) as a subtitle.
- Every figure carries a `caption` field in `result.json` and a matching line in
  report.md; `figures/index.json` is a machine-readable list of the figures.
- Scatter caption records n and Pearson r; heatmap caption records the column count
  and the encoding.

## 1.2.0

**Regression diagnostics and categorical association** — the two places where a
reviewer would previously have found "not covered yet".

- `results.regression.diagnostics`: residual normality (Jarque-Bera),
  heteroscedasticity (Breusch-Pagan), VIF per predictor from auxiliary
  regressions, Durbin-Watson on the row order, `max_vif`,
  `collinear_predictors[]`. Screening checks, labelled as such.
- `results.categorical_association`: chi-square test of independence for every
  pair of categorical columns, Cramer's V, Holm correction, and
  `expected_lt5` where the asymptotic p is unreliable.
- Report: "7b. Regression diagnostics" and "7c. Categorical association"
  sections; the regression finding now carries the residual and VIF numbers.
- Docs updated where they used to say these checks were out of scope
  (LIMITATIONS §7, METHODS §5, README limits).

## 1.1.0

**Statistics** — confidence intervals and a checkable findings list.

- 95% confidence interval for every mean (`mean_ci95`), from the t distribution,
  null where n < 2 or sd = 0. With a small n the t interval is the honest one;
  the normal approximation would be too narrow.
- Welch confidence interval for the mean difference in pairwise comparisons
  (`diff`, `diff_ci95`), mean-based branch only.
- `findings[]`: one sentence per checkable result, each carrying the field it was
  generated from (row accounting, missing values, outlier flags, the focus group
  test, the multiple-comparison count, the strongest correlation, the regression).
  Rendered as "0. Key findings" at the top of `report.md`.
- `t_quantile`, the inverse t CDF by bisection, validated against unrounded
  critical values in `verify_distributions.py` (41 checks now).

**Fixed** — degrees of freedom printed as `6e+01` instead of `61.8` in findings and
report (a precision argument that pushed a two-digit number into scientific
notation); a p-value now reads `p<1e-16` rather than `p=<1e-16`.

## 1.0.0

First complete release.

**Pipeline** — single-command load → profile → clean → describe → group test →
correlate → OLS → figures → report → `result.json`, standard library only.

**Added**

- Cleaning ledger recording rows before/after and the rule that fired for every
  step, with the dropped row indexes.
- Missing-value audit that counts and never imputes; written markers (`NA`,
  `n/a`, `-`, `?`, …) normalised to null before type inference.
- Type inference that does not demote a numeric column when a quarter of its
  cells are blank.
- Assumption-checked test selection (Jarque–Bera → rank or mean family), Welch
  variants by default on the parametric branch, effect size on every test,
  Holm–Bonferroni applied to the omnibus tests and again to the post-hoc pairs,
  post-hoc tests kept in the same family as their omnibus test.
- Contract discovery across eleven key names and four declaration shapes, with
  semantic routing, top-level and `results` aliasing, and an explicit
  `fallback_used` list.
- Dependency-free SVG charts (histogram, box, scatter, correlation heatmap) with
  inline presentation attributes, plus matplotlib PNGs when available.
- `evidence/` bundle: ledger, rules, plan, QA checks, scipy cross-check, run
  manifest with sha256 of input, script and every output, and a copy of the
  script that ran.
- `scripts/selftest.py` (40 behavioural checks) and
  `scripts/verify_distributions.py` (36 numerical checks).
- `scripts/baseline_compare.py`: artefact-level comparison against a naive path,
  explicitly not a benchmark score.

**Fixed during development — each found by a test, not by inspection**

| defect | how it showed up | fix |
|--------|------------------|-----|
| contract fields referenced the results dict itself | `ValueError: Circular reference detected` when serialising `result.json` | build the contract map without self-reference; alias only into free keys |
| a wrapper key was mistaken for a field name | a case declaring `{"fields": [...]}` produced one field named `fields` | container keys (`fields`, `required`, `properties`, …) are traversed, never added |
| `group_analysis` returned no `ok` flag on success | group comparison silently skipped downstream (no post-hoc, no CSV, null in the summary) | success branch sets `ok: True` |
| excess kurtosis mixed a biased fourth moment with the sample SD | Jarque–Bera rejected normality for ordinary symmetric samples, so every group fell back to a rank test | compute G1/G2 from the biased central moments; validated against the textbook formula |
| the box plot picked the last column with a p-value | the figure showed an arbitrary variable instead of the response | use the identified response, else the smallest-p variable |
| `result.json.dataset` omitted `encoding`, `query` and `table` | an SQLite case loaded correctly but the result could not show what it ran | carry the full resolved input block |
| text columns reported as "coerced to null" | a `sample_id` column claimed 98 coerced values with reason `not_numeric` | coercion is reported per inferred type; text columns report missing only, with a note |
| `n/a` kept as a value during type inference | a numeric column with 25 % written markers was demoted to a category | missing markers normalised to null before the ratio; counted as missing |
| post-hoc used Welch t after a Kruskal–Wallis omnibus test | a rank-based omnibus paired with mean-based pairwise tests | test family taken from the omnibus test; constant groups reported as `not assessable` |
| SVG background rect emitted `width="100%%"` | invalid attribute value; strict renderers reject the file | literal `100%` |
| axes and gridlines were styled only through `<style>` | a `<line>` defaults to `stroke: none`, so any renderer ignoring CSS showed an empty plot | presentation attributes written inline as well |
| p-values printed as exactly `0` | tail underflow cannot establish probability zero | displayed as `<1e-16`; the numeric field keeps the float |
| the same results block was serialised three times | `result.json` was 222 KB of duplication | contract fields receive the slice they name; the case-wide block stays only where a field asks for everything |
| example `code/analyze.py` could drift from `scripts/analyze.py` | the example would ship a stale copy of the code | regenerate the example after the script is final (see `examples/README.md`) |

**Known limits** — see `docs/LIMITATIONS.md`. The short version: column roles are
inferred, normality screening is weak below ~30 values per group, independence is
assumed, correlation is marginal, and regression is in-sample OLS on complete
cases.
