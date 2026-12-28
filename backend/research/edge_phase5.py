"""Phase 5: run the pre-registered hypotheses H-M4 (12 Strategy Bank H1 rules on unused history) and H-M3
(the publication quality score on the same trades) ONCE and record their verdicts.

    python -m research.edge_phase5 --smoke   every code path on already-used data, counts only
    python -m research.edge_phase5           the single real run; writes data/research/signal_intel/phase5-<date>.json

Multiple testing: Holm across the 14 tests of family phase5-2026-12 (12 rules + score tests A and B).
Conventions: signal_intel/h1sim.py. Per-rule instrument, session, direction and regime tables are written
as DESCRIPTIVE diagnostics (not pass criteria, not used to choose anything).
"""
from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from research import lab
from research.edge_baseline import _write
from research.edge_phase3 import FX, SUBPERIODS, mean, ts
from research.edge_phase4 import SESSIONS, session_of
from signal_intel import costs as cost_model, h1sim, registry, stats, validation as v

UTC = timezone.utc
ALPHA = 0.05
V3_BARS = lab.root() / "v3" / "bars"
SYMBOLS = (*FX, "XAUUSD")
RULES4 = ("ema_crossover", "ema_pullback", "rsi_divergence", "liquidity_sweep", "fair_value_gap", "order_block_retest",
          "market_structure_break", "ichimoku", "breakout_v2", "trend_pullback_v2", "momentum_v2", "divergence_v2")
EXTRA_FX = ("bollinger_reversion", "breakout", "donchian", "atr_breakout", "inside_bar_breakout")
EXTRA_GOLD = ("bollinger_reversion", "macd_momentum")
SPANS = {**{s: (ts(2010, 10, 1), ts(2011, 1, 1), ts(2024, 9, 1), ts(2024, 10, 1)) for s in FX},
         "XAUUSD": (ts(2020, 6, 1), ts(2021, 1, 1), ts(2024, 9, 1), ts(2024, 10, 1))}


def spec_of(key: str) -> dict[str, Any]:
    from strategy_bank import rules, upgrades
    return rules.BY_KEY.get(key) or upgrades.BY_KEY[key]


def load(symbol: str, warm: float, bars_end: float):
    import market_regime
    from strategy_bank import rules
    meta = h1sim.symbol_meta(symbol)
    bars = h1sim.load_bars(V3_BARS / f"{symbol}_H1.csv.gz", float(meta["point"]), warm, bars_end)
    ctx = rules.Ctx(symbol, {"H1": bars, "H4": h1sim.resample(bars, 14400), "D1": h1sim.resample(bars, 86400)})
    return bars, ctx, meta, market_regime.label_array(ctx, "H1")


def costs_for(symbol: str, meta: dict, floors: dict[str, float], mult: float = 1.0) -> h1sim.Costs:
    kw = {"floor_bp": 2.5} if symbol == "XAUUSD" else {"floor_abs": floors.get(symbol, 0.0)}
    return h1sim.Costs(symbol, meta, multiplier=mult, **kw)


def score_trade(key: str, t: dict[str, Any], bars, ctx, meta, labels, c: h1sim.Costs) -> dict[str, Any] | None:
    """tdq-score-v1 without the evidence component, rescaled to 100, on causal features at the signal close."""
    import market_regime
    from publication import scoring
    from research.simulate import COMMISSION_PRICE
    from signal_quality import features
    i = t["signal_index"]
    d = spec_of(key)["decide"](ctx, i, "H1")
    if d is None:
        return None
    k = i + 1
    long = d.direction == "LONG"
    spread = c.spread(bars[k])
    entry = bars[k]["open"] + spread if long else bars[k]["open"]
    atr = float(ctx.get("H1", "atr")[i])
    levels = h1sim.plan(d, entry, atr)
    if levels is None:
        return None
    stop, target = levels
    at = ctx.close_utc("H1", i)
    try:
        f = features.compute(ctx, at, key, d.direction, entry, stop, target)["features"]
    except Exception:                                          # noqa: BLE001 - a feature failure scores as unavailable
        f = {}
    fam = market_regime.family_of(key)
    cand = {"symbol": ctx.symbol, "direction": d.direction, "entry": entry, "stop": stop, "targets": [target],
            "spread": spread, "commission_price": COMMISSION_PRICE.get(ctx.symbol, 0.0), "features": f,
            "regime": {"in_design_regime": str(labels[i]) in set(market_regime.SUITABILITY.get(fam, ()))},
            "quote_age_s": 1}
    a = scoring.score(cand, None, at=datetime.fromtimestamp(at, UTC), news_path=lab.root() / "_none_")
    ev = next(x["points"] for x in a["components"] if x["name"] == "evidence")
    return {"score": round((a["score"] - ev) / 95 * 100, 1), "vetoes": a["vetoes"], "regime": str(labels[i])}


def table(rows: list[dict[str, Any]], field) -> dict[str, Any]:
    g: dict[str, list] = defaultdict(list)
    for t in rows:
        g[str(field(t))].append(t)
    return {k: stats.compact(stats.summarize(x, bootstrap=False)) for k, x in sorted(g.items())}


def run(floors: dict[str, float], spans: dict[str, tuple[float, float, float, float]]) -> dict[str, Any]:
    keys = list(dict.fromkeys([*RULES4, *EXTRA_FX, *EXTRA_GOLD]))
    trades: dict[str, list] = defaultdict(list)
    trades_x2: dict[str, list] = defaultdict(list)
    for symbol, (warm, start, end, bars_end) in spans.items():
        bars, ctx, meta, labels = load(symbol, warm, bars_end)
        c1, c2 = costs_for(symbol, meta, floors), costs_for(symbol, meta, floors, 2.0)
        for key in keys:
            spec = spec_of(key)
            if symbol not in spec["instruments"]:
                continue
            if key in EXTRA_FX and key not in RULES4 and key not in EXTRA_GOLD and symbol == "XAUUSD":
                continue
            if key in EXTRA_GOLD and key not in EXTRA_FX and symbol != "XAUUSD":
                continue
            kw = {"gates": "bank", "min_rr": spec["min_rr"]}
            for t in h1sim.run_rule(ctx, bars, spec["decide"], c1, start, end, **kw)["trades"]:
                s = score_trade(key, t, bars, ctx, meta, labels, c1)
                trades[key].append({**t, "rule": key, **(s or {"score": None, "vetoes": ["unscored"], "regime": "UNKNOWN"})})
            if key in RULES4:
                trades_x2[key] += h1sim.run_rule(ctx, bars, spec["decide"], c2, start, end, **kw)["trades"]
    fx_start, fx_end = spans["EURUSD"][1], spans["EURUSD"][2]
    rules_out = {}
    for key in RULES4:
        rows = sorted(trades[key], key=lambda t: t["utc"])
        fx = [t for t in rows if t["symbol"] in FX]
        rules_out[key] = {
            "summary": stats.summarize(rows, v.months(fx_start, fx_end)),
            "costs_x2": stats.compact(stats.summarize(trades_x2[key], bootstrap=False)),
            "fx_subperiods": {p: stats.compact(stats.summarize(v.window(fx, a, b), bootstrap=False)) for p, (a, b) in SUBPERIODS.items()},
            "by_instrument": table(rows, lambda t: t["symbol"]), "by_session": table(rows, lambda t: session_of(t["utc"])),
            "by_direction": table(rows, lambda t: t["direction"]), "by_regime": table(rows, lambda t: t["regime"]),
        }
    scored = sorted([t for rows in trades.values() for t in rows if t.get("score") is not None], key=lambda t: t["utc"])
    tests = {}
    for name, cut in (("A_floor_60", 60.0), ("B_publish_80", 80.0)):
        hi = [t for t in scored if t["score"] >= cut]
        lo = [t for t in scored if t["score"] < cut]
        per_rule = {}
        for key in trades:
            h = [t for t in hi if t["rule"] == key]
            lw = [t for t in lo if t["rule"] == key]
            if len(h) >= 30 and len(lw) >= 30:
                per_rule[key] = round(mean(h) - mean(lw), 4)
        tests[name] = {"high": stats.compact(stats.summarize(hi, bootstrap=False)), "low": stats.compact(stats.summarize(lo, bootstrap=False)),
                       "difference": h1sim.block_diff(hi, lo), "per_rule_diff": per_rule,
                       "rules_positive": sum(x > 0 for x in per_rule.values()), "rules_compared": len(per_rule)}
    bands = table(scored, lambda t: "<60" if t["score"] < 60 else "60-69" if t["score"] < 70 else "70-79" if t["score"] < 80 else ">=80")
    clean = table(scored, lambda t: "no veto" if not t["vetoes"] else "vetoed")
    extra = {key: {"summary": stats.compact(stats.summarize(trades[key], bootstrap=False)),
                   "by_instrument": table(trades[key], lambda t: t["symbol"]), "by_session": table(trades[key], lambda t: session_of(t["utc"])),
                   "by_regime": table(trades[key], lambda t: t["regime"])} for key in (*EXTRA_FX, *EXTRA_GOLD) if key not in RULES4}
    return {"rules": rules_out, "score_tests": tests, "score_bands": bands, "score_veto": clean, "scored_trades": len(scored),
            "reference_rules": extra}


def verdict_rule(r: dict[str, Any], holm_p: float) -> tuple[str, list[str], bool]:
    s = r["summary"]
    sub = [x.get("expectancy_r") or 0 for x in r["fx_subperiods"].values()]
    checks = {"holm_p < 0.05": holm_p < ALPHA, "net expectancy > 0": (s.get("expectancy_r") or 0) > 0,
              "expectancy > 0 at 2x costs": (r["costs_x2"].get("expectancy_r") or 0) > 0,
              "FX >= 2 of 3 subperiods positive": sum(x > 0 for x in sub) >= 2, ">= 100 trades": s["trades"] >= 100}
    failed = [k for k, ok in checks.items() if not ok]
    abandon = bool(s.get("ci95_block")) and s["ci95_block"][1] < 0
    if s["trades"] < 100:
        return "INCONCLUSIVE", failed, abandon
    return ("PROMISING" if not failed else "REJECTED"), failed, abandon


def verdict_score(t: dict[str, Any], holm_p: float) -> tuple[str, list[str]]:
    checks = {"holm_p < 0.05": holm_p < ALPHA,
              "positive for >= half of compared rules": t["rules_compared"] > 0 and t["rules_positive"] * 2 >= t["rules_compared"]}
    failed = [k for k, ok in checks.items() if not ok]
    return ("SUPPORTED" if not failed else "NOT_SUPPORTED"), failed


def smoke() -> None:
    import tempfile
    from pathlib import Path
    floors = cost_model.live_spread_floors()
    spans = {s: (ts(2024, 3, 1), ts(2024, 9, 1), ts(2024, 10, 15), ts(2024, 11, 1)) for s in SYMBOLS}
    out = run(floors, spans)
    print("smoke rules", {k: r["summary"]["trades"] for k, r in out["rules"].items()})
    print("smoke scored", out["scored_trades"], {k: x["trades"] for k, x in out["score_bands"].items()},
          {k: (t["high"]["trades"], t["low"]["trades"], t["rules_compared"]) for k, t in out["score_tests"].items()})
    with tempfile.TemporaryDirectory() as tmp:
        reg = registry.Registry(Path(tmp) / "h.jsonl")
        for spec in (registry.load_spec("H-M3"), registry.load_spec("H-M4")):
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
    specs = {i: registry.load_spec(i) for i in ("H-M3", "H-M4")}
    for spec in specs.values():
        state = reg.state(spec["id"]) or {}
        if state.get("status") == "running":
            if state.get("hash") != registry.spec_hash(spec):
                raise registry.RegistryError(f"{spec['id']}: spec changed since it started")
            continue
        reg.start(spec, "research.edge_phase5, single pre-registered run")
    floors = cost_model.live_spread_floors()
    out = run(floors, SPANS)
    pvalues = {f"H-M4:{k}": (r["summary"].get("p_le_0_block") if r["summary"].get("p_le_0_block") is not None else 1.0)
               for k, r in out["rules"].items()}
    for name, t in out["score_tests"].items():
        pvalues[f"H-M3:{name}"] = t["difference"].get("p_le_0") if t["difference"].get("p_le_0") is not None else 1.0
    holm = v.holm(pvalues)
    rv = {}
    for k, r in out["rules"].items():
        verdict, failed, abandon = verdict_rule(r, holm[f"H-M4:{k}"])
        rv[k] = {"verdict": verdict, "failed": failed, "abandon_flag": abandon, "holm_p": holm[f"H-M4:{k}"]}
    sv = {}
    for name, t in out["score_tests"].items():
        verdict, failed = verdict_score(t, holm[f"H-M3:{name}"])
        sv[name] = {"verdict": verdict, "failed": failed, "holm_p": holm[f"H-M3:{name}"]}
    m4 = "PROMISING" if any(x["verdict"] == "PROMISING" for x in rv.values()) else "REJECTED"
    m3 = "PROMISING" if any(x["verdict"] == "SUPPORTED" for x in sv.values()) else "REJECTED"
    report = {"generated_at": datetime.now(UTC).isoformat(), "family": "phase5-2026-12", "pvalues": pvalues, "holm": holm,
              "floors": floors, **out, "rule_verdicts": rv, "score_verdicts": sv, "H-M4": m4, "H-M3": m3,
              "seconds": round(time.time() - started)}
    path = _write(f"phase5-{datetime.now(UTC).date().isoformat()}.json", report, False)
    reg.verdict(specs["H-M4"], m4, path.name, 12, "; ".join(
        f"{k}: {out['rules'][k]['summary'].get('expectancy_r')}R n={out['rules'][k]['summary']['trades']} {x['verdict']}"
        f"{' (abandon flag)' if x['abandon_flag'] else ''}" for k, x in rv.items()))
    reg.verdict(specs["H-M3"], m3, path.name, 2, "; ".join(
        f"{n}: diff {out['score_tests'][n]['difference'].get('diff')} Holm p {x['holm_p']} {x['verdict']}" for n, x in sv.items()))
    for k, x in rv.items():
        s = out["rules"][k]["summary"]
        print(f"{k:24} n={s['trades']:5} exp={s.get('expectancy_r')} ci={s.get('ci95_block')} pf={s.get('profit_factor')} "
              f"x2={out['rules'][k]['costs_x2'].get('expectancy_r')} sub={[p.get('expectancy_r') for p in out['rules'][k]['fx_subperiods'].values()]} "
              f"-> {x['verdict']}{' ABANDON' if x['abandon_flag'] else ''}")
    print("bands", {k: (b["trades"], b["expectancy_r"]) for k, b in out["score_bands"].items()}, "veto", {k: (b["trades"], b["expectancy_r"]) for k, b in out["score_veto"].items()})
    for n, x in sv.items():
        t = out["score_tests"][n]
        print(n, x, t["difference"], "hi", t["high"]["expectancy_r"], t["high"]["trades"], "lo", t["low"]["expectancy_r"], t["low"]["trades"],
              "rules +", t["rules_positive"], "/", t["rules_compared"])
    print("reference", {k: (r["summary"]["trades"], r["summary"]["expectancy_r"]) for k, r in out["reference_rules"].items()})
    print("written", path, report["seconds"], "s")


if __name__ == "__main__":
    main()
