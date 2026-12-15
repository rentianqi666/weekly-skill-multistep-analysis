# Methods: what is computed, why that test, and what happens when an assumption fails

Every choice below is made by the code, recorded in the output, and testable with
`python scripts/verify_distributions.py`.

## 1. Type inference

A column is **numeric** when at least 80 % of its present cells parse as a
number. Missing markers (`NA`, `n/a`, `null`, `none`, `-`, `?`, ``, `.`) are
normalised to null *before* that ratio is computed, so a numeric column with a
quarter of its cells blank stays numeric instead of being demoted to a category.
A column is **categorical** when it has at most `max(20, 50 % of present cells)`
distinct values; otherwise it is **text**.

Both decisions are written to `dataset.column_kinds`, and the arithmetic behind
them to `cleaning.coercion`.

## 2. Cleaning

| rule | default | recorded as |
|------|---------|-------------|
| duplicate rows | removed, first kept | `drop_exact_duplicates` with the dropped row indexes |
| missing values | counted, **not** imputed | `missing_audit` with the per-column counts |
| unparsable numeric cells | set to null, **with the reason and the count** | `type_coercion` |
| outliers | flagged by IQR × 1.5 and modified z > 3.5, values kept | `outliers{col}` with the bounds |
| zero-variance columns | kept for description, dropped from correlations | `correlation.excluded` |

The default is `report_only` for missing data because imputing a value changes
every downstream statistic while leaving no trace in the output. A case may opt
into `drop_rows` by setting `rules.missing_policy`, and then the ledger shows how
many rows that cost.

## 3. Group comparison

**Test selection** — a single rule, applied per variable:

```
normality per group (Jarque-Bera)
  ├─ not assessable (n < 8 in a group)  → rank-based
  ├─ rejected at α = 0.05               → rank-based
  └─ not rejected                       → mean-based, Welch form
2 groups         3+ groups
Mann-Whitney U   Kruskal-Wallis
Welch t          Welch ANOVA
```

Welch is used unconditionally on the parametric branch. With unequal variances
and unequal group sizes, the pooled-variance t / ANOVA can be badly anti-
conservative; Welch costs almost nothing when variances *are* equal, so it needs no
separate gate. Levene's test is still reported (Brown–Forsythe, median-centred)
so a reader can see the variance situation, and a plain one-way ANOVA is included
as `parametric_anova_for_reference` for comparison.

**Why Jarque–Bera**: it needs only the first four moments, so it can be
implemented exactly in the standard library, and it is consistent against the
skew and heavy-tail departures that actually break a t-test. Its weakness is
power at small n, which is stated in every result rather than hidden: below 8
values the test is skipped and the rank-based branch is taken with a recorded
note.

**Effect sizes** — always reported, because a p-value says nothing about size:
η² (SS_between/SS_total) for ANOVA, ε² = (H − k + 1)/(n − k) for
Kruskal–Wallis, Cohen's d with the pooled SD for Welch t, rank-biserial
r = 1 − 2U/(n₁n₂) for Mann–Whitney.

**Post-hoc** — every pair of levels, in the *same family* as the omnibus test:
Mann–Whitney after Kruskal–Wallis, Welch t after Welch ANOVA. Mixing families
would put two sets of assumptions in one table. A pair where both groups are
constant is reported as `not assessable` with a reason, because no rank or mean
difference is defined.

**Multiple comparisons** — Holm–Bonferroni step-down, applied twice and
separately: across the per-variable omnibus tests, and across all post-hoc pairs
within a variable. Both raw and adjusted p are written. The decision column uses
the adjusted p.

## 4. Correlation

Pearson with the exact t approximation `t = r·√((n−2)/(1−r²))`, plus Spearman on
average ranks for monotone-but-not-linear cases. Holm-corrected across all pairs.
A constant column is excluded (r is undefined). Correlations are marginal, not
partial, and the result says so.

## 5. Regression

OLS on complete cases, with an intercept, via normal equations solved by
Gauss–Jordan elimination with partial pivoting. Reported: coefficients, standard
errors from the inverse of X'X, t, p, R², adjusted R², the overall F and its p, the
residual degrees of freedom.

Guards: a singular design returns `ok: false, reason: "singular design matrix"`; a
constant response returns `ok: false, reason: "constant response, R2 undefined"`;
too few complete rows returns the count. It does not report an R² it cannot
compute. Residual diagnostics and VIF are out of scope for this version and are
reported as screening checks: residual normality (Jarque-Bera on the residuals),
constant variance (Breusch-Pagan: squared residuals on the design, n·R² ~ χ²(k)),
VIF per predictor from auxiliary regressions (a predictor explained exactly by the
others is reported as `null`, i.e. infinite), and Durbin-Watson on the row order.
They are checks, not proof of a correct model — see `LIMITATIONS.md`.

Also reported: `categorical_association`, a chi-square test of independence for
every pair of categorical columns with Cramér's V as effect size and Holm
correction. `expected_lt5` marks a pair with an expected cell count under 5,
where the asymptotic p is unreliable; the pair is reported with that warning
rather than dropped.

## 6. Numbers

**Quantiles** — R type 7 (linear interpolation on `(n−1)q`), the numpy and R
default, so a reviewer's own check reproduces the same values.

**Moments** — `describe()` reports G1 and G2, the bias-corrected estimators,
computed from the *biased* central moments m₂…m₄. Using the sample SD (dividing by
n−1) in the denominator instead shrinks kurtosis and makes an ordinary symmetric
sample look flat; that bug is exactly what sent every group through a rank test in
an early build of this skill, and it is now checked by identity against the
textbook formula in `verify_distributions.py`.

**Distributions** — incomplete beta and incomplete gamma by continued fraction
(Numerical Recipes `betacf`, `gser`, `gcf`), from which the t, F and χ² tails
follow. Validated against unrounded critical values at 1e-8.

**Display** — a p-value that underflows is printed as `<1e-16` rather than `0`,
because a finite sample cannot establish a probability of exactly zero. The
numeric field keeps the computed float.

## 7. Charts

Six chart kinds are possible, all written as SVG with no dependency:

| figure | when |
|--------|------|
| histogram | first three numeric columns |
| box plot | the response by the group column, when a group comparison ran |
| scatter + least-squares line | the strongest correlation |
| correlation heatmap | 2–12 non-constant numeric columns |

The box plot shows the variable the case cares about: the identified response if
there is one, otherwise the variable with the smallest group p — not an arbitrary
first column.

The SVGs carry their presentation as inline attributes as well as in a `<style>`
block, because a `<line>` defaults to `stroke: none` and a viewer that ignores CSS
would show empty axes. Each figure is re-parsed after writing and its data marks
counted (`figures[].svg_valid`, `svg_elements`, `readable`); a chart that
degraded to an empty canvas fails the QA check instead of being counted as
delivered.

When matplotlib is importable, a PNG of the same data is written next to the SVG
and recorded as `figures[].png`.

## 8. Cross-checking against scipy

If scipy imports, the pipeline recomputes the headline test and the strongest
correlation with scipy and writes `evidence/scipy_crosscheck.json` with the
absolute deviations. scipy is never required: when it is absent the file records
`available: false` and the reason, which is an honest statement rather than a
silent pass.
