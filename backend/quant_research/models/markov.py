"""First-order Markov chain over observable market states."""
from __future__ import annotations

from typing import Any

import numpy as np

from quant_research import special
from quant_research.models.bayes import beta_summary

CARD = {
    "id": "markov", "lab": "regime", "name": "Markov transition matrix",
    "equations": [
        {"label": "Transition probability", "text": "p_{ij} = P(S_{t+1} = j | S_{t} = i),   Σ_{j} p_{ij} = 1"},
        {"label": "Estimate", "text": "p̂_{ij} = \\frac{n_{ij} + δ}{Σ_{k} (n_{ik} + δ)}"},
        {"label": "Expected duration", "text": "D_{i} = \\frac{1}{1 − p_{ii}}"},
        {"label": "Stationary distribution", "text": "π P = π,   Σ_{i} π_{i} = 1"},
        {"label": "Test of no memory", "text": "LR = 2 Σ_{ij} n_{ij} ln(\\frac{n_{ij} n}{n_{i·} n_{·j}}) ~ χ^{2}_{(K−1)^{2}}"}],
    "variables": {"Sₜ": "state of day t", "nᵢⱼ": "observed moves from state i to state j", "δ": "Dirichlet prior count per cell", "K": "number of states"},
    "assumptions": ["Tomorrow's state depends only on today's state.", "Transition probabilities are constant through time."],
    "parameters": [{"name": "K", "value": "3", "meaning": "low, normal and high daily range"}, {"name": "δ", "value": "1", "meaning": "uniform prior"}],
    "estimation": "Counting, with one pseudo-observation per cell. State thresholds are training-window terciles. Each day's state uses that day's data only, "
                  "so persistence is not created by overlapping windows.",
    "data": "Daily highs and lows; at least 250 training days.",
    "limitations": ["States are defined by thresholds chosen by the researcher.", "Volatility memory is longer than one day, which one lag cannot capture."],
    "interpretation": "A diagonal above the stationary share means the state persists. The LR test asks whether today's state carries any information about tomorrow's.",
    "implementation": "quant_research.models.markov:transition_matrix",
}
DELTA = 1.0


def counts(states: np.ndarray, k: int) -> np.ndarray:
    s = np.asarray(states, int)
    a, b = s[:-1], s[1:]
    ok = (a >= 0) & (b >= 0)
    return np.bincount(a[ok] * k + b[ok], minlength=k * k).reshape(k, k).astype(float)


def transition_matrix(n: np.ndarray, delta: float = DELTA) -> np.ndarray:
    return (n + delta) / (n + delta).sum(axis=1, keepdims=True)


def stationary(p: np.ndarray) -> np.ndarray:
    k = len(p)
    a = np.vstack([p.T - np.eye(k), np.ones(k)])
    pi = np.linalg.lstsq(a, np.r_[np.zeros(k), 1.0], rcond=None)[0]
    return np.clip(pi, 0, None) / np.clip(pi, 0, None).sum()


def durations(p: np.ndarray) -> np.ndarray:
    return 1 / np.maximum(1 - np.diag(p), 1e-12)


def independence_test(n: np.ndarray) -> dict[str, float]:
    total, row, col = n.sum(), n.sum(axis=1), n.sum(axis=0)
    expected = np.outer(row, col) / total
    mask = n > 0
    stat = max(0.0, 2 * float(np.sum(n[mask] * np.log(n[mask] / expected[mask]))))
    df = (int((row > 0).sum()) - 1) * (int((col > 0).sum()) - 1)
    return {"stat": stat, "df": df, "p": special.chi2_sf(stat, df) if df > 0 else 1.0}


def summary(states: np.ndarray, k: int) -> dict[str, Any]:
    n = counts(states, k)
    p = transition_matrix(n)
    m = n + DELTA
    intervals = [[[round(beta_summary(m[i, j], m[i].sum() - m[i, j])[q], 4) for q in ("low", "high")] for j in range(k)] for i in range(k)]
    return {"counts": n.astype(int).tolist(), "matrix": p.tolist(), "intervals": intervals, "stationary": stationary(p).tolist(),
            "durations": durations(p).tolist(), "independence": independence_test(n)}
