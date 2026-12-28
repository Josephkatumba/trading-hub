"""V8 confirmatory run: H-B1 and H-B2 (breakout_v2) on the sealed presample, ONCE.

    python -m research.edge_v8_confirm --smoke   code paths on the already-used cache (2025), counts only
    python -m research.edge_v8_confirm           the single real run (needs the sealed presample-2022-01_2024-08)

Prerequisite: the data-refresh window (docs/DATA_REFRESH_PLAN.md) has fetched the presample folder and it was
sealed as presample-2022-01_2024-08 (signal_intel.sealed). Bars are read only through sealed.open_bars.
Holm across family v8-confirm-2026-12 (2 tests).
"""
from __future__ import annotations

import statistics
import sys
import time
from datetime import datetime, timezone
from typing import Any

from research.edge_baseline import _write
from research.edge_phase3 import ts
from signal_intel import costs as cost_model, h1sim, registry, stats, validation as v

UTC = timezone.utc
DATASET = "presample-2022-01_2024-08"
SYMBOLS = ("NAS100", "US500", "GER40", "BTCUSD", "ETHUSD", "GBPJPY", "EURJPY", "XAGUSD")
START, END = ts(2022, 3, 1), ts(2024, 8, 13)          # two months of warm-up inside the presample
YEARS = {"2022": (ts(2022, 1, 1), ts(2023, 1, 1)), "2023": (ts(2023, 1, 1), ts(2024, 1, 1)), "2024": (ts(2024, 1, 1), END)}
ALPHA = 0.05


def hold72(decide):
    """breakout_v2 with no target: plan() falls back to target_r, so a huge target_r leaves only the stop and
    the 72-bar time exit (max_bars) to close the trade."""
    def f(ctx, i, tf="H1"):
        d = decide(ctx, i, tf)
        if d is None:
            return None
        import dataclasses
        return dataclasses.replace(d, target=None, target_r=1000.0)
    return f


def run(bars_for) -> dict[str, Any]:
    from strategy_bank import rules, upgrades
    spec = upgrades.BY_KEY["breakout_v2"]
    floors = cost_model.live_spread_floors()
    out: dict[str, Any] = {}
    for hid, decide, max_bars, gates_rr in (("H-B1", spec["decide"], h1sim.MAX_BARS, spec["min_rr"]), ("H-B2", hold72(spec["decide"]), 72, None)):
        trades, x2, comps = [], [], []
        for sym in SYMBOLS:
            bars = bars_for(sym)
            if not bars:
                continue
            meta = h1sim.symbol_meta(sym)
            ctx = rules.Ctx(sym, {"H1": bars, "H4": h1sim.resample(bars, 14400), "D1": h1sim.resample(bars, 86400)})
            kw = {"floor_bp": 2.5} if sym in ("XAUUSD", "XAGUSD") else {"floor_abs": floors.get(sym, 0.0)}
            c1 = h1sim.Costs(sym, meta, **kw)
            t1 = h1sim.run_rule(ctx, bars, decide, c1, START, END, gates="bank", min_rr=gates_rr, max_bars=max_bars)["trades"]
            trades += t1
            x2 += h1sim.run_rule(ctx, bars, decide, h1sim.Costs(sym, meta, multiplier=2.0, **kw), START, END, gates="bank",
                                 min_rr=gates_rr, max_bars=max_bars)["trades"]
            if t1:
                comps.append((len(t1), h1sim.random_comparator(t1, bars, ctx.get("H1", "atr"), c1, stop_atr=statistics.median(t["stop_atr"] for t in t1),
                                                               target_r=2.0 if hid == "H-B1" else 1000.0, draws=1000, max_bars=max_bars)))
        s = stats.summarize(trades, v.months(START, END))
        means = []
        if comps:
            total = sum(n for n, _ in comps)
            means = sorted(sum(n * c["means"][j] for n, c in comps) / total for j in range(min(len(c["means"]) for _, c in comps)))
        out[hid] = {"summary": s, "costs_x2": stats.compact(stats.summarize(x2, bootstrap=False)),
                    "by_year": {y: stats.compact(stats.summarize(v.window(trades, a, b), bootstrap=False)) for y, (a, b) in YEARS.items()},
                    "by_symbol": {sym: stats.compact(stats.summarize([t for t in trades if t["symbol"] == sym], bootstrap=False)) for sym in SYMBOLS},
                    "comparator": {"p95": round(means[int(0.95 * (len(means) - 1))], 4) if means else None,
                                   "mean": round(statistics.fmean(means), 4) if means else None}}
    return out


def verdict(r: dict[str, Any], holm_p: float) -> tuple[str, list[str]]:
    s = r["summary"]
    checks = {"holm_p < 0.05": holm_p < ALPHA, "net expectancy > 0": (s.get("expectancy_r") or 0) > 0,
              "expectancy > 0 at 2x costs": (r["costs_x2"].get("expectancy_r") or 0) > 0,
              "above comparator p95": (s.get("expectancy_r") or -9) > (r["comparator"]["p95"] if r["comparator"]["p95"] is not None else 9),
              ">= 2 of 3 years positive": sum((y.get("expectancy_r") or 0) > 0 for y in r["by_year"].values()) >= 2,
              ">= 100 trades": s.get("trades", 0) >= 100}
    failed = [k for k, ok in checks.items() if not ok]
    if s.get("trades", 0) < 100:
        return "INCONCLUSIVE", failed
    return ("PROMISING" if not failed else "REJECTED"), failed


def main() -> None:
    if "--smoke" in sys.argv:
        from research import history
        global START, END, YEARS
        START, END = ts(2025, 3, 1), ts(2025, 9, 1)
        YEARS = {"2025": (START, END)}
        r = run(lambda sym: [b for b in history.load(sym, "H1") if b["utc"] < END])
        print("smoke", {h: (x["summary"].get("trades"), x["comparator"]["p95"] is not None) for h, x in r.items()})
        return
    from signal_intel import sealed
    started = time.time()
    reg = registry.Registry()
    specs = {i: registry.load_spec(i) for i in ("H-B1", "H-B2")}
    vault = sealed.SealedStore(registry=reg)
    if not vault.dataset(DATASET):
        raise SystemExit(f"{DATASET} is not sealed yet: run the data-refresh window first (docs/DATA_REFRESH_PLAN.md)")
    for spec in specs.values():
        state = reg.state(spec["id"]) or {}
        if state.get("status") != "running":
            reg.start(spec, "research.edge_v8_confirm, single pre-registered run")
    r = run(lambda sym: vault.open_bars(DATASET, sym, "H1", specs["H-B1"]))
    pv = {h: (x["summary"].get("p_le_0_block") if x["summary"].get("p_le_0_block") is not None else 1.0) for h, x in r.items()}
    holm = v.holm(pv)
    report = {"generated_at": datetime.now(UTC).isoformat(), "family": "v8-confirm-2026-12", "pvalues": pv, "holm": holm, **r,
              "seconds": round(time.time() - started)}
    for h in r:
        report[h]["verdict"], report[h]["failed"] = verdict(r[h], holm[h])
    path = _write(f"v8-confirm-{datetime.now(UTC).date().isoformat()}.json", report, False)
    for h, spec in specs.items():
        s = r[h]["summary"]
        reg.verdict(spec, report[h]["verdict"], path.name, 1,
                    f"{s.get('trades')} trades, {s.get('expectancy_r')}R (block CI {s.get('ci95_block')}), Holm p {holm[h]}. Failed: {', '.join(report[h]['failed']) or 'none'}.")
        print(h, report[h]["verdict"], report[h]["failed"], stats.compact(s))


if __name__ == "__main__":
    main()
