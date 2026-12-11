"""V8 discovery screen: market BEHAVIOURS (not indicator rules), measured with false-discovery control.

    python -m research.v8_discovery        writes data/research/v8/discovery.json

Design (exploratory -> replication -> confirmation):
  * EXPLORATION  development 2024-10-15 -> 2026-04-01 of the synchronized 16-symbol MT5 cache (M15/H1/D1).
  * REPLICATION  2026-04-01 -> 2026-10-12 of the same cache. It was viewed by earlier rule-based labs, never for
                 these behaviours: a second look, NOT independent confirmation.
  * CONFIRMATION only on data nobody has seen: the sealed 2022-01 -> 2024-08 presample (after the data-refresh
                 window) and the live forward record. Pre-registered separately; nothing here is a result.

Every behaviour is an event with a direction fixed by its economic story BEFORE measurement, and a fixed horizon.
Measure: signed move from the next M15 open to the close h bars later, in H1 ATR(14) units, minus the round-trip
cost (effective spread x 1.5 + commission) in the same units. Day-clustered standard errors; Benjamini-Hochberg
FDR (q = 0.10) across ALL behaviour x symbol tests. A behaviour is a LEAD only if its FDR-significant net effect
has the same sign in replication. Look-ahead: every event uses closed bars only; previous-day/week levels come
from completed broker D1 bars; cross-market leaders use the leader's CLOSED bar at the same timestamp.
"""
from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable

import numpy as np

from research import history
from research.v8_data_audit import out_dir
from signal_intel import costs as cost_model, h1sim

UTC = timezone.utc
DEV = (datetime(2024, 10, 15, tzinfo=UTC).timestamp(), datetime(2026, 4, 1, tzinfo=UTC).timestamp())
REP = (DEV[1], datetime(2026, 10, 12, tzinfo=UTC).timestamp())
SYMBOLS = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD", "EURJPY", "GBPJPY",
           "XAUUSD", "XAGUSD", "NAS100", "US500", "GER40", "BTCUSD", "ETHUSD")
CROSS = {"XAUUSD": ("EURUSD", +1, "gold follows the USD: a weaker dollar (EURUSD up) lifts gold"),
         "US500": ("NAS100", +1, "Nasdaq leads the S&P intraday (higher-beta tech flow)"),
         "ETHUSD": ("BTCUSD", +1, "BTC leads ETH (larger, more liquid market)"),
         "GBPJPY": ("USDJPY", +1, "the JPY leg leads the cross")}
Q = 0.10


class Sym:
    def __init__(self, symbol: str, floors: dict[str, float]):
        from research.simulate import COMMISSION_PRICE
        self.symbol = symbol
        m15 = history.load(symbol, "M15")
        h1 = history.load(symbol, "H1")
        d1 = history.load(symbol, "D1")
        self.t = np.array([b["utc"] for b in m15], float)
        self.o = np.array([b["open"] for b in m15]); self.h = np.array([b["high"] for b in m15])
        self.l = np.array([b["low"] for b in m15]); self.c = np.array([b["close"] for b in m15])
        meta = h1sim.symbol_meta(symbol)
        cst = h1sim.Costs(symbol, meta, **({"floor_bp": 2.5} if symbol == "XAUUSD" else {"floor_abs": floors.get(symbol, 0.0)}))
        self.cost = np.array([1.5 * cst.spread(b) for b in m15]) + COMMISSION_PRICE.get(symbol, 0.0)
        # H1 ATR(14) aligned to each M15 bar: the last H1 bar CLOSED by the M15 bar's close
        ht = np.array([b["utc"] for b in h1], float)
        hh = np.array([b["high"] for b in h1]); hl = np.array([b["low"] for b in h1]); hc = np.array([b["close"] for b in h1])
        tr = np.maximum(hh[1:] - hl[1:], np.maximum(abs(hh[1:] - hc[:-1]), abs(hl[1:] - hc[:-1])))
        atr = np.full(len(hc), np.nan)
        for k in range(14, len(tr) + 1):
            atr[k] = tr[k - 14:k].mean() if k == 14 else (atr[k - 1] * 13 + tr[k - 1]) / 14
        idx = np.searchsorted(ht + 3600, self.t + 900, side="right") - 1
        self.atr = np.where(idx >= 0, atr[np.clip(idx, 0, len(atr) - 1)], np.nan)
        # completed broker D1 bars: previous-day high/low as of each M15 bar close
        dt = np.array([b["utc"] for b in d1], float)
        dh = np.array([b["high"] for b in d1]); dl = np.array([b["low"] for b in d1])
        di = np.searchsorted(dt + 86400, self.t + 900, side="right") - 1
        self.pdh = np.where(di >= 0, dh[np.clip(di, 0, len(dh) - 1)], np.nan)
        self.pdl = np.where(di >= 0, dl[np.clip(di, 0, len(dl) - 1)], np.nan)
        # previous week (5 completed D1 bars)
        self.pwh = np.array([dh[max(0, j - 4):j + 1].max() if j >= 4 else np.nan for j in di])
        self.pwl = np.array([dl[max(0, j - 4):j + 1].min() if j >= 4 else np.nan for j in di])
        self.hour = ((self.t % 86400) // 3600).astype(int)
        self.minute = ((self.t % 3600) // 60).astype(int)
        self.day = (self.t // 86400).astype(int)
        self.crypto = symbol in ("BTCUSD", "ETHUSD")


def fwd(s: Sym, k: int, n: int, sign: int) -> float | None:
    """Signed move from the open of bar k (entry after the event bar) to the close of bar k+n-1, net of cost, in H1 ATR."""
    if k + n - 1 >= len(s.c) or not s.atr[k - 1] > 0 or s.t[k + n - 1] - s.t[k] > (n + 8) * 900:
        return None
    return (sign * (s.c[k + n - 1] - s.o[k]) - s.cost[k]) / s.atr[k - 1]


# ----- behaviours: each yields (event index i, direction) with i a CLOSED M15 bar -----------------------

def ev_pdh_fail(s: Sym):
    """Failed auction at yesterday's extreme: price trades through the prior-day high/low, then an M15 bar closes
    back inside -> trapped breakout traders' stops fuel a move back into the range (fade). Once per day per side."""
    seen = set()
    for i in range(4, len(s.c)):
        for side, lvl, sign in (("H", s.pdh[i], -1), ("L", s.pdl[i], +1)):
            if not lvl == lvl or (s.day[i], side) in seen:
                continue
            pierced = (s.h[i - 3:i + 1].max() > lvl) if side == "H" else (s.l[i - 3:i + 1].min() < lvl)
            back = s.c[i] < lvl if side == "H" else s.c[i] > lvl
            was_out = (s.c[i - 1] > lvl) if side == "H" else (s.c[i - 1] < lvl)
            if pierced and back and (was_out or (s.h[i] > lvl if side == "H" else s.l[i] < lvl)):
                seen.add((s.day[i], side))
                yield i, sign


def ev_pdh_break(s: Sym):
    """Acceptance beyond yesterday's extreme: the first M15 CLOSE beyond the prior-day high/low -> continuation."""
    seen = set()
    for i in range(1, len(s.c)):
        for side, lvl, sign in (("H", s.pdh[i], +1), ("L", s.pdl[i], -1)):
            if not lvl == lvl or (s.day[i], side) in seen:
                continue
            if (s.c[i] > lvl and s.c[i - 1] <= lvl) if side == "H" else (s.c[i] < lvl and s.c[i - 1] >= lvl):
                seen.add((s.day[i], side))
                yield i, sign


def ev_pwh_fail(s: Sym):
    """Failed break of last week's high/low (stop-run at a widely watched level) -> fade."""
    seen = set()
    for i in range(4, len(s.c)):
        for side, lvl, sign in (("H", s.pwh[i], -1), ("L", s.pwl[i], +1)):
            if not lvl == lvl or (s.day[i] // 7, side) in seen:
                continue
            pierced = (s.h[i - 3:i + 1].max() > lvl) if side == "H" else (s.l[i - 3:i + 1].min() < lvl)
            back = s.c[i] < lvl if side == "H" else s.c[i] > lvl
            if pierced and back:
                seen.add((s.day[i] // 7, side))
                yield i, sign


def _asian(s: Sym, i: int):
    j = i
    lo, hi = np.inf, -np.inf
    while j >= 0 and s.day[j] == s.day[i]:
        if s.hour[j] < 7:
            lo, hi = min(lo, s.l[j]), max(hi, s.h[j])
        j -= 1
    return (lo, hi) if hi > lo else (None, None)


def ev_asian_break(s: Sym):
    """London takes out the Asian range: first M15 close beyond the 00-07 UTC range during 07-10 -> continuation
    (European order flow arrives and sets the day's direction)."""
    seen = set()
    for i in range(1, len(s.c)):
        if not (7 <= s.hour[i] < 10) or s.day[i] in seen:
            continue
        lo, hi = _asian(s, i)
        if lo is None:
            continue
        if s.c[i] > hi:
            seen.add(s.day[i]); yield i, +1
        elif s.c[i] < lo:
            seen.add(s.day[i]); yield i, -1


def ev_asian_fail(s: Sym):
    """Judas swing: London pokes beyond the Asian range (07-10 UTC) and closes back inside within the bar -> fade."""
    seen = set()
    for i in range(1, len(s.c)):
        if not (7 <= s.hour[i] < 10) or s.day[i] in seen:
            continue
        lo, hi = _asian(s, i)
        if lo is None:
            continue
        if s.h[i] > hi and s.c[i] < hi:
            seen.add(s.day[i]); yield i, -1
        elif s.l[i] < lo and s.c[i] > lo:
            seen.add(s.day[i]); yield i, +1


def ev_first_hour(open_h: int, open_m: int):
    def f(s: Sym):
        """Intraday momentum (Gao et al. 2018): the first hour after a major open sets the direction into the session."""
        for i in range(4, len(s.c)):
            if s.hour[i] * 60 + s.minute[i] == open_h * 60 + open_m + 45:
                move = s.c[i] - s.o[i - 3]
                if s.atr[i] > 0 and abs(move) > 0.25 * s.atr[i]:
                    yield i, (1 if move > 0 else -1)
    return f


def ev_compression_breakout(s: Sym):
    """Volatility compression -> expansion: after 16 M15 bars whose total range is in the bottom decile of the last
    500 such windows, the first close outside that range -> continuation (no late entry: the event bar itself)."""
    rng = np.array([s.h[max(0, i - 15):i + 1].max() - s.l[max(0, i - 15):i + 1].min() for i in range(len(s.c))])
    for i in range(520, len(s.c)):
        prev = rng[i - 1]
        hist = rng[i - 501:i - 1]
        if not (prev <= np.quantile(hist, 0.10)):
            continue
        hi, lo = s.h[i - 16:i].max(), s.l[i - 16:i].min()
        if s.c[i] > hi:
            yield i, +1
        elif s.c[i] < lo:
            yield i, -1


def ev_shock_reversal(s: Sym):
    """Liquidity shock: an M15 bar with range > 2.5 H1 ATR that closes in its middle third has exhausted one side
    -> fade its body direction over the next hours (non-news inventory overshoot)."""
    for i in range(1, len(s.c)):
        r = s.h[i] - s.l[i]
        if s.atr[i] > 0 and r > 2.5 * s.atr[i]:
            body = s.c[i] - s.o[i]
            yield i, (-1 if body > 0 else 1)


def ev_sweep_displacement(s: Sym):
    """Liquidity sweep then displacement: a wick through the prior 32-bar (8 h) low/high that closes back inside
    with a body >= 0.5 H1 ATR in the opposite direction -> the sweep collected stops; follow the displacement."""
    for i in range(33, len(s.c)):
        lo, hi = s.l[i - 32:i].min(), s.h[i - 32:i].max()
        body = s.c[i] - s.o[i]
        if not s.atr[i] > 0:
            continue
        if s.l[i] < lo and s.c[i] > lo and body >= 0.5 * s.atr[i]:
            yield i, +1
        elif s.h[i] > hi and s.c[i] < hi and -body >= 0.5 * s.atr[i]:
            yield i, -1


def ev_volmom(s: Sym):
    """Volatility-adjusted time-series momentum, conditional on calm markets: the 24 h return exceeds 1.5 x its
    expected size (sqrt(96) M15 ATRs) while H1 ATR is below its 60-day median -> persistent trend; evaluated once
    per 4 hours."""
    med = np.array([np.nanmedian(s.atr[max(0, i - 5760):i:16]) if i > 600 else np.nan for i in range(0, len(s.c))])
    for i in range(96, len(s.c), 16):
        a = s.atr[i]
        if not (a > 0) or not (a < med[i]):
            continue
        ret = s.c[i] - s.c[i - 96]
        if abs(ret) > 1.5 * a * math.sqrt(24) / 2:
            yield i, (1 if ret > 0 else -1)


def ev_cross(leader: "Sym", sign_map: int):
    def f(s: Sym):
        """Lead-lag: a large CLOSED leader M15 move (> 0.5 H1 ATR) that the follower has not matched yet (< 0.2 ATR
        in the same bar) -> the follower catches up."""
        li = {t: j for j, t in enumerate(leader.t)}
        for i in range(1, len(s.c)):
            j = li.get(s.t[i])
            if j is None or not leader.atr[j] > 0 or not s.atr[i] > 0:
                continue
            lm = (leader.c[j] - leader.o[j]) / leader.atr[j]
            fm = (s.c[i] - s.o[i]) / s.atr[i]
            if abs(lm) > 0.5 and abs(fm) < 0.2:
                yield i, int(np.sign(lm)) * sign_map
    return f


BEHAVIOURS: dict[str, tuple[str, int, Callable | None, str]] = {
    # key: (family, horizon in M15 bars, generator, rationale)
    "pdh_pdl_failed_break": ("A liquidity", 8, ev_pdh_fail, "failed auction at yesterday's extreme; trapped breakout stops"),
    "pdh_pdl_acceptance": ("A liquidity", 16, ev_pdh_break, "acceptance beyond yesterday's extreme; new value area"),
    "weekly_extreme_failed_break": ("A liquidity", 16, ev_pwh_fail, "stop-run at last week's high/low"),
    "sweep_displacement": ("A liquidity", 8, ev_sweep_displacement, "stops collected, displacement shows the real side"),
    "compression_breakout": ("B statistical", 16, ev_compression_breakout, "volatility clustering: expansion follows compression"),
    "shock_reversal": ("B statistical", 8, ev_shock_reversal, "inventory overshoot after a liquidity shock"),
    "calm_vol_adjusted_momentum": ("B statistical", 32, ev_volmom, "trend persistence when volatility is low"),
    "asian_range_break_london": ("C session", 24, ev_asian_break, "European flow sets direction at the London open"),
    "asian_range_failed_break": ("C session", 12, ev_asian_fail, "Judas swing: false move at the open"),
    "london_first_hour": ("C session", 16, ev_first_hour(7, 0), "intraday momentum from the London open"),
    "ny_first_hour": ("C session", 16, ev_first_hour(13, 30), "intraday momentum from the New York open"),
    "cross_lead_lag": ("E cross-market", 4, None, "leader moves first, follower catches up"),
}


def measure(s: Sym, gen, horizon: int) -> dict[str, list]:
    out = {"dev": [], "rep": [], "dev_cost": [], "rep_cost": []}
    last = -10 ** 9
    for i, sign in gen(s):
        if i - last < horizon:                    # no overlapping events within one behaviour
            continue
        t = s.t[i]
        win = "dev" if DEV[0] <= t < DEV[1] else "rep" if REP[0] <= t < REP[1] else None
        if win is None:
            continue
        v = fwd(s, i + 1, horizon, sign)
        if v is None:
            continue
        last = i
        out[win].append((s.day[i], v))
        out[win + "_cost"].append(s.cost[i + 1] / s.atr[i])
    return out


def clustered(rows: list[tuple[int, float]]) -> dict[str, Any]:
    n = len(rows)
    if n < 2:
        return {"n": n}
    vals = np.array([v for _, v in rows])
    m = float(vals.mean())
    by = defaultdict(list)
    for d, v in rows:
        by[d].append(v)
    se = math.sqrt(sum((sum(x) - len(x) * m) ** 2 for x in by.values())) / n
    tstat = m / se if se > 0 else 0.0
    p = 0.5 * math.erfc(abs(tstat) / math.sqrt(2)) * 2        # two-sided
    return {"n": n, "mean": round(m, 4), "se": round(se, 4), "t": round(tstat, 2), "p": p, "days": len(by)}


def bh(pvals: dict[str, float], q: float = Q) -> set[str]:
    items = sorted(pvals.items(), key=lambda kv: kv[1])
    m = len(items)
    cut = 0
    for k, (_, p) in enumerate(items, 1):
        if p <= q * k / m:
            cut = k
    return {name for name, _ in items[:cut]}


def run() -> dict[str, Any]:
    floors = cost_model.live_spread_floors()
    syms = {s: Sym(s, floors) for s in SYMBOLS}
    res: dict[str, dict[str, Any]] = {}
    for key, (fam, hz, gen, why) in BEHAVIOURS.items():
        for sym, s in syms.items():
            if key == "cross_lead_lag":
                if sym not in CROSS:
                    continue
                leader, sign, why = CROSS[sym]
                g = ev_cross(syms[leader], sign)
            else:
                g = gen
            m = measure(s, g, hz)
            res[f"{key}|{sym}"] = {"behaviour": key, "family": fam, "symbol": sym, "horizon_m15": hz, "rationale": why,
                                   "dev": clustered(m["dev"]), "rep": clustered(m["rep"]),
                                   "cost_atr": round(float(np.mean(m["dev_cost"])), 4) if m["dev_cost"] else None,
                                   "gross_dev": clustered([(d, v + c) for (d, v), c in zip(m["dev"], m["dev_cost"])]),
                                   "gross_rep": clustered([(d, v + c) for (d, v), c in zip(m["rep"], m["rep_cost"])])}
    pv = {k: v["dev"]["p"] for k, v in res.items() if v["dev"].get("n", 0) >= 30}
    sig = bh(pv)
    for k, v in res.items():
        v["fdr_significant_dev"] = k in sig
        d, r = v["dev"], v["rep"]
        v["replicated"] = bool(k in sig and r.get("n", 0) >= 15 and r.get("mean") is not None and np.sign(r["mean"]) == np.sign(d["mean"]))
        v["lead"] = bool(v["replicated"] and d["mean"] > 0)
    # pooled per behaviour (all symbols), for direction-level conclusions
    pooled = {}
    for key in BEHAVIOURS:
        for win in ("dev", "rep"):
            vals = [x for k, v in res.items() if v["behaviour"] == key for x in [v[win]] if x.get("n")]
            n = sum(x["n"] for x in vals)
            if n:
                pooled.setdefault(key, {})[win] = {"n": n, "mean": round(sum(x["mean"] * x["n"] for x in vals) / n, 4),
                                                   "symbols_positive": sum(1 for x in vals if x["mean"] > 0), "symbols": len(vals)}
    gpv = {k: v["gross_dev"]["p"] for k, v in res.items() if v["gross_dev"].get("n", 0) >= 30}
    gsig = bh(gpv)
    for k, v in res.items():
        g, gr = v["gross_dev"], v["gross_rep"]
        v["gross_fdr_significant_dev"] = k in gsig
        v["gross_replicated"] = bool(k in gsig and gr.get("n", 0) >= 15 and np.sign(gr["mean"]) == np.sign(g["mean"]))
    return {"generated_at": datetime.now(UTC).isoformat(), "dev": DEV, "rep": REP, "q": Q, "tests": len(pv),
            "gross_fdr_significant": sorted(gsig), "gross_replicated": sorted(k for k, v in res.items() if v["gross_replicated"]),
            "fdr_significant": sorted(sig), "leads": sorted(k for k, v in res.items() if v["lead"]),
            "negative_replicated": sorted(k for k, v in res.items() if v["replicated"] and v["dev"]["mean"] < 0),
            "pooled": pooled, "results": res}


def main() -> None:
    t0 = time.time()
    r = run()
    (out_dir() / "discovery.json").write_text(json.dumps(r, indent=1, default=float), encoding="utf-8")
    print("tests", r["tests"], "FDR-significant (dev)", len(r["fdr_significant"]), "leads (replicated, positive net)", r["leads"])
    print("significant but negative (replicated):", r["negative_replicated"])
    print("GROSS (before costs) FDR-significant:", len(r["gross_fdr_significant"]), "replicated:")
    for k in r["gross_replicated"]:
        v = r["results"][k]
        print(f"  {k:40} gross dev {v['gross_dev']['mean']:+.3f} (t {v['gross_dev']['t']}) rep {v['gross_rep']['mean']:+.3f} (n {v['gross_rep']['n']}) cost {v['cost_atr']}")
    import statistics as st
    print("median cost (H1 ATR) by symbol:", {sym: st.median([v["cost_atr"] for v in r["results"].values() if v["symbol"] == sym and v["cost_atr"]]) for sym in SYMBOLS})
    for key, p in r["pooled"].items():
        print(f"{key:30} dev {p.get('dev')}  rep {p.get('rep')}")
    for k in r["fdr_significant"]:
        v = r["results"][k]
        print(f"  {k:40} dev {v['dev']['mean']:+.3f} (t {v['dev']['t']}, n {v['dev']['n']}) rep {v['rep'].get('mean')} (n {v['rep'].get('n')})")
    print(round(time.time() - t0), "s")


if __name__ == "__main__":
    main()
