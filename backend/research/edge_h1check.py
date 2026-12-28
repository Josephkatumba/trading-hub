"""Phase 3 simulator check: does the H1 simulator agree with research/simulate.py?

    python -m research.edge_h1check      writes data/research/signal_intel/h1sim_check-<date>.json

Same trades, two simulators. Signals: strategy_bank.rules.macd_momentum on the main-cache H1 bars of
XAUUSD, EURUSD and GBPUSD, 2024-10-15 -> 2026-10-12 (already-viewed data: this checks MECHANICS only and
is not evidence for or against any hypothesis). Every signal is simulated twice with the same entry,
stop and target (recorded bar spreads, financing on, no position filter):
  H1   signal_intel.h1sim.simulate on H1 bars (both-touched bar = stop)
  M15  research/simulate.simulate on M15 bars with M1 tie-breaks (ambiguous = stop), 480 M15 bars
Reported: outcome agreement, mean R of each, and the mean difference. The H1 simulator is expected to be
slightly more pessimistic (a bar touching both levels is always a stop).
"""
from __future__ import annotations

import bisect
from datetime import datetime, timezone
from typing import Any

from research import lab
from research.edge_baseline import _write
from signal_intel import h1sim, validation as v

SYMBOLS = ("XAUUSD", "EURUSD", "GBPUSD")


def check_symbol(symbol: str) -> dict[str, Any]:
    from research.simulate import simulate as m15_simulate
    from strategy_bank import rules
    hist = lab.history_for(symbol)
    h1 = hist.full["H1"]
    ctx = rules.Ctx(symbol, {"H1": h1, "H4": hist.full["H4"]})
    m15 = hist.full["M15"]
    m15_utc = [b["utc"] for b in m15]
    costs = h1sim.Costs(symbol, hist.meta)
    atr = ctx.get("H1", "atr")
    pairs = []
    for i, d in h1sim.signal_indices(ctx, rules.macd_momentum, v.DEV_START, v.HOLD_END):
        k = i + 1
        long = d.direction == "LONG"
        entry = h1[k]["open"] + costs.spread(h1[k]) if long else h1[k]["open"]
        levels = h1sim.plan(d, entry, float(atr[i]))
        j = bisect.bisect_left(m15_utc, h1[k]["utc"])
        if levels is None or j >= len(m15) or m15_utc[j] != h1[k]["utc"]:
            continue
        stop, target = levels
        a = h1sim.simulate(h1, k, long, stop, target, costs, entry_price=entry)
        b = m15_simulate({"direction": d.direction, "entry": entry, "stop_loss": stop, "take_profit": target, "index": j},
                         hist, max_bars=480)
        if a["r"] is None or b["r"] is None:
            continue
        pairs.append((a, b))
    if not pairs:
        return {"trades": 0}
    def cls(o: str) -> str:
        return {"SL_BOTH": "SL", "AMBIGUOUS": "SL"}.get(o, o)
    agree = sum(cls(a["outcome"]) == cls(b["outcome"]) for a, b in pairs)
    ra, rb = [a["r"] for a, _ in pairs], [b["r"] for _, b in pairs]
    return {"trades": len(pairs), "outcome_agreement": round(agree / len(pairs), 4),
            "mean_r_h1": round(sum(ra) / len(ra), 4), "mean_r_m15": round(sum(rb) / len(rb), 4),
            "mean_diff_h1_minus_m15": round((sum(ra) - sum(rb)) / len(ra), 4),
            "h1_both_touched": sum(a["outcome"] == "SL_BOTH" for a, _ in pairs),
            "m15_ambiguous": sum(b["outcome"] == "AMBIGUOUS" for _, b in pairs)}


def main() -> None:
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "symbols": {s: check_symbol(s) for s in SYMBOLS}}
    path = _write(f"h1sim_check-{datetime.now(timezone.utc).date().isoformat()}.json", report, False)
    for s, r in report["symbols"].items():
        print(s, r)
    print("written", path)


if __name__ == "__main__":
    main()
