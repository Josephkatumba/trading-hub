"""Forecast generators: one function per experiment kind.

Each takes the daily series, the training mask of a fold and the experiment's fixed settings, estimates
parameters on the training days only, and returns per-day losses for the whole series:

    {"losses": {"model": array, <baseline>: array, ...},      lower is better; NaN = no forecast
     "variants": {name: {"model": array, <baseline>: array}},   robustness re-runs
     "params": {...}}

loss[t] uses forecasts made at the close of day t-1. The protocol then reads only the fold's test days.
tests/test_quant_research.py checks causality: changing the data from day t on leaves loss[<t] unchanged.
"""
from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np

from quant_research.data import Daily
from quant_research.models import bayes, ewma, garch, hmm, markov, realised, targeting

Output = dict[str, Any]


def lag(x: np.ndarray) -> np.ndarray:
    """Value known at the close of t-1, aligned with day t."""
    return np.r_[np.nan, x[:-1]]


def _returns(s: Daily) -> np.ndarray:
    return s.r[1:]                              # r[0] is undefined


def _pad(x: np.ndarray) -> np.ndarray:
    return np.r_[np.nan, x]


def _ewma_forecast(s: Daily, lam: float) -> np.ndarray:
    return lag(_pad(ewma.variance_path(_returns(s), lam)))


def _rolling_forecast(s: Daily, window: int) -> np.ndarray:
    return lag(_pad(realised.rolling_variance(_returns(s), window)))


def _garch_forecast(s: Daily, train: np.ndarray) -> tuple[np.ndarray, dict[str, Any]]:
    m = garch.fit(s.r[train])
    return _pad(garch.forecast_path(_returns(s), m)[:-1]), m


def _round(params: dict[str, Any]) -> dict[str, Any]:
    return {k: (round(float(v), 6) if isinstance(v, (int, float, np.floating)) and not isinstance(v, bool) else v) for k, v in params.items()}


def _proxy(s: Daily, name: str) -> np.ndarray:
    return {"rv15": s.rv, "r2": s.r ** 2, "parkinson": realised.parkinson(s.high, s.low)}[name]


def _qlike_set(forecasts: dict[str, np.ndarray], proxy: np.ndarray) -> dict[str, np.ndarray]:
    return {k: realised.qlike(h, proxy) for k, h in forecasts.items()}


def ewma_variance(s: Daily, train: np.ndarray, cfg: dict[str, Any]) -> Output:
    base = {"constant": np.full(len(s), float(np.mean(s.r[train] ** 2))), "rolling": _rolling_forecast(s, cfg["window"])}
    f = {"model": _ewma_forecast(s, cfg["lambda"]), **base}
    variants = {f"proxy {p}": _qlike_set(f, _proxy(s, p)) for p in cfg["robust_proxies"]}
    variants |= {f"λ = {lam}": _qlike_set({"model": _ewma_forecast(s, lam), **base}, _proxy(s, cfg["proxy"])) for lam in cfg["robust_lambdas"]}
    return {"losses": _qlike_set(f, _proxy(s, cfg["proxy"])), "variants": variants, "params": {"lambda": cfg["lambda"]}}


def garch_variance(s: Daily, train: np.ndarray, cfg: dict[str, Any]) -> Output:
    h, m = _garch_forecast(s, train)
    f = {"model": h, "rolling": _rolling_forecast(s, cfg["window"]), "ewma": _ewma_forecast(s, cfg["lambda"])}
    return {"losses": _qlike_set(f, _proxy(s, cfg["proxy"])),
            "variants": {f"proxy {p}": _qlike_set(f, _proxy(s, p)) for p in cfg["robust_proxies"]},
            "params": _round({k: m[k] for k in ("omega", "alpha", "beta", "persistence", "half_life", "converged")})}


def vol_target(s: Daily, train: np.ndarray, cfg: dict[str, Any]) -> Output:
    from research.simulate import COMMISSION_PRICE
    target = float(np.std(s.r[train]))
    spread = np.maximum(s.spread, cfg["spread_floor"].get(s.symbol, 0.0))
    # A round trip costs the spread plus the commission; each side pays half, relative to price.
    cost = lag((spread + COMMISSION_PRICE.get(s.symbol, 0.0)) / 2 / s.close)
    simple = np.expm1(s.r / 100)
    sigma = np.sqrt(_ewma_forecast(s, cfg["lambda"]))
    w = targeting.exposure(target, sigma, cfg["cap"])
    flat = np.where(np.isfinite(w), 1.0, np.nan)

    def losses(weights: np.ndarray, multiple: float, gamma: float) -> dict[str, np.ndarray]:
        return {"model": -targeting.utility(weights, simple, multiple * cost, gamma), "constant": -targeting.utility(flat, simple, multiple * cost, gamma)}
    return {"losses": losses(w, 1.0, cfg["gamma"]),
            "variants": {"no costs": losses(w, 0.0, cfg["gamma"]), "costs × 2": losses(w, 2.0, cfg["gamma"]), "costs × 3": losses(w, 3.0, cfg["gamma"]),
                         "γ = 2": losses(w, 1.0, 2.0), "γ = 10": losses(w, 1.0, 10.0), "cap 1.5": losses(targeting.exposure(target, sigma, 1.5), 1.0, cfg["gamma"])},
            "params": _round({"target_daily_vol": target, "mean_cost_bp": 1e4 * float(np.nanmean(cost))})}


def range_state(s: Daily, train: np.ndarray, k: int = 3) -> tuple[np.ndarray, np.ndarray]:
    """Quantile bucket of each day's log range; the cut points come from training days only."""
    x = np.log(s.high / s.low)
    cuts = np.quantile(x[train], np.arange(1, k) / k)
    return np.searchsorted(cuts, x, side="right"), cuts


def _probability(s: Daily, condition: np.ndarray, conditions: int, event: np.ndarray, train: np.ndarray, kappa: float) -> dict[str, np.ndarray]:
    base = float(np.clip(event[train].mean(), 0.01, 0.99))
    p, _ = bayes.sequential_probability(condition, event, base, conditions, kappa)
    q, _ = bayes.sequential_probability(np.zeros(len(event), int), event, base, 1, kappa)   # base rate, updated daily too
    return {"model": bayes.log_score(p, event), "base_rate": bayes.log_score(q, event)}


def _bayes(s: Daily, train: np.ndarray, cfg: dict[str, Any], event: np.ndarray, condition: Callable[[int], tuple[np.ndarray, int]]) -> Output:
    cond, n = condition(3)
    out = _probability(s, cond, n, event, train, cfg["kappa"])
    variants = {f"κ = {k:g}": _probability(s, cond, n, event, train, k) for k in cfg["robust_kappas"]}
    cond2, n2 = condition(2)
    variants["2 volatility buckets"] = _probability(s, cond2, n2, event, train, cfg["kappa"])
    return {"losses": out, "variants": variants, "params": _round({"training_base_rate": float(event[train].mean()), "conditions": n})}


def bayes_direction(s: Daily, train: np.ndarray, cfg: dict[str, Any]) -> Output:
    """P(tomorrow closes up | today's direction and volatility bucket)."""
    up = (np.nan_to_num(s.r) > 0).astype(float)

    def condition(k: int) -> tuple[np.ndarray, int]:
        c = range_state(s, train, k)[0] * 2 + up.astype(int)
        c[0] = -1
        return c, 2 * k
    return _bayes(s, train, cfg, up, condition)


def bayes_large_move(s: Daily, train: np.ndarray, cfg: dict[str, Any]) -> Output:
    """P(tomorrow's absolute return exceeds the training 80th percentile | today's volatility bucket)."""
    size = np.abs(np.nan_to_num(s.r))
    event = (size > np.quantile(size[train], cfg["quantile"])).astype(float)
    return _bayes(s, train, cfg, event, lambda k: (range_state(s, train, k)[0], k))


def hmm_density(s: Daily, train: np.ndarray, cfg: dict[str, Any]) -> Output:
    r = s.r

    def gauss(mean: float, var: np.ndarray | float) -> np.ndarray:
        return 0.5 * (np.log(2 * math.pi * var) + (r - mean) ** 2 / var)

    def score(k: int) -> tuple[np.ndarray, dict[str, Any]]:
        m = hmm.fit(r[train], k)
        return _pad(-np.log(hmm.run_filter(_returns(s), m)[2])), m
    mean = float(r[train].mean())
    h, g = _garch_forecast(s, train)
    base = {"iid_normal": gauss(mean, float(r[train].var())), "ewma_normal": gauss(0.0, _ewma_forecast(s, cfg["lambda"])),
            "garch_normal": gauss(g["mu"], h)}
    loss, m = score(cfg["states"])
    params = {"sd_calm": math.sqrt(m["var"][0]), "sd_turbulent": math.sqrt(m["var"][-1]), "stay_calm": m["p"][0, 0], "stay_turbulent": m["p"][-1, -1],
              "converged": m["converged"]}
    return {"losses": {"model": loss, **base}, "variants": {f"{k} regimes": {"model": score(k)[0], **base} for k in cfg["robust_states"]},
            "params": _round(params)}


def markov_range(s: Daily, train: np.ndarray, cfg: dict[str, Any]) -> Output:
    def losses(k: int) -> tuple[dict[str, np.ndarray], np.ndarray]:
        state, _ = range_state(s, train, k)
        # Training days are contiguous, so the training sub-series has no artificial transitions.
        p = markov.transition_matrix(markov.counts(state[train], k))
        freq = (np.bincount(state[train], minlength=k) + 1) / (train.sum() + k)
        return {"model": _pad(-np.log(p[state[:-1], state[1:]])), "frequencies": -np.log(freq[state])}, p
    main, p = losses(cfg["states"])
    return {"losses": main, "variants": {f"{k} states": losses(k)[0] for k in cfg["robust_states"]},
            "params": {"diagonal": [round(float(x), 4) for x in np.diag(p)]}}


KINDS: dict[str, Callable[[Daily, np.ndarray, dict[str, Any]], Output]] = {
    f.__name__: f for f in (ewma_variance, garch_variance, vol_target, bayes_direction, bayes_large_move, hmm_density, markov_range)}
