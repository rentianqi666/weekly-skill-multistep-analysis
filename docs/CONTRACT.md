# Output contract, `result.json` schema, and field dictionary

This file is normative: `scripts/analyze.py` produces exactly what is described
here, and `examples/example_output/result.json` is a real file of that shape.

## 1. How the required output fields are discovered

A case may declare which fields the result must carry. The declaration is looked
for under any of these keys, at any depth in `case.json`:

```
output_contract  outputContract  required_outputs  required_fields  output_fields
outputs  result_schema  output_schema  expected_outputs  deliverables
result_fields  report_contract
```

It may take any of four shapes, all of which are parsed:

```json
["analysis_result", "figures"]                                  // a list of names
{"analysis_result": "the cleaned table", "figures": "charts"}   // name -> description
{"type": "object", "properties": {"analysis_result": {...}}}    // JSON schema
[{"name": "analysis_result", "required": true}]                 // records
```

Wrapper keys (`fields`, `required`, `properties`, `items`, …) are treated as
containers and never mistaken for a field name. Where no declaration exists, the
pipeline writes the full result under `results` and records
`contract.declared = false`; it does not invent a contract.

`contract` in `result.json` reports the discovery:

| key | meaning |
|-----|---------|
| `declared` | whether a declaration was found |
| `declarations[]` | each hit: `found_at`, `shape`, `fields` |
| `fields[]` | the required field names, de-duplicated, in declaration order |
| `field_map` | per field: `key`, `semantic` (which content answered it), `aliases_written`, `collided_with_canonical_key` |
| `filled_fields` / `filled_aliases` | what was written |
| `fallback_used` | fields whose name carried no recognisable meaning and received the generic results block |
| `coverage` | `"6/6 declared fields filled"` |

Every declared field is written **both at the top level and inside `results`**, so
a checker may look it up at either path. A field name that would collide with a
canonical key (for example a contract asking for `figures`, which is already
canonical) is not written twice; `collided_with_canonical_key` records it and the
canonical key already holds the right content.

### Semantic routing

| field name contains | receives |
|---------------------|----------|
| figure, chart, plot, image, visuali[sz]ation | `figures[]` |
| clean, cleaned, prepared, tidy | `cleaning` (rules + ledger + missing + coercion + outliers) |
| result, analysis, main_result, findings | `results` (everything computed) |
| test, statistic, inference, hypothesis, p_value, anova, comparison | `results.group_comparison` + `results.posthoc` + the correction |
| descriptive, summary_stats, profile, distribution | `results.descriptives` |
| correlation, association, relationship | `results.correlation` |
| regression, model, coefficient, predict | `results.regression` |
| query, sql, database | the executed query and its result |
| code, script, notebook | `code/analyze.py` and its sha256 |
| log, trace, journal, evidence, provenance, source, hash | `evidence` |
| rule, policy, criteria, threshold | `rules` |
| uncertainty, limitation, caveat, risk | `uncertainty[]` |
| status, state, outcome | the status string |
| report, markdown, narrative, writeup, summary | `report.md` and the summary |
| qa, quality, check, validation, verification | `qa_checks[]` |
| table, csv, dataframe | the `tables/` directory listing |
| *(anything else)* | the full `results` block, and the name is listed in `fallback_used` |

## 2. Top-level schema

| field | type | content |
|-------|------|---------|
| `schema` | string | `multistep-analysis/result-1` |
| `pipeline_version` | string | version of `analyze.py` that produced the file |
| `case_id` | string | from the case file; never omitted, `unknown` if the case names none |
| `status` | string | `ok` · `partial` · `failed` |
| `status_reason` | string | why, when not `ok`; empty string only when `ok` |
| `generated_at` | string | UTC ISO-8601 |
| `summary` | object | small digest: row counts, duplicates removed, group column, per-variable p, strongest correlation, figure count, contract coverage |
| `plan` | object | `steps[]` of `{step, why}` — which analysis ran and why, derived from the request text |
| `input` | object | the dataset as resolved: `source`, `kind`, `encoding`, `query`, `table`, `candidates_tried` |
| `dataset` | object | `rows_in`, `rows_used`, `columns`, `column_kinds`, `numeric_columns`, `categorical_columns`, `header_map` |
| `cleaning` | object | `rules`, `ledger[]`, `rows_in`, `rows_out`, `missing[]`, `coercion[]`, `outliers{}` |
| `results` | object | `descriptives`, `group_comparison`, `posthoc`, `correlation`, `categorical_association`, `regression`, `query` |
| `figures` | array | one object per chart: `path`, `kind`, `variable` (or `variables`), `group_column`, `caption`, optional `subtitle`, `svg_valid`, `svg_elements`, `svg_labels`, `readable`, `png` when matplotlib exists; also listed in `figures/index.json` |
| `artifacts` | object | relative paths of `report`, `tables[]`, `figures[]`, `code` |
| `evidence` | object | `files`, `input_sha256`, `script_sha256`, and the evidence file paths |
| `sources` | array | provenance records for the input and the task statement |
| `uncertainty` | array | strings; each a specific reason a number may not mean what it seems |
| `limitations` | array | strings; the standing boundaries of the method |
| `qa_checks` | array | `{check, status, detail}` with status `pass` · `warn` · `fail` · `n/a` |
| `change_log` | array | versions and the notes that go with them |
| `findings` | array | one `{kind, statement, evidence}` per checkable result; `evidence` names the field the sentence was generated from |
| `contract` | object | as in §1 |
| *(declared fields)* | any | one entry per contract field, aliased at the top level |

## 3. Field dictionary — `cleaning`

| field | meaning |
|-------|---------|
| `rules.deduplicate` | whether exact-duplicate removal ran |
| `rules.missing_policy` | `report_only` (default, no imputation) · `drop_rows` (explicit only) |
| `rules.outlier_method` | `IQR(1.5)` and `modified z(3.5)`, flag only |
| `rules.group_test_policy` | parametric when normality is not rejected, rank-based otherwise |
| `rules.multiple_comparison` | `Holm-Bonferroni` |
| `rules.alpha` | `0.05` |
| `ledger[]` | one entry per step: `step`, `rows_before`, `rows_after`, `rows_removed`, `rule`, and the identifiers touched |
| `missing[]` | `{column, missing, percent}` — counted, never filled |
| `coercion[]` | `{column, type, present, parsed_numeric, coerced_to_null, reasons{}, missing, written_missing_markers}`. A text column reports `coerced_to_null: 0` with a note: it was never numeric, so nothing was coerced |
| `outliers{col}` | `{assessed, q1, q3, iqr, lower_bound, upper_bound, mad, iqr_flag_count, modified_z_flag_count, flag_count_union, percent_flagged, action, sample_rows[]}` |

## 4. Field dictionary — `results`

### `descriptives{column}`
`n, missing, mean, sd, min, q1, median, q3, max, iqr, cv, skew, kurtosis`.
`mean_ci95` is the 95% confidence interval for the mean from the t distribution
(`mean ± t(0.975, n−1)·sd/√n`), null when n < 2 or sd = 0.
Quantiles use R type 7 (the numpy default). `skew` and `kurtosis` are the
bias-corrected sample estimators (G1, G2, as `scipy.stats.skew/kurtosis` with
`bias=False`); `kurtosis` is excess kurtosis, so a normal sample sits near 0.

### `group_comparison`
| key | meaning |
|-----|---------|
| `ok` | a comparison was possible |
| `group_column`, `levels[]`, `group_sizes{}`, `group_reason` | what was compared and why that column |
| `variables{col}` | per numeric column: `n_by_group`, `group_descriptives`, `assumption_normality` (per-group Jarque–Bera + `all_normal_at_0.05`), `assumption_variance` (Levene/Brown–Forsythe), `test` |
| `variables{col}.test` | `test`, `statistic`, `df`/`df1`+`df2`, `p_value`, effect size (`eta_squared` / `epsilon_squared` / `cohens_d` / `rank_biserial`), `why` (the sentence that chose this test), `parametric_anova_for_reference` |
| `multiple_comparison` | `method`, `raw_p{}`, `adjusted_p{}`, `note` |

### `posthoc`
`groups[]`, `correction`, `comparisons{col}[]`. Each comparison is
`{pair, test, family, statistic, df, diff, diff_ci95, p_value, p_adjusted_holm}` plus
the effect size of that family. `diff` is the mean difference (a − b) and
`diff_ci95` its Welch confidence interval; both are present on the mean-based
branch only. `family` is `rank` after a rank-based omnibus test and `mean` after a
mean-based one — the same family as the test it follows. A pair where both groups
are constant is reported as `test: "not assessable"` with a `reason`, not as a
missing value.

### `correlation`
`ok`, `columns[]`, `matrix{}`, `pairs[]`, `strongest[]`, `excluded[]`, `note`.
Each pair carries `pearson_r/p`, `spearman_rho/p`, `n`, `pearson_p_holm`,
`significant_after_correction`. Zero-variance columns are listed in `excluded`.

### `categorical_association`
`ok`, `pairs[]`, `correction`, `note`. Each pair is
`{x, y, n, chi2, df, p_value, p_adjusted_holm, cramers_v, min_expected,
expected_lt5, significant_after_correction}`. `expected_lt5` marks a pair whose
smallest expected cell count is under 5, where the asymptotic p is unreliable;
the value is reported rather than silently suppressed.

### `regression`
`ok`, `target`, `target_reason`, `predictors[]`, `n`, `r2`, `adj_r2`, `f`, `f_p`,
`df_resid`, `coefficients[]` (`term, estimate, std_error, t, p`), `diagnostics`,
`note`.

`diagnostics` = `{assessed, residual_normality (Jarque-Bera), heteroscedasticity
(Breusch-Pagan chi-square), durbin_watson, durbin_watson_note, vif{}, max_vif,
collinear_predictors[]}`. VIF is computed from auxiliary regressions; a predictor
that is exactly explained by the others is `null` (infinite), not a large number.
Durbin-Watson describes the row sequence and means something only when rows are in
time or run order.

When the design is singular or there are too few complete rows it returns
`ok: false` with `reason` — it never reports a fabricated R².

### `query`
The SQL that ran and its row count, when the source was a database.

## 5. Field dictionary — `qa_checks`

| check | passes when |
|-------|-------------|
| `case_readable` | `case.json` parsed |
| `columns_distinct` | no duplicate column names after normalisation |
| `numeric_columns_present` | at least one numeric column |
| `rows_used_positive` | at least one row survived cleaning |
| `figures_generated` | at least one figure |
| `figures_parse_and_carry_data` | every SVG parses as XML and carries data marks plus labels |
| `report_numbers_from_results` | the report was rendered from the results dict |
| `multiple_comparison_applied` | Holm was applied to the tests that ran |
| `contract_fields_filled` | every declared field was filled (`warn` if any used the generic fallback) |
| `no_silent_imputation` | no value was imputed |
| `cross_check_with_scipy` | whether scipy was available to cross-check, and the deviation when it was |

## 6. Evidence files

| file | content |
|------|---------|
| `evidence/cleaning_ledger.json` | the ledger array, verbatim |
| `evidence/rules.json` | the decision rules actually used |
| `evidence/plan.json` | steps and the phrases that triggered them |
| `evidence/qa_checks.json` | the checks in §5 |
| `evidence/scipy_crosscheck.json` | `available`, `checks[]`, `max_abs_delta`, `max_p_delta` |
| `evidence/run_manifest.json` | `input_sha256`, `script_sha256`, every output with its size and sha256, duration, Python and platform |
| `evidence/run.log` | timestamped load/plan/figure lines |
| `code/analyze.py` | a byte copy of the script that ran |

## 7. Determinism

Two runs on the same input produce byte-identical `result.json` after removing
`generated_at`, `evidence` and the `change_log[].at` timestamps; figures are
byte-identical. `selftest.py` asserts both. No randomness is used anywhere in the
pipeline; there is no seeded sampling either, so nothing to leak between runs.
