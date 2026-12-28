"""Conjugate Bayesian inference: Beta-Binomial probabilities and the Normal-Inverse-Gamma mean."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from quant_research import special

BETA_CARD = {
    "id": "beta_binomial", "lab": "probability", "name": "Beta-Binomial conditional probability",
    "equations": [
        {"label": "Prior", "text": "p_{c} ~ Beta(a_{c}, b_{c}),   a_{c} = κ π,   b_{c} = κ (1 − π)"},
        {"label": "Update after each day", "text": "p_{c} | data ~ Beta(a_{c} + k_{c},  b_{c} + n_{c} − k_{c})"},
        {"label": "Predictive probability", "text": "P(event_{t+1} | c_{t} = c) = \\frac{a_{c} + k_{c}}{a_{c} + b_{c} + n_{c}}"},
        {"label": "Log score", "text": "L_{t} = −[y_{t} ln p_{t} + (1 − y_{t}) ln(1 − p_{t})]"}],
    "variables": {"c": "today's condition (for example, high-volatility day)", "nᴄ": "past days in condition c", "kᴄ": "of those, days followed by the event",
                  "π": "base rate of the event in the training window", "κ": "prior strength, in pseudo-days", "yₜ": "1 if the event happened"},
    "assumptions": ["Given the condition, events are exchangeable: the probability is constant through time.", "Conditions are set by thresholds fixed on training data."],
    "parameters": [{"name": "κ", "value": "20", "meaning": "the prior counts as 20 days at the base rate, so small cells stay near the base rate"}],
    "estimation": "Exact conjugate updating, one day at a time. No optimisation and no sampling.",
    "data": "Daily closes and ranges; at least 250 training days.",
    "limitations": ["Ignores drift of the probability over time.", "Many conditions leave few days in each cell."],
    "interpretation": "The posterior mean is the forecast probability. The credible interval shows how much the data have narrowed it.",
    "implementation": "quant_research.models.bayes:sequential_probability",
}
NIG_CARD = {
    "id": "normal_inverse_gamma", "lab": "probability", "name": "Bayesian mean with unknown variance",
    "equations": [
        {"label": "Prior", "text": "μ | σ^{2} ~ N(m_{0}, \\frac{σ^{2}}{k_{0}}),   σ^{2} ~ InvGamma(a_{0}, b_{0})"},
        {"label": "Posterior mean", "text": "m_{n} = \\frac{k_{0} m_{0} + n x̄}{k_{0} + n},   k_{n} = k_{0} + n,   a_{n} = a_{0} + \\frac{n}{2}"},
        {"label": "Posterior scale", "text": "b_{n} = b_{0} + \\frac{1}{2} Σ_{i} (x_{i} − x̄)^{2} + \\frac{k_{0} n (x̄ − m_{0})^{2}}{2 (k_{0} + n)}"},
        {"label": "Marginal of the mean", "text": "μ | data ~ t_{2a_{n}}(m_{n}, \\frac{b_{n}}{a_{n} k_{n}})"}],
    "variables": {"xᵢ": "observations, for example the R result of each resolved signal", "m₀, k₀": "prior mean and its weight in pseudo-observations",
                  "a₀, b₀": "prior shape and scale of the variance", "n": "number of observations"},
    "assumptions": ["Observations are independent and roughly normal. Overlapping signals break this, so intervals are too narrow.",
                    "The prior is sceptical: mean 0 with the weight of 30 observations."],
    "parameters": [{"name": "m₀", "value": "0", "meaning": "no edge"}, {"name": "k₀", "value": "30", "meaning": "prior weight"},
                   {"name": "a₀, b₀", "value": "2, 2", "meaning": "weak prior on the variance"}],
    "estimation": "Exact conjugate formulas.",
    "data": "Resolved forward outcomes of Strategy Bank signals.",
    "limitations": ["Not corrected for the number of strategies examined.", "A probability of positive expectancy is not a validated edge."],
    "interpretation": "P(μ > 0) is the posterior probability that mean R is positive, starting from scepticism.",
    "implementation": "quant_research.models.bayes:normal_inverse_gamma",
}
KAPPA = 20.0


def beta_summary(a: float, b: float, level: float = 0.95) -> dict[str, float]:
    tail = (1 - level) / 2
    return {"a": a, "b": b, "mean": a / (a + b), "low": special.beta_ppf(tail, a, b), "high": special.beta_ppf(1 - tail, a, b)}


def sequential_probability(condition: np.ndarray, event: np.ndarray, base_rate: float, conditions: int, kappa: float = KAPPA) -> tuple[np.ndarray, np.ndarray]:
    """p[t] = P(event[t]) given condition[t-1], from pairs completed by day t-1. Returns (p, final counts).

    condition < 0 marks an undefined day: it neither forecasts nor updates."""
    a0, b0 = kappa * base_rate, kappa * (1 - base_rate)
    k, n = [0.0] * conditions, [0.0] * conditions
    p = np.full(len(event), np.nan)
    for t in range(1, len(event)):
        c = int(condition[t - 1])
        if c < 0:
            continue
        p[t] = (a0 + k[c]) / (a0 + b0 + n[c])
        k[c] += float(event[t])
        n[c] += 1
    return p, np.array([k, n]).T


def log_score(p: np.ndarray, y: np.ndarray) -> np.ndarray:
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def normal_inverse_gamma(x: np.ndarray, m0: float = 0.0, k0: float = 30.0, a0: float = 2.0, b0: float = 2.0) -> dict[str, Any]:
    x = np.asarray(x, float)
    n = len(x)
    mean = float(x.mean()) if n else 0.0
    kn, an = k0 + n, a0 + n / 2
    mn = (k0 * m0 + n * mean) / kn
    bn = b0 + 0.5 * float(np.sum((x - mean) ** 2)) + k0 * n * (mean - m0) ** 2 / (2 * kn)
    scale, df = math.sqrt(bn / (an * kn)), 2 * an
    q = special.t_ppf(0.975, df)
    return {"n": n, "sample_mean": mean if n else None, "mean": mn, "low": mn - q * scale, "high": mn + q * scale,
            "p_positive": special.t_sf(-mn / scale, df), "df": df}
