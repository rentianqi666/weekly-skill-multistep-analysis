# Limitations, and what the numbers do not support

These are not hedges. Each one is a way this pipeline can be right about its
arithmetic and still give a scientist an answer that does not hold up.

## 1. Column roles are inferred

The group column and the response are chosen by name in the request text, then by
semantic token (`class`, `species`, `group`, `strength`, `target`, …), then by
structure. When the case is silent, that is a guess, and every test downstream
depends on it.

The pipeline records `group_reason` and `target_reason` next to the result. **Read
them before quoting a p-value.** If the intended grouping is different, the
comparison is different, and no amount of correctly computed arithmetic fixes
that.

## 2. Normality screening is weak at small n

Jarque–Bera needs a reasonable sample to have power. Below 8 values per group the
check is skipped and a rank-based test is used; between 8 and roughly 30 the
screen can fail to detect a real departure (so a t-test is chosen when a rank test
would be safer) or flag an ordinary sample (so a rank test is chosen when a t-test
would have been more powerful).

This is a genuine trade, not a bug, but it means: for small groups, treat "Welch
ANOVA" as "a mean-based test whose assumption was not contradicted", not as "the
data are normal".

## 3. Independence is assumed, never checked

Nothing in a table says whether rows are repeated measures on the same specimen,
clustered by batch, or a time series. The tests assume independent observations.
If the design is paired, blocked or longitudinal, a repeated-measures model is
needed and this pipeline will silently give the wrong standard errors.

A `sample_id`-like column and a `batch`-like column are a hint that the design may
not be independent. The pipeline reports them as categorical columns; it does not
act on them.

## 4. Outliers are flagged, not removed

IQR × 1.5 and modified z > 3.5 are reported with their bounds, and the values stay
in every mean and test. That is deliberate — removing points changes conclusions
and must be a human decision — but it means a single transcription error can move
the mean of a small group.

The flag counts per column are the place to look.

## 5. No imputation

Missing values are counted and left in place. Tests and the regression therefore
use complete cases only, and each test's `n` reflects that. If missingness is
systematic (for example, high values were never recorded), complete-case analysis
is biased and the result cannot show it.

## 6. Correlation is marginal

Correlations are pairwise, Holm-corrected, but not partial. Two variables can
correlate at r = 0.8 purely because both follow a third variable — in a mixture
table, `cement` and `water` often move together with the mixture family. No claim
about a pair survives unless the design controls for the others.

## 7. Regression is in-sample OLS on complete cases

Residual normality (Jarque-Bera), constant variance (Breusch-Pagan), VIF per
predictor and Durbin-Watson are reported beside the fit as **screening checks** —
they can point at a problem, they do not prove the model is right, and they are
not a validation of the causal structure. There is no penalty, no train/test
split, and no influence or leverage diagnostic. The reported R² is an in-sample
fit and **is not a predictive-accuracy claim**. Collinear predictors (very common
in mixtures that sum to a constant) inflate the standard errors; VIF above 10 is
listed in `collinear_predictors`, the singular case is reported, the merely
ill-conditioned one is only visible through the VIF.

## 8. Multiple testing is corrected within the run, not across studies

Holm across the variables in this case is not the same as correcting across every
analysis a research group runs. The adjusted p means "within this output", nothing
more.

## 9. Statistical significance is not scientific significance

With enough rows, trivial differences produce p < 0.001. The effect size is
reported alongside every test precisely so that the two can be told apart; a
decision column that says "difference supported" means the data are inconsistent
with no difference, not that the difference matters.

## 10. The figures are drawn from the cleaned table

Every chart uses the same rows as the tables. That is what makes the numbers and
the picture reconcile — but it also means a chart inherits every cleaning
decision. The histogram of a column with 20 % missing values shows the 80 % that
remain, and the missing share is in the report, not in the chart.

## 11. What is out of scope

Multi-table joins beyond the single query a case supplies, mixed-effects and
repeated-measures models, survival analysis, time-series decomposition, causal
inference, and image or signal data. The pipeline says so rather than guessing:
those cases usually arrive as `status: partial` with a reason, or as a plain
descriptive profile with `uncertainty` entries.
