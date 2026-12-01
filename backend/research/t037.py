"""T-037: long-history (2012-2026, bid/ask) re-test of the bank and new pre-registered families.

Protocol and every parameter grid: research/T037_PREREGISTRATION.md (committed before results).

    TRADEDEN_LONG_HISTORY_DIR=... python -m research.t037 bank      # Part A (+A2 D1-trend filter)
    TRADEDEN_LONG_HISTORY_DIR=... python -m research.t037 families  # Part B selection protocol
"""
from __future__ import annotations

import itertools
import json
import multiprocessing
import sys
import time
from collections import defaultdict
from datetime import datetime
from typing import Any, Callable

import numpy as np

from research import long_history as lh
from research.simulate import COMMISSION_PRICE

UTC = lh.UTC


# ----- Part A: the bank's own decide() functions --------------------------------------------------------

BANK_H1 = ("breakout", "ema_crossover", "ema_pullback", "rsi_divergence", "macd_momentum", "bollinger_reversion",
           "donchian", "liquidity_sweep", "fair_value_gap", "order_block_retest", "market_structure_break",
           "inside_bar_breakout", "atr_breakout", "ichimoku")


def bank_signals(symbol: str) -> dict[str, list[lh.Signal]]:
    from strategy_bank import engine, rules
    hist = lh.load(symbol)
    frames = {tf: lh.as_bank_bars(hist.frames[tf]) for tf in ("H1", "H4", "D1")}
    ctx = rules.Ctx(symbol, frames)
    h1 = hist.frames["H1"]
    d1 = hist.frames["D1"]
    d1_sma = lh.sma(d1.close, 200)
    d1_close_h1 = d1.last_h1                       # D1 bar m is known from H1 index d1_close_h1[m] on
    out: dict[str, list[lh.Signal]] = defaultdict(list)
    a, b = lh.FULL[0].timestamp(), lh.FULL[1].timestamp()
    for key in BANK_H1:
        spec = rules.BY_KEY[key]
        if symbol not in spec["instruments"]:
            continue
        for i in range(250, len(h1) - 1):
            if not (a <= h1.utc[i] < b):
                continue
            d = spec["decide"](ctx, i)
            if d is None:
                continue
            j = i + 1
            bid = float(hist.h1["bo"][j]); ask = float(hist.h1["ao"][j])
            quote = {"bid": bid, "ask": ask, "tick_age_seconds": 0.0, "basis": "historical next-bar open"}
            sig, _ = engine.confirm(spec, d, ctx, i, quote, ctx.close_utc("H1", i), check_freshness=False)
            if sig is None:
                continue
            long = sig["direction"] == "LONG"
            s = lh.Signal(symbol, "H1", i, long, stop=sig["stop_loss"], target=sig["take_profit"],
                          max_bars=(d.max_bars // 4 if d.max_bars else 5 * 24), tag=key)
            out[key].append(s)
            # A2: same signal, only when it agrees with the D1 trend (last CLOSED D1 bar vs its SMA200)
            m = int(np.searchsorted(d1_close_h1, i, side="right")) - 1
            if m >= 0 and np.isfinite(d1_sma[m]) and ((d1.close[m] > d1_sma[m]) == long):
                out[key + "+d1trend"].append(lh.Signal(**{**s.__dict__, "tag": key + "+d1trend"}))
    return dict(out)


def _bank_job(symbol: str) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    hist = lh.load(symbol)
    sigs = bank_signals(symbol)
    res = {}
    for key, ss in sigs.items():
        res[key] = lh.run(hist, ss, COMMISSION_PRICE)
        res[key + "|x2"] = lh.run(hist, ss, COMMISSION_PRICE, cost_multiplier=2.0)
    return symbol, res


# ----- Part B: new families -----------------------------------------------------------------------------

def _trail_channel(lows: np.ndarray, highs: np.ndarray, m_bars: int) -> Callable[[lh.Trade, int], None]:
    lo, hi = lh.rolling_min(lows, m_bars), lh.rolling_max(highs, m_bars)

    def manage(tr: lh.Trade, m: int) -> None:
        if tr.sig.long and np.isfinite(lo[m]):
            tr.stop = max(tr.stop, lo[m])
        elif not tr.sig.long and np.isfinite(hi[m]):
            tr.stop = min(tr.stop, hi[m])
    return manage


def donchian_trend(hist: lh.History, tf: str, n: int, exit_n: int, stop_atr: float = 2.0) -> list[lh.Signal]:
    fr = hist.frames[tf]
    at = lh.atr(fr, 20)
    hi, lo = lh.rolling_max(fr.high, n), lh.rolling_min(fr.low, n)
    manage = _trail_channel(fr.low, fr.high, exit_n)
    out = []
    for i in range(n + 2, len(fr)):
        if not np.isfinite(at[i]):
            continue
        for long in (True, False):
            lvl, lvl1 = (hi[i - 1], hi[i - 2]) if long else (lo[i - 1], lo[i - 2])
            if (long and fr.close[i] > lvl and fr.close[i - 1] <= lvl1) or (not long and fr.close[i] < lvl and fr.close[i - 1] >= lvl1):
                out.append(lh.Signal(hist.symbol, tf, i, long, stop_dist=stop_atr * at[i], manage=manage, max_bars=None))
    return out


def ema_trend(hist: lh.History, trail: float) -> list[lh.Signal]:
    fr = hist.frames["D1"]
    at = lh.atr(fr, 20)
    e50, e200 = lh.ema(fr.close, 50), lh.ema(fr.close, 200)
    up = e50 > e200

    def manage(tr: lh.Trade, m: int) -> None:
        if up[m] != tr.sig.long:
            tr.exit_request = True
            return
        if np.isfinite(at[m]):
            tr.stop = max(tr.stop, tr.extreme - trail * at[m]) if tr.sig.long else min(tr.stop, tr.extreme + trail * at[m])
    out = []
    for i in range(250, len(fr)):
        if up[i] != up[i - 1] and np.isfinite(at[i]):
            out.append(lh.Signal(hist.symbol, "D1", i, bool(up[i]), stop_dist=3.0 * at[i], manage=manage))
    return out


def rsi2_pullback(hist: lh.History, threshold: float, stop_atr: float) -> list[lh.Signal]:
    fr = hist.frames["D1"]
    at = lh.atr(fr, 14)
    r2, s200, s5 = lh.rsi(fr.close, 2), lh.sma(fr.close, 200), lh.sma(fr.close, 5)

    def manage(tr: lh.Trade, m: int) -> None:
        if (tr.sig.long and fr.close[m] > s5[m]) or (not tr.sig.long and fr.close[m] < s5[m]):
            tr.exit_request = True
    out = []
    for i in range(210, len(fr)):
        if not (np.isfinite(s200[i]) and np.isfinite(at[i]) and np.isfinite(r2[i])):
            continue
        if fr.close[i] > s200[i] and r2[i] < threshold:
            out.append(lh.Signal(hist.symbol, "D1", i, True, stop_dist=stop_atr * at[i], manage=manage, max_bars=10))
        elif fr.close[i] < s200[i] and r2[i] > 100 - threshold:
            out.append(lh.Signal(hist.symbol, "D1", i, False, stop_dist=stop_atr * at[i], manage=manage, max_bars=10))
    return out


def _trading_dates(hist: lh.History) -> list[datetime]:
    """Trading date of each D1 bar: the New York date one second before the bar closes (works for the
    17:00 New York grid and the 00:00 UTC Dukascopy grid alike)."""
    fr = hist.frames["D1"]
    step = 86400 if hist.base == "D1" else 3600
    return [datetime.fromtimestamp(float(hist.h1["utc"][k]) + step - 1, UTC).astimezone(lh.NEW_YORK).date() for k in fr.last_h1]


def turn_of_month(hist: lh.History, days_before: int, exit_day: int) -> list[lh.Signal]:
    """LONG at the close of the `days_before`-th last trading day of the month (2 = second to last),
    exit at the close of trading day `exit_day` of the next month."""
    if hist.symbol not in lh.INDICES + lh.METALS:
        return []
    fr = hist.frames["D1"]
    at = lh.atr(fr, 14)
    dates = _trading_dates(hist)
    out = []
    for i in range(20, len(fr) - days_before):
        if dates[i].weekday() >= 5:                 # crypto-style weekend bars never apply here
            continue
        nxt = i + days_before                       # first trading day of the next month
        if dates[nxt].month != dates[i].month and dates[nxt - 1].month == dates[i].month and np.isfinite(at[i]):
            out.append(lh.Signal(hist.symbol, "D1", i, True, stop_dist=2.0 * at[i], max_bars=days_before - 1 + exit_day))
    return out


def ibs_reversion(hist: lh.History, x: float) -> list[lh.Signal]:
    if hist.symbol not in lh.INDICES + lh.METALS:
        return []
    fr = hist.frames["D1"]
    at = lh.atr(fr, 14)
    s200 = lh.sma(fr.close, 200)
    rng = fr.high - fr.low
    ibs = np.where(rng > 0, (fr.close - fr.low) / np.where(rng > 0, rng, 1), 0.5)

    def manage(tr: lh.Trade, m: int) -> None:
        if m >= 1 and fr.close[m] > fr.high[m - 1]:
            tr.exit_request = True
    return [lh.Signal(hist.symbol, "D1", i, True, stop_dist=2.5 * at[i], manage=manage, max_bars=5)
            for i in range(210, len(fr)) if np.isfinite(s200[i]) and np.isfinite(at[i]) and ibs[i] < x and fr.close[i] > s200[i]]


def bollinger(hist: lh.History, z: float) -> list[lh.Signal]:
    """Bank #9 (rules.bollinger_reversion) re-expressed on frames, with the bank's confirm geometry:
    stop 1 ATR beyond the two-bar extreme, target the 20-bar mean, min R:R 0.5, 48h time exit."""
    fr = hist.frames["H1"]
    at = lh.atr(fr, 14)
    e50 = lh.ema(fr.close, 50)
    out = []
    c = fr.close
    for i in range(60, len(fr) - 1):
        if not np.isfinite(at[i]) or abs(e50[i] - e50[i - 10]) > 0.3 * at[i]:
            continue
        w = c[i - 20:i]
        mean, sd = w.mean(), w.std()
        if not sd:
            continue
        for long in (True, False):
            if (long and c[i - 1] < mean - z * sd and c[i] > mean - z * sd) or (not long and c[i - 1] > mean + z * sd and c[i] < mean + z * sd):
                ext = min(fr.low[i - 1], fr.low[i]) if long else max(fr.high[i - 1], fr.high[i])
                stop = ext - at[i] if long else ext + at[i]
                entry = hist.h1["ao"][i + 1] if long else hist.h1["bo"][i + 1]
                risk, reward = abs(entry - stop), (mean - entry) if long else (entry - mean)
                if risk > 0 and reward / risk >= 0.5 and 0.2 * at[i] <= risk <= 5 * at[i]:
                    out.append(lh.Signal(hist.symbol, "H1", i, long, stop=stop, target=mean, max_bars=48))
    return out


FAMILIES: dict[str, tuple[Callable[..., list[lh.Signal]], dict[str, list[Any]]]] = {
    "B1_d1_donchian": (lambda h, n, exit_n: donchian_trend(h, "D1", n, exit_n), {"n": [20, 55], "exit_n": [10, 20]}),
    "B2_d1_ema_trend": (ema_trend, {"trail": [3.0, 4.0]}),
    "B3_d1_rsi2": (rsi2_pullback, {"threshold": [5.0, 10.0], "stop_atr": [2.5, 3.5]}),
    "B4_turn_of_month": (turn_of_month, {"days_before": [2, 1], "exit_day": [3, 2]}),
    "B5_h1_bollinger": (bollinger, {"z": [2.0, 2.5, 3.0]}),
    "B6_d1_ibs": (ibs_reversion, {"x": [0.15, 0.25]}),
    "B7_h4_donchian": (lambda h, n, exit_n: donchian_trend(h, "H4", n, exit_n), {"n": [20, 55], "exit_n": [10, 20]}),
}


def configs(family: str) -> list[dict[str, Any]]:
    _, grid = FAMILIES[family]
    keys = list(grid)
    return [dict(zip(keys, vals)) for vals in itertools.product(*(grid[k] for k in keys))]


def cfg_key(family: str, cfg: dict[str, Any]) -> str:
    return family + "(" + ",".join(f"{k}={v}" for k, v in cfg.items()) + ")"


D1_FAMILIES = ("B1_d1_donchian", "B2_d1_ema_trend", "B3_d1_rsi2", "B4_turn_of_month", "B6_d1_ibs")
BASE = {"value": "H1"}          # set by main(): "D1" runs the daily families on daily execution bars


def _family_job(symbol: str) -> tuple[str, dict[str, list[dict[str, Any]]]]:
    hist = lh.load(symbol, base=BASE["value"])
    res = {}
    for fam, (fn, _) in FAMILIES.items():
        if hist.base == "D1" and fam not in D1_FAMILIES:
            continue
        for cfg in configs(fam):
            key = cfg_key(fam, cfg)
            sigs = fn(hist, **cfg)
            for s in sigs:
                s.tag = key
            res[key] = lh.run(hist, sigs, COMMISSION_PRICE)
            res[key + "|x2"] = lh.run(hist, sigs, COMMISSION_PRICE, cost_multiplier=2.0)
    return symbol, res


def _set_base(value: str) -> None:
    BASE["value"] = value


def collect(job: Callable, symbols: tuple[str, ...]) -> dict[str, list[dict[str, Any]]]:
    pooled: dict[str, list] = defaultdict(list)
    with multiprocessing.Pool(4, initializer=_set_base, initargs=(BASE["value"],)) as pool:
        for symbol, res in pool.imap_unordered(job, symbols):
            print(f"  {symbol} done", flush=True)
            for k, v in res.items():
                pooled[k] += v
    for v in pooled.values():
        v.sort(key=lambda t: t["entry_utc"])
    return dict(pooled)


def neighbours(cfg: dict[str, Any], all_cfgs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in all_cfgs if c != cfg and sum(c[k] != cfg[k] for k in cfg) == 1]


def select(pooled: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Pre-registered protocol: train shortlist -> one validation choice per family -> test once."""
    report: dict[str, Any] = {}
    test_p: dict[str, float] = {}
    for fam in FAMILIES:
        if BASE["value"] == "D1" and fam not in D1_FAMILIES:
            continue
        cfgs = configs(fam)
        rows = {}
        for cfg in cfgs:
            k = cfg_key(fam, cfg)
            tr = pooled.get(k, [])
            rows[k] = {p: lh.stats(lh.in_window(tr, w)) for p, w in lh.PERIODS.items() if p != "test"}
        train_e = {k: (v["train"]["expectancy_r"] or -9) for k, v in rows.items()}
        short = []
        for cfg in cfgs:
            k = cfg_key(fam, cfg)
            nb = neighbours(cfg, cfgs)
            nb_pos = sum(train_e[cfg_key(fam, c)] > 0 for c in nb)
            if rows[k]["train"]["trades"] >= 60 and train_e[k] > 0 and (not nb or nb_pos >= len(nb) / 2):
                short.append(k)
        chosen = None
        cands = [(rows[k]["validation"]["expectancy_r"] or -9, k) for k in short if rows[k]["validation"]["trades"] >= 30]
        if cands:
            best_e, best_k = max(cands)
            if best_e > 0:
                chosen = best_k
        entry: dict[str, Any] = {"configs": rows, "shortlist": short, "chosen": chosen}
        if chosen:
            trades = pooled[chosen]
            x2 = pooled[chosen + "|x2"]
            dev = (lh.TRAIN[0], lh.VALID[1])
            entry["test"] = lh.stats(lh.in_window(trades, lh.TEST))
            entry["test_x2"] = lh.stats(lh.in_window(x2, lh.TEST))
            entry["dev_x2"] = lh.stats(lh.in_window(x2, dev))
            entry["full"] = lh.stats(lh.in_window(trades, lh.FULL))
            test_p[chosen] = entry["test"]["p_one_sided"]
        report[fam] = entry
    adj = lh.holm(test_p)
    for fam, entry in report.items():
        if entry.get("chosen"):
            entry["holm_p"] = adj[entry["chosen"]]
            entry["verdict"] = verdict(entry)
        else:
            entry["verdict"] = "REJECTED (train/validation)"
    return report


def _years_ok(s: dict[str, Any]) -> bool:
    pos, n = (int(x) for x in s["years_positive"].split("/"))
    return n > 0 and pos / n >= 0.6


def verdict(e: dict[str, Any]) -> str:
    t, tx2, dx2, full = e["test"], e["test_x2"], e["dev_x2"], e["full"]
    base = (t["expectancy_r"] or 0) > 0 and (tx2["expectancy_r"] or 0) > 0 and (dx2["expectancy_r"] or 0) > 0 and _years_ok(full)
    if base and t["ci95"][0] > 0 and e["holm_p"] < 0.05:
        return "CREDIBLE"
    if base:
        return "PROMISING"
    return "FAILED ON TEST"


def bank_report(pooled: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    out = {}
    for key in sorted(k for k in pooled if not k.endswith("|x2")):
        tr = pooled[key]
        out[key] = {"full": lh.stats(lh.in_window(tr, lh.FULL)),
                    **{p: lh.stats(lh.in_window(tr, w)) for p, w in lh.PERIODS.items()},
                    "full_x2": lh.stats(lh.in_window(pooled.get(key + "|x2", []), lh.FULL))}
    return out


def _brief(s: dict[str, Any]) -> str:
    if not s.get("trades"):
        return "n=0"
    return f"n={s['trades']} E={s['expectancy_r']:+.3f} CI=[{s['ci95'][0]:+.3f},{s['ci95'][1]:+.3f}] PF={s['profit_factor']} yrs+={s['years_positive']} cost={s['avg_cost_r']:.3f}"


def main(argv: list[str]) -> None:
    what = argv[0] if argv else "families"
    started = time.time()
    out_dir = lh.data_dir().parent / "t037"
    out_dir.mkdir(parents=True, exist_ok=True)
    if what == "bank":
        pooled = collect(_bank_job, lh.SYMBOLS)
        rep = bank_report(pooled)
        for k, v in rep.items():
            print(f"{k:34} full {_brief(v['full'])} | x2 E={v['full_x2'].get('expectancy_r')} | tr {v['train'].get('expectancy_r')} va {v['validation'].get('expectancy_r')} te {v['test'].get('expectancy_r')}")
    else:
        if what == "families-d1":
            BASE["value"] = "D1"
        pooled = collect(_family_job, tuple(s for s in lh.SYMBOLS if (lh.data_dir() / (f"{s}_D1.npz" if BASE["value"] == "D1" else f"{s}.npz")).exists()))
        rep = select(pooled)
        for fam, e in rep.items():
            print(f"== {fam}: {e['verdict']}  chosen={e.get('chosen')}")
            for k, v in e["configs"].items():
                print(f"   {k:48} train {_brief(v['train'])} | valid {_brief(v['validation'])}")
            if e.get("chosen"):
                print(f"   TEST {_brief(e['test'])} | test x2 E={e['test_x2']['expectancy_r']} dev x2 E={e['dev_x2']['expectancy_r']} holm={e['holm_p']}")
                print(f"   FULL {_brief(e['full'])} by year {e['full']['by_year']}")
    (out_dir / f"{what}.json").write_text(json.dumps(rep, indent=1, default=str))
    import pickle
    with open(out_dir / f"{what}_trades.pkl", "wb") as fh:
        pickle.dump(pooled, fh)
    print(f"done in {time.time() - started:.0f}s -> {out_dir}")


if __name__ == "__main__":
    main(sys.argv[1:])
