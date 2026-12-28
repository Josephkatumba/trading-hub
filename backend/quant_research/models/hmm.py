"""Gaussian hidden Markov model: Baum-Welch estimation, causal filtering and Viterbi decoding."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

CARD = {
    "id": "hmm", "lab": "regime", "name": "Gaussian Hidden Markov Model",
    "equations": [
        {"label": "Hidden regime", "text": "P(S_{t} = j | S_{t-1} = i) = p_{ij}"},
        {"label": "Observed return", "text": "r_{t} | S_{t} = j ~ N(μ_{j}, σ^{2}_{j})"},
        {"label": "Prediction", "text": "ξ_{t+1|t}(j) = Σ_{i} ξ_{t|t}(i) p_{ij}"},
        {"label": "Filter", "text": "ξ_{t|t}(j) = \\frac{ξ_{t|t-1}(j) f_{j}(r_{t})}{Σ_{k} ξ_{t|t-1}(k) f_{k}(r_{t})}"},
        {"label": "Predictive density", "text": "f(r_{t+1} | r_{1..t}) = Σ_{j} ξ_{t+1|t}(j) f_{j}(r_{t+1})"}],
    "variables": {"Sₜ": "unobserved regime of day t", "ξₜ|ₜ(j)": "probability of regime j given returns up to day t", "fⱼ": "normal density of regime j",
                  "μⱼ, σ²ⱼ": "mean and variance of regime j", "pᵢⱼ": "transition probability"},
    "assumptions": ["Two regimes with normal returns inside each.", "Constant transition probabilities.", "Returns are independent given the regime."],
    "parameters": [{"name": "K", "value": "2", "meaning": "regimes, ordered by variance: 0 is calm, 1 is turbulent"},
                   {"name": "μ, σ², P", "value": "estimated", "meaning": "by maximum likelihood"}],
    "estimation": "Baum-Welch (EM) with scaled forward-backward recursions from three fixed starting points; the best likelihood wins. "
                  "Variances are floored at 1% of the sample variance to exclude degenerate regimes.",
    "data": "At least 250 daily returns.",
    "limitations": ["Finds the regimes it is told to find: K is assumed.", "EM finds local optima.",
                    "Smoothed and Viterbi regimes use future data. They describe history and must never be used as a signal.",
                    "Regimes are mostly volatility regimes; regime means are estimated very imprecisely."],
    "interpretation": "The filtered probability is what could have been known on the day. Regime persistence is the diagonal of P.",
    "implementation": "quant_research.models.hmm:forward",
}
MIN_OBS, FLOOR = 250, 0.01


def _densities(r: np.ndarray, mu: np.ndarray, var: np.ndarray) -> np.ndarray:
    d = np.exp(-0.5 * (r[:, None] - mu) ** 2 / var) / np.sqrt(2 * math.pi * var)
    return np.maximum(d, 1e-300)


def forward(f: np.ndarray, p: np.ndarray, start: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(filtered, predicted, scale): predicted[t] uses data up to t-1 and has n+1 rows; scale[t] is the predictive density."""
    n, k = f.shape
    rows, trans = f.tolist(), p.tolist()
    ks = range(k)
    pred = [float(x) for x in start]
    filt_all, pred_all, scale = [], [pred], []
    for row in rows:
        joint = [pred[j] * row[j] for j in ks]
        c = sum(joint) or 1e-300
        filt = [x / c for x in joint]
        pred = [sum(filt[i] * trans[i][j] for i in ks) for j in ks]
        filt_all.append(filt); pred_all.append(pred); scale.append(c)
    return np.array(filt_all), np.array(pred_all), np.array(scale)


def _backward(f: np.ndarray, p: np.ndarray, scale: np.ndarray) -> np.ndarray:
    n, k = f.shape
    rows, trans, c = f.tolist(), p.tolist(), scale.tolist()
    ks = range(k)
    beta = [1.0] * k
    out = [beta]
    for t in range(n - 1, 0, -1):
        w = [rows[t][j] * beta[j] / c[t] for j in ks]
        beta = [sum(trans[i][j] * w[j] for j in ks) for i in ks]
        out.append(beta)
    return np.array(out[::-1])


def _em(r: np.ndarray, mu: np.ndarray, var: np.ndarray, p: np.ndarray, start: np.ndarray, floor: float, iters: int, tol: float) -> dict[str, Any]:
    prev = -math.inf
    converged = False
    for it in range(iters):
        f = _densities(r, mu, var)
        filt, _, scale = forward(f, p, start)
        ll = float(np.log(scale).sum())
        if ll - prev < tol:
            converged = True
            break
        prev = ll
        back = _backward(f, p, scale)
        gamma = filt * back
        gamma /= gamma.sum(axis=1, keepdims=True)
        xi = p * (filt[:-1].T @ (f[1:] * back[1:] / scale[1:, None]))
        weight = gamma.sum(axis=0)
        p = xi / xi.sum(axis=1, keepdims=True)
        start = gamma[0]
        mu = (gamma * r[:, None]).sum(axis=0) / weight
        var = np.maximum((gamma * (r[:, None] - mu) ** 2).sum(axis=0) / weight, floor)
    return {"mu": mu, "var": var, "p": p, "start": start, "loglik": ll, "iterations": it, "converged": converged}


def fit(r: np.ndarray, k: int = 2, iters: int = 300, tol: float = 1e-5) -> dict[str, Any]:
    r = np.asarray(r, float)
    if len(r) < MIN_OBS:
        raise ValueError(f"HMM needs at least {MIN_OBS} returns, got {len(r)}")
    total = float(r.var())
    if total <= 0:
        raise ValueError("returns have no variance")
    best = None
    for stay, spread in ((0.95, 3.0), (0.98, 6.0), (0.8, 2.0)):
        var = total * np.geomspace(1 / spread, spread, k)
        p = np.full((k, k), (1 - stay) / (k - 1))
        np.fill_diagonal(p, stay)
        run = _em(r, np.full(k, r.mean()), var, p, np.full(k, 1 / k), FLOOR * total, iters, tol)
        if best is None or run["loglik"] > best["loglik"]:
            best = run
    order = np.argsort(best["var"], kind="stable")
    best.update(mu=best["mu"][order], var=best["var"][order], p=best["p"][np.ix_(order, order)], start=best["start"][order], n=len(r), k=k)
    free = k * (k - 1) + 2 * k + k - 1
    best["bic"] = free * math.log(len(r)) - 2 * best["loglik"]
    return best


def run_filter(r: np.ndarray, m: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return forward(_densities(np.asarray(r, float), m["mu"], m["var"]), m["p"], m["start"])


def predictive_variance(pred: np.ndarray, m: dict[str, Any]) -> np.ndarray:
    mean = pred @ m["mu"]
    return pred @ (m["var"] + m["mu"] ** 2) - mean ** 2


def viterbi(r: np.ndarray, m: dict[str, Any]) -> np.ndarray:
    """Most likely regime path given the whole sample (descriptive: it uses future data)."""
    lf, lp = np.log(_densities(np.asarray(r, float), m["mu"], m["var"])), np.log(np.maximum(m["p"], 1e-300))
    score = np.log(np.maximum(m["start"], 1e-300)) + lf[0]
    back = np.zeros((len(lf), len(lp)), int)
    for t in range(1, len(lf)):
        cand = score[:, None] + lp
        back[t] = cand.argmax(axis=0)
        score = cand.max(axis=0) + lf[t]
    path = [int(score.argmax())]
    for t in range(len(lf) - 1, 0, -1):
        path.append(int(back[t, path[-1]]))
    return np.array(path[::-1])
