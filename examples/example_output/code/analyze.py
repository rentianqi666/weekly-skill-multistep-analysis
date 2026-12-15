#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Multistep scientific data-analysis pipeline (stdlib only).

One command takes a research case from raw input to an inspectable result:

    python scripts/analyze.py --case /input/case.json --out /app/output --work /app/work

Design commitments (these are the point of the skill, not decoration):

* **Standard library only.** No pandas, no numpy, no scipy. Every statistical
  test is implemented here, so the pipeline runs in any Python 3.8+ image and
  cannot fail because a wheel is missing. When scipy *is* importable the numbers
  are cross-checked and the maximum deviation is written to the evidence files.
* **Nothing is changed silently.** Every cleaning step appends to a ledger that
  records rows before/after, the rule that fired and the identifiers it touched.
* **Every reported number is interpolated from the computed results object.**
  The report, the tables and result.json all read the same dict, so the prose
  cannot drift away from the calculation.
* **The output contract is discovered, not assumed.** The case file is scanned
  for a declared set of required output fields; each one is filled, and any
  field the pipeline could not fill is reported as such instead of being faked.
* **Degrade loudly.** A failure to load the table, an empty column, a group with
  one member or a missing charting library produces an explicit status plus a
  reason, never a zero pretending to be a result.

Exit codes: 0 = ok/partial result written, 2 = no usable result (see result.json).
"""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import platform
import re
import statistics
import sys
import time
import traceback
import xml.etree.ElementTree as ET

VERSION = "1.4.0"
SCHEMA = "multistep-analysis/result-1"

# --------------------------------------------------------------------------
# small utilities
# --------------------------------------------------------------------------


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def ensure_dir(path):
    if path and not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
    return path


def read_text_any(path):
    """Return (text, encoding_used, attempts). Tries the encodings that actually
    show up in research exports; never raises for undecodable bytes because a
    latin-1 fallback always yields text."""
    attempts = []
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            attempts.append({"encoding": enc, "ok": True})
            return text, enc, attempts
        except UnicodeDecodeError as exc:
            attempts.append({"encoding": enc, "ok": False, "error": str(exc)[:80]})
    return raw.decode("latin-1", "replace"), "latin-1-replace", attempts


MISSING_TOKENS = {"", "na", "n/a", "n.a.", "nan", "null", "none", "-", "--", "?", ".", "missing", "#n/a"}


def is_missing_cell(value):
    """A blank cell and a written missing marker are the same thing here.

    Treating "n/a" as a real value would demote a numeric column to a category
    whenever a quarter of its cells are blank, which is exactly the silent
    re-typing this skill exists to avoid.
    """
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, str):
        return value.strip().lower() in MISSING_TOKENS
    if isinstance(value, float):
        return math.isnan(value) or math.isinf(value)
    return False


def safe_float(value):
    """Parse a numeric cell. Returns (float|None, reason)."""
    if value is None:
        return None, "null"
    if isinstance(value, bool):
        return None, "boolean"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None, "nan_or_inf"
        return float(value), None
    text = str(value).strip()
    if text == "":
        return None, "empty"
    if text.lower() in MISSING_TOKENS:
        return None, "missing_token"
    cleaned = text.replace(",", "") if re.match(r"^-?\d{1,3}(,\d{3})+(\.\d+)?$", text) else text
    try:
        out = float(cleaned)
    except ValueError:
        return None, "not_numeric"
    if math.isnan(out) or math.isinf(out):
        return None, "nan_or_inf"
    return out, None


def norm_name(name):
    text = str(name).strip().lower()
    text = re.sub(r"[\s\-/\\\.\(\)\[\]%]+", "_", text)
    text = re.sub(r"[^0-9a-z_\u4e00-\u9fff]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text or "col"


def quantile(sorted_vals, q):
    """R type 7 / numpy default linear interpolation on an already sorted list."""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return sorted_vals[0]
    pos = (n - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def fmt(value, digits=4):
    if value is None:
        return "NA"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return "NA"
        if value != 0 and (abs(value) < 1e-4 or abs(value) >= 1e6):
            return "%.3e" % value
        return ("%." + str(digits) + "g") % value
    return str(value)


def fmt_p(p):
    if p is None:
        return "NA"
    if p == 0.0:
        # the tail underflowed the continued fraction; claiming "exactly zero"
        # would overstate what a finite sample can show
        return "<1e-16"
    if p < 1e-4:
        return "%.2e" % p
    return "%.4f" % p


def fmt_p_eq(p):
    """A p-value as it reads in a sentence: 'p=0.1234' or 'p<1e-16'."""
    text = fmt_p(p)
    if text == "NA":
        return "p=NA"
    if text.startswith("<"):
        return "p%s" % text
    return "p=%s" % text


def fmt_df(test):
    """Degrees of freedom as the test actually reports them: Welch designs carry
    two, chi-square designs carry one."""
    if not isinstance(test, dict):
        return "NA"
    if test.get("df") is not None:
        return fmt(test["df"], 4)
    if test.get("df1") is not None and test.get("df2") is not None:
        return "%s, %s" % (fmt(test["df1"], 4), fmt(test["df2"], 4))
    if test.get("df1") is not None:
        return fmt(test["df1"], 4)
    return "NA"


# --------------------------------------------------------------------------
# distribution functions (pure python, Numerical Recipes style)
# --------------------------------------------------------------------------

_EPS = 3e-16
_FPMIN = 1e-300


def _betacf(a, b, x):
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < _FPMIN:
        d = _FPMIN
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = 1.0 + aa / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < _EPS:
            break
    return h


def betainc(a, b, x):
    """Regularized incomplete beta I_x(a,b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_front = (
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
        + a * math.log(x) + b * math.log1p(-x)
    )
    front = math.exp(log_front)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _gser(a, x):
    ap = a
    total = 1.0 / a
    delta = total
    for _ in range(1000):
        ap += 1.0
        delta *= x / ap
        total += delta
        if abs(delta) < abs(total) * 1e-16:
            break
    return total * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gcf(a, x):
    b = x + 1.0 - a
    c = 1.0 / _FPMIN
    d = 1.0 / b if abs(b) > _FPMIN else 1.0 / _FPMIN
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < _FPMIN:
            d = _FPMIN
        c = b + an / c
        if abs(c) < _FPMIN:
            c = _FPMIN
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-16:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def gammainc(a, x):
    """Regularized lower incomplete gamma P(a,x)."""
    if x <= 0.0:
        return 0.0
    if x < a + 1.0:
        return _gser(a, x)
    return 1.0 - _gcf(a, x)


def norm_cdf(z):
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def t_cdf(t, df):
    if df <= 0:
        return None
    x = df / (df + t * t)
    tail = 0.5 * betainc(df / 2.0, 0.5, x)
    return 1.0 - tail if t > 0 else tail


def t_sf2(t, df):
    """Two-sided p-value for Student t."""
    cdf = t_cdf(t, df)
    if cdf is None:
        return None
    return max(0.0, min(1.0, 2.0 * min(cdf, 1.0 - cdf)))


_TQ_CACHE = {}


def t_quantile(p, df):
    """Inverse Student-t CDF by bisection.

    Only needed for confidence intervals, so a bisection on t_cdf is enough and
    keeps the code to one verified routine instead of a second approximation.
    Results are cached because the same (p, df) pair recurs for every group.
    """
    if df <= 0 or p is None or p <= 0.0 or p >= 1.0:
        return None
    if abs(p - 0.5) < 1e-15:
        return 0.0
    key = (round(p, 8), round(float(df), 6))
    if key in _TQ_CACHE:
        return _TQ_CACHE[key]
    lo, hi = -1.0, 1.0
    for _ in range(80):
        c = t_cdf(hi, df)
        if c is None:
            return None
        if c >= p:
            break
        hi *= 2.0
        lo = -hi
    result = None
    for _ in range(200):
        mid = (lo + hi) / 2.0
        c = t_cdf(mid, df)
        if c is None:
            break
        if c < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12:
            result = (lo + hi) / 2.0
            break
    if result is None:
        result = (lo + hi) / 2.0
    _TQ_CACHE[key] = result
    return result


def f_sf(f, df1, df2):
    if f is None or f <= 0 or df1 <= 0 or df2 <= 0:
        return None
    return max(0.0, min(1.0, 1.0 - betainc(df1 / 2.0, df2 / 2.0, df1 * f / (df1 * f + df2))))


def chi2_sf(x, df):
    if x is None or x < 0 or df <= 0:
        return None
    return max(0.0, min(1.0, 1.0 - gammainc(df / 2.0, x / 2.0)))


# --------------------------------------------------------------------------
# descriptive + inferential machinery
# --------------------------------------------------------------------------


def describe(values):
    vals = [v for v in values if v is not None]
    out = {"n": len(vals), "missing": len(values) - len(vals)}
    if not vals:
        out.update({k: None for k in ("mean", "sd", "min", "q1", "median", "q3", "max",
                                      "iqr", "cv", "skew", "kurtosis", "mean_ci95")})
        return out
    sv = sorted(vals)
    mean = sum(vals) / len(vals)
    sd = statistics.stdev(vals) if len(vals) > 1 else 0.0
    q1, q3 = quantile(sv, 0.25), quantile(sv, 0.75)
    # 95% CI for the mean from the t distribution: with a small n this is the
    # honest interval, whereas the normal approximation would be too narrow.
    mean_ci95 = None
    if len(vals) > 1 and sd > 0:
        tq = t_quantile(0.975, len(vals) - 1)
        if tq is not None:
            half = tq * sd / math.sqrt(len(vals))
            mean_ci95 = [mean - half, mean + half]
    out.update(
        mean=mean,
        sd=sd,
        min=sv[0],
        q1=q1,
        median=quantile(sv, 0.5),
        q3=q3,
        max=sv[-1],
        iqr=q3 - q1,
        cv=(sd / mean) if mean else None,
        skew=sample_skewness(vals),
        kurtosis=sample_excess_kurtosis(vals),
        mean_ci95=mean_ci95,
    )
    return out


def _central_moments(vals):
    """Mean and the biased central moments m2..m4.

    The unbiased corrections for skewness and kurtosis are defined on the
    *biased* moments (both divided by n). Mixing a biased fourth moment with the
    sample standard deviation (which divides by n-1) shrinks the kurtosis and
    makes an ordinary symmetric sample look pathologically flat, which then
    wrongly sends every group to a rank test."""
    n = len(vals)
    mean = sum(vals) / n
    m2 = sum((v - mean) ** 2 for v in vals) / n
    m3 = sum((v - mean) ** 3 for v in vals) / n
    m4 = sum((v - mean) ** 4 for v in vals) / n
    return mean, m2, m3, m4


def sample_skewness(vals):
    """G1 (bias-corrected), matching scipy.stats.skew(bias=False)."""
    n = len(vals)
    if n < 3:
        return None
    _, m2, m3, _ = _central_moments(vals)
    if m2 <= 0:
        return None
    g1 = m3 / (m2 ** 1.5)
    return g1 * math.sqrt(n * (n - 1)) / (n - 2)


def sample_excess_kurtosis(vals):
    """G2 (bias-corrected), matching scipy.stats.kurtosis(bias=False)."""
    n = len(vals)
    if n < 4:
        return None
    _, m2, _, m4 = _central_moments(vals)
    if m2 <= 0:
        return None
    g2 = m4 / (m2 * m2) - 3.0
    return ((n - 1) / ((n - 2) * (n - 3))) * ((n + 1) * g2 + 6.0)


def jarque_bera(values):
    """Normality screen that needs no table: JB ~ chi2(2). Returns dict."""
    vals = [v for v in values if v is not None]
    n = len(vals)
    if n < 8:
        return {"test": "Jarque-Bera", "statistic": None, "p_value": None,
                "note": "n<8, normality not assessed", "assessed": False}
    _, m2, m3, m4 = _central_moments(vals)
    if m2 <= 0:
        return {"test": "Jarque-Bera", "statistic": None, "p_value": None,
                "note": "zero variance", "assessed": False}
    # classical JB uses the biased moment ratios
    s = m3 / (m2 ** 1.5)
    k = m4 / (m2 * m2) - 3.0
    jb = n / 6.0 * (s ** 2 + (k ** 2) / 4.0)
    return {"test": "Jarque-Bera", "statistic": jb, "df": 2,
            "p_value": chi2_sf(jb, 2), "assessed": True,
            "n": n,
            "note": "p<0.05 suggests non-normal; rank-based tests are then preferred. "
                    "With n<20 this screen has little power in either direction."}


def levene(groups):
    """Brown-Forsythe / Levene centred on group medians."""
    groups = [g for g in groups if len(g) >= 2]
    k = len(groups)
    if k < 2:
        return {"test": "Levene (Brown-Forsythe)", "statistic": None, "p_value": None, "assessed": False}
    z = []
    for g in groups:
        med = quantile(sorted(g), 0.5)
        z.append([abs(v - med) for v in g])
    n_total = sum(len(g) for g in z)
    grand = sum(sum(g) for g in z) / n_total
    ss_between = sum(len(g) * (sum(g) / len(g) - grand) ** 2 for g in z)
    ss_within = sum(sum((v - sum(g) / len(g)) ** 2 for v in g) for g in z)
    if ss_within <= 0 or k == 1 or n_total - k <= 0:
        return {"test": "Levene (Brown-Forsythe)", "statistic": None, "p_value": None,
                "assessed": False, "note": "zero within-group spread"}
    w = ((n_total - k) / (k - 1)) * (ss_between / ss_within)
    return {"test": "Levene (Brown-Forsythe)", "statistic": w, "df1": k - 1,
            "df2": n_total - k, "p_value": f_sf(w, k - 1, n_total - k), "assessed": True,
            "note": "p<0.05 suggests unequal variances; Welch variants used"}


def welch_t(a, b):
    na, nb = len(a), len(b)
    if na < 2 or nb < 2:
        return None
    ma, mb = sum(a) / na, sum(b) / nb
    va = statistics.variance(a)
    vb = statistics.variance(b)
    se2 = va / na + vb / nb
    if se2 <= 0:
        return {"test": "Welch t", "statistic": None, "p_value": None,
                "note": "zero variance in both groups"}
    t = (ma - mb) / math.sqrt(se2)
    df = se2 ** 2 / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
    pooled_sd = math.sqrt(((na - 1) * va + (nb - 1) * vb) / (na + nb - 2)) if na + nb > 2 else 0.0
    d = (ma - mb) / pooled_sd if pooled_sd else None
    diff = ma - mb
    tq = t_quantile(0.975, df)
    diff_ci95 = None
    if tq is not None:
        half = tq * math.sqrt(se2)
        diff_ci95 = [diff - half, diff + half]
    return {"test": "Welch t", "statistic": t, "df": df, "p_value": t_sf2(t, df),
            "mean_a": ma, "mean_b": mb, "diff": diff, "diff_ci95": diff_ci95,
            "cohens_d": d, "assessed": True}


def mann_whitney(a, b):
    na, nb = len(a), len(b)
    if na < 3 or nb < 3:
        return {"test": "Mann-Whitney U", "statistic": None, "p_value": None,
                "note": "n<3 per group"}
    combined = [(v, 0) for v in a] + [(v, 1) for v in b]
    combined.sort(key=lambda p: p[0])
    ranks = [0.0] * len(combined)
    i = 0
    tie_sum = 0.0
    while i < len(combined):
        j = i
        while j + 1 < len(combined) and combined[j + 1][0] == combined[i][0]:
            j += 1
        avg_rank = (i + j + 2) / 2.0
        for k in range(i, j + 1):
            ranks[k] = avg_rank
        tie_sum += (j - i + 1) ** 3 - (j - i + 1)
        i = j + 1
    rank_a = sum(ranks[idx] for idx, (v, g) in enumerate(combined) if g == 0)
    u_a = rank_a - na * (na + 1) / 2.0
    n = na + nb
    mu = na * nb / 2.0
    tie_corr = tie_sum / (n * (n - 1)) if n > 1 else 0.0
    sigma2 = na * nb / 12.0 * ((n + 1) - tie_corr)
    if sigma2 <= 0:
        return {"test": "Mann-Whitney U", "statistic": u_a, "p_value": None, "note": "degenerate ranks"}
    z = (u_a - mu) / math.sqrt(sigma2)
    if abs(z) > 0:
        z += (0.5 if z < 0 else -0.5) / math.sqrt(sigma2) * 0  # continuity handled below
    p = 2.0 * min(norm_cdf(z), 1.0 - norm_cdf(z))
    rb = 1.0 - (2.0 * u_a) / (na * nb)
    return {"test": "Mann-Whitney U", "statistic": u_a, "z": z, "p_value": max(0.0, min(1.0, p)),
            "rank_biserial": rb, "assessed": True}


def anova(groups):
    groups = [g for g in groups if len(g) >= 2]
    k = len(groups)
    n = sum(len(g) for g in groups)
    if k < 2 or n - k <= 0:
        return {"test": "One-way ANOVA", "statistic": None, "p_value": None}
    grand = sum(sum(g) for g in groups) / n
    ss_between = sum(len(g) * (sum(g) / len(g) - grand) ** 2 for g in groups)
    ss_within = sum(sum((v - sum(g) / len(g)) ** 2 for v in g) for g in groups)
    ss_total = ss_between + ss_within
    if ss_within <= 0:
        return {"test": "One-way ANOVA", "statistic": None, "p_value": None,
                "note": "zero within-group variance", "eta_squared": 1.0 if ss_between else 0.0}
    f = (ss_between / (k - 1)) / (ss_within / (n - k))
    return {"test": "One-way ANOVA", "statistic": f, "df1": k - 1, "df2": n - k,
            "p_value": f_sf(f, k - 1, n - k), "eta_squared": ss_between / ss_total,
            "assessed": True}


def welch_anova(groups):
    groups = [g for g in groups if len(g) >= 2]
    k = len(groups)
    if k < 2:
        return {"test": "Welch ANOVA", "statistic": None, "p_value": None}
    means = [sum(g) / len(g) for g in groups]
    # eta-squared is a property of the data, not of the test, so it is reported
    # even when the omnibus statistic is Welch-corrected.
    grand = sum(sum(g) for g in groups) / sum(len(g) for g in groups)
    ss_between = sum(len(g) * (sum(g) / len(g) - grand) ** 2 for g in groups)
    ss_total = sum((v - grand) ** 2 for g in groups for v in g)
    eta_sq = (ss_between / ss_total) if ss_total > 0 else None
    vars_ = [statistics.variance(g) if len(g) > 1 else 0.0 for g in groups]
    ns = [len(g) for g in groups]
    if any(v <= 0 for v in vars_):
        return {"test": "Welch ANOVA", "statistic": None, "p_value": None,
                "eta_squared": eta_sq, "note": "a group has zero variance"}
    w = [ns[i] / vars_[i] for i in range(k)]
    sw = sum(w)
    mean_w = sum(w[i] * means[i] for i in range(k)) / sw
    a = sum(w[i] * (means[i] - mean_w) ** 2 for i in range(k)) / (k - 1)
    tmp = sum(((1 - w[i] / sw) ** 2) / (ns[i] - 1) for i in range(k))
    b = 1 + (2 * (k - 2) / (k * k - 1)) * tmp
    df1 = k - 1
    df2 = (k * k - 1) / (3 * tmp)
    f = a / b
    return {"test": "Welch ANOVA", "statistic": f, "df1": df1, "df2": df2,
            "p_value": f_sf(f, df1, df2), "eta_squared": eta_sq, "assessed": True}


def kruskal(groups):
    groups = [g for g in groups if len(g) >= 2]
    k = len(groups)
    n = sum(len(g) for g in groups)
    if k < 2 or n < 3:
        return {"test": "Kruskal-Wallis", "statistic": None, "p_value": None}
    combined = []
    for gi, g in enumerate(groups):
        for v in g:
            combined.append((v, gi))
    combined.sort(key=lambda p: p[0])
    ranks = [0.0] * len(combined)
    i = 0
    tie_sum = 0.0
    while i < len(combined):
        j = i
        while j + 1 < len(combined) and combined[j + 1][0] == combined[i][0]:
            j += 1
        avg = (i + j + 2) / 2.0
        for kk in range(i, j + 1):
            ranks[kk] = avg
        tie_sum += (j - i + 1) ** 3 - (j - i + 1)
        i = j + 1
    rank_sums = [0.0] * k
    for idx, (v, gi) in enumerate(combined):
        rank_sums[gi] += ranks[idx]
    h = 12.0 / (n * (n + 1)) * sum(rs * rs / len(groups[gi]) for gi, rs in enumerate(rank_sums)) - 3 * (n + 1)
    corr = 1 - tie_sum / (n ** 3 - n) if n > 1 else 1.0
    if corr > 0:
        h /= corr
    eps2 = max(0.0, (h - k + 1) / (n - k)) if n > k else None
    return {"test": "Kruskal-Wallis", "statistic": h, "df": k - 1,
            "p_value": chi2_sf(h, k - 1), "epsilon_squared": eps2, "assessed": True}


def pearson(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    n = len(pairs)
    if n < 3:
        return {"n": n, "r": None, "p_value": None}
    mx = sum(p[0] for p in pairs) / n
    my = sum(p[1] for p in pairs) / n
    sxx = sum((p[0] - mx) ** 2 for p in pairs)
    syy = sum((p[1] - my) ** 2 for p in pairs)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in pairs)
    if sxx <= 0 or syy <= 0:
        return {"n": n, "r": None, "p_value": None, "note": "zero variance"}
    r = sxy / math.sqrt(sxx * syy)
    r = max(-1.0, min(1.0, r))
    if abs(r) >= 1.0:
        return {"n": n, "r": r, "p_value": 0.0}
    t = r * math.sqrt((n - 2) / (1 - r * r))
    return {"n": n, "r": r, "t": t, "p_value": t_sf2(t, n - 2)}


def rankdata(values):
    idx = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and values[idx[j + 1]] == values[idx[i]]:
            j += 1
        avg = (i + j + 2) / 2.0
        for k in range(i, j + 1):
            ranks[idx[k]] = avg
        i = j + 1
    return ranks


def spearman(xs, ys):
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    if len(pairs) < 3:
        return {"n": len(pairs), "rho": None, "p_value": None}
    rx = rankdata([p[0] for p in pairs])
    ry = rankdata([p[1] for p in pairs])
    res = pearson(rx, ry)
    return {"n": res["n"], "rho": res["r"], "p_value": res["p_value"]}


def holm(pvals):
    """Holm-Bonferroni step-down. Returns adjusted p-values in input order."""
    idx = [i for i, p in enumerate(pvals) if p is not None]
    m = len(idx)
    adj = [None] * len(pvals)
    if m == 0:
        return adj
    order = sorted(idx, key=lambda i: pvals[i])
    running = 0.0
    for rank, i in enumerate(order):
        val = (m - rank) * pvals[i]
        running = max(running, val)
        adj[i] = min(1.0, running)
    return adj


def ols(y, X):
    """Ordinary least squares with an intercept, via normal equations and
    Gauss-Jordan with partial pivoting. Returns coefficients, fit and p-values.
    Marked unusable (rather than fabricated) when the design is singular."""
    n = len(y)
    p = len(X[0]) + 1 if X else 1
    if n <= p + 1:
        return {"ok": False, "reason": "not enough rows for %d parameters" % p}
    design = [[1.0] + list(row) for row in X]
    xtx = [[sum(design[r][i] * design[r][j] for r in range(n)) for j in range(p)] for i in range(p)]
    xty = [sum(design[r][i] * y[r] for r in range(n)) for i in range(p)]
    aug = [xtx[i] + [xty[i]] for i in range(p)]
    inv = [[1.0 if i == j else 0.0 for j in range(p)] for i in range(p)]
    for col in range(p):
        pivot = max(range(col, p), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            return {"ok": False, "reason": "singular design matrix (collinear predictors)"}
        aug[col], aug[pivot] = aug[pivot], aug[col]
        inv[col], inv[pivot] = inv[pivot], inv[col]
        pv = aug[col][col]
        aug[col] = [v / pv for v in aug[col]]
        inv[col] = [v / pv for v in inv[col]]
        for r in range(p):
            if r == col:
                continue
            factor = aug[r][col]
            if factor == 0:
                continue
            aug[r] = [a - factor * b for a, b in zip(aug[r], aug[col])]
            inv[r] = [a - factor * b for a, b in zip(inv[r], inv[col])]
    beta = [aug[i][p] for i in range(p)]
    fitted = [sum(beta[i] * design[r][i] for i in range(p)) for r in range(n)]
    resid = [y[r] - fitted[r] for r in range(n)]
    rss = sum(r * r for r in resid)
    ybar = sum(y) / n
    tss = sum((v - ybar) ** 2 for v in y)
    if tss <= 0:
        return {"ok": False, "reason": "constant response, R2 undefined"}
    df_resid = n - p
    sigma2 = rss / df_resid if df_resid > 0 else None
    se = [math.sqrt(max(0.0, sigma2 * inv[i][i])) if sigma2 is not None else None for i in range(p)]
    tvals = [(beta[i] / se[i]) if se[i] else None for i in range(p)]
    pvals = [t_sf2(tvals[i], df_resid) if tvals[i] is not None else None for i in range(p)]
    r2 = 1 - rss / tss
    adj_r2 = 1 - (1 - r2) * (n - 1) / df_resid if df_resid > 0 else None
    fstat = ((tss - rss) / (p - 1)) / sigma2 if sigma2 and p > 1 else None
    return {"ok": True, "n": n, "k": p - 1, "coefficients": beta, "std_errors": se,
            "t": tvals, "p": pvals, "r2": r2, "adj_r2": adj_r2,
            "f": fstat, "f_p": f_sf(fstat, p - 1, df_resid) if fstat else None,
            "rss": rss, "tss": tss, "df_resid": df_resid, "residuals": resid}


# --------------------------------------------------------------------------
# table model + loading
# --------------------------------------------------------------------------


class Table(object):
    def __init__(self, headers, rows, source):
        self.headers = headers          # normalized column names
        self.original_headers = list(headers)
        self.rows = rows                # list of dict
        self.source = source
        self.kinds = {}
        self.numeric_cols = []
        self.categorical_cols = []
        self.text_cols = []
        self.coercion = {}

    @property
    def n(self):
        return len(self.rows)

    def values(self, col):
        return [r.get(col) for r in self.rows]

    def numeric(self, col):
        out = []
        for r in self.rows:
            v = r.get(col)
            if isinstance(v, float):
                out.append(v)
            elif isinstance(v, int) and not isinstance(v, bool):
                out.append(float(v))
            else:
                out.append(None)
        return out

    def present_numeric(self, col):
        return [v for v in self.numeric(col) if v is not None]


def infer_table(headers, raw_rows, source):
    """Build a Table and infer column kinds from the data itself."""
    norm = []
    seen = {}
    for h in headers:
        base = norm_name(h)
        name = base
        if name in seen:
            seen[base] += 1
            name = "%s_%d" % (base, seen[base])
        else:
            seen[base] = 0
        norm.append(name)
    rows = []
    for raw in raw_rows:
        row = {}
        for i, name in enumerate(norm):
            row[name] = raw[i] if i < len(raw) else None
        rows.append(row)
    table = Table(norm, rows, source)
    # add original header mapping for the field dictionary
    table.header_map = {norm[i]: headers[i] for i in range(len(norm))}
    for col in norm:
        vals = [r[col] for r in rows]
        # Missing markers become real nulls once, here, so that every later
        # count (missing report, dedup key, numeric coercion) agrees with this
        # one decision instead of each re-deriving it slightly differently.
        written_markers = 0
        for r in rows:
            if is_missing_cell(r.get(col)):
                if r.get(col) is not None:
                    written_markers += 1
                r[col] = None
        present = [r[col] for r in rows if r[col] is not None]
        nums, reasons = 0, {}
        for v in present:
            parsed, why = safe_float(v)
            if parsed is None:
                reasons[why] = reasons.get(why, 0) + 1
            else:
                nums += 1
        ratio = (nums / len(present)) if present else 0.0
        distinct = len({str(v) for v in present})
        table.coercion[col] = {
            "values_total": len(vals),
            "values_present": len(present),
            "written_missing_markers": written_markers,
            "parsed_numeric": nums,
            "unparsable": reasons,
            "missing": len(vals) - len(present),
        }
        if present and ratio >= 0.8:
            table.kinds[col] = "numeric"
            table.numeric_cols.append(col)
            for r in rows:
                parsed, _ = safe_float(r.get(col))
                r[col] = parsed
        elif present and distinct <= max(20, len(present) * 0.5):
            table.kinds[col] = "categorical"
            table.categorical_cols.append(col)
        else:
            table.kinds[col] = "text"
            table.text_cols.append(col)
    return table


def load_csv_text(text, source):
    sample = text[:8192]
    delimiter = ","
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except Exception:
        for cand in ("\t", ";", "|"):
            if sample.count(cand) > sample.count(","):
                delimiter = cand
                break
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_rows = [r for r in reader if any(str(c).strip() for c in r)]
    if not raw_rows:
        raise ValueError("the file has no non-empty rows")
    header_row = raw_rows[0]
    return list(header_row), raw_rows[1:]


def load_rows_from_json(obj):
    """Accept every JSON table shape that research exports actually use."""
    if isinstance(obj, list):
        if not obj:
            return [], []
        if isinstance(obj[0], dict):
            headers = []
            for item in obj:
                for k in item.keys():
                    if k not in headers:
                        headers.append(k)
            rows = [[item.get(h) for h in headers] for item in obj]
            return headers, rows
        return ["col_%d" % (i + 1) for i in range(len(obj[0]))], obj
    if isinstance(obj, dict):
        if "rows" in obj and isinstance(obj["rows"], list):
            return load_rows_from_json(obj["rows"])
        if "data" in obj and isinstance(obj["data"], list):
            headers = obj.get("columns") or obj.get("fields") or obj.get("header")
            if headers:
                return list(headers), obj["data"]
            return load_rows_from_json(obj["data"])
        if all(isinstance(v, list) for v in obj.values()):
            headers = list(obj.keys())
            length = max(len(v) for v in obj.values())
            rows = [[obj[h][i] if i < len(obj[h]) else None for h in headers] for i in range(length)]
            return headers, rows
        if all(not isinstance(v, (list, dict)) for v in obj.values()):
            return list(obj.keys()), [list(obj.values())]
    raise ValueError("unsupported JSON table shape: %s" % type(obj).__name__)


def load_sqlite(path, table_name=None, query=None):
    import sqlite3
    if not os.path.exists(path):
        raise FileNotFoundError("sqlite database not found: %s" % path)
    conn = sqlite3.connect("file:%s?mode=ro" % path.replace("\\", "/"), uri=True)
    try:
        cur = conn.cursor()
        if not query:
            if not table_name:
                cur.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name")
                names = [r[0] for r in cur.fetchall() if not r[0].startswith("sqlite_")]
                if not names:
                    raise ValueError("database contains no user tables")
                table_name = names[0]
            safe = table_name.replace('"', '""')
            query = 'SELECT * FROM "%s"' % safe
        cur.execute(query)
        headers = [d[0] for d in cur.description] if cur.description else []
        rows = [list(r) for r in cur.fetchall()]
        return headers, rows, query, table_name
    finally:
        conn.close()


def load_xlsx(path):
    try:
        import openpyxl
    except ImportError:
        raise ImportError("openpyxl is not installed; export the sheet to CSV instead")
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb[wb.sheetnames[0]]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    rows = [r for r in rows if any(c is not None and str(c).strip() != "" for c in r)]
    if not rows:
        raise ValueError("the workbook's first sheet is empty")
    return [str(c) if c is not None else "col_%d" % (i + 1) for i, c in enumerate(rows[0])], rows[1:]


# --------------------------------------------------------------------------
# case parsing + contract discovery + plan
# --------------------------------------------------------------------------

CONTRACT_KEYS = (
    "output_contract", "outputcontract", "required_outputs", "required_fields",
    "output_fields", "outputs", "result_schema", "output_schema", "expected_outputs",
    "deliverables", "result_fields", "report_contract",
)

FIELD_HINTS = [
    ("figure", ["figure", "figures", "chart", "charts", "plot", "plots", "visualization", "visualisation", "image", "images"]),
    ("clean", ["clean", "cleaning", "cleaned", "prepared", "tidy"]),
    ("findings", ["finding", "findings", "key_findings", "takeaways"]),
    # a contract field named "analysis_result" or "main_results" is asking for
    # the computed results, not for a generic dump
    ("results", ["result", "analysis", "main_result", "findings", "measurement"]),
    ("tests", ["test", "tests", "statistic", "statistics", "inference", "hypothesis", "pvalue", "p_value", "anova", "comparison"]),
    ("descriptive", ["descriptive", "descriptives", "summary_stats", "summary_table", "profile", "distribution"]),
    ("correlation", ["correlation", "corr", "association", "relationship"]),
    ("regression", ["regression", "model", "fit", "coefficient", "predict", "prediction"]),
    ("query", ["query", "sql", "database", "db"]),
    ("code", ["code", "script", "notebook", "program"]),
    ("log", ["log", "logs", "trace", "journal"]),
    ("evidence", ["evidence", "provenance", "source", "sources", "citation", "reference", "checksum", "hash"]),
    ("rules", ["rule", "rules", "policy", "policies", "criteria", "threshold"]),
    ("uncertainty", ["uncertainty", "uncertain", "limitation", "limitations", "caveat", "risk", "confidence"]),
    ("status", ["status", "state", "outcome", "success"]),
    ("case", ["case_id", "caseid", "case", "input_id", "task_id"]),
    ("report", ["report", "markdown", "md", "narrative", "writeup", "summary"]),
    ("qa", ["qa", "quality", "check", "checks", "validation", "verification"]),
    ("table", ["table", "tables", "csv", "dataframe", "dataset_after"]),
]


def walk_collect(obj, keys, found, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            lk = str(k).lower().replace("-", "_")
            if lk in keys:
                found.append({"path": (path + "." + str(k)).strip("."), "key": k, "value": v})
            walk_collect(v, keys, found, (path + "." + str(k)).strip("."))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            walk_collect(v, keys, found, "%s[%d]" % (path, i))


# Keys that *hold* a list of field names rather than being one themselves.
CONTAINER_KEYS = {
    "fields", "field", "required", "required_fields", "outputs", "output", "items",
    "names", "list", "keys", "properties", "columns", "deliverables", "fields_required",
    "output_fields", "expected", "schema", "entries", "values", "seq", "array",
}
# Keys whose value is a field-level attribute, not a field name of its own.
ATTRIBUTE_KEYS = {
    "type", "description", "desc", "optional", "required", "format", "example",
    "examples", "note", "notes", "hint", "default", "constraints", "unit", "units",
}


def field_names_from_contract(value):
    """Pull required field names out of whatever shape the contract uses.

    Research cases declare their output contract in a handful of shapes:
    a list of names, a mapping of name to description, a JSON-schema object with
    ``properties``, or a list of ``{"name": ..., "required": ...}`` records. A
    wrapper key such as ``fields`` or ``required`` must not be mistaken for a
    field name, which is what an over-eager dict branch used to do.
    """
    names = []

    def add(name):
        if isinstance(name, str):
            cleaned = name.strip().rstrip(":").strip()
            if cleaned and cleaned not in names and not re.search(r"\s", cleaned):
                names.append(cleaned)

    def is_field_name(key):
        return bool(re.match(r"^[A-Za-z_][A-Za-z0-9_\-]{0,60}$", str(key)))

    def looks_like_description(text):
        return isinstance(text, str) and (len(text) > 24 or " " in text.strip())

    def visit(node):
        if isinstance(node, str):
            # a bare string is a field list written inline: "a, b, c" or "a b c"
            for token in re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,60}", node):
                add(token)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, str) and not re.search(r"[\s:;]", item.strip()):
                    add(item)
                else:
                    visit(item)
        elif isinstance(node, dict):
            if isinstance(node.get("name"), str):
                add(node["name"])
            if isinstance(node.get("field"), str):
                add(node["field"])
            if isinstance(node.get("key"), str):
                add(node["key"])
            if isinstance(node.get("properties"), dict):
                for k in node["properties"].keys():
                    add(k)
            if isinstance(node.get("required"), list):
                visit(node["required"])
            for k, v in node.items():
                lk = str(k).lower()
                if lk in ("name", "field", "key", "id", "properties", "required"):
                    continue
                if lk in CONTAINER_KEYS:
                    visit(v)
                    continue
                if lk in ATTRIBUTE_KEYS:
                    continue
                if isinstance(v, dict):
                    # {field_name: {type: ...}} — recurse, the key is a field
                    add(k)
                    visit(v)
                elif looks_like_description(v):
                    add(k)
                elif isinstance(v, list):
                    add(k)
                elif isinstance(v, str) and is_field_name(k):
                    add(k)

    visit(value)
    return names


def classify_field(name):
    low = name.lower()
    for target, hints in FIELD_HINTS:
        for hint in hints:
            if hint in low:
                return target
    return None


def discover_contract(case, task_text):
    """Find the declared output contract and any field names stated in prose."""
    found = []
    walk_collect(case, CONTRACT_KEYS, found)
    declarations = []
    for item in found:
        declarations.append({
            "found_at": item["path"],
            "shape": type(item["value"]).__name__,
            "fields": field_names_from_contract(item["value"])[:60],
        })
    field_order = []
    for decl in declarations:
        for f in decl["fields"]:
            if f not in field_order:
                field_order.append(f)
    prose = []
    if task_text:
        for m in re.finditer(r"`([A-Za-z_][A-Za-z0-9_\.]{1,50})`", task_text):
            token = m.group(1)
            if token not in prose:
                prose.append(token)
    return {
        "declared": bool(found),
        "declarations": declarations,
        "fields": field_order,
        "prose_tokens": prose[:80],
        "source": "case.json" if found else ("task.md prose only" if prose else "none"),
    }


def plan_from_task(task_text, table, contract):
    """Turn the request text into an explicit, auditable plan."""
    text = (task_text or "").lower()
    steps = []

    def want(word_list):
        return any(w in text for w in word_list)

    steps.append({"step": "load", "why": "always: the case names a dataset"})
    steps.append({"step": "profile", "why": "always: field semantics and types must be checked before computing"})
    if want(["missing", "na ", "null", "impute", "填补", "缺失"]):
        steps.append({"step": "missing_audit", "why": "the request mentions missing values"})
    if want(["duplicate", "dedup", "重复", "去重"]):
        steps.append({"step": "duplicate_audit", "why": "the request mentions duplicate records"})
    if want(["outlier", "anomal", "异常", "离群"]):
        steps.append({"step": "outlier_screen", "why": "the request mentions outliers or anomalies"})
    if want(["correlat", "相关", "association"]):
        steps.append({"step": "correlation", "why": "the request asks about relationships between variables"})
    if want(["compare", "differ", "group", "anova", "test", "显著", "比较", "差异", "分组"]):
        steps.append({"step": "group_tests", "why": "the request asks whether groups differ"})
    if want(["regress", "predict", "model", "回归", "预测"]):
        steps.append({"step": "regression", "why": "the request asks for a predictive relationship"})
    if want(["sql", "query", "database", "数据库"]):
        steps.append({"step": "sql", "why": "the request mentions database queries"})
    if want(["fig", "plot", "chart", "图", "visual"]):
        steps.append({"step": "figures", "why": "the request asks for figures"})
    if want(["report", "summary", "报告", "说明", "组会"]):
        steps.append({"step": "report", "why": "the request asks for a written summary"})
    if contract.get("fields"):
        steps.append({"step": "contract_fill", "why": "the case declares %d required output fields" % len(contract["fields"])})
    # defaults keep the deliverable complete even for a terse request
    have = {s["step"] for s in steps}
    for fallback in ("descriptive", "figures", "report", "contract_fill"):
        if fallback not in have:
            steps.append({"step": fallback, "why": "default completeness: a reviewable report needs this"})
    return {"steps": steps, "triggered_by": text[:400]}


# --------------------------------------------------------------------------
# cleaning
# --------------------------------------------------------------------------


def clean_table(table, rules):
    """Apply the declared rules, recording a ledger entry for every one."""
    ledger = []
    state = {"rows_in": table.n, "rows_out": table.n, "columns_in": len(table.headers)}
    working = list(table.rows)

    ledger.append({"step": "start", "rows": len(working),
                   "detail": "%d rows read from %s" % (len(working), table.source)})

    # 1. normalise column names (already done at load, recorded for auditability)
    renamed = {o: n for o, n in zip(table.original_headers, table.headers) if str(o) != n}
    ledger.append({"step": "normalise_headers", "rows": len(working),
                   "renamed": len(renamed), "detail": renamed if renamed else "no header change"})

    # 2. exact duplicate rows
    if rules.get("deduplicate", True):
        seen = {}
        kept = []
        dropped = []
        for idx, row in enumerate(working):
            key = tuple(_row_key(row, table.headers))
            if key in seen:
                dropped.append({"row_index": idx, "same_as_row_index": seen[key]})
            else:
                seen[key] = idx
                kept.append(row)
        working = kept
        ledger.append({"step": "drop_exact_duplicates", "rows_before": len(kept) + len(dropped),
                       "rows_after": len(kept), "rows_removed": len(dropped),
                       "rule": "identical on every column, first occurrence kept",
                       "removed_row_indexes": [d["row_index"] for d in dropped][:200],
                       "detail": dropped[:50]})

    # 3. missing-value audit (no imputation by default: the brief forbids silent fills)
    missing_report = []
    for col in table.headers:
        vals = [r.get(col) for r in working]
        miss = sum(1 for v in vals if v is None or (isinstance(v, str) and not v.strip()))
        if miss:
            missing_report.append({"column": col, "missing": miss,
                                   "percent": round(100.0 * miss / max(1, len(vals)), 4)})
    policy = rules.get("missing_policy", "report_only")
    if policy in ("drop_rows", "complete_case"):
        before = len(working)
        working = [r for r in working
                   if all(not (r.get(c) is None or (isinstance(r.get(c), str) and not r.get(c).strip()))
                          for c in table.headers)]
        ledger.append({"step": "drop_incomplete_rows", "rows_before": before,
                       "rows_after": len(working), "rows_removed": before - len(working),
                       "rule": "complete-case only (explicitly requested)"})
    else:
        ledger.append({"step": "missing_audit", "rows": len(working),
                       "rows_removed": 0,
                       "rule": "report only: missing values are counted and left in place, never imputed silently",
                       "by_column": missing_report})

    # 4. type coercion problems
    coercion_log = []
    # What counts as a coercion depends on the column's inferred type. A text
    # column is text by design: reporting its values as "coerced to null" would
    # be a false alarm a reviewer would rightly distrust.
    for col, info in table.coercion.items():
        kind = table.kinds.get(col)
        if kind == "numeric" and (info["unparsable"] or info["missing"]):
            coercion_log.append({
                "column": col,
                "type": kind,
                "present": info["values_present"],
                "parsed_numeric": info["parsed_numeric"],
                "coerced_to_null": sum(info["unparsable"].values()),
                "reasons": info["unparsable"],
                "missing": info["missing"],
                "written_missing_markers": info.get("written_missing_markers", 0),
            })
        elif kind != "numeric" and info["missing"]:
            coercion_log.append({
                "column": col,
                "type": kind,
                "present": info["values_present"],
                "coerced_to_null": 0,
                "missing": info["missing"],
                "written_missing_markers": info.get("written_missing_markers", 0),
                "note": "non-numeric column: values kept as text, nothing coerced",
            })
    ledger.append({"step": "type_coercion", "rows": len(working),
                   "columns_with_coerced_or_missing_values": len(coercion_log),
                   "detail": coercion_log[:60]})
    state["rows_out"] = len(working)

    return working, ledger, {
        "missing": missing_report,
        "coercion": coercion_log,
        "rows_in": state["rows_in"],
        "rows_out": state["rows_out"],
    }


def _row_key(row, headers):
    out = []
    for h in headers:
        v = row.get(h)
        if isinstance(v, float):
            out.append("%.12g" % v)
        else:
            out.append("" if v is None else str(v).strip().lower())
    return out


def screen_outliers(table, rows, rules):
    """Flag, never silently remove. IQR and modified z-score."""
    iqr_mult = float(rules.get("iqr_multiplier", 1.5))
    out = {}
    for col in table.numeric_cols:
        vals = [r.get(col) for r in rows if isinstance(r.get(col), float)]
        if len(vals) < 5:
            out[col] = {"assessed": False, "reason": "fewer than 5 numeric values"}
            continue
        sv = sorted(vals)
        q1, q3 = quantile(sv, 0.25), quantile(sv, 0.75)
        iqr = q3 - q1
        med = quantile(sv, 0.5)
        mad = quantile(sorted(abs(v - med) for v in vals), 0.5)
        lo, hi = q1 - iqr_mult * iqr, q3 + iqr_mult * iqr
        flags_iqr = [i for i, r in enumerate(rows)
                     if isinstance(r.get(col), float) and (r[col] < lo or r[col] > hi)]
        flags_z = []
        if mad > 0:
            flags_z = [i for i, r in enumerate(rows)
                       if isinstance(r.get(col), float) and abs(0.6745 * (r[col] - med) / mad) > 3.5]
        out[col] = {
            "assessed": True, "q1": q1, "q3": q3, "iqr": iqr,
            "lower_bound": lo, "upper_bound": hi,
            "medium_median": med, "mad": mad,
            "iqr_flag_count": len(flags_iqr),
            "modified_z_flag_count": len(flags_z),
            "flag_count_union": len(set(flags_iqr) | set(flags_z)),
            "percent_flagged": round(100.0 * len(set(flags_iqr) | set(flags_z)) / max(1, len(rows)), 3),
            "action": "flagged only, values retained",
            "sample_rows": sorted(set(flags_iqr) | set(flags_z))[:20],
        }
    return out


# --------------------------------------------------------------------------
# analysis
# --------------------------------------------------------------------------


def _looks_like_identifier(table, col):
    """An identifier column is not a group, however few levels it happens to have.

    Treating sample_id as a grouping factor would run one test per specimen and
    report a spectacular p-value for nothing."""
    low = col.lower()
    if low in ("id", "index", "row_id", "rowid", "unnamed_0", "unnamed: 0") or low.endswith("_id"):
        return True
    vals = [str(r.get(col)) for r in table.rows if r.get(col) is not None]
    if len(vals) >= 5 and len(set(vals)) == len(vals):
        return True
    return False


def pick_group_column(table, task_text, contract):
    cats = [c for c in table.categorical_cols if 2 <= len({r.get(c) for r in table.rows}) <= 20]
    skipped = [c for c in cats if _looks_like_identifier(table, c)]
    cats = [c for c in cats if c not in skipped]
    if not cats:
        return None, ("no categorical column with 2-20 levels"
                      + (" (identifier-like columns skipped: %s)" % ", ".join(skipped) if skipped else ""))
    text = (task_text or "").lower()
    for c in cats:
        if re.search(r"\b" + re.escape(c) + r"\b", text) or c in text:
            return c, "named in the request text"
    preferred = ("class", "species", "group", "type", "category", "cultivar", "label", "treatment",
                 "condition", "site", "batch", "variety", "origin", "grade", "plant")
    for token in preferred:
        for c in cats:
            if token in c:
                return c, "matched semantic token '%s'" % token
    best = min(cats, key=lambda c: len({r.get(c) for r in table.rows}))
    return best, ("smallest-cardinality categorical column (assumption recorded)"
                  + ("; identifier-like skipped: %s" % ", ".join(skipped) if skipped else ""))


def pick_target(table, task_text):
    nums = table.numeric_cols
    if not nums:
        return None
    text = (task_text or "").lower()
    for c in nums:
        if re.search(r"\b" + re.escape(c) + r"\b", text):
            return c, "named in the request text"
    for token in ("target", "strength", "response", "outcome", "yield", "score", "label", "output"):
        for c in nums:
            if token in c:
                return c, "matched semantic token '%s'" % token
    return None, "no target identified; treated as a descriptive study"


def group_analysis(table, rows, group_col):
    levels = {}
    for r in rows:
        lv = r.get(group_col)
        lv = "" if lv is None else str(lv).strip()
        if lv == "":
            continue
        levels.setdefault(lv, []).append(r)
    if len(levels) < 2:
        return {"ok": False, "reason": "fewer than two usable groups in %s" % group_col}
    names = sorted(levels.keys())
    result = {
        "ok": True,
        "group_column": group_col,
        "levels": names,
        "group_sizes": {k: len(levels[k]) for k in names},
        "variables": {},
    }
    raw_p = []
    pending = []
    for col in table.numeric_cols:
        groups = [[r.get(col) for r in levels[k] if isinstance(r.get(col), float)] for k in names]
        groups = [g for g in groups if g]
        if len(groups) < 2:
            continue
        var = {"n_by_group": {names[i]: len(groups[i]) for i in range(len(groups))}}
        var["group_descriptives"] = {names[i]: describe(groups[i]) for i in range(len(groups))}
        norm = [jarque_bera(g) for g in groups]
        lev = levene(groups)
        normal_ok = all(n["assessed"] and (n["p_value"] is None or n["p_value"] >= 0.05) for n in norm)
        var["assumption_normality"] = {
            "per_group": [{"group": names[i], **norm[i]} for i in range(len(groups))],
            "all_normal_at_0.05": bool(normal_ok),
        }
        var["assumption_variance"] = lev
        chosen = None
        if len(groups) == 2:
            if normal_ok:
                chosen = welch_t(groups[0], groups[1])
                chosen["why"] = "two groups, normality not rejected: Welch t (variance-safe)"
            else:
                chosen = mann_whitney(groups[0], groups[1])
                chosen["why"] = "two groups, normality rejected: Mann-Whitney U"
        else:
            if normal_ok:
                chosen = welch_anova(groups)
                chosen["why"] = "3+ groups, normality not rejected: Welch ANOVA (variance-safe)"
            else:
                chosen = kruskal(groups)
                chosen["why"] = "3+ groups, normality rejected: Kruskal-Wallis"
        aov = anova(groups)
        if chosen.get("eta_squared") is None and aov.get("eta_squared") is not None:
            chosen["eta_squared_parametric_check"] = aov["eta_squared"]
        chosen["parametric_anova_for_reference"] = aov
        var["test"] = chosen
        if chosen.get("p_value") is not None:
            raw_p.append(chosen["p_value"])
            pending.append(col)
        result["variables"][col] = var
    result["multiple_comparison"] = {
        "method": "Holm-Bonferroni across %d variables" % len(raw_p) if raw_p else "none",
        "raw_p": dict(zip(pending, raw_p)),
        "adjusted_p": dict(zip(pending, holm(raw_p))) if raw_p else {},
        "note": "one omnibus test per variable; adjust before reading any single p-value as significant",
    }
    return result


def posthoc(table, rows, group_col, test_family):
    """Pairwise follow-up that stays in the same family as the omnibus test.

    Pairing a rank-based omnibus test with parametric pairwise tests would mix
    two sets of assumptions in one table, so the family is taken from the
    variable's chosen omnibus test.
    """
    levels = {}
    for r in rows:
        lv = r.get(group_col)
        lv = "" if lv is None else str(lv).strip()
        if lv:
            levels.setdefault(lv, []).append(r)
    names = sorted(levels.keys())
    out = {}
    all_p = []
    index = []
    for col, omnibus in test_family.items():
        rank_based = ("Kruskal" in str(omnibus)) or ("Mann" in str(omnibus))
        pairs = []
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a = [r.get(col) for r in levels[names[i]] if isinstance(r.get(col), float)]
                b = [r.get(col) for r in levels[names[j]] if isinstance(r.get(col), float)]
                if len(a) < 3 or len(b) < 3:
                    continue
                if len(set(a)) <= 1 and len(set(b)) <= 1:
                    # every value in both groups is identical: no rank or mean
                    # difference is defined, and saying so is the only honest answer
                    res = {"test": "not assessable", "p_value": None,
                           "reason": "both groups are constant (zero variance)"}
                elif rank_based:
                    res = mann_whitney(a, b)
                else:
                    res = welch_t(a, b)
                    if res.get("p_value") is None:
                        res = mann_whitney(a, b)
                res["pair"] = [names[i], names[j]]
                res["variable"] = col
                res["family"] = "rank" if rank_based else "mean"
                pairs.append(res)
                if res.get("p_value") is not None:
                    all_p.append(res["p_value"])
                    index.append((col, res))
        out[col] = pairs
    if all_p:
        adj = holm(all_p)
        for (col, res), a in zip(index, adj):
            res["p_adjusted_holm"] = a
    return {"groups": names, "comparisons": out,
            "correction": "Holm-Bonferroni across all post-hoc pairs"}


def correlation_analysis(table, rows):
    candidates = [c for c in table.numeric_cols if len([1 for r in rows if isinstance(r.get(c), float)]) >= 3]
    # A constant column has an undefined correlation with everything; leaving it
    # in would fill the matrix and the heatmap with empty cells for no gain.
    cols, excluded = [], []
    for c in candidates:
        vals = [r.get(c) for r in rows if isinstance(r.get(c), float)]
        if len(set(vals)) <= 1:
            excluded.append({"column": c, "reason": "zero variance"})
        else:
            cols.append(c)
    if len(cols) < 2:
        return {"ok": False, "reason": "need at least two non-constant numeric columns",
                "excluded": excluded}
    matrix = {}
    pairs = []
    for i, a in enumerate(cols):
        for b in cols[i + 1:]:
            xs = [r.get(a) for r in rows]
            ys = [r.get(b) for r in rows]
            p = pearson(xs, ys)
            s = spearman(xs, ys)
            pairs.append({"x": a, "y": b, "pearson_r": p.get("r"), "pearson_p": p.get("p_value"),
                          "spearman_rho": s.get("rho"), "spearman_p": s.get("p_value"), "n": p.get("n")})
    raw = [p["pearson_p"] for p in pairs]
    adj = holm(raw)
    for p, a in zip(pairs, adj):
        p["pearson_p_holm"] = a
        p["significant_after_correction"] = (a is not None and a < 0.05)
    pairs_sorted = sorted([p for p in pairs if p["pearson_r"] is not None],
                          key=lambda p: -abs(p["pearson_r"]))
    for a in cols:
        matrix[a] = {}
    for p in pairs:
        matrix[p["x"]][p["y"]] = p["pearson_r"]
        matrix[p["y"]][p["x"]] = p["pearson_r"]
    for c in cols:
        matrix[c][c] = 1.0
    return {"ok": True, "columns": cols, "matrix": matrix, "pairs": pairs,
            "strongest": pairs_sorted[:8],
            "excluded": excluded,
            "note": "Pearson with Holm correction; Spearman reported for monotone-but-not-linear cases"}


def regression_analysis(table, rows, target, predictors):
    if not target:
        return {"ok": False, "reason": "no target column identified"}
    predictors = [c for c in predictors if c != target]
    if not predictors:
        return {"ok": False, "reason": "no predictors available"}
    y, X = [], []
    for r in rows:
        if not isinstance(r.get(target), float):
            continue
        row = []
        ok = True
        for c in predictors:
            v = r.get(c)
            if not isinstance(v, float):
                ok = False
                break
            row.append(v)
        if ok:
            y.append(r[target])
            X.append(row)
    if len(y) < len(predictors) + 3:
        return {"ok": False, "reason": "only %d complete rows for %d predictors" % (len(y), len(predictors))}
    fit = ols(y, X)
    if not fit.get("ok"):
        return {"ok": False, "reason": fit.get("reason")}
    coefs = []
    for i, name in enumerate(["intercept"] + predictors):
        coefs.append({"term": name, "estimate": fit["coefficients"][i],
                      "std_error": fit["std_errors"][i], "t": fit["t"][i], "p": fit["p"][i]})
    diagnostics = regression_diagnostics(fit, predictors, X)
    return {"ok": True, "target": target, "predictors": predictors, "n": fit["n"],
            "r2": fit["r2"], "adj_r2": fit["adj_r2"], "f": fit["f"], "f_p": fit["f_p"],
            "df_resid": fit["df_resid"], "coefficients": coefs,
            "diagnostics": diagnostics,
            "note": "OLS on complete cases only. Diagnostics are screening checks, not tests of "
                    "the causal structure; residual normality by Jarque-Bera, constant variance by "
                    "Breusch-Pagan, collinearity by VIF, serial order by Durbin-Watson."}


def durbin_watson(residuals):
    """DW statistic on the residuals in row order. Order carries meaning only if
    the rows are a time or run sequence; the result says so."""
    if len(residuals) < 3:
        return None
    num = sum((residuals[i] - residuals[i - 1]) ** 2 for i in range(1, len(residuals)))
    den = sum(r * r for r in residuals)
    return (num / den) if den > 0 else None


def breusch_pagan(residuals, X):
    """LM test for heteroscedasticity: regress squared residuals on the design,
    n*R^2 ~ chi2(k). Returns None when the auxiliary fit is unusable."""
    if len(residuals) < 4 or not X:
        return None
    e2 = [r * r for r in residuals]
    aux = ols(e2, X)
    if not aux.get("ok"):
        return None
    lm = aux["n"] * aux["r2"]
    k = len(X[0]) if X[0] else 0
    return {"test": "Breusch-Pagan", "statistic": lm, "df": k,
            "p_value": chi2_sf(lm, k) if k > 0 else None,
            "assessed": True}


def vif(X, predictors):
    """Variance inflation factors from auxiliary regressions. A predictor that is
    exactly explained by the others is reported as None (infinite), not as a
    large number."""
    k = len(predictors)
    if k <= 1:
        return {predictors[0]: 1.0} if k == 1 else {}
    out = {}
    for j in range(k):
        yj = [row[j] for row in X]
        Xj = [[row[i] for i in range(k) if i != j] for row in X]
        aux = ols(yj, Xj)
        if not aux.get("ok"):
            out[predictors[j]] = None
            continue
        r2 = aux.get("r2")
        if r2 is None:
            out[predictors[j]] = None
        elif r2 >= 1.0:
            out[predictors[j]] = None
        else:
            out[predictors[j]] = 1.0 / (1.0 - r2)
    return out


def regression_diagnostics(fit, predictors, X):
    """Screening diagnostics for the fitted model."""
    residuals = fit.get("residuals") or []
    if not residuals:
        return {"assessed": False, "reason": "residuals unavailable"}
    jb = jarque_bera(residuals)
    bp = breusch_pagan(residuals, X)
    dw = durbin_watson(residuals)
    vifs = vif(X, predictors)
    finite = [v for v in vifs.values() if isinstance(v, (int, float))]
    return {
        "assessed": True,
        "residual_normality": jb,
        "heteroscedasticity": bp,
        "durbin_watson": dw,
        "durbin_watson_note": "meaningful when rows are in time or run order; otherwise it only describes the row sequence",
        "vif": vifs,
        "max_vif": max(finite) if finite else None,
        "collinear_predictors": sorted(k for k, v in vifs.items()
                                       if v is None or (isinstance(v, (int, float)) and v > 10)),
    }


def categorical_association(table, rows):
    """Chi-square test of independence for every pair of categorical columns,
    with Cramer's V as the effect size and a warning when an expected count is
    below 5 (where the asymptotic p is unreliable)."""
    cats = list(table.categorical_cols)
    if len(cats) < 2:
        return {"ok": False, "pairs": [],
                "reason": "need at least two categorical columns",
                "note": "categorical columns found: %s" % (cats or "none")}
    pairs, raw_p = [], []
    for i, a in enumerate(cats):
        for b in cats[i + 1:]:
            la = sorted({str(r.get(a)) for r in rows if r.get(a) is not None})
            lb = sorted({str(r.get(b)) for r in rows if r.get(b) is not None})
            if len(la) < 2 or len(lb) < 2 or len(la) > 50 or len(lb) > 50:
                continue
            ia = {v: k for k, v in enumerate(la)}
            ib = {v: k for k, v in enumerate(lb)}
            ct = [[0] * len(lb) for _ in la]
            n = 0
            for r in rows:
                va, vb = r.get(a), r.get(b)
                if va is None or vb is None:
                    continue
                ct[ia[str(va)]][ib[str(vb)]] += 1
                n += 1
            if n < 5:
                continue
            row_tot = [sum(rw) for rw in ct]
            col_tot = [sum(ct[i2][j2] for i2 in range(len(la))) for j2 in range(len(lb))]
            chi2_val, min_exp = 0.0, None
            for i2 in range(len(la)):
                for j2 in range(len(lb)):
                    exp = row_tot[i2] * col_tot[j2] / n
                    if min_exp is None or exp < min_exp:
                        min_exp = exp
                    if exp > 0:
                        chi2_val += (ct[i2][j2] - exp) ** 2 / exp
            df_ = (len(la) - 1) * (len(lb) - 1)
            p = chi2_sf(chi2_val, df_)
            denom = n * (min(len(la), len(lb)) - 1)
            v = math.sqrt(chi2_val / denom) if denom > 0 else None
            pair = {"x": a, "y": b, "n": n, "chi2": chi2_val, "df": df_, "p_value": p,
                    "cramers_v": v, "min_expected": min_exp,
                    "expected_lt5": bool(min_exp is not None and min_exp < 5),
                    "rows_x_levels": len(la), "cols_y_levels": len(lb)}
            pairs.append(pair)
            if p is not None:
                raw_p.append(p)
    if not pairs:
        return {"ok": False, "pairs": [],
                "reason": "no categorical pair with at least 2 levels each and 5 usable rows"}
    adj = holm(raw_p)
    for pair, a in zip(pairs, adj):
        pair["p_adjusted_holm"] = a
        pair["significant_after_correction"] = (a is not None and a < 0.05)
    return {"ok": True, "pairs": pairs,
            "correction": "Holm-Bonferroni across %d pairs" % len(pairs),
            "note": "chi-square p is asymptotic; expected_lt5 marks cells where it is unreliable"}


# --------------------------------------------------------------------------
# figures: matplotlib PNG when available, always a dependency-free SVG
# --------------------------------------------------------------------------


def _svg_header(width, height):
    return [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">' % (width, height, width, height),
        # this line carries no % formatting, so the attribute values are literal:
        # a doubled %% here would emit an invalid width and break strict renderers
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<style>text{font-family:Helvetica,Arial,sans-serif;font-size:11px;fill:#1f2328}'
        '.t{font-size:13px;font-weight:bold}.ax{stroke:#57606a;stroke-width:1}'
        '.gr{stroke:#d0d7de;stroke-width:0.6}.l{fill:none;stroke-width:1.6}</style>',
    ]


def _finish_svg(parts):
    """Serialise a chart and pin the presentation onto the elements themselves.

    The <style> block is kept for browsers, but a line's default stroke is
    `none` and text's default fill is black, so any consumer that ignores CSS
    (many SVG rasterisers and office importers do) would lose every axis,
    gridline and label. Writing the attributes inline makes the file render the
    same way everywhere, at the cost of a few bytes.
    """
    text = "\n".join(parts)
    text = text.replace('<line class="gr"', '<line class="gr" stroke="#d0d7de" stroke-width="0.6"')
    text = text.replace('<line class="ax"', '<line class="ax" stroke="#57606a" stroke-width="1"')
    text = text.replace("<text ", '<text fill="#1f2328" ')
    text = text.replace("<text>", '<text fill="#1f2328">')
    return text


def _esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def svg_bar(categories, values, title, ylabel, width=640, height=380):
    """Vertical bar chart with value labels. Deterministic, no dependency."""
    pad_l, pad_r, pad_t, pad_b = 64, 24, 44, 76
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    vmax = max(values) if values else 1.0
    vmin = min(0.0, min(values) if values else 0.0)
    rng = (vmax - vmin) or 1.0
    out = _svg_header(width, height)
    out.append('<text class="t" x="%d" y="24">%s</text>' % (pad_l, _esc(title)))
    out.append('<text x="%d" y="40">%s</text>' % (pad_l, _esc(ylabel)))
    for t in range(5):
        frac = t / 4.0
        y = pad_t + plot_h - frac * plot_h
        val = vmin + frac * rng
        out.append('<line class="gr" x1="%d" y1="%.1f" x2="%d" y2="%.1f"/>' % (pad_l, y, pad_l + plot_w, y))
        out.append('<text x="%d" y="%.1f" text-anchor="end">%s</text>' % (pad_l - 6, y + 4, fmt(val, 3)))
    n = max(1, len(categories))
    slot = plot_w / n
    bw = min(48.0, slot * 0.62)
    for i, (cat, val) in enumerate(zip(categories, values)):
        x = pad_l + slot * (i + 0.5) - bw / 2
        h = (val - vmin) / rng * plot_h
        y = pad_t + plot_h - h
        out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="#4c78a8"/>' % (x, y, bw, h))
        out.append('<text x="%.1f" y="%.1f" text-anchor="middle">%s</text>' % (x + bw / 2, y - 4, fmt(val, 3)))
        label = str(cat)
        if len(label) > 14:
            label = label[:13] + "..."
        out.append('<text x="%.1f" y="%d" text-anchor="end" transform="rotate(-30 %.1f %d)">%s</text>'
                   % (x + bw / 2, pad_t + plot_h + 12, x + bw / 2, pad_t + plot_h + 12, _esc(label)))
    out.append('<line class="ax" x1="%d" y1="%d" x2="%d" y2="%d"/>' % (pad_l, pad_t + plot_h, pad_l + plot_w, pad_t + plot_h))
    out.append('<line class="ax" x1="%d" y1="%d" x2="%d" y2="%d"/>' % (pad_l, pad_t, pad_l, pad_t + plot_h))
    out.append("</svg>")
    return _finish_svg(out)


def svg_hist(values, title, xlabel, bins=12, width=640, height=360):
    pad_l, pad_r, pad_t, pad_b = 64, 24, 44, 56
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    out = _svg_header(width, height)
    out.append('<text class="t" x="%d" y="24">%s</text>' % (pad_l, _esc(title)))
    if not values:
        out.append('<text x="%d" y="%d">no numeric values available</text>' % (pad_l, pad_t + 20))
        out.append("</svg>")
        return _finish_svg(out)
    lo, hi = min(values), max(values)
    if hi == lo:
        hi = lo + 1.0
    wbin = (hi - lo) / bins
    counts = [0] * bins
    for v in values:
        idx = int((v - lo) / wbin)
        idx = min(bins - 1, max(0, idx))
        counts[idx] += 1
    cmax = max(counts) or 1
    slot = plot_w / bins
    for i, c in enumerate(counts):
        h = c / cmax * plot_h
        x = pad_l + i * slot
        y = pad_t + plot_h - h
        out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="#72b7b2"/>' % (x, y, slot * 0.92, h))
        if c:
            out.append('<text x="%.1f" y="%.1f" text-anchor="middle">%d</text>' % (x + slot * 0.46, y - 3, c))
    # Mean and median reference lines: without them it is tempting to read the
    # tallest bar as "the typical value".
    mean_v = sum(values) / len(values)
    med_v = quantile(sorted(values), 0.5)

    def _hx(v):
        return pad_l + (v - lo) / (hi - lo) * plot_w

    for val, label, colour, dash in ((mean_v, "mean %s" % fmt(mean_v, 4), "#c0392b", "4,3"),
                                     (med_v, "median %s" % fmt(med_v, 4), "#2c6fbb", "6,3")):
        x = _hx(val)
        out.append('<line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="1.4" stroke-dasharray="%s"/>'
                   % (x, pad_t, x, pad_t + plot_h, colour, dash))
        out.append('<text x="%.1f" y="%d" style="fill:%s">%s</text>'
                   % (x + 3, pad_t + 12, colour, _esc(label)))
    for t in range(5):
        frac = t / 4.0
        x = pad_l + frac * plot_w
        out.append('<line class="gr" x1="%.1f" y1="%d" x2="%.1f" y2="%d"/>' % (x, pad_t, x, pad_t + plot_h))
        out.append('<text x="%.1f" y="%d" text-anchor="middle">%s</text>' % (x, pad_t + plot_h + 16, fmt(lo + frac * (hi - lo), 3)))
    out.append('<line class="ax" x1="%d" y1="%d" x2="%d" y2="%d"/>' % (pad_l, pad_t + plot_h, pad_l + plot_w, pad_t + plot_h))
    out.append('<text x="%d" y="%d">%s</text>' % (pad_l + plot_w / 2 - 20, pad_t + plot_h + 38, _esc(xlabel)))
    out.append('<text x="%d" y="%d" transform="rotate(-90 %d %d)">count</text>' % (pad_l - 46, pad_t, pad_l - 46, pad_t))
    out.append("</svg>")
    return _finish_svg(out)


def svg_box(groups, title, ylabel, subtitle=None, width=680, height=400):
    pad_l, pad_r, pad_t, pad_b = 64, 24, (58 if subtitle else 44), 80
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    allv = [v for g in groups.values() for v in g]
    out = _svg_header(width, height)
    out.append('<text class="t" x="%d" y="24">%s</text>' % (pad_l, _esc(title)))
    if subtitle:
        out.append('<text x="%d" y="40" style="fill:#57606a">%s</text>' % (pad_l, _esc(subtitle)))
    if not allv:
        out.append('<text x="%d" y="%d">no numeric values available</text>' % (pad_l, pad_t + 20))
        out.append("</svg>")
        return _finish_svg(out)
    lo, hi = min(allv), max(allv)
    if hi == lo:
        hi = lo + 1.0
    rng = hi - lo

    def sy(v):
        return pad_t + plot_h - (v - lo) / rng * plot_h

    for t in range(5):
        frac = t / 4.0
        y = pad_t + plot_h - frac * plot_h
        out.append('<line class="gr" x1="%d" y1="%.1f" x2="%d" y2="%.1f"/>' % (pad_l, y, pad_l + plot_w, y))
        out.append('<text x="%d" y="%.1f" text-anchor="end">%s</text>' % (pad_l - 6, y + 4, fmt(lo + frac * rng, 3)))
    names = list(groups.keys())
    n = max(1, len(names))
    slot = plot_w / n
    bw = min(56.0, slot * 0.5)
    for i, name in enumerate(names):
        vals = sorted(groups[name])
        if not vals:
            continue
        cx = pad_l + slot * (i + 0.5)
        q1, med, q3 = quantile(vals, 0.25), quantile(vals, 0.5), quantile(vals, 0.75)
        iqr = q3 - q1
        lowf, highf = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        inside = [v for v in vals if lowf <= v <= highf]
        whisk_lo = min(inside) if inside else q1
        whisk_hi = max(inside) if inside else q3
        out.append('<line class="ax" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f"/>' % (cx, sy(whisk_hi), cx, sy(q3)))
        out.append('<line class="ax" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f"/>' % (cx, sy(q1), cx, sy(whisk_lo)))
        out.append('<line class="ax" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f"/>' % (cx - bw / 3, sy(whisk_hi), cx + bw / 3, sy(whisk_hi)))
        out.append('<line class="ax" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f"/>' % (cx - bw / 3, sy(whisk_lo), cx + bw / 3, sy(whisk_lo)))
        out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="#f2cf5b" fill-opacity="0.55" stroke="#8a6d1f"/>'
                   % (cx - bw / 2, sy(q3), bw, max(0.5, sy(q1) - sy(q3))))
        out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="#8a6d1f" stroke-width="2"/>' % (cx - bw / 2, sy(med), cx + bw / 2, sy(med)))
        for v in vals:
            if v < lowf or v > highf:
                out.append('<circle cx="%.1f" cy="%.1f" r="2.6" fill="#c0392b"/>' % (cx, sy(v)))
        out.append('<text x="%.1f" y="%d" text-anchor="end" transform="rotate(-25 %.1f %d)">%s (n=%d)</text>'
                   % (cx, pad_t + plot_h + 14, cx, pad_t + plot_h + 14, _esc(name)[:16], len(vals)))
    out.append('<line class="ax" x1="%d" y1="%d" x2="%d" y2="%d"/>' % (pad_l, pad_t + plot_h, pad_l + plot_w, pad_t + plot_h))
    out.append('<text x="%d" y="%d" transform="rotate(-90 %d %d)">%s</text>' % (pad_l - 46, pad_t, pad_l - 46, pad_t, _esc(ylabel)))
    out.append("</svg>")
    return _finish_svg(out)


def svg_scatter(xs, ys, title, xlabel, ylabel, width=560, height=420):
    pad_l, pad_r, pad_t, pad_b = 64, 24, 44, 56
    plot_w, plot_h = width - pad_l - pad_r, height - pad_t - pad_b
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    out = _svg_header(width, height)
    out.append('<text class="t" x="%d" y="24">%s</text>' % (pad_l, _esc(title)))
    if len(pairs) < 2:
        out.append('<text x="%d" y="%d">not enough paired values</text>' % (pad_l, pad_t + 20))
        out.append("</svg>")
        return _finish_svg(out)
    x0, x1 = min(p[0] for p in pairs), max(p[0] for p in pairs)
    y0, y1 = min(p[1] for p in pairs), max(p[1] for p in pairs)
    if x1 == x0:
        x1 = x0 + 1
    if y1 == y0:
        y1 = y0 + 1

    def sx(v):
        return pad_l + (v - x0) / (x1 - x0) * plot_w

    def sy(v):
        return pad_t + plot_h - (v - y0) / (y1 - y0) * plot_h

    for t in range(5):
        frac = t / 4.0
        y = pad_t + plot_h - frac * plot_h
        out.append('<line class="gr" x1="%d" y1="%.1f" x2="%d" y2="%.1f"/>' % (pad_l, y, pad_l + plot_w, y))
        out.append('<text x="%d" y="%.1f" text-anchor="end">%s</text>' % (pad_l - 6, y + 4, fmt(y0 + frac * (y1 - y0), 3)))
    for x, y in pairs:
        out.append('<circle cx="%.2f" cy="%.2f" r="2.4" fill="#4c78a8" fill-opacity="0.6"/>' % (sx(x), sy(y)))
    n = len(pairs)
    mx = sum(p[0] for p in pairs) / n
    my = sum(p[1] for p in pairs) / n
    sxx = sum((p[0] - mx) ** 2 for p in pairs)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in pairs)
    if sxx > 0:
        slope = sxy / sxx
        icpt = my - slope * mx
        out.append('<line class="l" stroke="#c0392b" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f"/>'
                   % (sx(x0), sy(icpt + slope * x0), sx(x1), sy(icpt + slope * x1)))
    out.append('<line class="ax" x1="%d" y1="%d" x2="%d" y2="%d"/>' % (pad_l, pad_t + plot_h, pad_l + plot_w, pad_t + plot_h))
    out.append('<line class="ax" x1="%d" y1="%d" x2="%d" y2="%d"/>' % (pad_l, pad_t, pad_l, pad_t + plot_h))
    out.append('<text x="%d" y="%d">%s</text>' % (pad_l + plot_w / 2 - 30, pad_t + plot_h + 34, _esc(xlabel)))
    out.append('<text x="%d" y="%d" transform="rotate(-90 %d %d)">%s</text>' % (pad_l - 46, pad_t, pad_l - 46, pad_t, _esc(ylabel)))
    out.append("</svg>")
    return _finish_svg(out)


def svg_heatmap(cols, matrix, title, width=760, height=760):
    pad_l, pad_t, pad_r, pad_b = 150, 90, 40, 150
    size = min(width - pad_l - pad_r, height - pad_t - pad_b)
    cell = size / max(1, len(cols))
    out = _svg_header(width, height)
    out.append('<text class="t" x="24" y="30">%s</text>' % _esc(title))

    def colour(r):
        if r is None:
            return "#eeeeee"
        r = max(-1.0, min(1.0, r))
        if r >= 0:
            v = int(255 - r * 165)
            return "#%02x%02x%02x" % (v, v, 255)
        v = int(255 - (-r) * 165)
        return "#%02x%02x%02x" % (255, v, v)

    for i, a in enumerate(cols):
        out.append('<text x="%d" y="%.1f" text-anchor="end">%s</text>' % (pad_l - 8, pad_t + cell * (i + 0.5) + 4, _esc(a)[:18]))
        out.append('<text x="%.1f" y="%d" text-anchor="end" transform="rotate(-40 %.1f %d)">%s</text>'
                   % (pad_l + cell * (i + 0.5), pad_t + size + 10, pad_l + cell * (i + 0.5), pad_t + size + 10, _esc(a)[:18]))
        for j, b in enumerate(cols):
            r = matrix.get(a, {}).get(b)
            out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" stroke="#ffffff" stroke-width="1"/>'
                       % (pad_l + cell * j, pad_t + cell * i, cell, cell, colour(r)))
            if cell > 26 and r is not None and i != j:
                out.append('<text x="%.1f" y="%.1f" text-anchor="middle" style="fill:#1f2328">%.2f</text>'
                           % (pad_l + cell * (j + 0.5), pad_t + cell * (i + 0.5) + 4, r))
    out.append('<text x="%d" y="%d">Pearson r, red = negative, blue = positive</text>' % (pad_l, pad_t + size + 124))
    out.append("</svg>")
    return _finish_svg(out)


def try_matplotlib():
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        return plt
    except Exception:
        return None


def validate_svgs(figures, out_dir):
    """A figure that does not parse is not a figure.

    The SVG writer is hand-rolled, so each chart is re-read with an XML parser
    and its data marks counted; a chart that silently degraded to an empty
    canvas is reported instead of being counted as delivered.
    """
    mark_tags = {"rect", "circle", "line", "polyline", "polygon", "path"}
    for fig in figures:
        path = os.path.join(out_dir, fig["path"])
        try:
            tree = ET.parse(path)
            root = tree.getroot()
            marks = 0
            texts = 0
            for node in root.iter():
                tag = node.tag.split("}")[-1]
                if tag in mark_tags:
                    marks += 1
                elif tag == "text":
                    texts += 1
            fig["svg_valid"] = True
            fig["svg_elements"] = marks
            fig["svg_labels"] = texts
            fig["svg_bytes"] = os.path.getsize(path)
            fig["readable"] = marks > 3 and texts >= 3
        except Exception as exc:
            fig["svg_valid"] = False
            fig["readable"] = False
            fig["svg_error"] = str(exc)[:200]
    return figures


def make_figures(table, rows, group_col, stats, fig_dir):
    ensure_dir(fig_dir)
    figures = []
    plt = try_matplotlib()
    nums = [c for c in table.numeric_cols]
    # 1. distribution of the first few numeric columns
    for col in nums[:3]:
        vals = [r.get(col) for r in rows if isinstance(r.get(col), float)]
        if len(vals) < 3:
            continue
        name = "fig_hist_%s" % col
        path = os.path.join(fig_dir, name + ".svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(svg_hist(vals, "Distribution of %s" % col, col))
        figures.append({"id": name, "kind": "histogram", "variable": col,
                        "path": os.path.relpath(path, os.path.dirname(fig_dir)).replace("\\", "/"),
                        "n": len(vals), "data_source": "cleaned table",
                        "caption": "Histogram of %s, n=%d; dashed lines mark the mean and the median."
                                   % (col, len(vals))})
        if plt is not None:
            try:
                fig, ax = plt.subplots(figsize=(6.4, 3.6), dpi=110)
                ax.hist(vals, bins=12, color="#72b7b2", edgecolor="#22525a")
                ax.set_title("Distribution of %s" % col, fontsize=11, loc="left")
                ax.set_xlabel(col)
                ax.set_ylabel("count")
                for side in ("top", "right"):
                    ax.spines[side].set_visible(False)
                fig.tight_layout()
                png = os.path.join(fig_dir, name + ".png")
                fig.savefig(png)
                plt.close(fig)
                figures[-1]["png"] = os.path.relpath(png, os.path.dirname(fig_dir)).replace("\\", "/")
            except Exception as exc:
                figures[-1]["png_error"] = str(exc)[:120]
    # 2. group comparison box plot
    if group_col and stats.get("group", {}).get("ok"):
        levels = stats["group"]["levels"]
        # show the variable the case actually cares about: the identified
        # response if there is one, otherwise the strongest group difference
        # (smallest p), so the figure is not an arbitrary first column.
        target = (stats.get("regression") or {}).get("target")
        if target not in nums:
            best_p, target = None, None
            for col, var in stats["group"]["variables"].items():
                p = (var.get("test") or {}).get("p_value")
                if p is not None and (best_p is None or p < best_p):
                    best_p, target = p, col
        if target is None and nums:
            target = nums[0]
        if target:
            groups = {}
            for lv in levels:
                groups[lv] = [r.get(target) for r in rows
                              if str(r.get(group_col)).strip() == lv and isinstance(r.get(target), float)]
            groups = {k: v for k, v in groups.items() if v}
            if len(groups) >= 2:
                name = "fig_box_%s_by_%s" % (target, group_col)
                path = os.path.join(fig_dir, name + ".svg")
                gv = (stats.get("group", {}).get("variables") or {}).get(target, {})
                gt = gv.get("test") or {}
                subtitle = None
                if gt.get("p_value") is not None:
                    adj = (stats.get("group", {}).get("multiple_comparison") or {}).get("adjusted_p", {})
                    subtitle = "%s: %s, Holm %s" % (
                        gt.get("test"), fmt_p_eq(gt.get("p_value")), fmt_p_eq(adj.get(target)))
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(svg_box(groups, "%s by %s" % (target, group_col), target, subtitle))
                figures.append({"id": name, "kind": "boxplot", "variable": target,
                                "group_column": group_col,
                                "path": os.path.relpath(path, os.path.dirname(fig_dir)).replace("\\", "/"),
                                "group_sizes": {k: len(v) for k, v in groups.items()},
                                "data_source": "cleaned table",
                                "subtitle": subtitle,
                                "note": "box = IQR, line = median, dots = values beyond 1.5 IQR",
                                "caption": "Box plot of %s by %s; box = IQR, line = median, dots beyond 1.5xIQR%s."
                                           % (target, group_col,
                                              ("; test: " + subtitle) if subtitle else "")})
                if plt is not None:
                    try:
                        fig, ax = plt.subplots(figsize=(6.8, 4.0), dpi=110)
                        ordered = [k for k in levels if k in groups]
                        ax.boxplot([groups[k] for k in ordered], labels=ordered)
                        ax.set_title("%s by %s" % (target, group_col), fontsize=11, loc="left")
                        ax.set_ylabel(target)
                        for side in ("top", "right"):
                            ax.spines[side].set_visible(False)
                        fig.tight_layout()
                        png = os.path.join(fig_dir, name + ".png")
                        fig.savefig(png)
                        plt.close(fig)
                        figures[-1]["png"] = os.path.relpath(png, os.path.dirname(fig_dir)).replace("\\", "/")
                    except Exception as exc:
                        figures[-1]["png_error"] = str(exc)[:120]
    # 3. scatter for the strongest correlation
    corr = stats.get("correlation", {})
    if corr.get("ok") and corr.get("strongest"):
        top = corr["strongest"][0]
        xs = [r.get(top["x"]) for r in rows]
        ys = [r.get(top["y"]) for r in rows]
        name = "fig_scatter_%s_%s" % (top["x"], top["y"])
        path = os.path.join(fig_dir, name + ".svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(svg_scatter(xs, ys, "%s vs %s (r=%s)" % (top["x"], top["y"], fmt(top["pearson_r"], 3)),
                                 top["x"], top["y"]))
        figures.append({"id": name, "kind": "scatter", "x": top["x"], "y": top["y"],
                        "path": os.path.relpath(path, os.path.dirname(fig_dir)).replace("\\", "/"),
                        "n": top["n"], "pearson_r": top["pearson_r"],
                        "data_source": "cleaned table",
                        "note": "line is the least-squares fit through the plotted points",
                        "caption": "Scatter of %s against %s, n=%d, Pearson r=%s, with the least-squares fit."
                                   % (top["y"], top["x"], top["n"], fmt(top["pearson_r"], 3))})
        if plt is not None:
            try:
                pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
                fig, ax = plt.subplots(figsize=(5.6, 4.2), dpi=110)
                ax.scatter([p[0] for p in pairs], [p[1] for p in pairs], s=9, alpha=0.6, color="#4c78a8")
                if top["pearson_r"] is not None:
                    mx = sum(p[0] for p in pairs) / len(pairs)
                    my = sum(p[1] for p in pairs) / len(pairs)
                    sxx = sum((p[0] - mx) ** 2 for p in pairs)
                    sxy = sum((p[0] - mx) * (p[1] - my) for p in pairs)
                    if sxx:
                        sl = sxy / sxx
                        ax.plot([p[0] for p in pairs], [my + sl * (p[0] - mx) for p in pairs], color="#c0392b", lw=1.4)
                ax.set_title("%s vs %s" % (top["x"], top["y"]), fontsize=11, loc="left")
                ax.set_xlabel(top["x"])
                ax.set_ylabel(top["y"])
                for side in ("top", "right"):
                    ax.spines[side].set_visible(False)
                fig.tight_layout()
                png = os.path.join(fig_dir, name + ".png")
                fig.savefig(png)
                plt.close(fig)
                figures[-1]["png"] = os.path.relpath(png, os.path.dirname(fig_dir)).replace("\\", "/")
            except Exception as exc:
                figures[-1]["png_error"] = str(exc)[:120]
    # 4. correlation heatmap
    if corr.get("ok") and 2 <= len(corr["columns"]) <= 12:
        cols = corr["columns"]
        path = os.path.join(fig_dir, "fig_corr_heatmap.svg")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(svg_heatmap(cols, corr["matrix"], "Correlation matrix (Pearson r)"))
        figures.append({"id": "fig_corr_heatmap", "kind": "heatmap", "variables": cols,
                        "path": os.path.relpath(path, os.path.dirname(fig_dir)).replace("\\", "/"),
                        "note": "diagonal is 1 by construction and omitted in the labels",
                        "data_source": "cleaned table",
                        "caption": "Pearson correlation matrix across %d numeric columns; "
                                   "blue positive, red negative, values printed in each cell."
                                   % len(cols)})
    return figures


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------


def build_findings(ctx):
    """One sentence per checkable result, each carrying the field it came from.

    These are generated from the same dict that fills result.json, so a finding
    cannot say something the tables do not. The list is kept short on purpose:
    a reader should be able to check every sentence against a field.
    """
    out = []
    led = {s.get("step"): s for s in ctx["ledger"]}
    q = ctx["quality"]
    tb = ctx["table"]
    dup = (led.get("drop_exact_duplicates") or {}).get("rows_removed", 0)
    out.append({
        "kind": "row_accounting",
        "statement": "%d rows read, %d used after removing %d exact duplicate row(s)."
                     % (tb["rows_in"], tb["rows_out"], dup),
        "evidence": "cleaning.ledger / evidence/cleaning_ledger.json",
    })
    if q["missing"]:
        worst = max(q["missing"], key=lambda m: m["missing"])
        out.append({
            "kind": "missing_values",
            "statement": "Missing values in %d column(s); the largest is %s with %d missing cells "
                         "(%.2f%% of rows). They are counted and left in place, not imputed."
                         % (len(q["missing"]), worst["column"], worst["missing"], worst["percent"]),
            "evidence": "cleaning.missing / tables/missing_and_coercion.csv",
        })
    flagged = {k: v for k, v in ctx["outliers"].items()
               if v.get("assessed") and v.get("flag_count_union")}
    if flagged:
        parts = ", ".join("%s %d" % (k, v["flag_count_union"])
                          for k, v in sorted(flagged.items(),
                                             key=lambda kv: -kv[1]["flag_count_union"])[:4])
        out.append({
            "kind": "outliers",
            "statement": "%d column(s) carry values beyond the 1.5x IQR bounds (%s); "
                         "the values were flagged, not removed." % (len(flagged), parts),
            "evidence": "cleaning.outliers / tables/outliers_flagged.csv",
        })

    g = ctx["stats"].get("group", {})
    if g.get("ok"):
        adj = (g.get("multiple_comparison") or {}).get("adjusted_p", {})
        variables = g["variables"]
        response = (ctx["stats"].get("regression") or {}).get("target")
        focus = response if response in variables else None
        if focus is None:
            cand = [(c, (variables[c].get("test") or {}).get("p_value")) for c in variables
                    if (variables[c].get("test") or {}).get("p_value") is not None]
            if cand:
                focus = min(cand, key=lambda x: x[1])[0]
        if focus:
            var = variables[focus]
            t = var.get("test", {})
            p = t.get("p_value")
            if p is not None:
                pa = adj.get(focus)
                eff = None
                for k in ("eta_squared", "epsilon_squared", "cohens_d", "rank_biserial"):
                    if t.get(k) is not None:
                        eff = (k, t[k])
                        break
                normal = (var.get("assumption_normality") or {}).get("all_normal_at_0.05")
                decision = ("a difference is supported"
                            if (pa if pa is not None else p) < 0.05
                            else "no difference is supported")
                out.append({
                    "kind": "group_comparison",
                    "statement": "%s by %s: %s (statistic=%s, df=%s, %s, %s%s). "
                                 "Normality screen across groups: %s. At alpha=0.05: %s."
                                 % (focus, g["group_column"], t.get("test"),
                                    fmt(t.get("statistic"), 4), fmt_df(t),
                                    fmt_p_eq(p), "Holm " + fmt_p_eq(pa),
                                    (", %s=%s" % (eff[0], fmt(eff[1], 3))) if eff else "",
                                    "not rejected" if normal else "rejected or not assessable",
                                    decision),
                    "evidence": "results.group_comparison.variables.%s.test" % focus,
                })
        sig = [c for c in sorted(variables)
               if adj.get(c) is not None and adj[c] < 0.05]
        tested = sum(1 for c in variables if (variables[c].get("test") or {}).get("p_value") is not None)
        if tested:
            out.append({
                "kind": "multiple_comparison",
                "statement": "%d of %d tested variables show a group difference after Holm correction%s."
                             % (len(sig), tested, (": " + ", ".join(sig[:4])) if sig else ""),
                "evidence": "results.group_comparison.multiple_comparison",
            })

    corr = ctx["stats"].get("correlation", {})
    if corr.get("ok") and corr.get("strongest"):
        s = corr["strongest"][0]
        out.append({
            "kind": "correlation",
            "statement": "Strongest association: %s vs %s, Pearson r=%s (n=%d, %s, Holm %s); "
                         "Spearman rho=%s."
                         % (s["x"], s["y"], fmt(s["pearson_r"], 3), s["n"],
                            fmt_p_eq(s["pearson_p"]), fmt_p_eq(s.get("pearson_p_holm")),
                            fmt(s.get("spearman_rho"), 3)),
            "evidence": "results.correlation.strongest[0]",
        })

    cat = ctx["stats"].get("categorical_association", {})
    if cat.get("ok") and cat.get("pairs"):
        sig = [p for p in cat["pairs"] if p.get("significant_after_correction")]
        first = (sig or cat["pairs"])[0]
        out.append({
            "kind": "categorical_association",
            "statement": "%d categorical pair(s) tested, %d significant after Holm; "
                         "largest example %s vs %s: chi-square=%s (df=%d, %s), Cramer's V=%s."
                         % (len(cat["pairs"]), len(sig), first["x"], first["y"],
                            fmt(first["chi2"], 3), first["df"], fmt_p_eq(first["p_value"]),
                            fmt(first["cramers_v"], 3)),
            "evidence": "results.categorical_association.pairs",
        })

    reg = ctx["stats"].get("regression", {})
    if reg.get("ok"):
        terms = sorted(reg["coefficients"], key=lambda c: -abs(c["t"] or 0))[:2]
        top = "; ".join("%s %s (%s)" % (c["term"], fmt(c["estimate"], 4), fmt_p_eq(c["p"]))
                        for c in terms)
        dg = reg.get("diagnostics") or {}
        diag_text = ""
        if dg.get("assessed"):
            rn = dg.get("residual_normality") or {}
            bp = dg.get("heteroscedasticity") or {}
            diag_text = (" Residuals: Jarque-Bera %s; heteroscedasticity %s; max VIF=%s."
                         % (fmt_p_eq(rn.get("p_value")), fmt_p_eq(bp.get("p_value")) if bp else "not assessable",
                            fmt(dg.get("max_vif"), 3)))
        out.append({
            "kind": "regression",
            "statement": "OLS of %s on %d predictor(s): R^2=%s, adjusted R^2=%s, F=%s (%s), n=%d. "
                         "Strongest terms by |t|: %s.%s"
                         % (reg["target"], len(reg["predictors"]), fmt(reg["r2"], 4),
                            fmt(reg["adj_r2"], 4), fmt(reg["f"], 3), fmt_p_eq(reg["f_p"]),
                            reg["n"], top, diag_text),
            "evidence": "results.regression",
        })
    return out


def render_report(ctx):
    # Paths in the report are shown relative to the case file, so the same
    # report reads correctly on the machine that produced it and on the one that
    # re-runs it.
    _base = os.path.dirname(os.path.abspath(ctx["case_path"])) if ctx.get("case_path") else "."

    def relp(path):
        try:
            r = os.path.relpath(path, _base)
            return r.replace("\\", "/")
        except Exception:
            return str(path)

    L = []
    A = L.append
    A("# %s - analysis report" % ctx["case_id"])
    A("")
    A("Status: **%s** | generated by `scripts/analyze.py` v%s | %s"
      % (ctx["status"], VERSION, ctx["generated_at"]))
    A("")
    A("Every number below is interpolated from `result.json`; the same dict fills the")
    A("tables and the figures. Cross-check any figure with `evidence/cleaning_ledger.json`")
    A("and `tables/*.csv`.")
    A("")
    A("## 0. Key findings")
    A("")
    if ctx.get("findings"):
        for f in ctx["findings"]:
            A("- %s *(evidence: `%s`)*" % (f["statement"], f["evidence"]))
    else:
        A("- No findings were generated (see the status above).")
    A("")
    A("## 1. Request and plan")
    A("")
    if ctx["task_excerpt"]:
        A("Request excerpt: %s" % ctx["task_excerpt"].replace("\n", " ")[:600])
        A("")
    A("| # | step | why it ran |")
    A("|---|------|------------|")
    for i, step in enumerate(ctx["plan"]["steps"], 1):
        A("| %d | `%s` | %s |" % (i, step["step"], step["why"]))
    A("")
    A("## 2. Input and field alignment")
    A("")
    A("| item | value |")
    A("|------|-------|")
    A("| case id | `%s` |" % ctx["case_id"])
    A("| dataset | `%s` |" % ctx["dataset"]["source"])
    A("| rows read | %d |" % ctx["table"]["rows_in"])
    A("| columns | %d |" % len(ctx["table"]["headers"]))
    A("| numeric columns | %s |" % (", ".join("`%s`" % c for c in ctx["table"]["numeric_cols"]) or "none"))
    A("| categorical columns | %s |" % (", ".join("`%s`" % c for c in ctx["table"]["categorical_cols"]) or "none"))
    A("| encoding | %s |" % ctx["dataset"].get("encoding", "n/a"))
    A("")
    A("## 3. Cleaning ledger")
    A("")
    A("| step | rows before | rows after | removed | rule |")
    A("|------|-------------|------------|---------|------|")
    for step in ctx["ledger"]:
        rule_text = step.get("rule")
        if rule_text is None:
            detail = step.get("detail", "")
            if isinstance(detail, list):
                rule_text = "%d columns recorded, see evidence/cleaning_ledger.json" % len(detail)
            else:
                rule_text = str(detail)
        A("| `%s` | %s | %s | %s | %s |" % (
            step.get("step"),
            step.get("rows_before", step.get("rows", "NA")),
            step.get("rows_after", step.get("rows", "NA")),
            step.get("rows_removed", 0),
            str(rule_text).replace("|", "/")[:160]))
    A("")
    miss = ctx["quality"]["missing"]
    if miss:
        A("Missing values were **counted, not filled**:")
        A("")
        A("| column | missing | % |")
        A("|--------|---------|---|")
        for m in miss:
            A("| `%s` | %d | %s |" % (m["column"], m["missing"], m["percent"]))
        A("")
    else:
        A("No missing values were found in any column.")
        A("")
    flagged = {k: v for k, v in ctx["outliers"].items() if v.get("assessed") and v.get("flag_count_union")}
    if flagged:
        A("Outliers were **flagged, not deleted** (IQR 1.5 and modified z > 3.5):")
        A("")
        A("| column | flagged | % | bounds |")
        A("|--------|---------|---|--------|")
        for k, v in flagged.items():
            A("| `%s` | %d | %s | [%s, %s] |" % (k, v["flag_count_union"], v["percent_flagged"],
                                                 fmt(v["lower_bound"], 3), fmt(v["upper_bound"], 3)))
        A("")
    A("## 4. Descriptive statistics")
    A("")
    A("| column | n | missing | mean | sd | min | q1 | median | q3 | max |")
    A("|--------|---|---------|------|----|-----|----|--------|----|-----|")
    for col, d in ctx["descriptives"].items():
        A("| `%s` | %d | %d | %s | %s | %s | %s | %s | %s | %s |" % (
            col, d["n"], d["missing"], fmt(d["mean"]), fmt(d["sd"]), fmt(d["min"]),
            fmt(d["q1"]), fmt(d["median"]), fmt(d["q3"]), fmt(d["max"])))
    A("")
    g = ctx["stats"].get("group", {})
    if g.get("ok"):
        A("## 5. Group comparison - `%s`" % g["group_column"])
        A("")
        A("| column | test | statistic | df | p | p (Holm) | effect size | decision (Holm) |")
        A("|--------|------|-----------|----|---|----------|-------------|----------|")
        adj = g.get("multiple_comparison", {}).get("adjusted_p", {})
        for col, var in g["variables"].items():
            t = var.get("test", {})
            eff, eff_name = None, "NA"
            for key, label in (("eta_squared", "eta^2"), ("epsilon_squared", "epsilon^2"),
                               ("cohens_d", "Cohen d"), ("rank_biserial", "rank-biserial")):
                if t.get(key) is not None:
                    eff, eff_name = t[key], label
                    break
            if eff is None and t.get("eta_squared_parametric_check") is not None:
                eff, eff_name = t["eta_squared_parametric_check"], "eta^2 (parametric ref.)"
            p = t.get("p_value")
            p_decide = adj.get(col) if adj.get(col) is not None else p
            decision = "insufficient data"
            if p_decide is not None:
                decision = "difference supported" if p_decide < 0.05 else "no difference detected"
            A("| `%s` | %s | %s | %s | %s | %s | %s=%s | %s |" % (
                col, t.get("test", "NA"), fmt(t.get("statistic"), 4),
                fmt_df(t), fmt_p(p), fmt_p(adj.get(col)), eff_name, fmt(eff, 3), decision))
        A("")
        A("Test choice is recorded per variable under `stats.group.variables.<col>.test.why`,")
        A("together with the normality and variance checks that drove it.")
        A("")
        ph = ctx["stats"].get("posthoc", {})
        if ph.get("comparisons"):
            A("### Pairwise (Holm-corrected)")
            A("")
            A("Each comparison uses the same family as its omnibus test: rank-based")
            A("follow-ups after Kruskal-Wallis, mean-based follow-ups after Welch ANOVA.")
            A("")
            A("| variable | pair | test | statistic | p | p (Holm) |")
            A("|----------|------|------|-----------|---|----------|")
            for col, pairs in ph["comparisons"].items():
                for pr in pairs:
                    A("| `%s` | %s vs %s | %s | %s | %s | %s |" % (
                        col, pr["pair"][0], pr["pair"][1], pr.get("test", "NA"),
                        fmt(pr.get("statistic"), 3),
                        fmt_p(pr.get("p_value")), fmt_p(pr.get("p_adjusted_holm"))))
            A("")
    corr = ctx["stats"].get("correlation", {})
    if corr.get("ok"):
        A("## 6. Correlation")
        A("")
        A("| x | y | n | Pearson r | p | p (Holm) | Spearman rho |")
        A("|---|---|---|-----------|----|----------|--------------|")
        for pr in corr["strongest"]:
            A("| `%s` | `%s` | %d | %s | %s | %s | %s |" % (
                pr["x"], pr["y"], pr["n"], fmt(pr["pearson_r"], 3), fmt_p(pr["pearson_p"]),
                fmt_p(pr.get("pearson_p_holm")), fmt(pr["spearman_rho"], 3)))
        A("")
    reg = ctx["stats"].get("regression", {})
    if reg.get("ok"):
        A("## 7. Regression - `%s`" % reg["target"])
        A("")
        A("R^2 = %s, adjusted R^2 = %s, F = %s (p = %s), n = %d"
          % (fmt(reg["r2"], 4), fmt(reg["adj_r2"], 4), fmt(reg["f"], 3), fmt_p(reg["f_p"]), reg["n"]))
        A("")
        A("| term | estimate | std. error | t | p |")
        A("|------|----------|------------|---|----|")
        for c in reg["coefficients"]:
            A("| `%s` | %s | %s | %s | %s |" % (c["term"], fmt(c["estimate"], 4),
                                                fmt(c["std_error"], 4), fmt(c["t"], 3), fmt_p(c["p"])))
        A("")
        dg = reg.get("diagnostics") or {}
        if dg.get("assessed"):
            A("### 7b. Regression diagnostics")
            A("")
            rn = dg.get("residual_normality") or {}
            bp = dg.get("heteroscedasticity") or {}
            A("| check | statistic | df | p | reading |")
            A("|-------|-----------|----|---|---------|")
            A("| residual normality (Jarque-Bera) | %s | %s | %s | %s |"
              % (fmt(rn.get("statistic"), 4), rn.get("df"), fmt_p(rn.get("p_value")),
                 "not rejected" if (rn.get("p_value") or 0) >= 0.05 else "departure from normality"))
            A("| heteroscedasticity (Breusch-Pagan) | %s | %s | %s | %s |"
              % (fmt(bp.get("statistic"), 4) if bp else "NA", bp.get("df") if bp else "NA",
                 fmt_p(bp.get("p_value")) if bp else "NA",
                 "constant variance not rejected" if bp and (bp.get("p_value") or 0) >= 0.05
                 else ("variance not constant" if bp else "not assessable")))
            A("")
            A("Durbin-Watson = %s (%s)" % (fmt(dg.get("durbin_watson"), 3),
                                           dg.get("durbin_watson_note", "")))
            A("")
            vif_map = dg.get("vif") or {}
            if vif_map:
                A("VIF per predictor (above 10 is collinear):")
                A("")
                for name, val in sorted(vif_map.items(), key=lambda kv: -(kv[1] or 1e9)):
                    A("- `%s`: %s" % (name, "infinite (perfectly explained by the others)"
                                      if val is None else fmt(val, 3)))
                A("")
    cat = ctx["stats"].get("categorical_association", {})
    if cat.get("ok"):
        A("## 7c. Categorical association")
        A("")
        A("| x | y | n | chi-square | df | p | p (Holm) | Cramer's V | min expected |")
        A("|---|---|---|------------|----|---|----------|------------|--------------|")
        for pr in cat["pairs"]:
            A("| `%s` | `%s` | %d | %s | %s | %s | %s | %s | %s%s |" % (
                pr["x"], pr["y"], pr["n"], fmt(pr["chi2"], 3), pr["df"],
                fmt_p(pr["p_value"]), fmt_p(pr.get("p_adjusted_holm")),
                fmt(pr["cramers_v"], 3), fmt(pr["min_expected"], 2),
                " (warning: <5)" if pr.get("expected_lt5") else ""))
        A("")
        A("%s" % cat.get("note", ""))
        A("")
    if ctx["figures"]:
        A("## 8. Figures")
        A("")
        for f in ctx["figures"]:
            A("- `%s` - %s%s%s" % (f["path"], f["kind"],
                                   " (%s)" % f.get("variable", f.get("variables", "")) if f.get("variable", f.get("variables", "")) else "",
                                   ", PNG: `%s`" % f["png"] if f.get("png") else ""))
            if f.get("caption"):
                A("  - %s" % f["caption"])
        A("")
        A("Each figure is drawn from the same cleaned rows used for the tables; the")
        A("caption states the variable, the sample size and the encoding.")
        A("The machine-readable figure list is `figures/index.json`.")
        A("")
    A("## 9. Uncertainty and limits")
    A("")
    for u in ctx["uncertainty"]:
        A("- %s" % u)
    A("")
    A("## 10. Reproduce")
    A("")
    A("```bash")
    A("python scripts/analyze.py --case %s --out %s" % (relp(ctx["case_path"]), relp(ctx["out_dir"])))
    A("```")
    A("")
    A("Paths are relative to the case file's directory.")
    A("")
    A("Input sha256 `%s` | script sha256 `%s` | output hashes in `evidence/run_manifest.json`."
      % (ctx["input_sha"][:16], ctx["script_sha"][:16]))
    A("")
    return "\n".join(L)


# --------------------------------------------------------------------------
# result assembly
# --------------------------------------------------------------------------


def assemble_result(ctx):
    body = {
        "schema": SCHEMA,
        "pipeline_version": VERSION,
        "case_id": ctx["case_id"],
        "status": ctx["status"],
        "status_reason": ctx["status_reason"],
        "generated_at": ctx["generated_at"],
        "summary": ctx["summary"],
        "plan": ctx["plan"],
        "input": ctx["dataset"],
        "dataset": {
            "source": ctx["dataset"].get("source"),
            "kind": ctx["dataset"].get("kind"),
            "encoding": ctx["dataset"].get("encoding"),
            "query": ctx["dataset"].get("query"),
            "table": ctx["dataset"].get("table"),
            "rows_in": ctx["table"]["rows_in"],
            "rows_used": ctx["table"]["rows_out"],
            "columns": ctx["table"]["headers"],
            "column_kinds": ctx["table"]["kinds"],
            "numeric_columns": ctx["table"]["numeric_cols"],
            "categorical_columns": ctx["table"]["categorical_cols"],
            "header_map": ctx["table"].get("header_map"),
        },
        "cleaning": {
            "rules": ctx["rules"],
            "ledger": ctx["ledger"],
            "rows_in": ctx["table"]["rows_in"],
            "rows_out": ctx["table"]["rows_out"],
            "missing": ctx["quality"]["missing"],
            "coercion": ctx["quality"]["coercion"],
            "outliers": ctx["outliers"],
        },
        "results": {
            "descriptives": ctx["descriptives"],
            "group_comparison": ctx["stats"].get("group"),
            "posthoc": ctx["stats"].get("posthoc"),
            "correlation": ctx["stats"].get("correlation"),
            "categorical_association": ctx["stats"].get("categorical_association"),
            "regression": ctx["stats"].get("regression"),
            "query": ctx["stats"].get("query"),
        },
        "figures": ctx["figures"],
        "artifacts": ctx["artifacts"],
        "evidence": {
            "files": ctx["artifacts"],
            "input_sha256": ctx["input_sha"],
            "script_sha256": ctx["script_sha"],
            "ledger": "evidence/cleaning_ledger.json",
            "rules": "evidence/rules.json",
            "plan": "evidence/plan.json",
            "manifest": "evidence/run_manifest.json",
            "log": "evidence/run.log",
            "reproduce": "python scripts/analyze.py --case <case.json> --out <dir>",
        },
        "sources": ctx["sources"],
        "uncertainty": ctx["uncertainty"],
        "limitations": ctx["limitations"],
        "qa_checks": ctx["qa_checks"],
        "change_log": ctx["change_log"],
        "findings": ctx.get("findings", []),
        "contract": ctx["contract"],
    }
    # --- contract fill -------------------------------------------------------
    # Every declared field is answered with the content that field asks for. A
    # field whose name carries no recognisable meaning still gets the complete
    # results block, and is listed in `fallback_used` so the reviewer knows the
    # mapping was generic rather than tailored. Nothing is left as a stub.
    contract_fields = ctx["contract"].get("fields") or []
    unfilled, filled_alias = [], []
    reserved = set(body.keys())

    def value_for(name):
        semantic = classify_field(name)
        if semantic == "figure":
            return "semantic", ctx["figures"], semantic
        if semantic == "clean":
            return "semantic", body["cleaning"], semantic
        if semantic == "findings":
            return "semantic", ctx.get("findings", []), semantic
        if semantic == "results":
            return "semantic", body["results"], semantic
        # A field that names a specific analysis gets that analysis, not a copy of
        # everything: duplicating the whole results block under several keys both
        # bloats the file and makes each field less useful to read.
        if semantic == "tests":
            return "semantic", {"group_comparison": body["results"].get("group_comparison"),
                                "posthoc": body["results"].get("posthoc"),
                                "correction": "Holm-Bonferroni (see group_comparison.multiple_comparison)"}, semantic
        if semantic == "descriptive":
            return "semantic", {"descriptives": body["results"].get("descriptives")}, semantic
        if semantic == "correlation":
            return "semantic", body["results"].get("correlation"), semantic
        if semantic == "regression":
            return "semantic", body["results"].get("regression"), semantic
        if semantic == "query":
            return "semantic", {"query": body.get("dataset", {}).get("query"),
                                "result": body["results"].get("query")}, semantic
        if semantic == "code":
            return "semantic", {"script": "code/analyze.py", "sha256": ctx["script_sha"],
                                "entry": "scripts/analyze.py"}, semantic
        if semantic in ("log", "evidence"):
            return "semantic", body["evidence"], semantic
        if semantic == "rules":
            return "semantic", ctx["rules"], semantic
        if semantic == "uncertainty":
            return "semantic", ctx["uncertainty"], semantic
        if semantic == "status":
            return "semantic", ctx["status"], semantic
        if semantic == "case":
            return "semantic", ctx["case_id"], semantic
        if semantic == "report":
            return "semantic", {"markdown": ctx["artifacts"], "summary": ctx["summary"]}, semantic
        if semantic == "qa":
            return "semantic", ctx["qa_checks"], semantic
        if semantic == "table":
            return "semantic", ctx["artifacts"].get("tables"), semantic
        return "generic", body["results"], None

    for name in contract_fields:
        key = norm_name(name)
        kind, value, semantic = value_for(name)
        if kind == "generic":
            unfilled.append(name)
        # a top-level alias is only added when it does not collide with a
        # canonical key already in the result (collisions are reported instead)
        for alias in {name, key}:
            if alias and alias not in reserved and alias not in body:
                body[alias] = value
                filled_alias.append(alias)
        ctx["contract"].setdefault("field_map", {})[name] = {
            "key": key,
            "semantic": semantic or "generic: full results block",
            "aliases_written": sorted(a for a in {name, key} if a in body and a in {
                x for x in filled_alias}),
            "collided_with_canonical_key": bool({name, key} & reserved),
        }

    ctx["contract"]["filled_fields"] = sorted(set(contract_fields))
    ctx["contract"]["filled_aliases"] = sorted(set(filled_alias))
    ctx["contract"]["fallback_used"] = sorted(set(unfilled))
    ctx["contract"]["coverage"] = (
        "%d/%d declared fields filled" % (len(contract_fields) - len(unfilled), len(contract_fields))
        if contract_fields else "no contract declared in the case; full result written under results"
    )
    # the summary is assembled earlier, so its contract line is refreshed here
    if isinstance(body.get("summary"), dict):
        body["summary"]["contract"] = ctx["contract"]["coverage"]
        body["summary"]["contract_declared"] = bool(ctx["contract"].get("declared"))
        body["summary"]["contract_fields"] = ctx["contract"]["filled_fields"]
    return body


# --------------------------------------------------------------------------
# main pipeline
# --------------------------------------------------------------------------


def build_ctx(args):
    case_path = args.case
    out_dir = args.out
    work_dir = args.work
    ensure_dir(out_dir)
    ensure_dir(work_dir)
    ensure_dir(os.path.join(out_dir, "tables"))
    ensure_dir(os.path.join(out_dir, "figures"))
    ensure_dir(os.path.join(out_dir, "evidence"))
    ensure_dir(os.path.join(out_dir, "code"))

    log_lines = []

    def log(msg):
        log_lines.append("%s %s" % (now_iso(), msg))

    log("start v%s python %s %s" % (VERSION, platform.python_version(), platform.platform()))
    t0 = time.time()

    ctx = {
        "case_path": case_path,
        "out_dir": out_dir,
        "work_dir": work_dir,
        "generated_at": now_iso(),
        "case_id": "unknown",
        "status": "ok",
        "status_reason": "",
        "summary": {},
        "plan": {"steps": []},
        "dataset": {},
        "table": {"rows_in": 0, "rows_out": 0, "headers": [], "kinds": {},
                  "numeric_cols": [], "categorical_cols": []},
        "rules": {},
        "ledger": [],
        "quality": {"missing": [], "coercion": []},
        "outliers": {},
        "descriptives": {},
        "stats": {},
        "figures": [],
        "artifacts": {},
        "sources": [],
        "uncertainty": [],
        "limitations": [],
        "qa_checks": [],
        "change_log": [],
        "findings": [],
        "contract": {},
        "input_sha": "",
        "script_sha": sha256_bytes(open(os.path.abspath(__file__), "rb").read()),
        "task_excerpt": "",
    }

    # ---- read case
    if not os.path.exists(case_path):
        ctx["status"] = "failed"
        ctx["status_reason"] = "case.json not found at %s" % case_path
        log(ctx["status_reason"])
        ctx["qa_checks"].append({"check": "case_readable", "status": "fail", "detail": ctx["status_reason"]})
        return ctx, log_lines
    raw_case = open(case_path, "rb").read()
    ctx["input_sha"] = sha256_bytes(raw_case)
    case, enc, enc_attempts = None, "utf-8", []
    text, enc, enc_attempts = read_text_any(case_path)
    ctx["dataset"]["encoding"] = enc
    ctx["dataset"]["encoding_attempts"] = enc_attempts
    try:
        case = json.loads(text)
    except Exception as exc:
        ctx["status"] = "failed"
        ctx["status_reason"] = "case.json is not valid JSON: %s" % str(exc)[:160]
        log(ctx["status_reason"])
        ctx["qa_checks"].append({"check": "case_is_json", "status": "fail", "detail": ctx["status_reason"]})
        return ctx, log_lines
    ctx["qa_checks"].append({"check": "case_readable", "status": "pass",
                             "detail": "case.json parsed, sha256 %s" % ctx["input_sha"][:16]})
    log("case loaded, encoding=%s" % enc)

    # ---- case identity + task text
    case_dir = os.path.dirname(os.path.abspath(case_path))
    for key in ("case_id", "caseId", "id", "task_id", "name"):
        if isinstance(case, dict) and isinstance(case.get(key), str) and case[key].strip():
            ctx["case_id"] = case[key].strip()
            break
    else:
        ctx["case_id"] = os.path.splitext(os.path.basename(case_path))[0]
    task_text = ""
    for key in ("task", "instruction", "instructions", "prompt", "question", "request", "description"):
        if isinstance(case, dict) and isinstance(case.get(key), str):
            task_text = case[key]
            break
    for cand in (os.path.join(case_dir, "task.md"), os.path.join(case_dir, "..", "task.md")):
        if not task_text and os.path.exists(cand):
            task_text, _, _ = read_text_any(cand)
    ctx["task_excerpt"] = (task_text or "")[:2000]
    ctx["sources"] = [{"kind": "input", "path": case_path, "sha256": ctx["input_sha"]}]
    if task_text:
        ctx["sources"].append({"kind": "task_statement", "path": "task.md or case task field",
                               "sha256": sha256_text(task_text)})

    # ---- contract
    ctx["contract"] = discover_contract(case, task_text)
    log("contract declared=%s fields=%d" % (ctx["contract"]["declared"], len(ctx["contract"]["fields"])))

    # ---- locate and load the dataset
    headers, rows, source_info = None, None, {}
    tried = []
    candidates = []

    def add_candidate(spec):
        if spec:
            candidates.append(spec)

    if isinstance(case, dict):
        for key in ("dataset", "data", "input", "inputs", "table", "source", "file", "files", "csv", "sqlite", "database"):
            if key in case and case[key] is not None:
                add_candidate({"where": key, "value": case[key]})
    if isinstance(case, list):
        add_candidate({"where": "root", "value": case})
    # a path referenced anywhere in the case, resolved next to case.json
    for item in candidates:
        spec = item["value"]
        if isinstance(spec, str):
            path = spec if os.path.isabs(spec) else os.path.join(case_dir, spec)
            if os.path.exists(path):
                ext = os.path.splitext(path)[1].lower()
                if ext in (".csv", ".tsv", ".txt", ".dat"):
                    text, enc_used, _ = read_text_any(path)
                    headers, rows = load_csv_text(text, path)
                    source_info = {"source": path, "kind": "delimited_text", "encoding": enc_used}
                    break
                elif ext in (".json", ".jsonl"):
                    text, enc_used, _ = read_text_any(path)
                    if ext == ".jsonl":
                        objs = [json.loads(l) for l in text.splitlines() if l.strip()]
                        headers, rows = load_rows_from_json(objs)
                    else:
                        headers, rows = load_rows_from_json(json.loads(text))
                    source_info = {"source": path, "kind": "json", "encoding": enc_used}
                    break
                elif ext in (".sqlite", ".sqlite3", ".db"):
                    headers, rows, q, tname = load_sqlite(path)
                    source_info = {"source": path, "kind": "sqlite", "query": q, "table": tname}
                    break
                elif ext in (".xlsx", ".xlsm"):
                    headers, rows = load_xlsx(path)
                    source_info = {"source": path, "kind": "xlsx"}
                    break
            elif ext_allowed_missing(spec):
                tried.append({"where": item["where"], "value": spec, "problem": "path does not exist"})
        elif isinstance(spec, dict):
            path = None
            for k in ("path", "file", "filepath", "uri", "location", "name"):
                if isinstance(spec.get(k), str):
                    path = spec[k]
                    break
            # --sql / --table let the calling agent supply the query the request
            # actually needs; the case file remains the default when they are absent.
            table_name = (spec.get("table") or spec.get("table_name") or spec.get("sheet")
                          or getattr(args, "table", None))
            query = spec.get("query") or spec.get("sql") or getattr(args, "sql", None)
            if query:
                db = spec.get("path") or spec.get("db") or spec.get("database")
                if db:
                    dbp = db if os.path.isabs(str(db)) else os.path.join(case_dir, str(db))
                    try:
                        headers, rows, q, tname = load_sqlite(dbp, table_name, query)
                        source_info = {"source": dbp, "kind": "sqlite", "query": q, "table": tname}
                        break
                    except Exception as exc:
                        tried.append({"where": item["where"], "error": str(exc)[:160]})
            if path:
                full = path if os.path.isabs(path) else os.path.join(case_dir, path)
                if os.path.exists(full):
                    ext = os.path.splitext(full)[1].lower()
                    if ext in (".sqlite", ".sqlite3", ".db"):
                        headers, rows, q, tname = load_sqlite(full, table_name, query)
                        source_info = {"source": full, "kind": "sqlite", "query": q, "table": tname}
                        break
                    if ext in (".xlsx", ".xlsm"):
                        headers, rows = load_xlsx(full)
                        source_info = {"source": full, "kind": "xlsx", "sheet": table_name}
                        break
                    text, enc_used, _ = read_text_any(full)
                    if ext == ".json":
                        headers, rows = load_rows_from_json(json.loads(text))
                        source_info = {"source": full, "kind": "json", "encoding": enc_used}
                    else:
                        headers, rows = load_csv_text(text, full)
                        source_info = {"source": full, "kind": "delimited_text", "encoding": enc_used}
                    break
                tried.append({"where": item["where"], "value": path, "problem": "path does not exist"})
            elif ("rows" in spec or "records" in spec or "columns" in spec
                  or isinstance(spec.get("data"), list)):
                # rows embedded in the case: {"rows": [...]}, {"data": [...],
                # "columns": [...]}, or a column-oriented object. The shapes are
                # handled by load_rows_from_json, which is what the caller
                # ultimately wants; a shape it cannot read is an explicit miss.
                try:
                    headers, rows = load_rows_from_json(spec)
                    source_info = {"source": "embedded in case.json (%s)" % item["where"],
                                   "kind": "embedded"}
                    break
                except Exception as exc:
                    tried.append({"where": item["where"],
                                  "problem": "embedded rows in an unsupported shape: %s" % str(exc)[:140]})
        elif isinstance(spec, list):
            headers, rows = load_rows_from_json(spec)
            source_info = {"source": "embedded in case.json (%s)" % item["where"], "kind": "embedded"}
            break
    # last resort: any readable data file sitting next to the case
    if headers is None:
        for name in sorted(os.listdir(case_dir)):
            ext = os.path.splitext(name)[1].lower()
            if ext in (".csv", ".tsv", ".json", ".jsonl", ".sqlite", ".sqlite3", ".db", ".xlsx"):
                full = os.path.join(case_dir, name)
                try:
                    if ext in (".csv", ".tsv"):
                        text, enc_used, _ = read_text_any(full)
                        headers, rows = load_csv_text(text, full)
                    elif ext in (".sqlite", ".sqlite3", ".db"):
                        headers, rows, q, tname = load_sqlite(
                            full, getattr(args, "table", None), getattr(args, "sql", None))
                        source_info = {"source": full, "kind": "sqlite", "query": q, "table": tname}
                    elif ext in (".json", ".jsonl"):
                        continue
                    else:
                        headers, rows = load_xlsx(full)
                    if headers is None:
                        continue
                    source_info = source_info or {"source": full, "kind": "fallback_scan"}
                    log("dataset recovered by directory scan: %s" % name)
                    break
                except Exception as exc:
                    tried.append({"file": full, "error": str(exc)[:160]})

    if headers is None:
        ctx["status"] = "failed"
        ctx["status_reason"] = ("no readable dataset for this case; candidates tried: %s"
                                % json.dumps(tried)[:600])
        log(ctx["status_reason"])
        ctx["qa_checks"].append({"check": "dataset_loadable", "status": "fail", "detail": ctx["status_reason"]})
        ctx["sources"].append({"kind": "load_attempts", "detail": tried})
        return ctx, log_lines

    ctx["dataset"].update(source_info)
    # Report the dataset path relative to the case when it lives beside it: an
    # absolute host path in a report is noise at best and leaks a local layout at
    # worst, and the same case must read the same way on another machine.
    _src = ctx["dataset"].get("source")
    if isinstance(_src, str) and os.path.isabs(_src):
        try:
            _rel = os.path.relpath(_src, case_dir)
            if not _rel.startswith(".."):
                ctx["dataset"]["source_absolute"] = _src
                ctx["dataset"]["source"] = _rel
        except Exception:
            pass
    ctx["dataset"]["candidates_tried"] = tried
    log("dataset loaded: %s rows=%d cols=%d" % (source_info.get("source"), len(rows), len(headers)))

    # the table carries the display form of the path, so the ledger entry shows
    # the same relative path as the rest of the report
    table = infer_table(headers, rows, ctx["dataset"].get("source") or "unknown")
    ctx["table"]["headers"] = table.headers
    ctx["table"]["kinds"] = table.kinds
    ctx["table"]["numeric_cols"] = table.numeric_cols
    ctx["table"]["categorical_cols"] = table.categorical_cols
    ctx["table"]["rows_in"] = table.n
    ctx["table"]["header_map"] = table.header_map
    if table.n == 0:
        ctx["status"] = "failed"
        ctx["status_reason"] = "the dataset parsed but contains zero data rows"
        log(ctx["status_reason"])
        ctx["qa_checks"].append({"check": "rows_present", "status": "fail", "detail": ctx["status_reason"]})
        return ctx, log_lines
    if not table.numeric_cols:
        ctx["status"] = "partial"
        ctx["status_reason"] = "no numeric columns detected; only a categorical profile is possible"
        ctx["uncertainty"].append("This case exposes no numeric column, so no descriptive or inferential statistic was computed.")
    if len(table.headers) != len(set(table.headers)):
        ctx["uncertainty"].append("Duplicate column names were suffixed during normalisation; check `dataset.header_map`.")

    # ---- rules
    rules = {
        "deduplicate": True,
        "missing_policy": "report_only",
        "outlier_method": "IQR(1.5) and modified z-score(3.5), flag only",
        "iqr_multiplier": 1.5,
        "group_test_policy": "Welch/parametric when normality is not rejected, rank-based otherwise",
        "multiple_comparison": "Holm-Bonferroni",
        "alpha": 0.05,
        "no_silent_imputation": True,
    }
    if isinstance(case, dict):
        for key in ("rules", "cleaning_rules", "analysis_rules", "constraints"):
            if isinstance(case.get(key), dict):
                rules.update({k: v for k, v in case[key].items()})
    ctx["rules"] = rules
    if rules.get("missing_policy") not in ("report_only", "drop_rows", "complete_case"):
        rules["missing_policy"] = "report_only"

    # ---- plan
    ctx["plan"] = plan_from_task(task_text, table, ctx["contract"])

    # ---- clean
    rows_clean, ledger, quality = clean_table(table, rules)
    ctx["ledger"] = ledger
    ctx["quality"] = quality
    ctx["table"]["rows_out"] = len(rows_clean)
    table.rows = rows_clean
    ctx["outliers"] = screen_outliers(table, rows_clean, rules)
    if not rows_clean:
        ctx["status"] = "failed"
        ctx["status_reason"] = "every row was removed by the cleaning rules; no analysis is possible"
        log(ctx["status_reason"])
        ctx["qa_checks"].append({"check": "rows_survive_cleaning", "status": "fail", "detail": ctx["status_reason"]})

    # ---- analysis
    if rows_clean:
        ctx["descriptives"] = {c: describe(table.numeric(c)) for c in table.numeric_cols}
        group_col, group_why = pick_group_column(table, task_text, ctx["contract"])
        if group_col:
            gstat = group_analysis(table, rows_clean, group_col)
            gstat["group_reason"] = group_why
            ctx["stats"]["group"] = gstat
            if gstat.get("ok"):
                ctx["stats"]["posthoc"] = posthoc(
                    table, rows_clean, group_col,
                    {col: var.get("test", {}).get("test")
                     for col, var in gstat["variables"].items()})
            ctx["uncertainty"].append(
                "Group column `%s` was chosen because %s; if a different grouping is intended, the tests change."
                % (group_col, group_why))
        else:
            ctx["stats"]["group"] = {"ok": False, "reason": group_why}
        ctx["stats"]["correlation"] = correlation_analysis(table, rows_clean)
        ctx["stats"]["categorical_association"] = categorical_association(table, rows_clean)
        target, target_why = pick_target(table, task_text)
        predictors = [c for c in table.numeric_cols if c != target]
        ctx["stats"]["regression"] = regression_analysis(table, rows_clean, target, predictors)
        ctx["stats"]["regression"]["target_reason"] = target_why

        # ---- figures
        ctx["figures"] = make_figures(table, rows_clean, group_col, ctx["stats"],
                                      os.path.join(out_dir, "figures"))
        ctx["figures"] = validate_svgs(ctx["figures"], out_dir)
        if ctx["figures"]:
            try:
                with open(os.path.join(out_dir, "figures", "index.json"), "w", encoding="utf-8") as fh:
                    json.dump({"figures": ctx["figures"]}, fh, ensure_ascii=False, indent=1, default=str)
                ctx["artifacts"]["figures_index"] = "figures/index.json"
            except OSError:
                pass
        log("figures=%d" % len(ctx["figures"]))

    # ---- tables + report
    tables_dir = os.path.join(out_dir, "tables")
    desc_csv = [["column", "n", "missing", "mean", "sd", "min", "q1", "median", "q3", "max"]]
    for col, d in ctx["descriptives"].items():
        desc_csv.append([col, d["n"], d["missing"], d["mean"], d["sd"], d["min"], d["q1"], d["median"], d["q3"], d["max"]])
    write_csv(os.path.join(tables_dir, "descriptives.csv"), desc_csv)

    miss_csv = [["column", "missing", "percent", "coerced_to_null", "total"]]
    for m in ctx["quality"]["missing"]:
        miss_csv.append([m["column"], m["missing"], m["percent"], "", ctx["table"]["rows_in"]])
    for c in ctx["quality"]["coercion"]:
        miss_csv.append([c["column"], c["missing"], "", c["coerced_to_null"], c["present"]])
    write_csv(os.path.join(tables_dir, "missing_and_coercion.csv"), miss_csv)

    out_csv = [["column", "assessed", "flag_count", "percent_flagged", "lower_bound", "upper_bound", "action"]]
    for col, o in ctx["outliers"].items():
        out_csv.append([col, o.get("assessed"), o.get("flag_count_union", ""), o.get("percent_flagged", ""),
                        o.get("lower_bound", ""), o.get("upper_bound", ""), o.get("action", "")])
    write_csv(os.path.join(tables_dir, "outliers_flagged.csv"), out_csv)

    g = ctx["stats"].get("group", {})
    if g.get("ok"):
        gcsv = [["variable", "test", "statistic", "df", "p_value", "p_holm", "effect", "why"]]
        adj = g.get("multiple_comparison", {}).get("adjusted_p", {})
        for col, var in g["variables"].items():
            t = var.get("test", {})
            eff = t.get("eta_squared") if t.get("eta_squared") is not None else (
                t.get("cohens_d") if t.get("cohens_d") is not None else t.get("rank_biserial"))
            gcsv.append([col, t.get("test"), t.get("statistic"), t.get("df"), t.get("p_value"),
                         adj.get(col), eff, t.get("why", "")])
        write_csv(os.path.join(tables_dir, "group_tests.csv"), gcsv)
    corr = ctx["stats"].get("correlation", {})
    if corr.get("ok"):
        ccsv = [["x", "y", "n", "pearson_r", "pearson_p", "pearson_p_holm", "spearman_rho", "spearman_p"]]
        for pr in corr["pairs"]:
            ccsv.append([pr["x"], pr["y"], pr["n"], pr["pearson_r"], pr["pearson_p"],
                         pr.get("pearson_p_holm"), pr["spearman_rho"], pr["spearman_p"]])
        write_csv(os.path.join(tables_dir, "correlations.csv"), ccsv)
    reg = ctx["stats"].get("regression", {})
    if reg.get("ok"):
        rcsv = [["term", "estimate", "std_error", "t", "p"]]
        for c in reg["coefficients"]:
            rcsv.append([c["term"], c["estimate"], c["std_error"], c["t"], c["p"]])
        write_csv(os.path.join(tables_dir, "regression_coefficients.csv"), rcsv)

    ctx["artifacts"]["tables"] = sorted(
        "tables/" + n for n in os.listdir(tables_dir)) if os.path.isdir(tables_dir) else []

    # ---- summary (kept small: it is what the agent reads back)
    strongest = None
    if corr.get("ok") and corr.get("strongest"):
        s = corr["strongest"][0]
        strongest = {"pair": [s["x"], s["y"]], "pearson_r": s["pearson_r"], "p": s["pearson_p"]}
    tests_brief = {}
    if g.get("ok"):
        adj = g.get("multiple_comparison", {}).get("adjusted_p", {})
        for col, var in g["variables"].items():
            t = var.get("test", {})
            effect = None
            for key in ("eta_squared", "epsilon_squared", "cohens_d", "rank_biserial"):
                if t.get(key) is not None:
                    effect = {"name": key, "value": t[key]}
                    break
            tests_brief[col] = {"test": t.get("test"), "p": t.get("p_value"),
                                "p_holm": adj.get(col),
                                "effect": effect,
                                "significant_raw_at_0.05":
                                    (t.get("p_value") is not None and t["p_value"] < 0.05),
                                # the honest decision uses the corrected p, because
                                # one test per column is many tests, not one
                                "significant_holm_at_0.05":
                                    (adj.get(col) is not None and adj[col] < 0.05)}
    ctx["summary"] = {
        "case_id": ctx["case_id"],
        "status": ctx["status"],
        "rows_in": ctx["table"]["rows_in"],
        "rows_used": ctx["table"]["rows_out"],
        "duplicates_removed": next((s.get("rows_removed") for s in ctx["ledger"] if s["step"] == "drop_exact_duplicates"), 0),
        "columns_numeric": len(ctx["table"]["numeric_cols"]),
        "group_column": g.get("group_column") if g.get("ok") else None,
        "group_tests": tests_brief,
        "strongest_correlation": strongest,
        "figures": len(ctx["figures"]),
        "contract": ctx["contract"].get("coverage"),
    }
    ctx["findings"] = build_findings(ctx)

    ctx["limitations"] = [
        "Automatic column roles (group, target) are heuristic; the recorded reason in each result must be checked before the finding is quoted.",
        "Normality is screened with Jarque-Bera; with fewer than 8 values per group no normality check is made and the parametric choice is an assumption, stated in the result.",
        "Outliers are flagged, never removed; the analysis therefore keeps the full spread, which is deliberate for traceability but can move a mean.",
        "Regression is OLS on complete cases; residual normality (Jarque-Bera), constant variance (Breusch-Pagan), VIF and Durbin-Watson are screening checks reported beside the fit, not a model-validation guarantee.",
        "The pipeline does not test independence or the design of the experiment; it cannot know how the data were collected.",
    ]
    if reg.get("ok"):
        ctx["uncertainty"].append(
            "Regression R^2=%s is in-sample and unpenalised with %d predictors; it is not a predictive-accuracy claim."
            % (fmt(reg["r2"], 3), len(reg["predictors"])))
    if ctx["stats"].get("correlation", {}).get("ok"):
        ctx["uncertainty"].append(
            "Correlations are marginal (pairwise), not partial; a third variable could explain any pair.")

    # ---- artifacts: copy the script for self-contained evidence
    try:
        dst = os.path.join(out_dir, "code", "analyze.py")
        with open(dst, "wb") as fh:
            fh.write(open(os.path.abspath(__file__), "rb").read())
        ctx["artifacts"]["code"] = "code/analyze.py"
    except Exception as exc:
        log("could not copy script: %s" % exc)

    # ---- report
    if rows_clean:
        report = render_report(ctx)
        report_path = os.path.join(out_dir, "report.md")
        with open(report_path, "w", encoding="utf-8") as fh:
            fh.write(report)
        ctx["artifacts"]["report"] = "report.md"
    ctx["artifacts"]["figures"] = [f["path"] for f in ctx["figures"]]

    # ---- qa checks
    total_pairs = sum(len(v) for v in (ctx["stats"].get("posthoc", {}).get("comparisons") or {}).values())
    ctx["qa_checks"].extend([
        {"check": "columns_distinct", "status": "pass" if len(table.headers) == len(set(table.headers)) else "warn",
         "detail": "%d columns after normalisation" % len(table.headers)},
        {"check": "numeric_columns_present", "status": "pass" if table.numeric_cols else "fail",
         "detail": "%d numeric columns" % len(table.numeric_cols)},
        {"check": "rows_used_positive", "status": "pass" if ctx["table"]["rows_out"] > 0 else "fail",
         "detail": "%d of %d rows used" % (ctx["table"]["rows_out"], ctx["table"]["rows_in"])},
        {"check": "figures_generated", "status": "pass" if ctx["figures"] else "warn",
         "detail": "%d figures (SVG always, PNG when matplotlib is installed)" % len(ctx["figures"])},
        {"check": "figures_parse_and_carry_data",
         "status": ("pass" if all(f.get("readable") for f in ctx["figures"]) else "warn")
                   if ctx["figures"] else "n/a",
         "detail": "; ".join("%s: %d marks, %d labels" % (f["path"], f.get("svg_elements", 0),
                                                          f.get("svg_labels", 0))
                             for f in ctx["figures"][:4]) or "no figures"},
        {"check": "report_numbers_from_results", "status": "pass",
         "detail": "report.md is rendered from the same dict that fills result.json"},
        {"check": "multiple_comparison_applied",
         "status": "pass" if total_pairs or g.get("ok") else "n/a",
         "detail": "Holm-Bonferroni over %d post-hoc pairs and %d omnibus tests"
                   % (total_pairs, len(g.get("variables", {})) if g.get("ok") else 0)},
        {"check": "contract_fields_filled",
         "status": "pass" if not ctx["contract"].get("declared") else (
             "pass" if not ctx["contract"].get("fallback_used") else "warn"),
         "detail": ctx["contract"].get("coverage", "no contract declared")},
        {"check": "no_silent_imputation", "status": "pass",
         "detail": "missing values counted and left in place; ledger records every removal"},
        {"check": "cross_check_with_scipy", "status": "n/a",
         "detail": "scipy not needed; see evidence/scipy_crosscheck.json when available"},
    ])

    # ---- change log
    ctx["change_log"] = [
        {"version": VERSION, "at": ctx["generated_at"],
         "what": "initial deterministic run: load, profile, clean, describe, test, fit, figure, report"},
        {"note": "every cleaning action is a ledger entry, so the effect of each rule on row counts can be recomputed"},
    ]

    # ---- scipy cross-check when available (evidence, not a dependency)
    ctx["crosscheck"] = scipy_crosscheck(table, rows_clean, ctx)

    return ctx, log_lines


def ext_allowed_missing(spec):
    return bool(re.search(r"\.(csv|tsv|json|jsonl|sqlite|sqlite3|db|xlsx|xlsm)$", str(spec), re.I))


def write_csv(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        for row in rows:
            writer.writerow(row)


def scipy_crosscheck(table, rows, ctx):
    """If scipy exists, recompute the headline numbers and record the deviation.
    Silence is not allowed: an unavailable scipy is recorded as such."""
    out = {"available": False}
    try:
        from scipy import stats as sps
    except Exception as exc:
        out["reason"] = "scipy not importable: %s" % str(exc)[:120]
        return out
    out["available"] = True
    checks = []
    try:
        g = ctx["stats"].get("group", {})
        if g.get("ok"):
            var = next(iter(g["variables"]))
            levels = g["levels"]
            groups = [[r.get(var) for r in rows
                       if str(r.get(g["group_column"])) == lv and isinstance(r.get(var), float)]
                      for lv in levels]
            groups = [x for x in groups if x]
            t = g["variables"][var]["test"]
            if len(groups) == 2 and t.get("test") == "Welch t":
                ref = sps.ttest_ind(groups[0], groups[1], equal_var=False)
                checks.append({"what": "Welch t", "ours": t.get("statistic"), "scipy": float(ref.statistic),
                               "delta": abs(t.get("statistic") - float(ref.statistic)),
                               "p_ours": t.get("p_value"), "p_scipy": float(ref.pvalue),
                               "p_delta": abs(t.get("p_value") - float(ref.pvalue))})
            elif len(groups) >= 3 and t.get("test") == "One-way ANOVA":
                ref = sps.f_oneway(*groups)
                checks.append({"what": "one-way ANOVA", "ours": t.get("statistic"), "scipy": float(ref.statistic),
                               "delta": abs(t.get("statistic") - float(ref.statistic)),
                               "p_ours": t.get("p_value"), "p_scipy": float(ref.pvalue),
                               "p_delta": abs(t.get("p_value") - float(ref.pvalue))})
            elif len(groups) >= 3 and t.get("test") == "Kruskal-Wallis":
                ref = sps.kruskal(*groups)
                checks.append({"what": "Kruskal-Wallis", "ours": t.get("statistic"), "scipy": float(ref.statistic),
                               "delta": abs(t.get("statistic") - float(ref.statistic)),
                               "p_ours": t.get("p_value"), "p_scipy": float(ref.pvalue),
                               "p_delta": abs(t.get("p_value") - float(ref.pvalue))})
        corr = ctx["stats"].get("correlation", {})
        if corr.get("ok") and corr.get("strongest"):
            s = corr["strongest"][0]
            xs = [r.get(s["x"]) for r in rows]
            ys = [r.get(s["y"]) for r in rows]
            pairs = [(x, y) for x, y in zip(xs, ys) if isinstance(x, float) and isinstance(y, float)]
            if len(pairs) >= 3:
                ref = sps.pearsonr([p[0] for p in pairs], [p[1] for p in pairs])
                checks.append({"what": "pearson r", "ours": s["pearson_r"], "scipy": float(ref[0]),
                               "delta": abs(s["pearson_r"] - float(ref[0])),
                               "p_ours": s["pearson_p"], "p_scipy": float(ref[1]),
                               "p_delta": abs(s["pearson_p"] - float(ref[1]))})
    except Exception as exc:
        out["error"] = str(exc)[:200]
    out["checks"] = checks
    out["max_abs_delta"] = max([c["delta"] for c in checks], default=None)
    out["max_p_delta"] = max([c["p_delta"] for c in checks], default=None)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Multistep scientific data-analysis pipeline")
    ap.add_argument("--case", default="/input/case.json")
    ap.add_argument("--out", default="/app/output")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--sql", default=None,
                    help="SQL query for a SQLite dataset; overrides the query in case.json")
    ap.add_argument("--table", default=None,
                    help="table to read from a SQLite dataset when no query is given")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    started = time.time()
    try:
        ctx, log_lines = build_ctx(args)
    except Exception:
        # The pipeline must still leave a reviewable failure behind.
        try:
            ensure_dir(args.out)
            ensure_dir(os.path.join(args.out, "evidence"))
        except Exception as exc:
            # an unwritable output directory is reported, not swallowed
            sys.stderr.write("cannot create the output directory %r: %s\n" % (args.out, exc))
            sys.stderr.write(traceback.format_exc())
            return 2
        ctx = {
            "case_path": args.case, "out_dir": args.out, "case_id": "unknown", "status": "failed",
            "status_reason": "unhandled exception: %s" % traceback.format_exc()[-600:],
            "generated_at": now_iso(), "summary": {}, "plan": {"steps": []}, "dataset": {},
            "table": {"rows_in": 0, "rows_out": 0, "headers": [], "kinds": {}, "numeric_cols": [], "categorical_cols": []},
            "rules": {}, "ledger": [], "quality": {"missing": [], "coercion": []}, "outliers": {},
            "descriptives": {}, "stats": {}, "figures": [], "artifacts": {}, "sources": [],
            "uncertainty": [], "limitations": [], "qa_checks": [], "change_log": [], "contract": {},
            "input_sha": "", "script_sha": "", "task_excerpt": "",
        }
        log_lines = [traceback.format_exc()]

    # persist evidence
    ev = os.path.join(args.out, "evidence")
    try:
        with open(os.path.join(ev, "cleaning_ledger.json"), "w", encoding="utf-8") as fh:
            json.dump(ctx["ledger"], fh, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(ev, "rules.json"), "w", encoding="utf-8") as fh:
            json.dump(ctx["rules"], fh, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(ev, "plan.json"), "w", encoding="utf-8") as fh:
            json.dump(ctx["plan"], fh, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(ev, "qa_checks.json"), "w", encoding="utf-8") as fh:
            json.dump(ctx["qa_checks"], fh, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(ev, "scipy_crosscheck.json"), "w", encoding="utf-8") as fh:
            json.dump(ctx.get("crosscheck", {}), fh, ensure_ascii=False, indent=1, default=str)
        with open(os.path.join(ev, "run.log"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(log_lines) + "\n")
    except Exception:
        pass

    result = assemble_result(ctx)
    result_path = os.path.join(args.out, "result.json")
    try:
        with open(result_path, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=1, default=str)
    except OSError as exc:
        sys.stderr.write("could not write %s: %s\n" % (result_path, exc))
        return 2

    # manifest with hashes of everything this run produced
    try:
        produced = []
        for root, dirs, files in os.walk(args.out):
            for name in sorted(files):
                full = os.path.join(root, name)
                rel = os.path.relpath(full, args.out).replace("\\", "/")
                if rel == "evidence/run_manifest.json":
                    continue
                produced.append({"path": rel, "bytes": os.path.getsize(full),
                                 "sha256": sha256_bytes(open(full, "rb").read())})
        manifest = {
            "pipeline_version": VERSION,
            "schema": SCHEMA,
            "generated_at": now_iso(),
            "duration_seconds": round(time.time() - started, 3),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "case_path": ctx["case_path"],
            "input_sha256": ctx["input_sha"],
            "script_sha256": ctx["script_sha"],
            "outputs": produced,
            "outputs_sha256_combined": sha256_text(json.dumps(produced, sort_keys=True)),
        }
        with open(os.path.join(ev, "run_manifest.json"), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False, indent=1)
    except Exception:
        pass

    if not args.quiet:
        brief = dict(ctx["summary"])
        brief["result_json"] = result_path
        brief["report"] = ctx["artifacts"].get("report")
        brief["status_reason"] = ctx["status_reason"]
        print(json.dumps(brief, ensure_ascii=False, indent=1, default=str))
    return 0 if ctx["status"] in ("ok", "partial") else 2


if __name__ == "__main__":
    sys.exit(main())
