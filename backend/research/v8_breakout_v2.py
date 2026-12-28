"""V8 breakout_v2 investigation. EXPLORATORY: runs on the H-M4 spans (FX majors 2011-2024-08, gold 2021-2024-08),
which are spent; nothing here is confirmatory and no variant found here may be adopted without a new
pre-registered test on unused data (H-B1).

    python -m research.v8_breakout_v2       writes data/research/v8/breakout_v2.json

Questions (from the V8 brief): where/when it made money, volatility concentration, entry lateness,
stop placement, exits, cost sensitivity, and whether it differs from random entries.
"""
from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

import numpy as np

from research.edge_phase3 import FX, ts
from research.edge_phase5 import SPANS, load
from research.v8_data_audit import out_dir
from research.v8_diagnosis import summarize, walk
from signal_intel import costs as cost_model, h1sim

UTC = timezone.utc


def _year(t: float) -> int:
    return datetime.fromtimestamp(t, UTC).year


def run() -> dict[str, Any]:
    from research.simulate import COMMISSION_PRICE
    from strategy_bank import upgrades
    spec = upgrades.BY_KEY["breakout_v2"]
    floors = cost_model.live_spread_floors()
    rows: list[dict[str, Any]] = []
    comps = []
    for symbol, (warm, start, end, bars_end) in SPANS.items():
        bars, ctx, meta, labels = load(symbol, warm, bars_end)
        kw = {"floor_bp": 2.5} if symbol == "XAUUSD" else {"floor_abs": floors.get(symbol, 0.0)}
        runs = {m: h1sim.run_rule(ctx, bars, spec["decide"], h1sim.Costs(symbol, meta, multiplier=m, **kw), start, end,
                                  gates="bank", min_rr=spec["min_rr"])["trades"] for m in (0.0, 1.0, 2.0)}
        gross = {t["signal_index"]: t["r"] for t in runs[0.0]}
        x2 = {t["signal_index"]: t["r"] for t in runs[2.0]}
        c = np.array([b["close"] for b in bars]); o = np.array([b["open"] for b in bars])
        h = np.array([b["high"] for b in bars]); l = np.array([b["low"] for b in bars])
        atr_a = ctx.get("H1", "atr")
        d1 = ctx.get("D1", "atr") if "D1" in ctx.a else None
        cst = h1sim.Costs(symbol, meta, **kw)
        for t in runs[1.0]:
            i = t["signal_index"]; k = i + 1
            d = spec["decide"](ctx, i, "H1")
            long = d.direction == "LONG"; sgn = 1 if long else -1
            atr = float(atr_a[i])
            # volatility state: H1 ATR relative to its 1-year median (slow regime), and D1 ATR rank
            hist = atr_a[max(0, i - 6000):i]
            vol_ratio = float(atr / np.nanmedian(hist)) if len(hist) > 500 else None
            risk = abs(o[k] - d.stop) if d.stop is not None else 1.5 * atr
            mgmt = {}
            if k + 72 < len(c) and risk > 0:
                cost_r = (1.5 * cst.spread(bars[k]) + COMMISSION_PRICE.get(symbol, 0.0)) / risk
                for name, tr, te, mode in (("t1R", 1.0, None, False), ("t2R_rule", 2.0, None, False), ("t3R", 3.0, None, False),
                                           ("time24", None, 24, False), ("time72", None, 72, False),
                                           ("trail2ATR", None, None, "trail"), ("t2R_be1R", 2.0, None, "be")):
                    mgmt[name] = walk(h, l, c, o, k, long, risk, tr, te, mode, atr) - cost_r
                mgmt["stop1.5ATR_t2R"] = walk(h, l, c, o, k, long, 1.5 * atr, 2.0, None, False, atr) - cost_r * risk / (1.5 * atr)
            rows.append({"symbol": symbol, "utc": t["utc"], "year": _year(t["utc"]), "direction": d.direction, "r": t["r"],
                         "gross_r": gross.get(i), "x2_r": x2.get(i), "outcome": t["outcome"],
                         "range_atr": d.evidence.get("range_atr"), "atr_pct": d.evidence.get("atr_percentile"),
                         "vol_ratio": vol_ratio, "stop_atr": risk / atr if atr else None,
                         "pre6_atr": sgn * (c[i] - c[max(0, i - 6)]) / atr,
                         "bar_body_atr": sgn * (c[i] - o[i]) / atr,
                         "mfe_24_atr": (max(h[k:k + 24]) - o[k]) / atr if long else (o[k] - min(l[k:k + 24])) / atr,
                         "mae_24_atr": (o[k] - min(l[k:k + 24])) / atr if long else (max(h[k:k + 24]) - o[k]) / atr,
                         "regime": str(labels[i]), "mgmt": mgmt})
        trades = runs[1.0]
        if trades:
            comps.append((len(trades), h1sim.random_comparator(trades, bars, atr_a, cst, stop_atr=statistics.median(x["stop_atr"] for x in trades),
                                                               target_r=2.0, draws=1000)))
    total = sum(n for n, _ in comps)
    draws = min(len(cp["means"]) for _, cp in comps)
    means = sorted(sum(n * cp["means"][j] for n, cp in comps) / total for j in range(draws))
    rmean = statistics.fmean(r["r"] for r in rows)

    def grp(f) -> dict[str, Any]:
        g = defaultdict(list)
        for r in rows:
            g[f(r)].append(r["r"])
        return {str(k): summarize(v) for k, v in sorted(g.items(), key=lambda kv: str(kv[0]))}

    def tercile(key):
        vals = sorted(r[key] for r in rows if r[key] is not None)
        a, b = vals[len(vals) // 3], vals[2 * len(vals) // 3]
        return lambda r: "unknown" if r[key] is None else ("low" if r[key] <= a else "mid" if r[key] <= b else "high")

    mg = defaultdict(list)
    for r in rows:
        for k_, v in r["mgmt"].items():
            mg[k_].append(v)
    return {"generated_at": datetime.now(UTC).isoformat(), "label": "EXPLORATORY (spent H-M4 spans)",
            "overall": summarize([r["r"] for r in rows]), "gross": summarize([r["gross_r"] for r in rows if r["gross_r"] is not None]),
            "x2": summarize([r["x2_r"] for r in rows if r["x2_r"] is not None]),
            "random_comparator": {"mean": round(statistics.fmean(means), 4), "p05": round(means[int(0.05 * len(means))], 4),
                                  "p95": round(means[int(0.95 * len(means))], 4), "rule_percentile": round(sum(m < rmean for m in means) / len(means), 4)},
            "by_year": grp(lambda r: r["year"]), "by_symbol": grp(lambda r: r["symbol"]), "by_direction": grp(lambda r: r["direction"]),
            "by_regime": grp(lambda r: r["regime"]), "by_vol_ratio": grp(tercile("vol_ratio")), "by_atr_pct": grp(tercile("atr_pct")),
            "by_range_atr": grp(tercile("range_atr")), "by_pre6": grp(tercile("pre6_atr")), "by_stop_atr": grp(tercile("stop_atr")),
            "by_body": grp(tercile("bar_body_atr")),
            "mfe_mae": {"mfe_24_median": round(statistics.median(r["mfe_24_atr"] for r in rows), 3),
                        "mae_24_median": round(statistics.median(r["mae_24_atr"] for r in rows), 3),
                        "stop_atr_median": round(statistics.median(r["stop_atr"] for r in rows), 3),
                        "pre6_median": round(statistics.median(r["pre6_atr"] for r in rows), 3)},
            "management_net": {k_: summarize(v) for k_, v in mg.items()},
            "trades": rows}


def main() -> None:
    r = run()
    (out_dir() / "breakout_v2.json").write_text(json.dumps(r, indent=1, default=str), encoding="utf-8")
    for k in ("overall", "gross", "x2", "random_comparator", "mfe_mae"):
        print(k, r[k])
    for k in ("by_year", "by_symbol", "by_direction", "by_regime", "by_vol_ratio", "by_atr_pct", "by_range_atr", "by_pre6", "by_stop_atr", "by_body"):
        print(k, {g: (v["n"], v["mean"]) for g, v in r[k].items()})
    print("management (net)", {g: (v["n"], v["mean"], v["pf"]) for g, v in r["management_net"].items()})


if __name__ == "__main__":
    main()
