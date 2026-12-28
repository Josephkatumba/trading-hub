"""H1-bar research simulator for the pre-registered Phase 3 hypotheses (H-G1, H-R1).

Why a separate simulator: the independent periods (gold 2021-01..2024-08, FX 2011..2024-08) exist only
as H1 bars, while research/simulate.py walks M15 bars with M1 tie-breaks. The conventions below are the
ones frozen in the hypothesis specs, and they copy research/simulate.py wherever possible:

  signals   strategy_bank.rules decide(ctx, i, "H1") on CLOSED H1 bars (rules.Ctx; causal indicators)
  entry     open of bar i+1; a LONG pays the effective spread (ask), a SHORT enters at the bid (open)
  stop      Decision.stop (absolute) or entry -/+ stop_atr x ATR(14)[i]
  target    Decision.target (absolute) or entry +/- target_r x risk
  exits     per H1 bar from the entry bar: a bar that OPENS beyond a level fills at that open (after the
            entry bar); LONG exits at the bid (bar prices), SHORT at the ask (bar price + spread); a bar
            touching both levels is a STOP (pessimistic: no finer data); a stop slips 0.5 x spread;
            time exit at the close of the max_bars-th bar (120 = 5 trading days)
  costs     effective spread = max(recorded spread, floor) per bar; commission per
            research/simulate.COMMISSION_PRICE; financing per night via research/simulate (current swap
            spec, an approximation); cost_multiplier scales spread, commission, slippage and financing
  position  one open position per rule and symbol: a signal whose entry bar is at or before the previous
            exit bar is skipped
  gates     "spread" (effective spread <= 25% of risk) and, for gates="bank", also the Strategy Bank's
            stop 0.2-5 ATR, minimum reward/risk and entry drift <= 0.5 ATR from the signal close

CSV histories store the spread in POINTS; `load_bars` converts it to price with the symbol's point size.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

import numpy as np

MAX_BARS = 120
STOP_SLIPPAGE_SPREADS = 0.5
MAX_SPREAD_RISK = 0.25
MAX_ENTRY_DRIFT_ATR = 0.5


# ----- data ----------------------------------------------------------------------------------------

def symbol_meta(symbol: str) -> dict[str, Any]:
    from research import history
    return history.manifest().get("symbols", {}).get(symbol, {}).get("meta") or {}


def load_bars(path, point: float, start_utc: float | None = None, end_utc: float | None = None) -> list[dict[str, Any]]:
    """CSV H1 bars (data_quality.load_csv_bars) with spread converted from points to price."""
    from signal_intel.data_quality import load_csv_bars
    out = []
    for b in load_csv_bars(path):
        if start_utc is not None and b["utc"] < start_utc or end_utc is not None and b["utc"] >= end_utc:
            continue
        out.append({**b, "spread": b["spread"] * point, "tick_volume": 0})
    return out


def resample(bars: list[dict[str, Any]], seconds: int) -> list[dict[str, Any]]:
    """Aggregate bars into UTC-aligned buckets of `seconds` (e.g. H1 -> H4)."""
    out: list[dict[str, Any]] = []
    for b in bars:
        start = b["utc"] - b["utc"] % seconds
        if out and out[-1]["utc"] == start:
            o = out[-1]
            o["high"], o["low"], o["close"] = max(o["high"], b["high"]), min(o["low"], b["low"]), b["close"]
        else:
            out.append({"utc": start, "open": b["open"], "high": b["high"], "low": b["low"], "close": b["close"],
                        "spread": b["spread"], "tick_volume": 0})
    return out


# ----- costs ---------------------------------------------------------------------------------------

@dataclass
class Costs:
    symbol: str
    meta: dict[str, Any]
    floor_abs: float = 0.0               # price units
    floor_bp: float = 0.0                # basis points of the bar close
    commission: float | None = None      # round trip, price units (default: research/simulate)
    multiplier: float = 1.0
    financing: bool = True

    def fee(self) -> float:
        from research.simulate import COMMISSION_PRICE
        base = COMMISSION_PRICE.get(self.symbol, 0.0) if self.commission is None else self.commission
        return base * self.multiplier

    def spread(self, bar: dict[str, Any]) -> float:
        eff = max(float(bar.get("spread") or 0.0), self.floor_abs, self.floor_bp * 1e-4 * float(bar["close"]))
        return eff * self.multiplier

    def swap(self, long: bool, price: float, start_utc: float, end_utc: float) -> float:
        from research.simulate import financing_per_night, rollovers
        if not self.financing or not self.meta.get("swap_mode"):
            return 0.0
        triple = self.meta.get("swap_rollover3days")
        nights = rollovers(start_utc, end_utc, triple if triple in range(7) else None)
        return nights * financing_per_night(self.meta, long, price) * self.multiplier


# ----- one trade -----------------------------------------------------------------------------------

def simulate(bars: list[dict[str, Any]], entry_index: int, long: bool, stop: float, target: float,
             costs: Costs, max_bars: int = MAX_BARS, entry_price: float | None = None) -> dict[str, Any]:
    """First-barrier outcome of one trade entered at the open of bars[entry_index]."""
    i0 = entry_index
    if i0 >= len(bars):
        return {"outcome": "NO_ENTRY_BAR", "r": None}
    first = bars[i0]
    entry = entry_price if entry_price is not None else (first["open"] + costs.spread(first) if long else first["open"])
    risk = (entry - stop) if long else (stop - entry)
    if not (risk > 0) or (long and target <= entry) or (not long and target >= entry):
        return {"outcome": "INVALID_PLAN", "r": None}
    sign = 1 if long else -1
    fee = costs.fee()
    outcome, exit_price, exit_index = None, None, None
    for k in range(i0, min(len(bars), i0 + max_bars)):
        bar = bars[k]
        spread = costs.spread(bar)
        if k > i0:
            open_exit = bar["open"] if long else bar["open"] + spread
            if (open_exit <= stop) if long else (open_exit >= stop):
                outcome, exit_price, exit_index = "SL", open_exit, k
                break
            if (open_exit >= target) if long else (open_exit <= target):
                outcome, exit_price, exit_index = "TP", open_exit, k
                break
        high, low = bar["high"], bar["low"]
        stop_hit = low <= stop if long else high + spread >= stop
        target_hit = high >= target if long else low + spread <= target
        if stop_hit:                                       # both touched -> stop (pessimistic)
            slip = STOP_SLIPPAGE_SPREADS * spread
            outcome = "SL" if not target_hit else "SL_BOTH"
            exit_price, exit_index = (stop - slip) if long else (stop + slip), k
            break
        if target_hit:
            outcome, exit_price, exit_index = "TP", target, k
            break
    if outcome is None:
        if i0 + max_bars > len(bars):
            return {"outcome": "OPEN", "r": None, "exit_index": len(bars) - 1}
        k = i0 + max_bars - 1
        bar = bars[k]
        outcome, exit_index = "TIMEOUT", k
        exit_price = bar["close"] if long else bar["close"] + costs.spread(bar)
    swap = costs.swap(long, entry, bars[i0]["utc"], bars[exit_index]["utc"])
    r = (sign * (exit_price - entry) - fee - swap) / risk
    return {"outcome": outcome, "r": round(r, 5), "exit_index": exit_index, "exit_utc": bars[exit_index]["utc"],
            "entry": entry, "risk": risk, "hold_hours": round((bars[exit_index]["utc"] - bars[i0]["utc"]) / 3600, 2)}


# ----- signals -> trades ---------------------------------------------------------------------------

def plan(d: Any, entry: float, atr: float) -> tuple[float, float] | None:
    long = d.direction == "LONG"
    stop = d.stop if d.stop is not None else (entry - d.stop_atr * atr if long else entry + d.stop_atr * atr)
    if stop is None or not math.isfinite(stop):
        return None
    risk = (entry - stop) if long else (stop - entry)
    if not risk > 0:
        return None
    target = d.target if d.target is not None else (entry + d.target_r * risk if long else entry - d.target_r * risk)
    return float(stop), float(target)


def gate(gates: str, d: Any, entry: float, stop: float, target: float, atr: float, close: float, spread: float,
         min_rr: float | None) -> str | None:
    """Reason the signal is rejected, or None."""
    long = d.direction == "LONG"
    risk = (entry - stop) if long else (stop - entry)
    if spread > MAX_SPREAD_RISK * risk:
        return "spread above 25% of risk"
    if gates == "bank":
        if abs(entry - close) > MAX_ENTRY_DRIFT_ATR * atr:
            return "entry drift"
        if not (0.2 * atr <= risk <= 5 * atr):
            return "stop outside 0.2-5 ATR"
        reward = (target - entry) if long else (entry - target)
        if not reward > 0:
            return "target not on the profit side"
        if min_rr is not None and reward / risk < min_rr:
            return "reward/risk below minimum"
    return None


def signal_indices(ctx: Any, decide: Callable, start_utc: float, end_utc: float, tf: str = "H1") -> Iterable[tuple[int, Any]]:
    a = ctx.a[tf]
    for i in range(1, len(a["close"]) - 1):
        t = float(a["utc"][i])
        if t < start_utc or t >= end_utc:
            continue
        d = decide(ctx, i, tf)
        if d is not None:
            yield i, d


def run_rule(ctx: Any, bars: list[dict[str, Any]], decide: Callable, costs: Costs, start_utc: float, end_utc: float,
             gates: str = "spread", min_rr: float | None = None, keep: Callable[[int, Any], bool] | None = None,
             max_bars: int = MAX_BARS) -> dict[str, Any]:
    """Trades of one rule on one symbol, one position at a time. `keep(i, decision)` is an extra filter
    applied before the position check (e.g. a regime gate)."""
    atr_arr = ctx.get("H1", "atr")
    closes = ctx.a["H1"]["close"]
    busy = -1
    trades, rejected = [], {}
    for i, d in signal_indices(ctx, decide, start_utc, end_utc):
        if keep is not None and not keep(i, d):
            rejected["filtered"] = rejected.get("filtered", 0) + 1
            continue
        k = i + 1
        if k <= busy:
            rejected["in position"] = rejected.get("in position", 0) + 1
            continue
        long = d.direction == "LONG"
        spread = costs.spread(bars[k])
        entry = bars[k]["open"] + spread if long else bars[k]["open"]
        atr = float(atr_arr[i])
        if not (atr == atr and atr > 0):
            continue
        levels = plan(d, entry, atr)
        if levels is None:
            rejected["invalid plan"] = rejected.get("invalid plan", 0) + 1
            continue
        stop, target = levels
        reason = gate(gates, d, entry, stop, target, atr, float(closes[i]), spread, min_rr)
        if reason:
            rejected[reason] = rejected.get(reason, 0) + 1
            continue
        result = simulate(bars, k, long, stop, target, costs, max_bars, entry_price=entry)
        if result["r"] is None:
            continue
        busy = result["exit_index"]
        trades.append({"utc": bars[k]["utc"], "symbol": costs.symbol, "direction": d.direction, "signal_index": i,
                       "r": result["r"], "outcome": result["outcome"], "exit_utc": result["exit_utc"],
                       "hold_hours": result["hold_hours"], "stop_atr": abs(entry - stop) / atr})
    return {"trades": trades, "rejected": rejected}


# ----- drift-matched random comparator (H-G1) -----------------------------------------------------

def _month(utc: float) -> str:
    d = datetime.fromtimestamp(utc, timezone.utc)
    return f"{d.year}-{d.month:02d}"


def random_comparator(trades: list[dict[str, Any]], bars: list[dict[str, Any]], atr: np.ndarray, costs: Costs,
                      stop_atr: float = 1.5, target_r: float = 2.0, draws: int = 1000, seed: int = 11,
                      max_bars: int = MAX_BARS) -> dict[str, Any]:
    """Mean R of `draws` random portfolios: per calendar month the same number of LONG and SHORT trades as
    `trades`, entered at the open of a random bar of that month (after a closed bar with a finite ATR),
    with the same stop/target geometry, gates (spread) and costs. Trades in one portfolio may overlap."""
    import random
    rng = random.Random(seed)
    by_month: dict[str, list[int]] = {}
    for k in range(1, len(bars)):
        a = float(atr[k - 1])
        if a == a and a > 0:
            by_month.setdefault(_month(bars[k]["utc"]), []).append(k)
    need: dict[tuple[str, str], int] = {}
    for t in trades:
        key = (_month(t["utc"]), t["direction"])
        need[key] = need.get(key, 0) + 1
    cache: dict[tuple[int, bool], float | None] = {}

    def trade_r(k: int, long: bool) -> float | None:
        if (k, long) not in cache:
            spread = costs.spread(bars[k])
            entry = bars[k]["open"] + spread if long else bars[k]["open"]
            risk = stop_atr * float(atr[k - 1])
            if spread > MAX_SPREAD_RISK * risk:
                cache[(k, long)] = None
            else:
                stop = entry - risk if long else entry + risk
                target = entry + target_r * risk if long else entry - target_r * risk
                cache[(k, long)] = simulate(bars, k, long, stop, target, costs, max_bars, entry_price=entry)["r"]
        return cache[(k, long)]

    means = []
    for _ in range(draws):
        rs = []
        for (month, direction), n in need.items():
            pool = by_month.get(month) or []
            got, tries = 0, 0
            while got < n and pool and tries < 50 * n:
                tries += 1
                r = trade_r(rng.choice(pool), direction == "LONG")
                if r is not None:
                    rs.append(r)
                    got += 1
        means.append(sum(rs) / len(rs) if rs else float("nan"))
    means = sorted(m for m in means if m == m)
    return {"draws": len(means), "mean": round(sum(means) / len(means), 4) if means else None,
            "p95": round(means[int(0.95 * len(means)) - 1], 4) if means else None,
            "p05": round(means[int(0.05 * len(means))], 4) if means else None, "means": means}


# ----- paired weekly-block bootstrap of a difference (H-R1) ---------------------------------------

def block_diff(a: list[dict[str, Any]], b: list[dict[str, Any]], draws: int = 2000, seed: int = 7) -> dict[str, Any]:
    """mean(a) - mean(b), resampling ISO weeks jointly for both lists (they share calendar time)."""
    import random
    from collections import defaultdict
    weeks: dict[tuple[int, int], list[list[float]]] = defaultdict(lambda: [[], []])
    for idx, rows in enumerate((a, b)):
        for t in rows:
            iso = datetime.fromtimestamp(t["utc"], timezone.utc).isocalendar()
            weeks[(iso[0], iso[1])][idx].append(t["r"])
    keys = list(weeks)
    if len(keys) < 5 or not a or not b:
        return {"diff": None, "p_le_0": None}
    observed = sum(t["r"] for t in a) / len(a) - sum(t["r"] for t in b) / len(b)
    rng = random.Random(seed)
    diffs = []
    for _ in range(draws):
        sa = na = sb = nb = 0.0
        for key in rng.choices(keys, k=len(keys)):
            ra, rb = weeks[key]
            sa += sum(ra); na += len(ra); sb += sum(rb); nb += len(rb)
        if na and nb:
            diffs.append(sa / na - sb / nb)
    diffs.sort()
    return {"diff": round(observed, 4), "p_le_0": round(sum(d <= 0 for d in diffs) / len(diffs), 4),
            "ci95": [round(diffs[int(0.025 * len(diffs))], 4), round(diffs[int(0.975 * len(diffs)) - 1], 4)]}
