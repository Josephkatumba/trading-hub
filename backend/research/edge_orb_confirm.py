"""orb_v2 independent confirmation on sealed pre-2022 M15 index history (cTrader export), ONCE.

    python -m research.edge_orb_confirm --smoke [--id H-O1a]   code paths on the already-spent MT5 cache (2025), counts only
    python -m research.edge_orb_confirm --id H-O1a              the single real run (bars read only through sealed.open_bars)

Implements the pre-registered spec exactly:
  * signal: strategy_bank.upgrades.orb_v2 unchanged, Strategy Bank gates (engine.confirm), entry at the next M15 open
    (BUY at the ask), stop = range midpoint, 2R target, exit at the session close (the rule's max_bars);
  * resolution: research.simulate.simulate on M15 (gap-at-open exits, stop slippage 0.5 x spread, commission,
    financing). No M1 exists before 2022, so a bar touching stop and target counts as a STOP (AMBIGUOUS -> stop R);
  * costs: bar spread = max(recorded, live spread floor); recorded spread is 0 in cTrader trendbars; stress at 2x;
  * one position per symbol at a time; trades at or after 2022-01-01 are impossible (bars dropped at import);
  * comparator: 1,000 draws of random entries at the same session minutes on a random session day of the same
    month and symbol, same direction (keeps the LONG/SHORT mix per month), the symbol's median stop distance
    (relative to price), 2R target, session-close exit;
  * criteria: one-sided weekly-block bootstrap p < 0.05 (family size 1), > 0 at 2x costs, above comparator p95,
    positive in >= 2 of 3 equal chronological thirds, positive on >= 2 of 3 indices, >= 300 trades (else INCONCLUSIVE).
"""
from __future__ import annotations

import bisect
import random
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from research.edge_baseline import _write
from signal_intel import costs as cost_model, h1sim, registry, stats, validation as v

UTC = timezone.utc
DATASET = "ctrader-pre2022-m15"
SYMBOLS = ("NAS100", "US500", "GER40")
START, END = datetime(2016, 1, 1, tzinfo=UTC).timestamp(), datetime(2022, 1, 1, tzinfo=UTC).timestamp()
ALPHA = 0.05
DRAWS = 1000


class Hist:
    """The minimum research.simulate needs: M15 bars, no M1 (ties resolve as stops), symbol meta for financing."""

    def __init__(self, symbol: str, m15: list[dict[str, Any]], meta: dict[str, Any]) -> None:
        self.symbol, self.meta = symbol, meta
        self.full = {"M15": m15}
        self.m1_utc: list[float] = []


def floored(bars: list[dict[str, Any]], floor: float) -> list[dict[str, Any]]:
    return [{**b, "spread": max(float(b.get("spread") or 0.0), floor)} for b in bars]


def thirds(start: float, end: float) -> dict[str, tuple[float, float]]:
    step = (end - start) / 3
    return {f"T{k + 1}": (start + k * step, start + (k + 1) * step) for k in range(3)}


def signals_for(sym: str, m15: list[dict[str, Any]], h1: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    from strategy_bank import engine, rules, upgrades
    spec = upgrades.BY_KEY["orb_v2"]
    ctx = rules.Ctx(sym, {"M15": m15, "H1": h1, "H4": h1sim.resample(h1, 14400), "D1": h1sim.resample(h1, 86400)})
    utc = [b["utc"] for b in m15]
    out = []
    for i in range(400, len(m15)):
        close_t = ctx.close_utc("M15", i)
        if close_t < start or close_t >= end:
            continue
        d = spec["decide"](ctx, i)
        if d is None:
            continue
        j = bisect.bisect_left(utc, close_t)
        if j >= len(m15) or utc[j] - close_t > 3 * 86400:
            continue
        bid, spread = m15[j]["open"], m15[j]["spread"]
        quote = {"bid": bid, "ask": bid + spread, "tick_age_seconds": 0.0, "basis": "historical next-bar open"}
        sig, _reason = engine.confirm(spec, d, ctx, i, quote, close_t, check_freshness=False)
        if sig is None:
            continue
        out.append({"index": j, "utc": m15[j]["utc"], "symbol": sym, "strategy_id": "orb_v2", "direction": sig["direction"],
                    "entry": sig["entry"], "stop_loss": sig["stop_loss"], "take_profit": sig["take_profit"],
                    "max_bars": d.max_bars or 5 * 96})
    return out


def simulate_all(signals: list[dict[str, Any]], hist: Hist, mult: float = 1.0) -> list[dict[str, Any]]:
    from research.simulate import simulate
    busy, trades = -1, []
    for s in signals:
        if s["index"] <= busy:
            continue
        r = simulate(s, hist, max_bars=s["max_bars"], cost_multiplier=mult)
        if r.get("r") is None:
            continue
        busy = r.get("exit_index", s["index"])
        trades.append({**s, "r": r["r"], "outcome": r["outcome"], "risk": r.get("risk")})
    return trades


def comparator(trades: list[dict[str, Any]], hist: Hist, draws: int = DRAWS, seed: int = 11) -> list[float]:
    """Mean R of each draw (one random twin per real trade)."""
    from research.simulate import simulate
    m15 = hist.full["M15"]
    by_utc = {b["utc"]: k for k, b in enumerate(m15)}
    days_by_month: dict[str, list[float]] = defaultdict(list)       # midnight-UTC days with bars, by YYYY-MM
    for b in m15:
        day = b["utc"] - b["utc"] % 86400
        key = datetime.fromtimestamp(day, UTC).strftime("%Y-%m")
        if not days_by_month[key] or days_by_month[key][-1] != day:
            days_by_month[key].append(day)
    rel_stop = statistics.median(abs(t["entry"] - t["stop_loss"]) / t["entry"] for t in trades)
    rng = random.Random(seed)
    means = []
    for _ in range(draws):
        rs = []
        for t in trades:
            offset = t["utc"] % 86400                                    # same UTC minute of day as the real entry
            month = datetime.fromtimestamp(t["utc"], UTC).strftime("%Y-%m")
            for _try in range(20):
                k = by_utc.get(rng.choice(days_by_month[month]) + offset)
                if k is not None:
                    break
            else:
                continue
            long = t["direction"] == "LONG"
            entry = m15[k]["open"] + (m15[k]["spread"] if long else 0.0)
            risk = rel_stop * entry
            sl, tp = (entry - risk, entry + 2 * risk) if long else (entry + risk, entry - 2 * risk)
            r = simulate({"index": k, "direction": t["direction"], "entry": entry, "stop_loss": sl, "take_profit": tp},
                         hist, max_bars=t["max_bars"])
            if r.get("r") is not None:
                rs.append(r["r"])
        means.append(sum(rs) / len(rs) if rs else 0.0)
    return means


def run(bars_for, start: float, end: float) -> dict[str, Any]:
    floors = cost_model.live_spread_floors()
    trades, x2, comp_means, n_by = [], [], [], []
    for sym in SYMBOLS:
        m15_raw, h1_raw, meta = bars_for(sym)
        if not m15_raw or not h1_raw:
            continue
        m15 = floored(m15_raw, floors.get(sym, 0.0))
        h1 = floored(h1_raw, floors.get(sym, 0.0))
        hist = Hist(sym, m15, meta)
        sigs = signals_for(sym, m15, h1, start, end)
        t1 = simulate_all(sigs, hist)
        trades += t1
        x2 += simulate_all(sigs, hist, 2.0)
        if t1:
            comp_means.append(comparator(t1, hist))
            n_by.append(len(t1))
    trades.sort(key=lambda t: t["utc"])
    s = stats.summarize(trades, v.months(start, end))
    pooled = []
    if comp_means:
        total = sum(n_by)
        pooled = sorted(sum(n * c[j] for n, c in zip(n_by, comp_means)) / total for j in range(min(len(c) for c in comp_means)))
    return {"summary": s, "costs_x2": stats.compact(stats.summarize(x2, bootstrap=False)),
            "by_third": {k: stats.compact(stats.summarize(v.window(trades, a, b), bootstrap=False)) for k, (a, b) in thirds(start, end).items()},
            "by_symbol": {sym: stats.compact(stats.summarize([t for t in trades if t["symbol"] == sym], bootstrap=False)) for sym in SYMBOLS},
            "by_direction": {d: stats.compact(stats.summarize([t for t in trades if t["direction"] == d], bootstrap=False)) for d in ("LONG", "SHORT")},
            "ambiguous_as_stop": sum(t["outcome"] == "AMBIGUOUS" for t in trades),
            "comparator": {"p95": round(pooled[int(0.95 * (len(pooled) - 1))], 4) if pooled else None,
                           "mean": round(statistics.fmean(pooled), 4) if pooled else None, "draws": len(pooled)}}


def verdict(r: dict[str, Any]) -> tuple[str, list[str]]:
    s = r["summary"]
    p = s.get("p_le_0_block")
    exp = s.get("expectancy_r") or 0
    checks = {"net expectancy > 0, block p < 0.05": exp > 0 and p is not None and p < ALPHA,
              "expectancy > 0 at 2x costs": (r["costs_x2"].get("expectancy_r") or 0) > 0,
              "above comparator p95": exp > (r["comparator"]["p95"] if r["comparator"]["p95"] is not None else 9),
              ">= 2 of 3 thirds positive": sum((x.get("expectancy_r") or 0) > 0 for x in r["by_third"].values()) >= 2,
              ">= 2 of 3 indices positive": sum((x.get("expectancy_r") or 0) > 0 for x in r["by_symbol"].values()) >= 2,
              ">= 300 trades": s.get("trades", 0) >= 300}
    failed = [k for k, ok in checks.items() if not ok]
    if s.get("trades", 0) < 300:
        return "INCONCLUSIVE", failed
    return ("PROMISING" if not failed else "REJECTED"), failed


def _arg(name: str, default: str) -> str:
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def main() -> None:
    hid = _arg("--id", "H-O1a")
    if "--smoke" in sys.argv:
        from research import history
        a, b = datetime(2025, 3, 1, tzinfo=UTC).timestamp(), datetime(2025, 6, 1, tzinfo=UTC).timestamp()
        r = run(lambda sym: ([x for x in history.load(sym, "M15") if x["utc"] < b], [x for x in history.load(sym, "H1") if x["utc"] < b],
                             h1sim.symbol_meta(sym)), a, b)
        print("smoke", r["summary"].get("trades"), {k: x["trades"] for k, x in r["by_symbol"].items()}, r["comparator"]["draws"],
              "ambiguous", r["ambiguous_as_stop"])
        return
    import json
    from pathlib import Path
    from signal_intel import sealed
    started = time.time()
    reg = registry.Registry()
    spec = registry.load_spec(hid)
    vault = sealed.SealedStore(registry=reg)
    info = vault.dataset(DATASET)
    if not info:
        raise SystemExit(f"{DATASET} is not sealed yet")
    state = reg.state(hid) or {}
    if state.get("status") != "running":
        reg.start(spec, "research.edge_orb_confirm, single pre-registered run")
    metas = {s: (x.get("meta") or {}) for s, x in json.loads((Path(info["folder"]) / "manifest.json").read_text(encoding="utf-8"))["symbols"].items()}
    r = run(lambda sym: (vault.open_bars(DATASET, sym, "M15", spec), vault.open_bars(DATASET, sym, "H1", spec), metas.get(sym) or {}),
            START, END)
    r["verdict"], r["failed"] = verdict(r)
    report = {"generated_at": datetime.now(UTC).isoformat(), "hypothesis": hid, "family": spec.get("holm_family"), "dataset": DATASET,
              **r, "seconds": round(time.time() - started)}
    path = _write(f"orb-confirm-{datetime.now(UTC).date().isoformat()}.json", report, False)
    s = r["summary"]
    reg.verdict(spec, r["verdict"], path.name, 1,
                f"{s.get('trades')} trades, {s.get('expectancy_r')}R (block CI {s.get('ci95_block')}, p {s.get('p_le_0_block')}). "
                f"Failed: {', '.join(r['failed']) or 'none'}.")
    print(hid, r["verdict"], r["failed"], stats.compact(s))


if __name__ == "__main__":
    main()
