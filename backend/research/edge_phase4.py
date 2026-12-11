"""Phase 4: run the pre-registered hypotheses H-M1 and H-M2 ONCE and record their verdicts.

    python -m research.edge_phase4 --smoke   every code path on already-used data, counts only
    python -m research.edge_phase4           the single real run; writes data/research/signal_intel/phase4-<date>.json

H-M1: the paper-testing strategy bollinger_reversion on unused H1 history (FX 2011-2024-08, gold 2021-2024-08).
H-M2: development-selected instrument x session filters vs the live forward Strategy Bank record (after
      2026-10-19), which no selection has used.
Multiple testing: Holm across the 2 tests of family phase4-2026-12. Conventions: signal_intel/h1sim.py.
"""
from __future__ import annotations

import gzip
import json
import statistics
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from research import lab
from research.edge_baseline import _write
from research.edge_phase3 import FX, SUBPERIODS, history, mean, ts
from signal_intel import costs as cost_model, h1sim, registry, stats, validation as v

UTC = timezone.utc
ALPHA = 0.05
FX_WARMUP, FX_START, FX_END, FX_BARS_END = ts(2010, 10, 1), ts(2011, 1, 1), ts(2024, 9, 1), ts(2024, 10, 1)
GOLD_WARMUP, GOLD_START, GOLD_END, GOLD_BARS_END = ts(2020, 6, 1), ts(2021, 1, 1), ts(2024, 9, 1), ts(2024, 10, 1)
DEV = (ts(2024, 10, 15), ts(2026, 4, 1))
FORWARD_START = datetime(2026, 10, 19, 7, 0, tzinfo=UTC).timestamp()
SESSIONS = (("Asia", 0, 7), ("London", 7, 12), ("London/NY overlap", 12, 16), ("New York", 16, 21), ("Late / rollover", 21, 24))
LINKED = ("trendline_break_retest", "trendline_bounce", "support_resistance")


def session_of(utc: float) -> str:
    h = datetime.fromtimestamp(utc, UTC).hour
    return next(n for n, lo, hi in SESSIONS if lo <= h < hi)


# ----- H-M1 ---------------------------------------------------------------------------------------------

def run_hm1(floors: dict[str, float], spans: dict[str, tuple[float, float, float, float]]) -> dict[str, Any]:
    from strategy_bank import rules
    spec = rules.BY_KEY["bollinger_reversion"]
    trades, trades_x2, per_symbol, comps = [], [], {}, []
    data = {}
    for symbol, (warm, start, end, bars_end) in spans.items():
        bars, ctx, meta = history(symbol, warm, bars_end)
        data[symbol] = (bars, ctx, meta, start, end)
        kw = {"floor_bp": 2.5} if symbol == "XAUUSD" else {"floor_abs": floors.get(symbol, 0.0)}
        t1 = h1sim.run_rule(ctx, bars, spec["decide"], h1sim.Costs(symbol, meta, **kw), start, end, gates="bank", min_rr=spec["min_rr"])["trades"]
        t2 = h1sim.run_rule(ctx, bars, spec["decide"], h1sim.Costs(symbol, meta, multiplier=2.0, **kw), start, end, gates="bank",
                            min_rr=spec["min_rr"])["trades"]
        trades += t1
        trades_x2 += t2
        per_symbol[symbol] = stats.compact(stats.summarize(t1, bootstrap=False))
    # comparator geometry from the rule's own trades (declared in the spec)
    stop_atr = statistics.median(t["stop_atr"] for t in trades) if trades else 1.5
    target_r = _median_planned_rr(trades) or 1.0
    means = []
    for symbol, (bars, ctx, meta, start, end) in data.items():
        rows = [t for t in trades if t["symbol"] == symbol]
        if not rows:
            continue
        kw = {"floor_bp": 2.5} if symbol == "XAUUSD" else {"floor_abs": floors.get(symbol, 0.0)}
        comps.append((len(rows), h1sim.random_comparator(rows, bars, ctx.get("H1", "atr"), h1sim.Costs(symbol, meta, **kw),
                                                         stop_atr=stop_atr, target_r=target_r, draws=1000)))
    # pooled comparator: trade-count-weighted mean of per-symbol draw means, draw by draw
    if comps:
        draws = min(len(c["means"]) for _, c in comps)
        total = sum(n for n, _ in comps)
        means = sorted(sum(n * c["means"][k] for n, c in comps) / total for k in range(draws))
    rule_mean = mean(trades) or 0.0
    fx = [t for t in trades if t["symbol"] in FX]
    return {
        "summary": stats.summarize(trades, v.months(FX_START, FX_END)),
        "costs_x2": stats.compact(stats.summarize(trades_x2, bootstrap=False)),
        "per_symbol": per_symbol,
        "fx_subperiods": {p: stats.compact(stats.summarize(v.window(fx, a, b), bootstrap=False)) for p, (a, b) in SUBPERIODS.items()},
        "by_session": {s: stats.compact(stats.summarize([t for t in trades if session_of(t["utc"]) == s], bootstrap=False)) for s, _, _ in SESSIONS},
        "by_direction": {d: stats.compact(stats.summarize([t for t in trades if t["direction"] == d], bootstrap=False)) for d in ("LONG", "SHORT")},
        "comparator": {"draws": len(means), "stop_atr": round(stop_atr, 3), "target_r": round(target_r, 3),
                       "mean": round(sum(means) / len(means), 4) if means else None,
                       "p05": round(means[int(0.05 * (len(means) - 1))], 4) if means else None,
                       "p95": round(means[int(0.95 * (len(means) - 1))], 4) if means else None,
                       "rule_percentile": round(sum(m < rule_mean for m in means) / len(means), 4) if means else None},
        "_trades": trades,
    }


def _median_planned_rr(trades: list[dict[str, Any]]) -> float | None:
    """Planned reward/risk is not stored per trade by h1sim; winners exit at the target, so the median
    winning R (net) is the realised target distance and is used as the planned R."""
    wins = [t["r"] for t in trades if t.get("outcome") in ("TP", "TARGET", "TARGET_HIT") or t["r"] > 0]
    return statistics.median(wins) if wins else None


def verdict_hm1(r: dict[str, Any], holm_p: float) -> tuple[str, list[str]]:
    s = r["summary"]
    sub = [x.get("expectancy_r") or 0 for x in r["fx_subperiods"].values()]
    checks = {
        "holm_p < 0.05": holm_p < ALPHA,
        "net expectancy > 0": (s.get("expectancy_r") or 0) > 0,
        "expectancy > 0 at 2x costs": (r["costs_x2"].get("expectancy_r") or 0) > 0,
        "above comparator 95th percentile": (s.get("expectancy_r") or -9) > (r["comparator"]["p95"] if r["comparator"]["p95"] is not None else 9),
        "FX >= 2 of 3 subperiods positive": sum(x > 0 for x in sub) >= 2,
        "XAUUSD 2021-2024 positive": ((r["per_symbol"].get("XAUUSD") or {}).get("expectancy_r") or 0) > 0,
        ">= 100 trades": s["trades"] >= 100,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if s["trades"] < 100:
        return "INCONCLUSIVE", failed
    return ("PROMISING" if not failed else "REJECTED"), failed


# ----- H-M2 ---------------------------------------------------------------------------------------------

def development_filters(path=None) -> dict[str, dict[str, list[str]]]:
    from strategy_bank import engine
    path = path or engine.bank_dir() / "baselines" / "2026-11-26" / "trades.jsonl.gz"
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            t = json.loads(line)
            if t["strategy"] in LINKED or t.get("r") is None or not (DEV[0] <= t["utc"] < DEV[1]):
                continue
            by[t["strategy"]].append(t)
    out = {}
    for strat, rows in by.items():
        inst, sess = defaultdict(list), defaultdict(list)
        for t in rows:
            inst[t["symbol"]].append(t["r"])
            sess[session_of(t["utc"])].append(t["r"])
        out[strat] = {"instruments": sorted(k for k, rs in inst.items() if len(rs) >= 20 and sum(rs) / len(rs) > 0),
                      "sessions": sorted(k for k, rs in sess.items() if len(rs) >= 30 and sum(rs) / len(rs) > 0),
                      "dev_trades": len(rows)}
    return out


def forward_signals(end_utc: float, path=None) -> list[dict[str, Any]]:
    from research.simulate import COMMISSION_PRICE
    from strategy_bank import engine
    path = path or engine.bank_dir() / "signals.jsonl"
    latest: dict[str, dict[str, Any]] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("signal_id"):
                latest[r["signal_id"]] = {**latest.get(r["signal_id"], {}), **r}
    out = []
    for s in latest.values():
        if s.get("outcome_status") not in ("TARGET_HIT", "STOP_HIT", "TIME_EXIT") or s.get("r_multiple") is None:
            continue
        t = datetime.fromisoformat(str(s["confirmed_at"]).replace("Z", "+00:00")).timestamp()
        if not (FORWARD_START <= t < end_utc) or not s.get("risk"):
            continue
        fee = COMMISSION_PRICE.get(s["symbol"], 0.0) / float(s["risk"])
        out.append({"utc": t, "strategy": s["strategy_key"], "symbol": s["symbol"], "session": session_of(t),
                    "direction": s.get("direction"), "r": float(s["r_multiple"]) - fee})
    return sorted(out, key=lambda x: x["utc"])


def run_hm2(end_utc: float) -> dict[str, Any]:
    filters = development_filters()
    fwd = [t for t in forward_signals(end_utc) if t["strategy"] in filters]
    kept = [t for t in fwd if t["symbol"] in filters[t["strategy"]]["instruments"] and t["session"] in filters[t["strategy"]]["sessions"]]
    per = {}
    for strat, f in sorted(filters.items()):
        a = [t for t in fwd if t["strategy"] == strat]
        k = [t for t in kept if t["strategy"] == strat]
        per[strat] = {"filter": f, "forward_all": stats.compact(stats.summarize(a, bootstrap=False)),
                      "forward_filtered": stats.compact(stats.summarize(k, bootstrap=False))}
    return {"filtered": stats.summarize(kept), "unfiltered": stats.summarize(fwd),
            "difference": h1sim.block_diff(kept, fwd), "per_strategy": per,
            "forward_window": [datetime.fromtimestamp(FORWARD_START, UTC).isoformat(), datetime.fromtimestamp(end_utc, UTC).isoformat()]}


def verdict_hm2(r: dict[str, Any], holm_p: float) -> tuple[str, list[str]]:
    checks = {"holm_p < 0.05 (filtered - unfiltered)": holm_p < ALPHA,
              "filtered forward expectancy > 0": (r["filtered"].get("expectancy_r") or 0) > 0,
              ">= 100 filtered forward signals": r["filtered"]["trades"] >= 100}
    failed = [k for k, ok in checks.items() if not ok]
    if r["filtered"]["trades"] < 100:
        return "INCONCLUSIVE", failed
    return ("PROMISING" if not failed else "REJECTED"), failed


# ----- driver -------------------------------------------------------------------------------------------

def smoke() -> None:
    """Already-used data (2024-09..2024-11) for H-M1 and a throw-away registry. Prints COUNTS only."""
    import tempfile
    from pathlib import Path
    floors = cost_model.live_spread_floors()
    spans = {s: (ts(2024, 3, 1), ts(2024, 9, 1), ts(2024, 11, 1), ts(2024, 12, 1)) for s in (*FX, "XAUUSD")}
    m1 = run_hm1(floors, spans)
    m2 = run_hm2(time.time())
    print("smoke H-M1 trades", m1["summary"]["trades"], {k: p["trades"] for k, p in m1["per_symbol"].items()}, "comparator draws", m1["comparator"]["draws"])
    print("smoke H-M2 forward", m2["unfiltered"]["trades"], "filtered", m2["filtered"]["trades"],
          "strategies", len(m2["per_strategy"]), "with a filter", sum(1 for x in m2["per_strategy"].values() if x["filter"]["instruments"] and x["filter"]["sessions"]))
    with tempfile.TemporaryDirectory() as tmp:
        reg = registry.Registry(Path(tmp) / "h.jsonl")
        for spec in (registry.load_spec("H-M1"), registry.load_spec("H-M2")):
            reg.preregister(spec, {"matches": []}, "smoke")
            reg.start(spec)
            reg.verdict(spec, "REJECTED", "smoke", 1, "smoke")
    print("smoke ok")


def main() -> None:
    import sys
    if "--smoke" in sys.argv:
        smoke()
        return
    started = time.time()
    reg = registry.Registry()
    specs = {i: registry.load_spec(i) for i in ("H-M1", "H-M2")}
    for spec in specs.values():
        state = reg.state(spec["id"]) or {}
        if state.get("status") == "running":
            if state.get("hash") != registry.spec_hash(spec):
                raise registry.RegistryError(f"{spec['id']}: spec changed since it started")
            continue
        reg.start(spec, "research.edge_phase4, single pre-registered run")
    floors = cost_model.live_spread_floors()
    spans = {**{s: (FX_WARMUP, FX_START, FX_END, FX_BARS_END) for s in FX}, "XAUUSD": (GOLD_WARMUP, GOLD_START, GOLD_END, GOLD_BARS_END)}
    m1 = run_hm1(floors, spans)
    end = time.time()
    m2 = run_hm2(end)
    pvalues = {"H-M1": m1["summary"].get("p_le_0_block") if m1["summary"].get("p_le_0_block") is not None else 1.0,
               "H-M2": m2["difference"].get("p_le_0") if m2["difference"].get("p_le_0") is not None else 1.0}
    holm = v.holm(pvalues)
    v1, f1 = verdict_hm1(m1, holm["H-M1"])
    v2, f2 = verdict_hm2(m2, holm["H-M2"])
    report = {"generated_at": datetime.now(UTC).isoformat(), "family": "phase4-2026-12", "pvalues": pvalues, "holm": holm, "floors": floors,
              "H-M1": {**{k: x for k, x in m1.items() if not k.startswith("_")}, "verdict": v1, "failed": f1},
              "H-M2": {**m2, "verdict": v2, "failed": f2}, "seconds": round(time.time() - started)}
    path = _write(f"phase4-{datetime.now(UTC).date().isoformat()}.json", report, False)
    s = m1["summary"]
    reg.verdict(specs["H-M1"], v1, str(path.name), 1,
                f"{s['trades']} trades, {s.get('expectancy_r')}R (block CI {s.get('ci95_block')}), 2x costs {m1['costs_x2'].get('expectancy_r')}R, "
                f"comparator p95 {m1['comparator']['p95']}R, Holm p {holm['H-M1']}. Failed: {', '.join(f1) or 'none'}.")
    reg.verdict(specs["H-M2"], v2, str(path.name), 1,
                f"filtered {m2['filtered'].get('expectancy_r')}R (n {m2['filtered']['trades']}) vs unfiltered {m2['unfiltered'].get('expectancy_r')}R "
                f"(n {m2['unfiltered']['trades']}), diff {m2['difference'].get('diff')}, Holm p {holm['H-M2']}. Failed: {', '.join(f2) or 'none'}.")
    print("H-M1", v1, f1, {k: s.get(k) for k in ("trades", "win_rate", "expectancy_r", "ci95_block", "profit_factor", "max_drawdown_r")},
          "x2", m1["costs_x2"].get("expectancy_r"), "comparator", m1["comparator"], "per symbol",
          {k: p.get("expectancy_r") for k, p in m1["per_symbol"].items()}, "subperiods", {k: p.get("expectancy_r") for k, p in m1["fx_subperiods"].items()})
    print("H-M2", v2, f2, "filtered", stats.compact(m2["filtered"]), "unfiltered", stats.compact(m2["unfiltered"]), "diff", m2["difference"])
    print("holm", holm, "written", path, report["seconds"], "s")


if __name__ == "__main__":
    main()
