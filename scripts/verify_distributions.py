# -*- coding: utf-8 -*-
"""Known-value validation of the pure-Python distribution functions.

Every expectation below is a published critical value (standard statistical
tables), so this file fails loudly if a continued fraction is transcribed wrong.
Run: python scripts/verify_distributions.py
"""
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyze import (  # noqa: E402
    t_cdf, t_sf2, t_quantile, f_sf, chi2_sf, norm_cdf, betainc, quantile,
    welch_t, welch_anova, anova, kruskal, mann_whitney, holm, spearman,
    pearson, rankdata, describe,
)

CASES = []


def check(name, got, want, tol):
    CASES.append((name, got, want, tol, got is not None and abs(got - want) <= tol))


# --- normal ---------------------------------------------------------------
check("norm_cdf(0)", norm_cdf(0.0), 0.5, 1e-12)
check("norm_cdf(1.959964)", norm_cdf(1.959964), 0.975, 5e-7)
check("norm_cdf(2.575829)", norm_cdf(2.575829), 0.995, 5e-7)
check("norm_cdf(-1.644854)", norm_cdf(-1.644854), 0.05, 5e-7)

# --- t: published critical values at full precision ----------------------
# A table printed to three decimals carries ~4e-5 of error in the probability,
# so the expectations below use the unrounded critical values.
check("t_cdf(2.228138852,10)", t_cdf(2.228138852, 10), 0.975, 1e-8)
check("t_cdf(4.032142984,5)", t_cdf(4.032142984, 5), 0.995, 1e-8)
check("t_cdf(12.70620474,1)", t_cdf(12.70620474, 1), 0.975, 1e-8)
check("t_cdf(1.812461123,10)", t_cdf(1.812461123, 10), 0.95, 1e-8)
check("t_cdf(2.776445105,4)", t_cdf(2.776445105, 4), 0.975, 1e-8)
check("t_sf2(1.959964,1e6)", t_sf2(1.959964, 1000000), 0.05, 1e-5)
check("t_sf2(0,10)", t_sf2(0.0, 10), 1.0, 1e-12)
# inverse CDF used for the confidence intervals
check("t_quantile(0.975,10)", t_quantile(0.975, 10), 2.228138852, 1e-6)
check("t_quantile(0.975,1)", t_quantile(0.975, 1), 12.70620474, 1e-5)
check("t_quantile(0.95,10)", t_quantile(0.95, 10), 1.812461123, 1e-6)
check("t_quantile(0.5,5)", t_quantile(0.5, 5), 0.0, 1e-12)
check("t_quantile(t_cdf round trip)", t_cdf(t_quantile(0.975, 7), 7), 0.975, 1e-9)

# --- F ------------------------------------------------------------------
check("f_sf(3.098391212,3,20)", f_sf(3.098391212, 3, 20), 0.05, 1e-7)
check("f_sf(4.102821015,2,10)", f_sf(4.102821015, 2, 10), 0.05, 1e-7)
check("f_sf(161.4476388,1,1)", f_sf(161.4476388, 1, 1), 0.05, 1e-6)
check("f_sf(19.0,1,20)", f_sf(19.0, 1, 20), 0.000302, 3e-6)

# --- chi-square ----------------------------------------------------------
check("chi2_sf(3.841458821,1)", chi2_sf(3.841458821, 1), 0.05, 1e-8)
check("chi2_sf(5.991464547,2)", chi2_sf(5.991464547, 2), 0.05, 1e-8)
check("chi2_sf(11.07049769,5)", chi2_sf(11.07049769, 5), 0.05, 1e-8)
check("chi2_sf(0.102586589,2)", chi2_sf(0.102586589, 2), 0.95, 1e-8)

# --- identities: these must hold exactly, with no reference table -------
# Welch ANOVA on two groups is the square of Welch's t, by construction.
_a = [5.1, 4.9, 4.7, 4.6, 5.0, 5.4, 4.6, 5.0, 4.4, 4.9]
_b = [7.0, 6.4, 6.9, 5.5, 6.5, 5.7, 6.3, 4.9, 6.6, 5.2]
_wt = welch_t(_a, _b)
_wa = welch_anova([_a, _b])
check("welch_anova F == welch_t^2", _wa["statistic"], _wt["statistic"] ** 2, 1e-9)
check("welch_anova p == welch_t p", _wa["p_value"], _wt["p_value"], 1e-9)

# One-way ANOVA on two equal-variance groups is the pooled t squared.
_pooled_var = ((len(_a) - 1) * statistics.variance(_a)
               + (len(_b) - 1) * statistics.variance(_b)) / (len(_a) + len(_b) - 2)
_t_pooled = (sum(_a) / len(_a) - sum(_b) / len(_b)) / (
    (_pooled_var * (1.0 / len(_a) + 1.0 / len(_b))) ** 0.5)
check("anova F == pooled t^2", anova([_a, _b])["statistic"], _t_pooled ** 2, 1e-9)

# Spearman is invariant under a monotone transform.
check("spearman(x, x^3) == 1", spearman(_a, [v ** 3 for v in _a])["rho"], 1.0, 1e-12)
# Pearson is exactly 1 for an affine transform.
check("pearson(x, 2x+3) == 1", pearson(_a, [2 * v + 3 for v in _a])["r"], 1.0, 1e-12)
# Kendall-free identity: rankdata returns 1..n for distinct values.
check("rankdata min", min(rankdata(_a)), 1.0, 1e-12)
check("rankdata max", max(rankdata(_a)), float(len(_a)), 1e-12)

# Holm-Bonferroni on a hand-computed example: p=[.01,.04,.03] -> [.03,.06,.06]
_holm = holm([0.01, 0.04, 0.03])
check("holm[0]", _holm[0], 0.03, 1e-12)
check("holm[1]", _holm[1], 0.06, 1e-12)
check("holm[2]", _holm[2], 0.06, 1e-12)

# Bias-corrected moments, checked against the independent textbook formula
# (normalised by the sample standard deviation rather than the biased m2).
_sample = [1.0, 2.0, 3.0, 4.0, 10.0]
_n = len(_sample)
_m = sum(_sample) / _n
_s = statistics.stdev(_sample)
_g1_ref = (_n / ((_n - 1) * (_n - 2))) * sum((((v - _m) / _s) ** 3) for v in _sample)
_g2_ref = ((_n * (_n + 1)) / ((_n - 1) * (_n - 2) * (_n - 3))) * sum(
    (((v - _m) / _s) ** 4) for v in _sample) - (3 * (_n - 1) ** 2) / ((_n - 2) * (_n - 3))
_d = describe(_sample)
check("skew vs textbook formula", _d["skew"], _g1_ref, 1e-10)
check("kurtosis vs textbook formula", _d["kurtosis"], _g2_ref, 1e-10)
# A perfectly symmetric sample must have zero skew, and a flat one negative
# excess kurtosis: a sign or scaling slip in the moment code shows up here.
check("skew symmetric", describe([1.0, 2.0, 3.0, 4.0, 5.0])["skew"], 0.0, 1e-12)
check("kurtosis uniform-ish", describe([1.0, 2.0, 3.0, 4.0, 5.0])["kurtosis"] < 0, True, 0)

# --- incomplete beta identity ------------------------------------------
check("betainc(2,3,0.5)", betainc(2, 3, 0.5), 0.6875, 1e-9)

# --- quantile (R type 7) ------------------------------------------------
check("quantile(1..10,0.25)", quantile(list(range(1, 11)), 0.25), 3.25, 1e-12)
check("quantile(1..10,0.5)", quantile(list(range(1, 11)), 0.5), 5.5, 1e-12)


def main():
    width = max(len(c[0]) for c in CASES)
    failed = 0
    for name, got, want, tol, ok in CASES:
        status = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print("%-4s %-*s got=%-14.10g want=%-14.10g tol=%g"
              % (status, width, name, got if got is not None else float("nan"), want, tol))
    print("\n%d/%d checks passed" % (len(CASES) - failed, len(CASES)))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
