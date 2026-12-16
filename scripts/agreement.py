"""Two-rater agreement on nominal codes: Cohen's kappa and companions.

All functions take two equal-length sequences of category labels (one per
grant, one sequence per rater). Labels are compared as strings, so a
structural null can be passed as its own label when wanted.

- ``cohen_kappa``: unweighted Cohen's kappa (chance = product of each rater's
  own marginals).
- ``kappa_max``: the largest kappa attainable given the two raters' marginals.
- ``per_code``: one-vs-rest 2x2 statistics per code: kappa (equal to Lin's
  CCC on the 0/1 indicators), positive specific agreement and each rater's
  prevalence.
- ``stuart_maxwell``: test of marginal homogeneity (do the raters use codes
  at the same rates?).
- ``bootstrap_ci``: percentile CI for any statistic, resampling grants
  (optionally within strata), reporting how many replicates were undefined.

Two gradings of the same grant (no chance correction):

- ``jaccard``: Jaccard index between two sets of codes.
- ``gorodkin_rk``: multiclass Matthews correlation (Gorodkin's R_K) of a
  K x K table of paired codes.
- ``cluster_bootstrap``: percentile CI resampling clusters (grants), keeping
  every pair of a drawn cluster.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Sequence

import numpy as np


def _table(a: Sequence, b: Sequence) -> tuple[list, np.ndarray]:
    if len(a) != len(b):
        raise ValueError("raters must label the same items")
    cats = sorted(set(map(str, a)) | set(map(str, b)))
    idx = {c: i for i, c in enumerate(cats)}
    t = np.zeros((len(cats), len(cats)))
    for x, y in zip(a, b):
        t[idx[str(x)], idx[str(y)]] += 1
    return cats, t


def cohen_kappa(a: Sequence, b: Sequence) -> float:
    """Unweighted Cohen's kappa; NaN when chance agreement is 1."""
    _, t = _table(a, b)
    n = t.sum()
    if n == 0:
        return math.nan
    po = np.trace(t) / n
    pe = float((t.sum(1) / n) @ (t.sum(0) / n))
    return math.nan if pe >= 1 else (po - pe) / (1 - pe)


def kappa_max(a: Sequence, b: Sequence) -> float:
    """Maximum kappa attainable with these two sets of marginals."""
    _, t = _table(a, b)
    n = t.sum()
    r, c = t.sum(1) / n, t.sum(0) / n
    pe = float(r @ c)
    pmax = float(np.minimum(r, c).sum())
    return math.nan if pe >= 1 else (pmax - pe) / (1 - pe)


def krippendorff_alpha_nominal(a: Sequence, b: Sequence) -> float:
    """Krippendorff's alpha (nominal, two raters, no missing values).

    Chance uses the marginal pooled across both raters, so a difference in the
    raters' base rates lowers alpha relative to kappa.
    """
    _, t = _table(a, b)
    n = t.sum()
    if n == 0:
        return math.nan
    pooled = (t.sum(1) + t.sum(0)) / (2 * n)
    do = 1 - np.trace(t) / n
    # expected disagreement for pairable values (2n values, without replacement)
    m = 2 * n
    de = 1 - float(((pooled * m) * (pooled * m - 1)).sum() / (m * (m - 1)))
    return math.nan if de == 0 else 1 - do / de


def per_code(a: Sequence, b: Sequence) -> list[dict]:
    """One-vs-rest statistics for each code either rater used."""
    a, b = list(map(str, a)), list(map(str, b))
    n = len(a)
    out = []
    for code in sorted(set(a) | set(b)):
        x = [v == code for v in a]
        y = [v == code for v in b]
        both = sum(p and q for p, q in zip(x, y))
        only_a = sum(p and not q for p, q in zip(x, y))
        only_b = sum(q and not p for p, q in zip(x, y))
        denom = 2 * both + only_a + only_b
        out.append(
            {
                "code": code,
                "n_rater_a": both + only_a,
                "n_rater_b": both + only_b,
                "n_both": both,
                "kappa": cohen_kappa(x, y),
                "positive_agreement": both * 2 / denom if denom else math.nan,
                "n": n,
            }
        )
    return out


def stuart_maxwell(a: Sequence, b: Sequence) -> dict:
    """Stuart-Maxwell test of marginal homogeneity.

    Categories used by neither rater off the diagonal carry no information and
    are dropped; one remaining category is dropped to make the covariance
    matrix invertible.
    """
    from scipy.stats import chi2

    cats, t = _table(a, b)
    off = t - np.diag(np.diag(t))
    keep = [i for i in range(len(cats)) if off[i].sum() + off[:, i].sum() > 0]
    if len(keep) < 2:
        return {"statistic": 0.0, "df": 0, "p_value": 1.0}
    t = t[np.ix_(keep, keep)]
    d = (t.sum(1) - t.sum(0))[:-1]
    s = -(t + t.T)[:-1, :-1]
    np.fill_diagonal(s, (t.sum(1) + t.sum(0) - 2 * np.diag(t))[:-1])
    stat = float(d @ np.linalg.pinv(s) @ d)
    df = len(d)
    return {"statistic": stat, "df": df, "p_value": float(chi2.sf(stat, df))}


def bootstrap_ci(
    a: Sequence,
    b: Sequence,
    stat: Callable[[Sequence, Sequence], float],
    strata: Sequence | None = None,
    n_boot: int = 2000,
    seed: int = 0,
    level: float = 0.95,
) -> dict:
    """Percentile bootstrap CI, resampling items (within strata if given)."""
    a, b = np.asarray(list(map(str, a))), np.asarray(list(map(str, b)))
    rng = np.random.default_rng(seed)
    groups = (
        [np.arange(len(a))]
        if strata is None
        else [
            np.flatnonzero(np.asarray(strata) == s)
            for s in sorted(Counter(map(str, strata)))
        ]
    )
    vals = []
    for _ in range(n_boot):
        ix = np.concatenate([rng.choice(g, size=len(g), replace=True) for g in groups])
        vals.append(stat(a[ix], b[ix]))
    vals = np.asarray(vals, dtype=float)
    ok = vals[~np.isnan(vals)]
    lo, hi = (
        np.quantile(ok, [(1 - level) / 2, 1 - (1 - level) / 2])
        if len(ok)
        else (math.nan, math.nan)
    )
    return {
        "estimate": stat(a, b),
        "lo": float(lo),
        "hi": float(hi),
        "undefined_share": float(1 - len(ok) / n_boot),
    }


def jaccard(a, b) -> float:
    """Jaccard index of two collections of codes: |A & B| / |A | B|.

    Nulls (None, NaN, '') are dropped and repeats count once. 1 = the same
    codes, 0 = no code in common. Two empty sets count as the same codes (1).
    """

    def clean(x) -> set:
        return {
            str(v)
            for v in x
            if v is not None
            and not (isinstance(v, float) and math.isnan(v))
            and v != ""
        }

    a, b = clean(a), clean(b)
    union = a | b
    return 1.0 if not union else len(a & b) / len(union)


def gorodkin_rk(table) -> float:
    """Multiclass Matthews correlation (Gorodkin's R_K) of a K x K table.

    table[i, j] = number of pairs with code i in the first grading and code
    j in the second. 1 = the same code in every pair; 0 = no association.
    The value is the same for the transposed table. NaN when either grading
    uses a single code (the denominator is zero) or the table is empty.
    """
    t = np.asarray(table, dtype=float)
    n = t.sum()
    row, col = t.sum(1), t.sum(0)
    num = np.trace(t) * n - row @ col
    den = math.sqrt((n * n - row @ row) * (n * n - col @ col))
    return float(num / den) if den > 0 else math.nan


def cluster_bootstrap(
    per_cluster,
    stats: dict[str, Callable[[np.ndarray], float]],
    n_boot: int = 2000,
    seed: int = 0,
    level: float = 0.95,
) -> dict[str, dict]:
    """Percentile CIs from resampling clusters, not the items inside them.

    per_cluster: array of shape (clusters, m) holding each cluster's ADDITIVE
    summary (sums, counts, a flattened table of its pairs). A replicate draws
    as many clusters as there are, with replacement, and adds up their rows,
    so every pair of a drawn cluster stays together. Each function in
    ``stats`` maps such a length-m total to a number; all of them are
    evaluated on the same replicates.

    Returns, per statistic: estimate (on the data), lo, hi and
    undefined_share (replicates where it was NaN, left out of the interval).
    """
    x = np.asarray(per_cluster, dtype=float)
    c = len(x)
    rng = np.random.default_rng(seed)
    draws = rng.multinomial(c, np.full(c, 1 / c), size=n_boot) @ x
    q = [(1 - level) / 2, 1 - (1 - level) / 2]
    out = {}
    for name, f in stats.items():
        vals = np.array([f(d) for d in draws], dtype=float)
        ok = vals[~np.isnan(vals)]
        lo, hi = np.quantile(ok, q) if len(ok) else (math.nan, math.nan)
        out[name] = {
            "estimate": float(f(x.sum(0))),
            "lo": float(lo),
            "hi": float(hi),
            "undefined_share": float(1 - len(ok) / n_boot),
        }
    return out
