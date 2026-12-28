"""GARCH(1,1) by Gaussian quasi-maximum likelihood with Bollerslev-Wooldridge robust standard errors."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from quant_research import special, stats
from quant_research.optimize import nelder_mead

CARD = {
    "id": "garch11", "lab": "volatility", "name": "GARCH(1,1)",
    "equations": [
        {"label": "Return", "text": "r_{t} = μ + ε_{t},   ε_{t} = σ_{t} z_{t},   z_{t} ~ iid(0, 1)"},
        {"label": "Conditional variance", "text": "σ^{2}_{t} = ω + α ε^{2}_{t-1} + β σ^{2}_{t-1}"},
        {"label": "Long-run variance", "text": "σ^{2}_{∞} = \\frac{ω}{1 − α − β}"},
        {"label": "h-day-ahead variance", "text": "E_{t}[σ^{2}_{t+h}] = σ^{2}_{∞} + (α + β)^{h−1} (σ^{2}_{t+1} − σ^{2}_{∞})"},
        {"label": "Quasi log-likelihood", "text": "ℓ = −\\frac{1}{2} Σ_{t} [ln 2π + ln σ^{2}_{t} + \\frac{ε^{2}_{t}}{σ^{2}_{t}}]"}],
    "variables": {"σ²ₜ": "variance of day t, known at the close of day t−1", "εₜ": "return minus its mean, in percent",
                  "ω": "constant", "α": "reaction to yesterday's shock", "β": "persistence of yesterday's variance", "μ": "mean daily return"},
    "assumptions": ["ω > 0, α ≥ 0, β ≥ 0 and α + β < 1 (covariance stationarity).", "Rises and falls of equal size have equal effect.",
                    "Gaussian likelihood: estimates remain consistent under fat tails, and robust errors are used."],
    "parameters": [{"name": "ω", "value": "estimated", "meaning": "variance floor"}, {"name": "α", "value": "estimated", "meaning": "shock reaction"},
                   {"name": "β", "value": "estimated", "meaning": "persistence"}, {"name": "μ", "value": "training mean", "meaning": "mean daily return"}],
    "estimation": "Quasi-maximum likelihood by Nelder-Mead from three starting points, with the constraints built into the parameterisation. "
                  "The recursion starts at the sample variance. Standard errors use the sandwich H⁻¹ S H⁻¹.",
    "data": "At least 250 daily returns; 1,000 or more give stable estimates.",
    "limitations": ["With only 1 to 2 years of data, α and β are imprecise.", "No leverage effect, no jumps.",
                    "A break in the volatility level looks like near-unit persistence.", "Says nothing about direction."],
    "interpretation": "α + β near 1 means slow decay. The half-life ln 0.5 / ln(α + β) is the number of days for half a shock to fade.",
    "implementation": "quant_research.models.garch:filter_variance",
}
MIN_OBS = 250


def filter_variance(e: np.ndarray, omega: float, alpha: float, beta: float, s0: float) -> np.ndarray:
    """sigma2[t] for t = 0..n (n+1 values): sigma2[0] = s0 and sigma2[n] is the forecast after the last shock."""
    out = np.empty(len(e) + 1)
    s = out[0] = s0
    for t, x in enumerate(np.asarray(e, float).tolist()):
        s = omega + alpha * x * x + beta * s
        out[t + 1] = s
    return out


def _nll(e2: list[float], omega: float, alpha: float, beta: float, s0: float) -> float:
    s, total, log = s0, 0.0, math.log
    for x in e2:
        total += log(s) + x / s
        s = omega + alpha * x + beta * s
    return 0.5 * (total + len(e2) * math.log(2 * math.pi))


def _sig(x: float) -> float:
    return 1 / (1 + math.exp(-max(-35.0, min(35.0, x))))


def _unpack(theta: np.ndarray, var: float) -> tuple[float, float, float]:
    """theta = (log of long-run variance / sample variance, logit persistence, logit share of alpha)."""
    p = _sig(theta[1]) * 0.9999
    a = p * _sig(theta[2])
    return math.exp(max(-12.0, min(12.0, theta[0]))) * var * (1 - p), a, p - a


def _robust_se(e2: np.ndarray, params: tuple[float, float, float], s0: float) -> list[float] | None:
    """Sandwich errors from numerical per-observation scores and a numerical Hessian; None at a boundary."""
    p = np.array(params)
    h = np.maximum(np.abs(p) * 1e-4, 1e-7)
    if p[1] - 2 * h[1] <= 0 or p[2] - 2 * h[2] <= 0 or p[1] + p[2] + 2 * (h[1] + h[2]) >= 1:
        return None

    def ll(q: np.ndarray) -> np.ndarray:
        s = filter_variance(np.sqrt(e2), q[0], q[1], q[2], s0)[:-1]
        return -0.5 * (np.log(s) + e2 / s)
    step = np.diag(h)
    scores = np.column_stack([(ll(p + step[i]) - ll(p - step[i])) / (2 * h[i]) for i in range(3)])
    hess = np.array([[(ll(p + step[i] + step[j]) - ll(p + step[i] - step[j]) - ll(p - step[i] + step[j])
                       + ll(p - step[i] - step[j])).sum() / (4 * h[i] * h[j]) for j in range(3)] for i in range(3)])
    try:
        inv = np.linalg.inv(hess)
    except np.linalg.LinAlgError:
        return None
    d = np.diag(inv @ (scores.T @ scores) @ inv)
    return [float(x) for x in np.sqrt(d)] if np.all(np.isfinite(d)) and np.all(d > 0) else None


def fit(r: np.ndarray, errors: bool = False) -> dict[str, Any]:
    r = np.asarray(r, float)
    if len(r) < MIN_OBS:
        raise ValueError(f"GARCH needs at least {MIN_OBS} returns, got {len(r)}")
    mu = float(r.mean())
    e = r - mu
    var = float(e @ e) / len(e)
    if var <= 0:
        raise ValueError("returns have no variance")
    e2 = (e * e).tolist()
    best = None
    for persistence, share in ((0.95, 0.08), (0.80, 0.2), (0.985, 0.04)):
        x0 = np.array([0.0, math.log(persistence / (1 - persistence)), math.log(share / (1 - share))])
        x, value, ok = nelder_mead(lambda th: _nll(e2, *_unpack(th, var), var), x0)
        if best is None or value < best[1]:
            best = (x, value, ok)
    omega, alpha, beta = _unpack(best[0], var)
    p = alpha + beta
    out = {"mu": mu, "omega": omega, "alpha": alpha, "beta": beta, "s0": var, "persistence": p, "loglik": -best[1], "converged": best[2],
           "n": len(r), "long_run_variance": omega / (1 - p), "half_life": math.log(0.5) / math.log(p) if 0 < p < 1 else None}
    if errors:
        se = _robust_se(np.array(e2), (omega, alpha, beta), var)
        out["se"] = dict(zip(("omega", "alpha", "beta"), se)) if se else None
        s = filter_variance(e, omega, alpha, beta, var)[:-1]
        z = e / np.sqrt(s)
        # Likelihood ratio against constant variance. alpha = 0 is on the boundary, so chi2(2) is conservative.
        const = 0.5 * (len(e) * (math.log(2 * math.pi) + math.log(var)) + len(e))
        lr = max(0.0, 2 * (const - best[1]))
        out["diagnostics"] = {"arch_lm_returns": stats.arch_lm(e), "ljung_box_z2": stats.ljung_box(z ** 2, 10), "arch_lm_z": stats.arch_lm(z),
                              "jarque_bera_z": stats.jarque_bera(z), "lr_vs_constant": {"stat": lr, "df": 2, "p": special.chi2_sf(lr, 2)}}
    return out


def forecast_path(r: np.ndarray, params: dict[str, Any]) -> np.ndarray:
    """h[t] = variance forecast for day t from data up to t-1 (length n+1; the last is the next day)."""
    return filter_variance(np.asarray(r, float) - params["mu"], params["omega"], params["alpha"], params["beta"], params["s0"])


def term_structure(next_variance: float, params: dict[str, Any], horizon: int) -> np.ndarray:
    v, p = params["long_run_variance"], params["persistence"]
    return v + p ** np.arange(horizon) * (next_variance - v)
