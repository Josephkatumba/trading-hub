"""Descriptive full-sample fits for the laboratory views -> <data>/research/quant/diagnostics.json.

These describe the past, in sample. Evidence comes only from registered experiments. Every payload carries
the last day of data it used, because the bar cache is refreshed manually.
"""
from __future__ import annotations

import json
import math
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Any

import numpy as np

from quant_research import data, experiments, protocol, registry, stats
from quant_research.models import bayes, ewma, garch, hmm, markov, realised
from quant_research.runner import clean

SHOW, LAGS, HORIZON = 260, 20, 20
RANGE_STATES = ("Low", "Normal", "High")


def path():
    return registry.root() / "diagnostics.json"


def volatility(s: data.Daily, year: int) -> dict[str, Any]:
    r = s.r[1:]
    m = garch.fit(r, errors=True)
    h = garch.forecast_path(r, m)
    e, roll = ewma.variance_path(r), realised.rolling_variance(r)
    size = np.abs(r)
    n = min(SHOW, len(r) - 21)
    # Forecasts are aligned with the day they were made for; realised volatility is what then happened.
    series = {"t": s.t[1:][-n:], "ewma": np.sqrt(e[-n - 1:-1]), "garch": np.sqrt(h[:-1][-n:]), "realised": np.sqrt(s.rv[1:][-n:])}
    return {"garch": m, "series": series, "next": {"ewma": math.sqrt(e[-1]), "garch": math.sqrt(h[-1]), "rolling": math.sqrt(roll[-1])},
            "ewma_percentile": float(np.mean(e[20:] <= e[-1])), "term_structure": np.sqrt(garch.term_structure(h[-1], m, HORIZON)),
            "acf_abs": stats.acf(size, LAGS), "acf_returns": stats.acf(r, LAGS), "acf_band": 1.96 / math.sqrt(len(r)),
            "arch_lm": stats.arch_lm(r), "annualisation": math.sqrt(year), "ewma_half_life": ewma.half_life()}


def probability(s: data.Daily) -> dict[str, Any]:
    r = s.r[1:]
    full = np.isfinite(s.r)
    up = (np.nan_to_num(s.r) > 0).astype(float)
    state, _ = experiments.range_state(s, full)
    size = np.abs(np.nan_to_num(s.r))
    big = (size > np.quantile(size[1:], 0.8)).astype(float)

    def cells(cond: np.ndarray, names: list[str], event: np.ndarray) -> dict[str, Any]:
        base = float(event[1:].mean())
        _, n = bayes.sequential_probability(cond, event, base, len(names))
        rows = [{"condition": name, "days": int(n[i, 1]), "events": int(n[i, 0]),
                 **bayes.beta_summary(bayes.KAPPA * base + n[i, 0], bayes.KAPPA * (1 - base) + n[i, 1] - n[i, 0])} for i, name in enumerate(names)]
        return {"base_rate": base, "cells": rows, "today": int(cond[-1])}
    both = state * 2 + up.astype(int)
    both[0] = -1
    sd = float(r.std())
    edges = np.linspace(-4, 4, 33)
    z = np.clip((r - r.mean()) / sd, -3.999, 3.999)
    normal = np.diff([0.5 * math.erfc(-x / math.sqrt(2)) for x in edges])
    normal[0] += 0.5 * math.erfc(4 / math.sqrt(2)); normal[-1] += 0.5 * math.erfc(4 / math.sqrt(2))
    return {"up_day": cells(both, [f"{v} range, {d} day" for v in RANGE_STATES for d in ("down", "up")], up),
            "large_move": {**cells(state, [f"{v} range" for v in RANGE_STATES], big), "threshold_pct": float(np.quantile(size[1:], 0.8))},
            "distribution": {"edges": edges, "observed": np.histogram(z, edges)[0] / len(z), "normal": normal, "mean": float(r.mean()), "sd": sd,
                             "jarque_bera": stats.jarque_bera(r), "worst": float(r.min()), "best": float(r.max())}}


def regime(s: data.Daily) -> dict[str, Any]:
    r = s.r[1:]
    m = hmm.fit(r)
    filt, pred, _ = hmm.run_filter(r, m)
    one = len(r) * (math.log(2 * math.pi * r.var()) + 1) + 2 * math.log(len(r))
    state, cuts = experiments.range_state(s, np.isfinite(s.r))
    n = min(SHOW, len(r))
    return {"hmm": {"sd": np.sqrt(m["var"]), "mean": m["mu"], "matrix": m["p"], "stationary": markov.stationary(m["p"]), "durations": markov.durations(m["p"]),
                    "loglik": m["loglik"], "converged": m["converged"], "bic": {"1": one, "2": m["bic"], "3": hmm.fit(r, 3)["bic"]}, "turbulent_now": filt[-1, 1],
                    "turbulent_next": pred[-1, 1], "series": {"t": s.t[1:][-n:], "turbulent": filt[-n:, 1], "abs_return": np.abs(r[-n:])}},
            "markov": {**markov.summary(state, 3), "states": list(RANGE_STATES), "today": int(state[-1]), "cuts_pct": 100 * cuts}}


def garch_vs_constant(s: data.Daily) -> dict[str, Any] | None:
    """Post-hoc check of QX-VOL-2, which does not list a constant variance among its baselines.

    GARCH contains constant variance (α = β = 0), and a constant beats rolling and EWMA when volatility does not
    move. On pure noise GARCH therefore "passes" often without finding any dynamics. Same folds, days and loss as
    the registered experiment; it informs the reader and never changes a recorded status.
    """
    specs = registry.specs()
    parts = {k: protocol.collect(specs[i]["kind"], s, specs[i]["settings"], protocol.folds("platform")["development"])["parts"]
             for k, i in (("garch", "QX-VOL-2"), ("constant", "QX-VOL-1"))}
    if not parts["garch"] or sum(len(p["t"]) for p in parts["garch"]) < protocol.MIN_OOS:
        return None
    if not all(np.array_equal(a["t"], b["t"]) for a, b in zip(parts["garch"], parts["constant"], strict=True)):
        raise ValueError(f"{s.symbol}: the two experiments cover different days")
    x = protocol.compare({"model": protocol._pool(parts["garch"])["model"], "constant": protocol._pool(parts["constant"])["constant"]})
    return {k: x[k] for k in ("n", "gain", "t", "p", "ci95")}


def one(symbol: str) -> dict[str, Any]:
    s = data.load(symbol)
    kind = data.asset_class(symbol)
    out = {"symbol": symbol, "asset_class": kind, "days": len(s) - 1, "first_day": s.t[1], "last_day": s.t[-1], "files": data.fingerprint(symbol, "cache")}
    return clean({**out, "volatility": volatility(s, 365 if kind == "Crypto" else 252), "probability": probability(s), "regime": regime(s), "garch_vs_constant": garch_vs_constant(s)})


def strategy_posteriors() -> dict[str, Any]:
    """Posterior of mean R for every strategy with resolved live signals (hypothetical outcomes, no orders)."""
    from strategy_bank import engine
    results: dict[str, list[float]] = {}
    names: dict[str, str] = {}
    for x in engine.BankStore().signals.values():
        if x.get("outcome_status") in ("TARGET_HIT", "STOP_HIT", "TIME_EXIT") and x.get("r_multiple") is not None:
            results.setdefault(x["strategy_key"], []).append(float(x["r_multiple"]))
            names[x["strategy_key"]] = x.get("strategy_name") or x["strategy_key"]
    rows = [{"key": k, "name": names[k], **bayes.normal_inverse_gamma(np.array(v))} for k, v in results.items()]
    return {"strategies": sorted(rows, key=lambda x: -x["p_positive"]), "examined": len(rows)}


def refresh(workers: int = 4) -> str:
    from research.lab import SYMBOLS
    with ProcessPoolExecutor(workers) as pool:
        rows = list(pool.map(one, SYMBOLS))
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "instruments": {x["symbol"]: x for x in rows},
               "strategy_posteriors": clean(strategy_posteriors())}
    path().parent.mkdir(parents=True, exist_ok=True)
    tmp = path().with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    tmp.replace(path())
    return f"{len(rows)} instruments written to {path()}"
