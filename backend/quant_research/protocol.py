"""Evaluation protocol: purged walk-forward losses -> tests -> gates -> status, separately per instrument.

Every experiment is a forecast comparison. d_t = L_t(baseline) - L_t(model); positive means the model was
better on day t. With several baselines the model must beat all of them, so the p-value is the largest of
the individual one-sided Diebold-Mariano p-values (intersection-union test; no extra correction needed).

Gates, all fixed before running:
  sample        >= MIN_OOS out-of-sample development days
  significance  Holm-adjusted p < 0.05 across every instrument listed in the spec
  stability     model better in >= 2/3 of the walk-forward folds
  robustness    model better in every pre-registered variant (costs, proxy, parameter choices)
  replication   model better in the later period. For cached bars this is the platform's previously VIEWED
                holdout, so it is a consistency check and never independent evidence

Status: sample fails -> INCONCLUSIVE; significance fails -> REJECTED; another gate fails -> INCONCLUSIVE;
all pass -> EXPERIMENTAL. VALIDATED needs confirm() on days after registration.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

import numpy as np

from quant_research import experiments, stats
from quant_research.data import Daily
from signal_intel import validation as v

STATUSES = ("EXPERIMENTAL", "INCONCLUSIVE", "REJECTED", "VALIDATED")
MIN_TRAIN, MIN_OOS, MIN_FORWARD = 250, 250, v.MIN_FORWARD_TRADES
ALPHA, FOLD_SHARE, BLOCK = 0.05, 2 / 3, 10
GATES = ("sample", "significance", "stability", "robustness", "replication")


def _utc(year: int) -> float:
    return datetime(year, 1, 1, tzinfo=timezone.utc).timestamp()


def folds(scheme: str) -> dict[str, list[tuple[float, float]]]:
    if scheme == "platform":            # the same quarters and viewed holdout as every other TradeDen study
        return {"development": list(v.FOLDS), "replication": [(v.HOLD_START, v.HOLD_END)]}
    if scheme == "long":
        years = [(_utc(y), _utc(y + 1)) for y in range(2005, 2027)]
        return {"development": years[:16], "replication": years[16:]}
    raise ValueError(f"unknown fold scheme {scheme}")


def train_mask(s: Daily, test_start: float) -> np.ndarray:
    """All days ending EMBARGO_SECONDS (5 days) before the test fold."""
    lo, hi = v.purged_train_window(test_start, math.inf, floor=-math.inf)
    return (s.t >= lo) & (s.t < hi) & np.isfinite(s.r)


def _finite(losses: dict[str, np.ndarray]) -> np.ndarray:
    return np.all([np.isfinite(x) for x in losses.values()], axis=0)


def collect(kind: str, s: Daily, cfg: dict[str, Any], windows: list[tuple[float, float]]) -> dict[str, Any]:
    """Run the generator once per fold and keep only that fold's test days."""
    parts: list[dict[str, Any]] = []
    for start, end in windows:
        train = train_mask(s, start)
        test = (s.t >= start) & (s.t < end)
        if train.sum() < MIN_TRAIN or not test.any():
            continue
        out = experiments.KINDS[kind](s, train, cfg)
        keep = test & _finite(out["losses"])
        inside = train & _finite(out["losses"])
        parts.append({"start": start, "end": end, "n_train": int(train.sum()), "t": s.t[keep], "params": out["params"],
                      "losses": {k: x[keep] for k, x in out["losses"].items()},
                      "variants": {name: {k: x[test & _finite(l)] for k, x in l.items()} for name, l in out["variants"].items()},
                      "in_sample": {k: float(x[inside].mean()) for k, x in out["losses"].items()} if inside.any() else None})
    return {"parts": [p for p in parts if len(p["t"])]}


def _pool(parts: list[dict[str, Any]]) -> dict[str, np.ndarray]:
    return {k: np.concatenate([p["losses"][k] for p in parts]) for k in parts[0]["losses"]}


def _gains(losses: dict[str, np.ndarray]) -> dict[str, float]:
    return {k: float(np.mean(x - losses["model"])) for k, x in losses.items() if k != "model"}


def _r(x: float | None, digits: int = 6) -> float | None:
    return None if x is None or not math.isfinite(x) else round(float(x), digits)


def compare(losses: dict[str, np.ndarray]) -> dict[str, Any]:
    """Tests against each baseline; `binding` is the hardest baseline (largest p)."""
    tests = {}
    for name, x in losses.items():
        if name != "model":
            d = x - losses["model"]
            tests[name] = {**stats.diebold_mariano(d), "ci95": stats.stationary_ci(d, BLOCK)}
    binding = max(tests, key=lambda k: (tests[k]["p"], -tests[k]["mean"]))
    b = tests[binding]
    sd = b["se"] * math.sqrt(b["n"])
    return {"n": b["n"], "binding": binding, "gain": b["mean"], "t": b["t"], "p": b["p"], "ci95": b["ci95"], "tests": tests, "long_run_sd": sd,
            "mean_loss": {k: float(x.mean()) for k, x in losses.items()}}


def evaluate(kind: str, s: Daily, cfg: dict[str, Any], scheme: str) -> dict[str, Any]:
    """Everything about one instrument except the Holm correction, which needs the whole family."""
    f = folds(scheme)
    dev = collect(kind, s, cfg, f["development"])["parts"]
    rep = collect(kind, s, cfg, f["replication"])["parts"]
    out: dict[str, Any] = {"symbol": s.symbol, "bars": len(s), "n": sum(len(p["t"]) for p in dev)}
    if out["n"] < 10:
        return {**out, "p": None, "gain": None}
    pooled = _pool(dev)
    out |= compare(pooled)
    d = pooled[out["binding"]] - pooled["model"]
    t = np.concatenate([p["t"] for p in dev])
    fold_rows = [{"start": p["start"], "end": p["end"], "n": len(p["t"]), "n_train": p["n_train"], "gains": _gains(p["losses"]), "params": p["params"]} for p in dev]
    out["folds"] = fold_rows
    out["fold_share"] = float(np.mean([min(x["gains"].values()) > 0 for x in fold_rows]))
    out["variants"] = {}
    for name in dev[0]["variants"]:
        joined = {k: np.concatenate([p["variants"][name][k] for p in dev]) for k in dev[0]["variants"][name]}
        gains = _gains(joined)
        worst = min(gains, key=gains.get)
        out["variants"][name] = {"gain": gains[worst], "baseline": worst, "n": len(joined["model"])}
    out["in_sample"] = dev[-1]["in_sample"]
    if rep:
        out["replication"] = compare(_pool(rep)) if sum(len(p["t"]) for p in rep) >= 10 else None
    # Cumulative gain over the binding baseline, thinned for the chart.
    cum, step = np.cumsum(d), max(1, len(d) // 160)
    idx = np.unique(np.r_[np.arange(0, len(d), step), len(d) - 1])
    out["curve"] = [[int(t[i]), _r(cum[i], 4)] for i in idx]
    return out


def judge(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Holm over the whole family. Instruments without enough data stay in the family with p = 1."""
    p = {r["symbol"]: (r["p"] if r["p"] is not None and r["n"] >= MIN_OOS else 1.0) for r in rows}
    adjusted = v.holm(p)
    for r in rows:
        rep = r.get("replication")
        gates = {"sample": r["n"] >= MIN_OOS}
        gates["significance"] = gates["sample"] and (r["gain"] or 0) > 0 and adjusted[r["symbol"]] < ALPHA
        gates["stability"] = r.get("fold_share", 0) >= FOLD_SHARE - 1e-9
        gates["robustness"] = bool(r.get("variants")) and all(x["gain"] > 0 for x in r["variants"].values())
        gates["replication"] = bool(rep) and all(x["mean"] > 0 for x in rep["tests"].values())
        r["holm_p"] = adjusted[r["symbol"]]
        r["gates"] = {k: bool(x) for k, x in gates.items()}
        r["failed"] = [k for k in GATES if not gates[k]]
        r["status"] = ("INCONCLUSIVE" if not gates["sample"] else "REJECTED" if not gates["significance"]
                       else "INCONCLUSIVE" if r["failed"] else "EXPERIMENTAL")
        r["days_for_80pct_power"] = (v.trades_needed(r["gain"], r["long_run_sd"], ALPHA, 0.8, len(rows))
                                     if (r["gain"] or 0) > 0 and r.get("long_run_sd") else None)
    return rows


def overall(rows: list[dict[str, Any]]) -> str:
    """Experiment status. Instruments keep their own status; this never generalises to untested markets."""
    tested = [r for r in rows if r["gates"]["sample"]]
    passed = sum(r["status"] == "EXPERIMENTAL" for r in rows)
    if not tested:
        return "INCONCLUSIVE"
    if passed * 2 >= len(tested):
        return "EXPERIMENTAL"
    return "REJECTED" if all(r["status"] == "REJECTED" for r in tested) else "INCONCLUSIVE"


def confirm(kind: str, s: Daily, cfg: dict[str, Any], start: float) -> dict[str, Any]:
    """Frozen experiment on days after `start` (its registration). The only route to VALIDATED."""
    parts = collect(kind, s, cfg, [(start, math.inf)])["parts"]
    n = sum(len(p["t"]) for p in parts)
    if n < MIN_FORWARD:
        return {"symbol": s.symbol, "n": n, "required": MIN_FORWARD, "sufficient": False}
    return {"symbol": s.symbol, "required": MIN_FORWARD, "sufficient": True, **compare(_pool(parts))}
