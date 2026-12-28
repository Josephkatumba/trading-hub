"""Realised variance and the forecast losses used to score volatility models."""
from __future__ import annotations

import math

import numpy as np

CARD = {
    "id": "realised", "lab": "volatility", "name": "Realised variance",
    "equations": [
        {"label": "Realised variance", "text": "RV_{t} = Σ_{i=1}^{M} r^{2}_{t,i}"},
        {"label": "Parkinson range variance", "text": "P_{t} = \\frac{(ln H_{t} − ln L_{t})^{2}}{4 ln 2}"},
        {"label": "QLIKE loss", "text": "L_{t} = ln h_{t} + \\frac{RV_{t}}{h_{t}}"}],
    "variables": {"rₜ,ᵢ": "i-th 15-minute log return of day t, in percent", "M": "number of 15-minute bars in the day",
                  "Hₜ, Lₜ": "daily high and low", "hₜ": "variance forecast for day t"},
    "assumptions": ["Price is a continuous semimartingale between samples.", "15-minute sampling keeps bid-ask noise small."],
    "parameters": [{"name": "sampling", "value": "15 min", "meaning": "platform's finest history covering the study period"}],
    "estimation": "Direct sum. Days with fewer than half the usual number of bars are excluded. The first return of a day includes the gap from the previous close.",
    "data": "M15 closes, available from 2024-08. Before that only squared daily returns or the daily range can be used.",
    "limitations": ["Measured after the fact: it scores forecasts, it is not itself a forecast.", "The range measure ignores overnight gaps."],
    "interpretation": "The best available measurement of how volatile a day was. QLIKE ranks forecasts correctly even when the measurement is noisy (Patton, 2011).",
    "implementation": "quant_research.models.realised:realised_variance",
}


def realised_variance(day_open: np.ndarray, m15_time: np.ndarray, m15_close: np.ndarray, end: float) -> np.ndarray:
    """Per-day sum of squared 15-minute returns (percent squared); NaN for days with too few bars."""
    r = 100 * np.diff(np.log(m15_close))
    t = m15_time[1:]
    n = len(day_open)
    day = np.searchsorted(day_open, t, side="right") - 1
    ok = (day >= 0) & (t < end)
    total = np.bincount(day[ok], r[ok] ** 2, n)
    count = np.bincount(day[ok], minlength=n)
    usual = np.median(count[count > 0]) if (count > 0).any() else 0
    return np.where((count >= usual / 2) & (count > 0), total, np.nan)


def parkinson(high: np.ndarray, low: np.ndarray) -> np.ndarray:
    return (100 * np.log(np.asarray(high) / np.asarray(low))) ** 2 / (4 * math.log(2))


def qlike(h: np.ndarray, proxy: np.ndarray) -> np.ndarray:
    return np.log(h) + proxy / h


def rolling_variance(r: np.ndarray, window: int = 21) -> np.ndarray:
    """Mean squared return of the last `window` days, known at the close of day t."""
    c = np.cumsum(np.r_[0.0, np.asarray(r, float) ** 2])
    out = np.full(len(r), np.nan)
    out[window - 1:] = (c[window:] - c[:-window]) / window
    return out
