"""Phase 3: run the pre-registered hypotheses H-G1 and H-R1 ONCE and record their verdicts.

    python -m research.edge_phase3        writes data/research/signal_intel/phase3-<date>.json

The specs are read from backend/signal_intel/hypotheses/ and presented to the registry, which refuses
them if their hash differs from the pre-registered one. Conventions: signal_intel/h1sim.py (checked
against research/simulate.py by research/edge_h1check.py). Multiple testing: Holm across the 5 tests of
family phase3-2026-12 (H-G1: 1, H-R1: 4). Verdict rules are the specs' pass criteria, coded below.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from research import lab
from research.edge_baseline import _write
from signal_intel import costs as cost_model, h1sim, registry, stats, validation as v

UTC = timezone.utc
V3_BARS = lab.root() / "v3" / "bars"


def ts(y: int, m: int, d: int) -> float:
    return datetime(y, m, d, tzinfo=UTC).timestamp()


GOLD_WARMUP, GOLD_START, GOLD_END, GOLD_BARS_END = ts(2020, 6, 1), ts(2021, 1, 1), ts(2024, 9, 1), ts(2024, 10, 1)
FX_WARMUP, FX_START, FX_END, FX_BARS_END = ts(2010, 10, 1), ts(2011, 1, 1), ts(2024, 9, 1), ts(2024, 10, 1)
FX = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF")
H_R1_RULES = ("breakout", "donchian", "atr_breakout", "inside_bar_breakout")
SUBPERIODS = {"2011-2015": (ts(2011, 1, 1), ts(2016, 1, 1)), "2016-2020": (ts(2016, 1, 1), ts(2021, 1, 1)),
              "2021-2024-08": (ts(2021, 1, 1), FX_END)}
ALPHA = 0.05


def history(symbol: str, warmup: float, bars_end: float) -> tuple[list[dict[str, Any]], Any, dict[str, Any]]:
    from strategy_bank import rules
    meta = h1sim.symbol_meta(symbol)
    bars = h1sim.load_bars(V3_BARS / f"{symbol}_H1.csv.gz", float(meta["point"]), warmup, bars_end)
    ctx = rules.Ctx(symbol, {"H1": bars, "H4": h1sim.resample(bars, 14400)})
    return bars, ctx, meta


def year_of(utc: float) -> int:
    return datetime.fromtimestamp(utc, UTC).year


def mean(rows: list[dict[str, Any]]) -> float | None:
    return sum(t["r"] for t in rows) / len(rows) if rows else None


# ----- H-G1 -------------------------------------------------------------------------------------------

def run_hg1(floors: dict[str, float]) -> dict[str, Any]:
    from strategy_bank import rules
    bars, ctx, meta = history("XAUUSD", GOLD_WARMUP, GOLD_BARS_END)
    out: dict[str, Any] = {}
    runs = {}
    for name, mult in (("x1", 1.0), ("x2", 2.0)):
        c = h1sim.Costs("XAUUSD", meta, floor_bp=2.5, multiplier=mult)
        runs[name] = h1sim.run_rule(ctx, bars, rules.macd_momentum, c, GOLD_START, GOLD_END)
    trades = runs["x1"]["trades"]
    out["summary"] = stats.summarize(trades, v.months(GOLD_START, GOLD_END))
    out["costs_x2"] = stats.compact(stats.summarize(runs["x2"]["trades"], bootstrap=False))
    out["rejected_signals"] = runs["x1"]["rejected"]
    out["by_year"] = {y: stats.compact(stats.summarize([t for t in trades if year_of(t["utc"]) == y], bootstrap=False))
                      for y in (2021, 2022, 2023, 2024)}
    out["by_direction"] = {d: stats.compact(stats.summarize([t for t in trades if t["direction"] == d], bootstrap=False))
                           for d in ("LONG", "SHORT")}
    comp = h1sim.random_comparator(trades, bars, ctx.get("H1", "atr"),
                                   h1sim.Costs("XAUUSD", meta, floor_bp=2.5), draws=1000)
    out["comparator"] = {k: comp[k] for k in ("draws", "mean", "p05", "p95")}
    out["comparator"]["rule_percentile"] = round(sum(m < (mean(trades) or 0) for m in comp["means"]) / max(1, len(comp["means"])), 4)
    # peer check (reported only)
    peers = {}
    for symbol in FX:
        pb, pctx, pmeta = history(symbol, GOLD_WARMUP, GOLD_BARS_END)
        pc = h1sim.Costs(symbol, pmeta, floor_abs=floors.get(symbol, 0.0))
        peers[symbol] = stats.compact(stats.summarize(h1sim.run_rule(pctx, pb, rules.macd_momentum, pc, GOLD_START, GOLD_END)["trades"],
                                                      bootstrap=False))
    out["peer_check"] = peers
    out["_trades"] = trades
    return out


def verdict_hg1(r: dict[str, Any], holm_p: float) -> tuple[str, list[str]]:
    s = r["summary"]
    checks = {
        "holm_p < 0.05": holm_p < ALPHA,
        "net expectancy > 0": (s.get("expectancy_r") or 0) > 0,
        "expectancy > 0 at 2x costs": (r["costs_x2"].get("expectancy_r") or 0) > 0,
        "above comparator 95th percentile": (s.get("expectancy_r") or -9) > (r["comparator"]["p95"] or 9),
        ">= 3 of 4 years positive": sum((y.get("expectancy_r") or 0) > 0 for y in r["by_year"].values()) >= 3,
        ">= 100 trades": s["trades"] >= 100,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if s["trades"] < 100:
        return "INCONCLUSIVE", failed
    return ("PROMISING" if not failed else "REJECTED"), failed


# ----- H-R1 -------------------------------------------------------------------------------------------

def run_hr1(floors: dict[str, float]) -> dict[str, Any]:
    import market_regime
    from strategy_bank import rules
    data = {}
    for symbol in FX:
        bars, ctx, meta = history(symbol, FX_WARMUP, FX_BARS_END)
        data[symbol] = (bars, ctx, meta, market_regime.label_array(ctx, "H1"))
    out: dict[str, Any] = {}
    for key in H_R1_RULES:
        spec = rules.BY_KEY[key]
        family = market_regime.family_of(key)
        allowed = set(market_regime.SUITABILITY.get(family, ()))
        res: dict[str, list] = {"gated": [], "ungated": [], "gated_x2": [], "ungated_x2": []}
        regime_counts: dict[str, int] = {}
        for symbol, (bars, ctx, meta, labels) in data.items():
            keep = (lambda labels_: (lambda i, d: labels_[i] in allowed))(labels)
            for mult, suffix in ((1.0, ""), (2.0, "_x2")):
                c = h1sim.Costs(symbol, meta, floor_abs=floors.get(symbol, 0.0), multiplier=mult)
                res["ungated" + suffix] += h1sim.run_rule(ctx, bars, spec["decide"], c, FX_START, FX_END, gates="bank",
                                                          min_rr=spec["min_rr"])["trades"]
                res["gated" + suffix] += h1sim.run_rule(ctx, bars, spec["decide"], c, FX_START, FX_END, gates="bank",
                                                        min_rr=spec["min_rr"], keep=keep)["trades"]
            for i, _d in h1sim.signal_indices(ctx, spec["decide"], FX_START, FX_END):
                regime_counts[str(labels[i])] = regime_counts.get(str(labels[i]), 0) + 1
        gated, ungated = sorted(res["gated"], key=lambda t: t["utc"]), sorted(res["ungated"], key=lambda t: t["utc"])
        diff = h1sim.block_diff(gated, ungated)
        per_pair = {s: (mean([t for t in gated if t["symbol"] == s]), mean([t for t in ungated if t["symbol"] == s])) for s in FX}
        per_period = {p: (mean(v.window(gated, a, b)), mean(v.window(ungated, a, b))) for p, (a, b) in SUBPERIODS.items()}
        out[key] = {
            "family": family, "allowed_regimes": sorted(allowed), "signal_regimes": regime_counts,
            "gated": stats.summarize(gated, v.months(FX_START, FX_END)),
            "ungated": stats.summarize(ungated, v.months(FX_START, FX_END)),
            "gated_x2": stats.compact(stats.summarize(res["gated_x2"], bootstrap=False)),
            "ungated_x2": stats.compact(stats.summarize(res["ungated_x2"], bootstrap=False)),
            "difference": diff,
            "per_pair_diff": {s: (round(g - u, 4) if g is not None and u is not None else None) for s, (g, u) in per_pair.items()},
            "per_subperiod_diff": {p: (round(g - u, 4) if g is not None and u is not None else None) for p, (g, u) in per_period.items()},
        }
    return out


def verdict_hr1_rule(r: dict[str, Any], holm_p: float) -> tuple[bool, bool, list[str]]:
    """(passes as an edge, passes as a filter only, failed checks)."""
    pairs_pos = sum((x or 0) > 0 for x in r["per_pair_diff"].values())
    periods_pos = sum((x or 0) > 0 for x in r["per_subperiod_diff"].values())
    filter_checks = {
        "holm_p < 0.05 (gated - ungated)": holm_p < ALPHA,
        "difference > 0 in >= 3 of 4 pairs": pairs_pos >= 3,
        "difference > 0 in >= 2 of 3 subperiods": periods_pos >= 2,
        ">= 100 gated trades": r["gated"]["trades"] >= 100,
    }
    edge_checks = {**filter_checks, "gated expectancy > 0": (r["gated"].get("expectancy_r") or 0) > 0,
                   "gated expectancy > 0 at 2x costs": (r["gated_x2"].get("expectancy_r") or 0) > 0}
    failed = [k for k, ok in edge_checks.items() if not ok]
    return not failed, all(filter_checks.values()), failed


# ----- driver -----------------------------------------------------------------------------------------

def smoke() -> None:
    """Exercise every code path on 2024-09..2024-11 (already-used data, outside both independent spans) with
    a throw-away registry. Prints trade COUNTS only, never R, so it reveals nothing about the hypotheses."""
    import tempfile
    from pathlib import Path
    global GOLD_START, GOLD_END, GOLD_BARS_END, FX_START, FX_END, FX_BARS_END, GOLD_WARMUP, FX_WARMUP
    GOLD_WARMUP, GOLD_START, GOLD_END, GOLD_BARS_END = ts(2024, 3, 1), ts(2024, 9, 1), ts(2024, 11, 1), ts(2024, 12, 1)
    FX_WARMUP, FX_START, FX_END, FX_BARS_END = GOLD_WARMUP, GOLD_START, GOLD_END, GOLD_BARS_END
    floors = cost_model.live_spread_floors()
    hg1 = run_hg1(floors)
    hr1 = run_hr1(floors)
    print("smoke H-G1 trades", hg1["summary"]["trades"], "comparator draws", hg1["comparator"]["draws"],
          "peers", {k: p["trades"] for k, p in hg1["peer_check"].items()})
    print("smoke H-R1 trades", {k: (r["gated"]["trades"], r["ungated"]["trades"]) for k, r in hr1.items()})
    with tempfile.TemporaryDirectory() as tmp:
        reg = registry.Registry(Path(tmp) / "h.jsonl")
        for spec in (registry.load_spec("H-G1"), registry.load_spec("H-R1")):
            reg.preregister(spec, {"matches": []}, "smoke")
            reg.start(spec)
            reg.verdict(spec, "REJECTED", "smoke", spec["max_configs"], "smoke")
    print("smoke ok")


def main() -> None:
    import sys
    if "--smoke" in sys.argv:
        smoke()
        return
    started = time.time()
    reg = registry.Registry()
    specs = {i: registry.load_spec(i) for i in ("H-G1", "H-R1")}
    for spec in specs.values():                       # hash check + "running" event; refuses changed specs
        state = reg.state(spec["id"]) or {}
        if state.get("status") == "running":          # resumed after an interrupted run: hash still checked
            if state.get("hash") != registry.spec_hash(spec):
                raise registry.RegistryError(f"{spec['id']}: spec changed since it started")
            continue
        reg.start(spec, "research.edge_phase3, single pre-registered run")
    floors = cost_model.live_spread_floors()
    hg1 = run_hg1(floors)
    hr1 = run_hr1(floors)
    pvalues = {"H-G1": hg1["summary"].get("p_le_0_block") if hg1["summary"].get("p_le_0_block") is not None else 1.0}
    for key in H_R1_RULES:
        p = hr1[key]["difference"].get("p_le_0")
        pvalues[f"H-R1:{key}"] = p if p is not None else 1.0
    holm = v.holm(pvalues)
    g_verdict, g_failed = verdict_hg1(hg1, holm["H-G1"])
    rule_results = {}
    for key in H_R1_RULES:
        edge, filt, failed = verdict_hr1_rule(hr1[key], holm[f"H-R1:{key}"])
        rule_results[key] = {"edge": edge, "filter_only": filt and not edge, "failed": failed, "holm_p": holm[f"H-R1:{key}"]}
    r_verdict = "PROMISING" if any(x["edge"] for x in rule_results.values()) else "REJECTED"
    report = {"generated_at": datetime.now(UTC).isoformat(), "family": "phase3-2026-12", "pvalues": pvalues, "holm": holm,
              "floors": floors,
              "H-G1": {**{k: val for k, val in hg1.items() if not k.startswith("_")}, "verdict": g_verdict, "failed": g_failed},
              "H-R1": {"rules": hr1, "rule_verdicts": rule_results, "verdict": r_verdict},
              "seconds": round(time.time() - started)}
    path = _write(f"phase3-{datetime.now(UTC).date().isoformat()}.json", report, False)
    s = hg1["summary"]
    reg.verdict(specs["H-G1"], g_verdict, str(path.name), 1,
                f"{s['trades']} trades, {s.get('expectancy_r')}R (block CI {s.get('ci95_block')}), 2x costs "
                f"{hg1['costs_x2'].get('expectancy_r')}R, comparator p95 {hg1['comparator']['p95']}R, Holm p {holm['H-G1']}. "
                f"Failed: {', '.join(g_failed) or 'none'}.")
    filt = [k for k, x in rule_results.items() if x["filter_only"]]
    reg.verdict(specs["H-R1"], r_verdict, str(path.name), 4,
                "; ".join(f"{k}: gated {hr1[k]['gated'].get('expectancy_r')}R (n {hr1[k]['gated']['trades']}) vs ungated "
                          f"{hr1[k]['ungated'].get('expectancy_r')}R, diff {hr1[k]['difference'].get('diff')}, Holm p {holm['H-R1:' + k]}"
                          for k in H_R1_RULES)
                + (f". Useful filter but not an edge: {', '.join(filt)}" if filt else ""))
    print("H-G1", g_verdict, g_failed)
    print("   ", {k: s.get(k) for k in ("trades", "win_rate", "expectancy_r", "ci95_block", "profit_factor", "max_drawdown_r")},
          "x2", hg1["costs_x2"].get("expectancy_r"), "comparator", hg1["comparator"], "years",
          {y: r.get("expectancy_r") for y, r in hg1["by_year"].items()}, "peers", {k: p.get("expectancy_r") for k, p in hg1["peer_check"].items()})
    print("H-R1", r_verdict)
    for k in H_R1_RULES:
        r = hr1[k]
        print(f"   {k:20} gated {r['gated'].get('expectancy_r')} n={r['gated']['trades']} | ungated {r['ungated'].get('expectancy_r')} "
              f"n={r['ungated']['trades']} | diff {r['difference']} | holm {holm['H-R1:' + k]} | x2 gated {r['gated_x2'].get('expectancy_r')} "
              f"| pairs {r['per_pair_diff']} | periods {r['per_subperiod_diff']} -> {rule_results[k]}")
    print("holm", holm, "written", path, report["seconds"], "s")


if __name__ == "__main__":
    main()
