"""Statistical inference shared by every QUANT laboratory.

  ols               y = X b + e, with classical, White (HC1) or Newey-West (HAC) standard errors
  diebold_mariano   is the mean loss difference d_t = L(baseline) - L(model) above zero? HAC variance
  stationary_ci     Politis-Romano stationary bootstrap interval of a mean (dependent data)
  ljung_box, arch_lm, jarque_bera   residual autocorrelation, conditional heteroskedasticity, normality

Holm and Benjamini-Hochberg corrections and the purge rules are NOT re-implemented here; they come from
signal_intel.validation.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from quant_research import special

SEED, BOOTSTRAP = 7, 2000


def hac_bandwidth(n: int) -> int:
    """Newey-West rule of thumb: floor(4 (n/100)^(2/9))."""
    return max(1, int(4 * (n / 100) ** (2 / 9)))


def long_run_variance(x: np.ndarray, lags: int | None = None) -> float:
    """Newey-West long-run variance of x (Bartlett weights, always >= 0)."""
    x = np.asarray(x, float)
    n = len(x)
    e = x - x.mean()
    lags = hac_bandwidth(n) if lags is None else lags
    out = float(e @ e) / n
    for k in range(1, min(lags, n - 1) + 1):
        out += 2 * (1 - k / (lags + 1)) * float(e[k:] @ e[:-k]) / n
    return max(out, 0.0)


def ols(y: Any, x: Any, cov: str = "HAC", lags: int | None = None) -> dict[str, Any]:
    """x must already contain the constant column if one is wanted."""
    y, x = np.asarray(y, float), np.asarray(x, float)
    if x.ndim == 1:
        x = x[:, None]
    n, k = x.shape
    if n <= k:
        raise ValueError("OLS needs more observations than regressors")
    if np.linalg.matrix_rank(x) < k:
        raise ValueError("OLS regressors are collinear")
    inv = np.linalg.inv(x.T @ x)
    b = inv @ x.T @ y
    e = y - x @ b
    if cov == "classical":
        v = inv * float(e @ e) / (n - k)
    else:
        u = x * e[:, None]
        s = u.T @ u
        if cov == "HAC":
            q = hac_bandwidth(n) if lags is None else lags
            for j in range(1, q + 1):
                g = u[j:].T @ u[:-j]
                s = s + (1 - j / (q + 1)) * (g + g.T)
        elif cov != "HC1":
            raise ValueError("cov must be classical, HC1 or HAC")
        v = inv @ s @ inv * n / (n - k)
    se = np.sqrt(np.diag(v))
    t = b / se
    centred = y - y.mean()
    return {"beta": b, "se": se, "t": t, "p": np.array([2 * special.t_sf(abs(a), n - k) for a in t]), "resid": e,
            "r2": 1 - float(e @ e) / float(centred @ centred) if centred @ centred > 0 else None, "n": n, "cov": cov, "vcov": v}


def diebold_mariano(d: Any, horizon: int = 1) -> dict[str, float]:
    """One-sided test of E[d] > 0. Positive d means the model has the lower loss.

    HAC variance plus the Harvey-Leybourne-Newbold small-sample factor, against Student t(n-1)."""
    d = np.asarray(d, float)
    n = len(d)
    if n < 10:
        raise ValueError("Diebold-Mariano needs at least 10 observations")
    var = long_run_variance(d, max(hac_bandwidth(n), horizon - 1)) / n
    mean = float(d.mean())
    if var <= 0:
        return {"mean": mean, "se": 0.0, "t": 0.0, "p": 1.0 if mean <= 0 else 0.0, "n": n}
    factor = math.sqrt((n + 1 - 2 * horizon + horizon * (horizon - 1) / n) / n)
    t = mean / math.sqrt(var) * factor
    return {"mean": mean, "se": math.sqrt(var), "t": t, "p": special.t_sf(t, n - 1), "n": n}


def stationary_indices(n: int, block: float, rng: np.random.Generator) -> np.ndarray:
    """Politis-Romano (1994): geometric block lengths with mean `block`, wrapping at the end."""
    new = rng.random(n) < 1 / block
    new[0] = True
    start = np.flatnonzero(new)
    starts = rng.integers(0, n, len(start))
    offset = np.arange(n) - np.repeat(start, np.diff(np.r_[start, n]))
    return (np.repeat(starts, np.diff(np.r_[start, n])) + offset) % n


def stationary_ci(x: Any, block: float = 10, b: int = BOOTSTRAP, seed: int = SEED, level: float = 0.95) -> list[float]:
    x = np.asarray(x, float)
    rng = np.random.default_rng(seed)
    means = np.array([x[stationary_indices(len(x), block, rng)].mean() for _ in range(b)])
    a = (1 - level) / 2
    return [float(np.quantile(means, a)), float(np.quantile(means, 1 - a))]


def acf(x: Any, lags: int) -> np.ndarray:
    e = np.asarray(x, float) - np.mean(x)
    d = float(e @ e)
    return np.array([float(e[k:] @ e[:-k]) / d if d > 0 else 0.0 for k in range(1, lags + 1)])


def ljung_box(x: Any, lags: int = 10, fitted: int = 0) -> dict[str, float]:
    n, r = len(x), acf(x, lags)
    q = n * (n + 2) * float(np.sum(r ** 2 / (n - np.arange(1, lags + 1))))
    return {"stat": q, "df": lags - fitted, "p": special.chi2_sf(q, lags - fitted)}


def arch_lm(x: Any, lags: int = 5) -> dict[str, float]:
    """Engle (1982): regress e2_t on a constant and its lags; n R2 ~ chi2(lags) under no ARCH."""
    e2 = (np.asarray(x, float) - np.mean(x)) ** 2
    e2 = e2 / e2.mean()
    y = e2[lags:]
    design = np.column_stack([np.ones(len(y))] + [e2[lags - k:-k] for k in range(1, lags + 1)])
    stat = max(0.0, len(y) * (ols(y, design, "classical")["r2"] or 0.0))
    return {"stat": stat, "df": lags, "p": special.chi2_sf(stat, lags)}


def jarque_bera(x: Any) -> dict[str, float]:
    x = np.asarray(x, float)
    z = (x - x.mean()) / x.std()
    skew, kurt = float(np.mean(z ** 3)), float(np.mean(z ** 4) - 3)
    stat = len(x) / 6 * (skew ** 2 + kurt ** 2 / 4)
    return {"stat": stat, "p": special.chi2_sf(stat, 2), "skew": skew, "excess_kurtosis": kurt}
