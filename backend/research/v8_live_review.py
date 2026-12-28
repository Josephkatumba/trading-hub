"""V8 review of the four LIVE engine strategies: honest baseline and pre-registered improvements.

    python -m research.v8_live_review                # writes data/research/v8_live_review.json

Strategies: trendline_v5 (trendline-first-v5.1), support_resistance (sr-levels-v2),
trend_momentum (tm-pullback-v2), smc (smc-confluence-v1). Signals are the cached production replays
in data/research/signals/<id>.jsonl (research/replay.py: production code, closed bars, no look-ahead,
production apply_plan + qualification at the next-bar quote). The V7 audit verified that the current
code reproduces them exactly. Trades are simulated by research/simulate.py (spread on the correct
side, commission, 0.5-spread stop slippage, gap fills, financing, M1 tie-break), one position per
strategy and symbol, as in every earlier ledger.

PERIODS (same as research/lab.py)
  development  2024-10-15 .. 2026-04-01, six quarterly folds
  holdout      2026-04-01 .. 2026-10-12. CAVEAT: earlier programmes (V6, T-033, T-036) already looked
               at this window for these strategies' baselines and other overlays. The variants below
               were never evaluated on it, but it is not a virgin hold-out for the strategies.

WHAT IS NEW HERE (none of these was in the earlier ledgers: those tested H4 alignment, London/NY
hours, rollover, score >= 80, stop floor and target cap)

  Diagnostics (not candidates): gross (cost x0), stress (cost x2), and FADE (reverse direction, the
  original target becomes the stop and the original stop the target). If gross expectancy is below
  minus the round-trip cost the rule is anti-predictive and the fade would show it.

  E  exit-geometry family, chosen walk-forward (best trailing-6-month expectancy, >= 30 trades,
     default = production plan):  plan | 1.0R | 1.5R | plan + 8 h time stop | plan + 24 h time stop |
     1R trailing stop, no fixed target.
  F  setup-family selection, chosen walk-forward: all | each setup family alone.
  I  instrument selection, walk-forward: trade only symbols whose trailing-6-month expectancy of the
     production plan is > 0 on >= 10 trades.

  Walk-forward: for each development fold (after the first) and for the holdout, the choice is made on
  the 6 months before the fold only; only fold results enter the statistics. The first fold uses the
  default (nothing before it to learn from).

DECISION RULE (pre-registered, written before the run)
  A variant becomes a SHADOW candidate only if ALL hold:
    1. walk-forward out-of-sample expectancy over the development folds > 0 and > the baseline's;
    2. holdout expectancy > 0 with >= 30 holdout trades;
    3. development out-of-sample expectancy stays > 0 with costs x2;
    4. >= 100 out-of-sample development trades.
  Multiple testing: 4 strategies x 3 families = 12 candidate tests (the fade is a diagnostic). The
  report gives Holm-adjusted p-values (one-sided bootstrap, holdout + development OOS pooled). A
  candidate that passes the rule but not Holm is reported as "promising, unproven", never as an edge.
"""
from __future__ import annotations

import json
import math
import multiprocessing
import random
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from research import lab

STRATEGIES = ("trendline_v5", "support_resistance", "trend_momentum", "smc")
DEV_START, DEV_END = lab._ts(lab.DEV_START), lab._ts(lab.DEV_END)
HOLD_START, HOLD_END = lab._ts(lab.HOLDOUT_START), lab._ts(lab.HOLDOUT_END)
FOLDS = [(lab._ts(a), lab._ts(b)) for a, b in lab.FOLDS] + [(HOLD_START, HOLD_END)]
TRAIN_SECONDS = 182 * 86400
MIN_TRAIN = 30
MIN_TRAIN_SYMBOL = 10

# exit-geometry family E (name -> spec); also the diagnostics
EXITS = {
    "plan": {},
    "target_1.0R": {"target_r": 1.0},
    "target_1.5R": {"target_r": 1.5},
    "plan_time_8h": {"max_bars": 32},
    "plan_time_24h": {"max_bars": 96},
    "trail_1R": {"trail_r": 1.0, "no_target": True},
}
DIAGNOSTICS = {"gross": {"cost": 0.0}, "stress_x2": {"cost": 2.0}, "fade": {"fade": True},
               "stress_x2_target_1.0R": {"cost": 2.0, "target_r": 1.0},
               "stress_x2_target_1.5R": {"cost": 2.0, "target_r": 1.5},
               "stress_x2_plan_time_8h": {"cost": 2.0, "max_bars": 32},
               "stress_x2_plan_time_24h": {"cost": 2.0, "max_bars": 96},
               "stress_x2_trail_1R": {"cost": 2.0, "trail_r": 1.0, "no_target": True}}
SPECS = {**EXITS, **DIAGNOSTICS}


def session(utc: float) -> str:
    hour = (utc % 86400) / 3600
    if hour < 7:
        return "Asia 00-07"
    if hour < 12:
        return "London 07-12"
    if hour < 16:
        return "London/NY 12-16"
    if hour < 21:
        return "New York 16-21"
    return "Rollover/late 21-24"


def _overrides(signal: dict[str, Any], spec: dict[str, Any]) -> dict[str, Any]:
    entry, sl, tp = float(signal["entry"]), float(signal["stop_loss"]), signal.get("take_profit")
    long = signal["direction"] == "LONG"
    risk = abs(entry - sl)
    out: dict[str, Any] = {}
    if spec.get("fade"):
        if tp is None:
            return {"skip": True}
        # The fade fills on the other side of the spread: a LONG signal's entry is the ask, the fade SELLs at the bid.
        spread = float(signal.get("spread") or 0.0)
        out = {"direction": "SHORT" if long else "LONG", "entry": entry - spread if long else entry + spread,
               "stop_loss": float(tp), "take_profit": sl}
    if "target_r" in spec:
        out["take_profit"] = entry + spec["target_r"] * risk if long else entry - spec["target_r"] * risk
    if "trail_r" in spec:
        out["trail"] = spec["trail_r"] * risk
    if spec.get("no_target"):
        out["no_target"] = True
    if "max_bars" in spec:
        out["max_bars"] = spec["max_bars"]
    return out


def simulate_symbol(args: tuple[str, str, list[dict[str, Any]], list[str]]) -> tuple[str, str, dict[str, list[dict[str, Any]]]]:
    """All variants for one strategy and symbol (positions are per strategy and symbol, so this is exact)."""
    strategy_id, symbol, signals, names = args
    from research.replay import SymbolHistory
    from research.simulate import simulate
    history_ = SymbolHistory.load(symbol)
    out: dict[str, list[dict[str, Any]]] = {}
    for name in names:
        spec = SPECS[name]
        busy = -1
        trades = []
        for signal in signals:
            if signal["index"] <= busy:
                continue
            o = _overrides(signal, spec)
            if o.get("skip"):
                continue
            sig = {**signal, **{k: o[k] for k in ("direction", "entry") if k in o}}
            if o.get("no_target"):
                sig["take_profit"] = None            # trailing stop only
            result = simulate(sig, history_, stop=o.get("stop_loss"),
                              target=None if o.get("no_target") else o.get("take_profit"),
                              max_bars=o.get("max_bars", 480), cost_multiplier=spec.get("cost", 1.0),
                              trail=o.get("trail"))
            if o.get("no_target") and result["outcome"] == "INVALID_PLAN":
                continue
            if result["outcome"] == "INVALID_PLAN":
                continue
            busy = result.get("exit_index", signal["index"])
            if result.get("r") is None:          # still open at the end of history
                continue
            trades.append({"utc": signal["utc"], "symbol": symbol, "direction": signal["direction"],
                           "family": signal["evidence"].get("setup_family") or "?", "session": session(signal["utc"]),
                           "score": signal["evidence"].get("score"), "r": result["r"], "outcome": result["outcome"],
                           "planned_r": result.get("planned_r"), "hold_hours": result.get("hold_hours"),
                           "mfe_r": result.get("mfe_r"), "risk": result.get("risk"),
                           "spread_r": (signal.get("spread") or 0) / result["risk"] if result.get("risk") else None})
        out[name] = trades
    return strategy_id, symbol, out


# ----- statistics ---------------------------------------------------------------------------------

def stats(trades: list[dict[str, Any]], boot: bool = False) -> dict[str, Any]:
    rs = [t["r"] for t in sorted(trades, key=lambda t: t["utc"])]
    n = len(rs)
    if not n:
        return {"trades": 0}
    mean = sum(rs) / n
    wins = sum(r > 0 for r in rs)
    gw, gl = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    peak = eq = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1)) if n > 1 else None
    out = {"trades": n, "win_rate": round(wins / n, 3), "expectancy_r": round(mean, 4),
           "profit_factor": round(gw / gl, 3) if gl else None, "total_r": round(sum(rs), 1), "max_dd_r": round(dd, 1),
           "sd_r": round(sd, 3) if sd else None, "t": round(mean / (sd / math.sqrt(n)), 2) if sd else None}
    if boot and n > 1:
        rng = random.Random(7)
        means = sorted(sum(rng.choices(rs, k=n)) / n for _ in range(2000))
        out["ci95"] = [round(means[50], 4), round(means[1949], 4)]
        out["p_le_0"] = round(sum(m <= 0 for m in means) / 2000, 4)
    return out


def window(trades: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    return [t for t in trades if start <= t["utc"] < end]


def breakdown(trades: list[dict[str, Any]], key: str) -> dict[str, Any]:
    groups: dict[str, list] = defaultdict(list)
    for t in trades:
        groups[str(t[key])].append(t)
    return {k: {"all": stats(v), "dev": stats(window(v, DEV_START, DEV_END)), "hold": stats(window(v, HOLD_START, HOLD_END))}
            for k, v in sorted(groups.items())}


def walk_forward(members: dict[str, list[dict[str, Any]]], default: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Pick, before each fold, the member with the best trailing-6-month expectancy (>= MIN_TRAIN trades)."""
    dev_oos, hold_oos, chosen = [], [], []
    for k, (start, end) in enumerate(FOLDS):
        pick = default
        if k > 0:
            best = None
            for name, trades in members.items():
                train = window(trades, max(DEV_START, start - TRAIN_SECONDS), start)
                if len(train) >= MIN_TRAIN:
                    e = sum(t["r"] for t in train) / len(train)
                    if best is None or e > best:
                        best, pick = e, name
        chosen.append(pick)
        fold = window(members[pick], start, end)
        (hold_oos if start == HOLD_START else dev_oos).extend(fold)
    return dev_oos, hold_oos, chosen


def instrument_walk_forward(trades: list[dict[str, Any]]) -> tuple[list, list, list]:
    dev_oos, hold_oos, chosen = [], [], []
    for k, (start, end) in enumerate(FOLDS):
        if k == 0:
            keep = None                              # nothing to learn from: trade everything
        else:
            train = window(trades, max(DEV_START, start - TRAIN_SECONDS), start)
            by: dict[str, list[float]] = defaultdict(list)
            for t in train:
                by[t["symbol"]].append(t["r"])
            keep = sorted(s for s, rs in by.items() if len(rs) >= MIN_TRAIN_SYMBOL and sum(rs) / len(rs) > 0)
        chosen.append(keep)
        fold = [t for t in window(trades, start, end) if keep is None or t["symbol"] in keep]
        (hold_oos if start == HOLD_START else dev_oos).extend(fold)
    return dev_oos, hold_oos, chosen


def sr_v3_keep(trade: dict[str, Any]) -> bool:
    """POST-HOC S&R subset (formed after reading the baseline breakdowns, so NOT out-of-sample on
    replay data): SR_BOUNCE only, no entries 00:00-07:00 UTC. Its only clean test is forward data."""
    return trade["family"] == "SR_BOUNCE" and trade["session"] != "Asia 00-07"


def cost_quintiles(net: list[dict[str, Any]], gross: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Net and gross expectancy by quintile of spread / planned risk (does a cheap subset have gross edge?)."""
    g = {(x["symbol"], x["utc"]): x["r"] for x in gross}
    rows = sorted((x for x in net if x["spread_r"] is not None), key=lambda x: x["spread_r"])
    out = []
    for i in range(5):
        part = rows[i * len(rows) // 5:(i + 1) * len(rows) // 5]
        if not part:
            continue
        item = {"spread_r_range": [round(part[0]["spread_r"], 4), round(part[-1]["spread_r"], 4)]}
        for label, (a, b) in (("dev", (DEV_START, DEV_END)), ("hold", (HOLD_START, HOLD_END))):
            p = window(part, a, b)
            gr = [g[(x["symbol"], x["utc"])] for x in p if (x["symbol"], x["utc"]) in g]
            item[label] = {"trades": len(p), "net": round(sum(x["r"] for x in p) / len(p), 4) if p else None,
                           "gross": round(sum(gr) / len(gr), 4) if gr else None}
        out.append(item)
    return out


def holm(pvalues: dict[str, float]) -> dict[str, float]:
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m, out, running = len(items), {}, 0.0
    for i, (name, p) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        out[name] = round(running, 4)
    return out


def verdict(base_dev: dict, dev: dict, hold: dict, dev_x2: dict) -> str:
    checks = {
        "dev_oos_positive_and_better": (dev.get("expectancy_r") or -9) > 0 and (dev.get("expectancy_r") or -9) > (base_dev.get("expectancy_r") or -9),
        "holdout_positive_30": hold.get("trades", 0) >= 30 and (hold.get("expectancy_r") or -9) > 0,
        "survives_x2_costs": (dev_x2.get("expectancy_r") or -9) > 0,
        "min_100_oos_trades": dev.get("trades", 0) >= 100,
    }
    return "SHADOW CANDIDATE" if all(checks.values()) else "REJECTED: fails " + ", ".join(k for k, v in checks.items() if not v)


# ----- driver -----------------------------------------------------------------------------------------

def run(processes: int = 12) -> dict[str, Any]:
    started = time.time()
    jobs = []
    for strategy_id in STRATEGIES:
        by_symbol: dict[str, list] = defaultdict(list)
        for s in lab.load_signals(strategy_id):
            by_symbol[s["symbol"]].append(s)
        for symbol, signals in by_symbol.items():
            jobs.append((strategy_id, symbol, signals, list(SPECS)))
    trades: dict[str, dict[str, list]] = {s: defaultdict(list) for s in STRATEGIES}
    with multiprocessing.Pool(processes) as pool:
        for strategy_id, symbol, out in pool.imap_unordered(simulate_symbol, jobs):
            for name, rows in out.items():
                trades[strategy_id][name].extend(rows)
    report: dict[str, Any] = {"generated_at": datetime.now(timezone.utc).isoformat(), "strategies": {}}
    pvalues: dict[str, float] = {}
    for strategy_id in STRATEGIES:
        t = {name: sorted(rows, key=lambda r: r["utc"]) for name, rows in trades[strategy_id].items()}
        base = t["plan"]
        base_dev_window = window(base, DEV_START, DEV_END)
        # The baseline's own "OOS" over the same folds as the walk-forward (folds 1..5 + fold 0 default).
        r: dict[str, Any] = {
            "baseline": {"all": stats(window(base, DEV_START, HOLD_END), boot=True), "dev": stats(base_dev_window, boot=True),
                         "hold": stats(window(base, HOLD_START, HOLD_END), boot=True)},
            "folds": [{"from": datetime.fromtimestamp(a, timezone.utc).date().isoformat(), **stats(window(base, a, b))} for a, b in FOLDS],
            "by_symbol": breakdown(window(base, DEV_START, HOLD_END), "symbol"),
            "by_session": breakdown(window(base, DEV_START, HOLD_END), "session"),
            "by_family": breakdown(window(base, DEV_START, HOLD_END), "family"),
            "by_direction": breakdown(window(base, DEV_START, HOLD_END), "direction"),
            "costs": {}, "fixed_variants": {}, "walk_forward": {},
        }
        gross = window(t["gross"], DEV_START, HOLD_END)
        net = window(base, DEV_START, HOLD_END)
        r["costs"] = {"gross": stats(gross), "net": stats(net), "stress_x2": stats(window(t["stress_x2"], DEV_START, HOLD_END)),
                      "avg_cost_r": round((sum(x["r"] for x in gross) / max(1, len(gross))) - (sum(x["r"] for x in net) / max(1, len(net))), 4),
                      "median_spread_r": sorted(x["spread_r"] for x in net if x["spread_r"] is not None)[len(net) // 2] if net else None,
                      "avg_planned_r": round(sum(x["planned_r"] or 0 for x in net) / max(1, len(net)), 3),
                      "avg_mfe_r": round(sum(x["mfe_r"] or 0 for x in net) / max(1, len(net)), 3),
                      "fade": {"dev": stats(window(t["fade"], DEV_START, DEV_END)), "hold": stats(window(t["fade"], HOLD_START, HOLD_END))}}
        for name in EXITS:
            r["fixed_variants"][name] = {"dev": stats(window(t[name], DEV_START, DEV_END)), "hold": stats(window(t[name], HOLD_START, HOLD_END))}
        base_wf_dev = [x for x in window(base, FOLDS[0][0], DEV_END)]
        base_dev_stats = stats(base_wf_dev)
        # E: exits
        dev_oos, hold_oos, chosen = walk_forward({k: t[k] for k in EXITS}, "plan")
        x2_members = {k: t["stress_x2" if k == "plan" else f"stress_x2_{k}"] for k in EXITS}
        dev_x2 = []
        for (start, end), pick in zip(FOLDS[:-1], chosen[:-1]):
            dev_x2.extend(window(x2_members[pick], start, end))
        families = {"E_exit_geometry": (dev_oos, hold_oos, chosen, dev_x2)}
        # F: setup families
        fams = sorted({x["family"] for x in base})
        if len(fams) > 1:
            members = {"all": base, **{f: [x for x in base if x["family"] == f] for f in fams}}
            members_x2 = {"all": t["stress_x2"], **{f: [x for x in t["stress_x2"] if x["family"] == f] for f in fams}}
            d, h, c = walk_forward(members, "all")
            dx2 = []
            for (start, end), pick in zip(FOLDS[:-1], c[:-1]):
                dx2.extend(window(members_x2[pick], start, end))
            families["F_setup_family"] = (d, h, c, dx2)
        # I: instruments
        d, h, c = instrument_walk_forward(base)
        dx2 = []
        for (start, end), keep in zip(FOLDS[:-1], c[:-1]):
            dx2.extend([x for x in window(t["stress_x2"], start, end) if keep is None or x["symbol"] in keep])
        families["I_instrument_selection"] = (d, h, c, dx2)
        for fam, (d, h, c, dx2) in families.items():
            sd, sh, sx2 = stats(d, boot=True), stats(h, boot=True), stats(dx2)
            pooled = stats(d + h, boot=True)
            pvalues[f"{strategy_id}:{fam}"] = pooled.get("p_le_0", 1.0)
            r["walk_forward"][fam] = {"chosen": c, "dev_oos": sd, "holdout": sh, "dev_oos_x2": sx2, "pooled_oos": pooled,
                                      "baseline_same_folds": base_dev_stats, "verdict": verdict(base_dev_stats, sd, sh, sx2)}
        r["cost_quintiles"] = cost_quintiles(t["plan"], t["gross"])
        if strategy_id == "support_resistance":
            r["post_hoc_subset"] = {name: {"dev": stats(window(rows, DEV_START, DEV_END)), "hold": stats(window(rows, HOLD_START, HOLD_END)),
                                           "folds": [stats(window(rows, a, b)).get("expectancy_r") for a, b in FOLDS]}
                                    for name, rows in (("plan", [x for x in t["plan"] if sr_v3_keep(x)]),
                                                       ("stress_x2", [x for x in t["stress_x2"] if sr_v3_keep(x)]))}
        report["strategies"][strategy_id] = r
    adjusted = holm(pvalues)
    for key, p in adjusted.items():
        strategy_id, fam = key.split(":")
        report["strategies"][strategy_id]["walk_forward"][fam]["holm_p"] = p
    report["tests"] = len(pvalues)
    report["seconds"] = round(time.time() - started)
    return report


def main() -> None:
    report = run()
    path = lab.root() / "v8_live_review.json"
    path.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    for strategy_id, r in report["strategies"].items():
        b = r["baseline"]
        print(f"{strategy_id}: base dev {b['dev'].get('expectancy_r')} (n={b['dev'].get('trades')}) hold {b['hold'].get('expectancy_r')} (n={b['hold'].get('trades')})")
        for fam, w in r["walk_forward"].items():
            print(f"   {fam:24} devOOS {w['dev_oos'].get('expectancy_r')} n={w['dev_oos'].get('trades')} | hold {w['holdout'].get('expectancy_r')} "
                  f"n={w['holdout'].get('trades')} | x2 {w['dev_oos_x2'].get('expectancy_r')} | holm {w.get('holm_p')} -> {w['verdict']}")
    print("written", path, report["seconds"], "s")


if __name__ == "__main__":
    main()
