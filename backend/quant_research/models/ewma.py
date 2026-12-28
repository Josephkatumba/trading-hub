"""Exponentially weighted moving average variance (RiskMetrics)."""
from __future__ import annotations

import math

import numpy as np

LAMBDA = 0.94
SEED_OBS = 21

CARD = {
    "id": "ewma", "lab": "volatility", "name": "EWMA variance",
    "equations": [
        {"label": "Recursion", "text": "σ^{2}_{t} = λ σ^{2}_{t-1} + (1 − λ) r^{2}_{t}"},
        {"label": "One-day forecast", "text": "E_{t}[r^{2}_{t+1}] = σ^{2}_{t}"},
        {"label": "Half-life of a shock", "text": "h_{1/2} = \\frac{ln 0.5}{ln λ}"}],
    "variables": {"σ²ₜ": "variance estimate after the close of day t", "rₜ": "log return of day t, in percent",
                  "λ": "decay factor, 0 < λ < 1"},
    "assumptions": ["The mean daily return is zero.", "Volatility has no long-run level: shocks decay but forecasts never revert to a mean.",
                    "One decay factor holds for the whole sample."],
    "parameters": [{"name": "λ", "value": "0.94", "meaning": "RiskMetrics daily value, fixed in advance and not fitted"}],
    "estimation": "None. λ is fixed. The recursion starts from the mean squared return of the first 21 days.",
    "data": "Daily closes. No intraday data is needed to forecast.",
    "limitations": ["Cannot represent mean reversion of volatility.", "Reacts identically to rises and falls.",
                    "Says nothing about direction."],
    "interpretation": "The current conditional variance. Its square root is a one-day volatility in percent.",
    "implementation": "quant_research.models.ewma:variance_path",
}


def variance_path(r: np.ndarray, lam: float = LAMBDA, seed_obs: int = SEED_OBS) -> np.ndarray:
    """sigma2[t] after observing r[t]; NaN before the seed window is complete."""
    r = np.asarray(r, float)
    if not 0 < lam < 1:
        raise ValueError("lambda must be in (0, 1)")
    out = np.full(len(r), np.nan)
    if len(r) < seed_obs:
        return out
    s = float(np.mean(r[:seed_obs] ** 2))
    out[seed_obs - 1] = s
    for t in range(seed_obs, len(r)):
        s = lam * s + (1 - lam) * r[t] * r[t]
        out[t] = s
    return out


def half_life(lam: float = LAMBDA) -> float:
    return math.log(0.5) / math.log(lam)
