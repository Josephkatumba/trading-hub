"""Edge-research Phase 2: how much does the live-spread floor change the frozen baseline?

    python -m research.edge_costs          writes data/research/signal_intel/cost_floor-<date>.json

Re-simulates the four live engine strategies' production replays exactly as research.edge_baseline
does (production plan, 1x costs, one position per strategy and symbol), once with recorded bar spreads
and once with signal_intel.costs floors (median live quoted spread per symbol). Reports per strategy
and per priority instrument. Read-only on every input.
"""
from __future__ import annotations

import json
import multiprocessing
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from research import lab
from research.edge_baseline import ENGINE, PRIORITY, _write
from signal_intel import costs, stats, validation as v


def _run_symbol(args: tuple[str, str, list[dict[str, Any]], dict[str, float]]) -> tuple[str, str, dict[str, list]]:
    strategy_id, symbol, signals, floors = args
    from research.replay import SymbolHistory
    from research.simulate import simulate
    base = SymbolHistory.load(symbol)
    variants = {"recorded": base, "floored": costs.floored_history(base, floors)}
    out: dict[str, list] = {}
    for name, hist in variants.items():
        busy, trades = -1, []
        for signal in signals:
            if signal["index"] <= busy:
                continue
            sig = costs.floored_signal(signal, hist)
            result = simulate(sig, hist)
            if result["outcome"] == "INVALID_PLAN":
                continue
            busy = result.get("exit_index", signal["index"])
            if result.get("r") is None:
                continue
            trades.append({"utc": signal["utc"], "symbol": symbol, "r": result["r"]})
        out[name] = trades
    return strategy_id, symbol, out


def run(processes: int = 8) -> dict[str, Any]:
    floors = costs.live_spread_floors()
    jobs = []
    for strategy_id in ENGINE:
        grouped: dict[str, list] = defaultdict(list)
        for s in lab.load_signals(strategy_id):
            grouped[s["symbol"]].append(s)
        jobs += [(strategy_id, symbol, sigs, floors) for symbol, sigs in grouped.items()]
    trades: dict[str, dict[str, list]] = {s: defaultdict(list) for s in ENGINE}
    with multiprocessing.Pool(processes) as pool:
        for strategy_id, _symbol, out in pool.imap_unordered(_run_symbol, jobs):
            for name, rows in out.items():
                trades[strategy_id][name].extend(rows)
    report: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(), "floors": floors, "strategies": {}}
    for strategy_id in ENGINE:
        t = trades[strategy_id]
        row: dict[str, Any] = {}
        for name in ("recorded", "floored"):
            rows = t[name]
            row[name] = {"development": stats.compact(stats.summarize(v.window(rows, v.DEV_START, v.DEV_END), bootstrap=False)),
                         "holdout_viewed": stats.compact(stats.summarize(v.window(rows, v.HOLD_START, v.HOLD_END), bootstrap=False)),
                         "priority": {s: stats.compact(stats.summarize(v.window([x for x in rows if x["symbol"] == s], v.DEV_START, v.HOLD_END), bootstrap=False))
                                      for s in PRIORITY}}
        d0, d1 = row["recorded"]["development"]["expectancy_r"], row["floored"]["development"]["expectancy_r"]
        row["development_change_r"] = round(d1 - d0, 4) if d0 is not None and d1 is not None else None
        report["strategies"][strategy_id] = row
    return report


def main() -> None:
    started = time.time()
    report = run()
    report["seconds"] = round(time.time() - started)
    path = _write(f"cost_floor-{datetime.now(timezone.utc).date().isoformat()}.json", report, False)
    print("floors", report["floors"])
    for sid, r in report["strategies"].items():
        print(f"{sid:20} dev recorded {r['recorded']['development']['expectancy_r']} -> floored {r['floored']['development']['expectancy_r']} "
              f"(change {r['development_change_r']}) | XAU {r['recorded']['priority']['XAUUSD'].get('expectancy_r')} -> "
              f"{r['floored']['priority']['XAUUSD'].get('expectancy_r')} | BTC {r['recorded']['priority']['BTCUSD'].get('expectancy_r')} -> "
              f"{r['floored']['priority']['BTCUSD'].get('expectancy_r')}")
    print("written", path, report["seconds"], "s")


if __name__ == "__main__":
    main()
