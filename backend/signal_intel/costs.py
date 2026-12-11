"""Spread-floor cost model for research simulations.

Why: MT5 bar spreads are not the spread a trader pays. Measured on 2026-12-03 against the spreads
quoted live at signal confirmation (strategy_bank/signals.jsonl, from 2026-10-19):
  XAUUSD  bars median 0.05,  live median 0.10   -> bars understate gold's spread by half
  BTCUSD  bars median 5 with 61-74% zero bars in several quarters, live median 5 (never 0)
  FX majors on the Raw account: live quotes are also 0-2 points; there the zero bar spreads are
            mostly real and the cost is the commission, which research/simulate.py already charges.

Model: effective spread of a bar = max(recorded bar spread, floor[symbol]), where floor[symbol] is the
median live quoted spread of that symbol. It is a cost assumption measured on forward data, never a
signal input, so using later quotes does not leak information into entries or exits. A LONG entry is
quoted at the ask, so it pays (effective - recorded) more at entry; exits use the floored bars.

This does not change research/simulate.py: `floored_history` wraps a history object so simulate() sees
floored M15 and M1 bars, and `floored_signal` moves a LONG entry to the floored ask.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Any, Iterable

MIN_QUOTES = 20


def live_spread_floors(signals: Iterable[dict[str, Any]] | None = None, minimum: int = MIN_QUOTES) -> dict[str, float]:
    """Median live quoted spread per symbol from bank signals (latest row per signal)."""
    if signals is None:
        from strategy_bank import engine
        signals = engine.BankStore().signals.values()
    by: dict[str, list[float]] = defaultdict(list)
    for row in signals:
        spread = row.get("spread")
        if spread is not None and row.get("symbol"):
            by[row["symbol"]].append(float(spread))
    return {s: float(statistics.median(v)) for s, v in sorted(by.items()) if len(v) >= minimum}


class FlooredHistory:
    """A research history whose M15 and M1 bars carry max(recorded spread, floor). Everything else
    is delegated to the wrapped history unchanged."""

    def __init__(self, history_: Any, floor: float) -> None:
        self._inner = history_
        self.floor = float(floor)
        self.full = dict(history_.full)
        for tf in ("M15", "M1"):
            if tf in self.full:
                self.full[tf] = [b if (b.get("spread") or 0) >= self.floor else {**b, "spread": self.floor}
                                 for b in history_.full[tf]]

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def floored_history(history_: Any, floors: dict[str, float]) -> Any:
    floor = floors.get(history_.symbol)
    return FlooredHistory(history_, floor) if floor else history_


def floored_signal(signal: dict[str, Any], history_: Any) -> dict[str, Any]:
    """A LONG entry is the ask: add the extra spread the floor implies at the signal's entry bar."""
    if not isinstance(history_, FlooredHistory) or signal.get("direction") != "LONG":
        return signal
    recorded = float(history_._inner.full["M15"][signal["index"]].get("spread") or 0)
    extra = max(0.0, history_.floor - recorded)
    return {**signal, "entry": float(signal["entry"]) + extra} if extra else signal


def zero_share(bars: Iterable[dict[str, Any]]) -> float:
    rows = list(bars)
    return sum(1 for b in rows if not b.get("spread")) / len(rows) if rows else 0.0
