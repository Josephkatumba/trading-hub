"""EXPLORATORY diagnostic: why the tdq-score-v1 quality score does not predict outcomes (H-M3, NOT SUPPORTED).

    python -m research.score_diagnostic          ~15 min; writes data/research/signal_intel/score-diagnostic-<date>.json

This is NOT a hypothesis test and spends no new data. It recomputes the H-M3 trade set exactly
(research.edge_phase5: the same rules, already-spent spans FX H1 2011-2024-08 and gold 2021-2024-08, the
same costs and scoring) and keeps what H-M3 did not store: every score component, every raw feature and the
trade's outcome. It then reports, per component and per feature level:
  * win rate and expectancy, pooled and WITHIN rule (pooled differences can be rule mix);
  * how much of the score's variance lies between rules rather than within a rule;
  * whether the geometry components (costs, reward/risk) trade win rate for payoff.
Nothing here changes the scorer, the publication gate or any production qualification rule. Any idea it
suggests must be pre-registered and tested on data it has not seen before it can be used.
"""
from __future__ import annotations

import statistics
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from research import edge_phase5 as p5
from research.edge_baseline import _write
from signal_intel import costs as cost_model, h1sim

UTC = timezone.utc


def score_detail(key: str, t: dict[str, Any], bars, ctx, meta, labels, c) -> dict[str, Any] | None:
    """edge_phase5.score_trade, keeping components and raw features."""
    import market_regime
    from publication import scoring
    from research.simulate import COMMISSION_PRICE
    from signal_quality import features
    i = t["signal_index"]
    d = p5.spec_of(key)["decide"](ctx, i, "H1")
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
    except Exception:                                          # noqa: BLE001
        f = {}
    fam = market_regime.family_of(key)
    cand = {"symbol": ctx.symbol, "direction": d.direction, "entry": entry, "stop": stop, "targets": [target],
            "spread": spread, "commission_price": COMMISSION_PRICE.get(ctx.symbol, 0.0), "features": f,
            "regime": {"in_design_regime": str(labels[i]) in set(market_regime.SUITABILITY.get(fam, ()))},
            "quote_age_s": 1}
    a = scoring.score(cand, None, at=datetime.fromtimestamp(at, UTC), news_path=p5.lab.root() / "_none_")
    comps = {x["name"]: x["points"] for x in a["components"] if x["name"] != "evidence"}
    return {"score": round(sum(comps.values()) / 95 * 100, 1), "components": comps, "features": f,
            "vetoes": a["vetoes"], "planned_rr": round((abs(target - entry)) / abs(entry - stop), 3)}


def collect(floors, spans) -> list[dict[str, Any]]:
    keys = list(dict.fromkeys([*p5.RULES4, *p5.EXTRA_FX, *p5.EXTRA_GOLD]))
    rows = []
    for symbol, (warm, start, end, bars_end) in spans.items():
        bars, ctx, meta, labels = p5.load(symbol, warm, bars_end)
        c1 = p5.costs_for(symbol, meta, floors)
        for key in keys:
            spec = p5.spec_of(key)
            if symbol not in spec["instruments"]:
                continue
            if key in p5.EXTRA_FX and key not in p5.RULES4 and key not in p5.EXTRA_GOLD and symbol == "XAUUSD":
                continue
            if key in p5.EXTRA_GOLD and key not in p5.EXTRA_FX and symbol != "XAUUSD":
                continue
            for t in h1sim.run_rule(ctx, bars, spec["decide"], c1, start, end, gates="bank", min_rr=spec["min_rr"])["trades"]:
                s = score_detail(key, t, bars, ctx, meta, labels, c1)
                if s and t.get("r") is not None:
                    rows.append({"rule": key, "symbol": symbol, "r": t["r"], "win": t["r"] > 0, **s})
    return rows


def _stats(rs: list[float]) -> dict[str, Any]:
    n = len(rs)
    return {"n": n, "win_rate": round(sum(r > 0 for r in rs) / n, 4) if n else None,
            "expectancy_r": round(sum(rs) / n, 4) if n else None}


def within_rule_effect(rows, group) -> dict[str, Any]:
    """Expectancy and win-rate of each level minus its rule's mean, weighted across rules (removes rule mix)."""
    by_rule = defaultdict(list)
    for r in rows:
        by_rule[r["rule"]].append(r)
    acc = defaultdict(lambda: {"n": 0, "d_exp": 0.0, "d_win": 0.0})
    for rule, rs in by_rule.items():
        m_exp = statistics.fmean(x["r"] for x in rs)
        m_win = statistics.fmean(x["win"] for x in rs)
        lv = defaultdict(list)
        for x in rs:
            lv[group(x)].append(x)
        for level, xs in lv.items():
            a = acc[level]
            a["n"] += len(xs)
            a["d_exp"] += sum(x["r"] - m_exp for x in xs)
            a["d_win"] += sum(x["win"] - m_win for x in xs)
    return {str(k): {"n": v["n"], "within_rule_exp_diff": round(v["d_exp"] / v["n"], 4),
                     "within_rule_win_diff": round(v["d_win"] / v["n"], 4)} for k, v in sorted(acc.items(), key=lambda kv: str(kv[0]))}


def analyse(rows: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"trades": len(rows), "overall": _stats([r["r"] for r in rows])}
    # 1. variance decomposition of the score: between rules vs within rule
    by_rule = defaultdict(list)
    for r in rows:
        by_rule[r["rule"]].append(r)
    allv = [r["score"] for r in rows]
    gm = statistics.fmean(allv)
    total = sum((v - gm) ** 2 for v in allv)
    between = sum(len(rs) * (statistics.fmean(x["score"] for x in rs) - gm) ** 2 for rs in by_rule.values())
    out["score_variance"] = {"between_rules_share": round(between / total, 3) if total else None,
                             "score_sd": round(statistics.pstdev(allv), 2)}
    out["by_rule"] = {k: {**_stats([x["r"] for x in rs]), "mean_score": round(statistics.fmean(x["score"] for x in rs), 1),
                          "score_sd": round(statistics.pstdev([x["score"] for x in rs]), 1)} for k, rs in sorted(by_rule.items())}
    # 2. each component: points level -> pooled and within-rule effect
    comps = sorted({c for r in rows for c in r["components"]})
    out["components"] = {}
    for c in comps:
        lv = defaultdict(list)
        for r in rows:
            lv[r["components"].get(c)].append(r["r"])
        out["components"][c] = {"pooled": {str(k): _stats(v) for k, v in sorted(lv.items(), key=lambda kv: (kv[0] is None, kv[0]))},
                                "within_rule": within_rule_effect(rows, lambda x, c=c: x["components"].get(c))}
    # 3. raw features (categorical levels)
    feats = sorted({k for r in rows for k in (r["features"] or {})})
    out["features"] = {}
    for fname in feats:
        levels = {str((r["features"] or {}).get(fname)) for r in rows}
        if len(levels) > 12:
            continue
        lv = defaultdict(list)
        for r in rows:
            lv[str((r["features"] or {}).get(fname))].append(r["r"])
        out["features"][fname] = {"pooled": {k: _stats(v) for k, v in sorted(lv.items())},
                                  "within_rule": within_rule_effect(rows, lambda x, f=fname: str((x["features"] or {}).get(f)))}
    # 4. score excluding geometry (costs + reward_risk): does the 'setup' part carry anything?
    def setup_score(x):
        return sum(v for k, v in x["components"].items() if k not in ("costs", "reward_risk"))
    q = sorted(setup_score(x) for x in rows)
    cuts = [q[int(len(q) * p)] for p in (0.2, 0.4, 0.6, 0.8)]
    def quint(x):
        s = setup_score(x)
        return sum(s >= c for c in cuts)
    lv = defaultdict(list)
    for r in rows:
        lv[quint(r)].append(r["r"])
    out["setup_score_quintiles"] = {"pooled": {str(k): _stats(v) for k, v in sorted(lv.items())},
                                    "within_rule": within_rule_effect(rows, quint)}
    # 5. planned R:R vs win rate (payoff/probability trade-off)
    lv = defaultdict(list)
    for r in rows:
        lv["<1.5" if r["planned_rr"] < 1.5 else "1.5-2" if r["planned_rr"] < 2 else "2-3" if r["planned_rr"] < 3 else ">=3"].append(r["r"])
    out["planned_rr"] = {k: _stats(v) for k, v in sorted(lv.items())}
    return out


def main() -> None:
    started = time.time()
    rows = collect(cost_model.live_spread_floors(), p5.SPANS)
    report = {"generated_at": datetime.now(UTC).isoformat(), "kind": "EXPLORATORY diagnostic (no hypothesis, no new data)",
              "data": "H-M3 trade set: FX majors H1 2011-01..2024-08, XAUUSD H1 2021-01..2024-08 (already spent)",
              **analyse(rows), "seconds": round(time.time() - started)}
    path = _write(f"score-diagnostic-{datetime.now(UTC).date().isoformat()}.json", report, False)
    print(path, report["trades"], report["overall"], report["score_variance"])


if __name__ == "__main__":
    main()
