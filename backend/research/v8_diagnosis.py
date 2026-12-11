"""V8 diagnosis: why do the Strategy Bank rules lose money? EXPLORATORY, on already-spent data.

    python -m research.v8_diagnosis      writes data/research/v8/diagnosis.json

For every rule's signals on FX majors 2016-2020 and gold 2016-2020 H1 (spans used by earlier programmes,
so nothing here is confirmatory) it measures, independently of any stop or target:

  information  mean signed move after entry (direction x (close[k+h] - entry) / ATR) at h = 1..48 bars;
               a rule with predictive information drifts away from zero in its own direction
  lateness     the signed move over the 6 bars BEFORE entry, and its share of the 24-bar move
  costs        round-trip cost (effective spread + commission + 0.5 spread stop slippage) in ATR and in R
  management   the same signals under a fixed grid of exits applied to EVERY rule (never chosen per rule):
               ATR stop 1 / 1.5 / 2 with target 1R / 2R / 3R, a 24-bar time exit, a 2-ATR chandelier trail
               and break-even after 1R; gross (no costs) and net

Conclusions drawn here are hypotheses to be pre-registered, never results.
"""
from __future__ import annotations

import json
import math
import statistics
import time
from datetime import datetime, timezone
from typing import Any

import numpy as np

from research.edge_phase3 import FX, ts
from research.edge_phase5 import RULES4, load, spec_of
from research.v8_data_audit import out_dir
from signal_intel import costs as cost_model, h1sim

UTC = timezone.utc
SPAN = (ts(2015, 10, 1), ts(2016, 1, 1), ts(2021, 1, 1), ts(2021, 2, 1))
RULES = (*RULES4, "bollinger_reversion", "breakout", "donchian", "atr_breakout", "inside_bar_breakout", "macd_momentum")
HORIZONS = (1, 3, 6, 12, 24, 48)
MGMT = [("stop1.0_t1R", 1.0, 1.0, None, False), ("stop1.5_t2R", 1.5, 2.0, None, False), ("stop2.0_t3R", 2.0, 3.0, None, False),
        ("stop1.5_time24", 1.5, None, 24, False), ("stop1.5_trail2ATR", 1.5, None, None, "trail"),
        ("stop1.5_t2R_be1R", 1.5, 2.0, None, "be")]
MAX_HOLD = 72


def walk(h, l, c, o, k, long, risk, target_r, time_exit, mode, atr):
    """Gross R of one trade entered at open[k]; pessimistic (stop first on a bar touching both)."""
    entry = o[k]
    stop = entry - risk if long else entry + risk
    target = (entry + target_r * risk if long else entry - target_r * risk) if target_r else None
    peak = entry
    end = min(len(c) - 1, k + (time_exit or MAX_HOLD))
    for j in range(k, end + 1):
        hi, lo = h[j], l[j]
        if (long and lo <= stop) or (not long and hi >= stop):
            px = min(o[j], stop) if long else max(o[j], stop)
            return ((px - entry) if long else (entry - px)) / risk
        if target is not None and ((long and hi >= target) or (not long and lo <= target)):
            px = max(o[j], target) if long else min(o[j], target)
            return ((px - entry) if long else (entry - px)) / risk
        if mode == "trail":
            peak = max(peak, hi) if long else min(peak, lo)
            stop = max(stop, peak - 2 * atr) if long else min(stop, peak + 2 * atr)
        elif mode == "be" and ((long and hi >= entry + risk) or (not long and lo <= entry - risk)):
            stop = max(stop, entry) if long else min(stop, entry)
    px = c[end]
    return ((px - entry) if long else (entry - px)) / risk


def summarize(xs: list[float]) -> dict[str, Any]:
    if not xs:
        return {"n": 0}
    m = statistics.fmean(xs)
    sd = statistics.pstdev(xs) if len(xs) > 1 else 0.0
    wins = sum(x for x in xs if x > 0)
    losses = -sum(x for x in xs if x <= 0)
    return {"n": len(xs), "mean": round(m, 4), "se": round(sd / math.sqrt(len(xs)), 4) if len(xs) > 1 else None,
            "t": round(m / (sd / math.sqrt(len(xs))), 2) if sd else None, "win_rate": round(sum(x > 0 for x in xs) / len(xs), 3),
            "pf": round(wins / losses, 3) if losses else None}


def run() -> dict[str, Any]:
    from research.simulate import COMMISSION_PRICE
    floors = cost_model.live_spread_floors()
    acc: dict[str, dict[str, list]] = {r: {"info": {h: [] for h in HORIZONS}, "pre": [], "share": [], "cost_atr": [],
                                            **{m[0]: [] for m in MGMT}, **{m[0] + "_net": [] for m in MGMT}} for r in RULES}
    rand = {h: [] for h in HORIZONS}
    for symbol in (*FX, "XAUUSD"):
        bars, ctx, meta, _ = load(symbol, SPAN[0], SPAN[3])
        c = np.array([b["close"] for b in bars]); o = np.array([b["open"] for b in bars])
        h = np.array([b["high"] for b in bars]); l = np.array([b["low"] for b in bars])
        atr_a = ctx.get("H1", "atr")
        costs = h1sim.Costs(symbol, meta, **({"floor_bp": 2.5} if symbol == "XAUUSD" else {"floor_abs": floors.get(symbol, 0.0)}))
        comm = COMMISSION_PRICE.get(symbol, 0.0)
        rng = np.random.default_rng(3)
        for key in RULES:
            spec = spec_of(key)
            if symbol not in spec["instruments"] or (key == "macd_momentum" and symbol != "XAUUSD"):
                continue
            busy = -1
            for i, d in h1sim.signal_indices(ctx, spec["decide"], SPAN[1], SPAN[2]):
                k = i + 1
                if k <= busy or k + 48 >= len(c):
                    continue
                atr = float(atr_a[i])
                if not atr > 0:
                    continue
                busy = k + 6                       # thin overlapping signals; same rule for every rule
                long = d.direction == "LONG"
                sgn = 1 if long else -1
                a = acc[key]
                for hz in HORIZONS:
                    a["info"][hz].append(sgn * (c[k + hz - 1] - o[k]) / atr)
                pre = sgn * (c[i] - c[max(0, i - 6)]) / atr
                post = sgn * (c[k + 23] - o[k]) / atr
                a["pre"].append(pre)
                if abs(pre) + abs(post) > 0:
                    a["share"].append(pre / (abs(pre) + abs(post)))
                spread = costs.spread(bars[k])
                cost = 1.5 * spread + comm
                a["cost_atr"].append(cost / atr)
                for name, sm, tr, te, mode in MGMT:
                    risk = sm * atr
                    g = walk(h, l, c, o, k, long, risk, tr, te, mode, atr)
                    a[name].append(g)
                    a[name + "_net"].append(g - cost / risk)
        # unconditional drift: random bar, random side
        idx = rng.integers(300, len(c) - 60, 3000)
        for i in idx:
            atr = float(atr_a[i])
            if atr > 0:
                s = 1 if rng.random() < 0.5 else -1
                for hz in HORIZONS:
                    rand[hz].append(s * (c[i + hz] - o[i + 1]) / atr)
    out = {"generated_at": datetime.now(UTC).isoformat(), "label": "EXPLORATORY (spent data FX+gold H1 2016-2020)",
           "random_drift": {hz: summarize(v) for hz, v in rand.items()}, "rules": {}}
    for key, a in acc.items():
        if not a["pre"]:
            continue
        out["rules"][key] = {
            "signals": len(a["pre"]),
            "information": {hz: summarize(v) for hz, v in a["info"].items()},
            "pre_move_atr": round(statistics.fmean(a["pre"]), 3),
            "pre_share_of_move": round(statistics.fmean(a["share"]), 3) if a["share"] else None,
            "cost_atr_median": round(statistics.median(a["cost_atr"]), 4),
            "management_gross": {m[0]: summarize(a[m[0]]) for m in MGMT},
            "management_net": {m[0]: summarize(a[m[0] + "_net"]) for m in MGMT},
        }
    return out


def main() -> None:
    t = time.time()
    r = run()
    (out_dir() / "diagnosis.json").write_text(json.dumps(r, indent=1), encoding="utf-8")
    print(r["label"], round(time.time() - t), "s")
    print("random 24h drift", r["random_drift"][24])
    print(f"{'rule':24} {'n':>5} {'d1':>7} {'d6':>7} {'d24':>7} {'t24':>6} {'d48':>7} {'pre6':>6} {'preshare':>8} {'costATR':>7} | best gross mgmt / net")
    for k, x in sorted(r["rules"].items(), key=lambda kv: -(kv[1]["information"][24]["mean"])):
        inf = x["information"]
        g = max(x["management_gross"].items(), key=lambda kv: kv[1]["mean"])
        nt = x["management_net"][g[0]]
        print(f"{k:24} {x['signals']:5} {inf[1]['mean']:7.3f} {inf[6]['mean']:7.3f} {inf[24]['mean']:7.3f} {inf[24]['t']:6} {inf[48]['mean']:7.3f} "
              f"{x['pre_move_atr']:6.2f} {x['pre_share_of_move']:8.2f} {x['cost_atr_median']:7.3f} | {g[0]} {g[1]['mean']:+.3f} / {nt['mean']:+.3f}")


if __name__ == "__main__":
    main()
