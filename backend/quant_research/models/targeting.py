"""Volatility-scaled exposure and its quadratic utility after trading costs."""
from __future__ import annotations

import numpy as np

CARD = {
    "id": "vol_target", "lab": "volatility", "name": "Volatility-scaled exposure",
    "equations": [
        {"label": "Exposure", "text": "w_{t} = min(w_{max}, \\frac{σ*}{σ̂_{t}})"},
        {"label": "Net return", "text": "R_{t} = w_{t} r_{t} − c |w_{t} − w_{t-1}|"},
        {"label": "Daily utility", "text": "U_{t} = R_{t} − \\frac{γ}{2} R^{2}_{t}"}],
    "variables": {"wₜ": "long exposure held on day t, chosen at the close of day t−1", "σ*": "volatility of the training window",
                  "σ̂ₜ": "EWMA volatility forecast for day t", "c": "cost per unit of exposure traded: half the spread plus commission, as a share of price",
                  "γ": "risk aversion"},
    "assumptions": ["Exposure can be changed once a day at the close.", "Overnight financing is left out; it applies to both portfolios.",
                    "The investor has mean-variance preferences."],
    "parameters": [{"name": "w max", "value": "2", "meaning": "leverage cap"}, {"name": "γ", "value": "5", "meaning": "risk aversion, fixed in advance"}],
    "estimation": "None beyond the EWMA forecast and the training-window volatility.",
    "data": "Daily closes, recorded spreads and the platform's commission table.",
    "limitations": ["Tests the use of a volatility forecast, not a directional signal.", "Long-only: results depend on each market's drift."],
    "interpretation": "Positive utility gain means a mean-variance investor would have preferred scaled to constant exposure, after costs.",
    "implementation": "quant_research.models.targeting:utility",
}


def exposure(target: float, sigma: np.ndarray, cap: float) -> np.ndarray:
    return np.minimum(cap, target / sigma)


def utility(w: np.ndarray, r: np.ndarray, cost: np.ndarray, gamma: float) -> np.ndarray:
    """Per-day utility in percent. r and cost are fractions; the first valid day pays to open the position."""
    prev = np.r_[0.0, np.nan_to_num(w[:-1])]
    net = w * r - cost * np.abs(w - prev)
    return 100 * (net - gamma / 2 * net ** 2)
