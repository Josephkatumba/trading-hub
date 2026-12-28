"""V8 data audit: coverage, structure and integrity of every local bar dataset, and what is missing.

    python -m research.v8_data_audit       writes data/research/v8/data_audit.json, prints the coverage matrix

Read-only. Checks: missing candles (gaps by type), duplicates, out-of-order and misaligned timestamps,
impossible OHLC, abnormal jumps and ranges, flat bars, spread coverage, spikes and negatives, weekend bars,
hour coverage (session alignment), and cross-timeframe consistency (M1 -> M15, M15 -> H1).
Nothing is repaired, filled or downloaded.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from signal_intel import data_quality as dq
from storage_config import data_directory

PRIORITY = ("XAUUSD", "BTCUSD", "ETHUSD", "NAS100", "US500", "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD")
NEEDS = {"M1": 3 * 365, "M15": 5 * 365, "H1": 8 * 365}       # days of history a confirmatory test needs (rule of thumb)


def out_dir() -> Path:
    p = data_directory() / "research" / "v8"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _span_days(rep: dict[str, Any]) -> float:
    if not rep.get("first"):
        return 0.0
    a = datetime.fromisoformat(rep["first"]).timestamp()
    b = datetime.fromisoformat(rep["last"]).timestamp()
    return (b - a) / 86400


def run() -> dict[str, Any]:
    now = time.time()
    cache = data_directory() / "research" / "bars"
    sets: dict[str, dict[str, Any]] = {}
    loaded: dict[tuple[str, str, str], list] = {}
    for path in sorted(cache.glob("*_*.json.gz")):
        sym, tf = path.name[:-len(".json.gz")].rsplit("_", 1)
        if tf not in dq.TF_SECONDS:
            continue
        bars = dq.load_bars(path)
        loaded[("cache", sym, tf)] = bars
        sets[f"cache/{sym}_{tf}"] = {"source": "MT5 IC Markets demo cache", "symbol": sym, "timeframe": tf,
                                     **dq.audit_bars(bars, tf, now), "integrity": dq.integrity(bars, tf, sym)}
    for rel in dq.EXTRA_CACHES:
        for path in sorted((data_directory() / rel).glob("*_*.csv.gz")):
            sym, tf = path.name[:-len(".csv.gz")].rsplit("_", 1)
            if tf not in dq.TF_SECONDS or tf == "D1":
                continue
            bars = dq.load_csv_bars(path)
            loaded[(rel, sym, tf)] = bars
            sets[f"{rel}/{sym}_{tf}"] = {"source": f"MT5 export ({rel})", "symbol": sym, "timeframe": tf,
                                         **dq.audit_bars(bars, tf, now), "integrity": dq.integrity(bars, tf, sym)}
    cross = {}
    for (src, sym, tf), bars in loaded.items():
        if src != "cache":
            continue
        for lower, higher in (("M1", "M15"), ("M15", "H1")):
            if tf == higher and ("cache", sym, lower) in loaded:
                h = bars
                med = sorted(b["close"] for b in h)[len(h) // 2] if h else 1
                cross[f"{sym} {lower}->{higher}"] = dq.cross_timeframe(loaded[("cache", sym, lower)], h, higher, tol=med * 2e-4)
    coverage = {}
    for sym in PRIORITY:
        row = {}
        for tf in ("M1", "M15", "H1"):
            best = max((v for v in sets.values() if v["symbol"] == sym and v["timeframe"] == tf),
                       key=lambda v: _span_days(v), default=None)
            if best is None:
                row[tf] = {"days": 0, "status": "MISSING"}
                continue
            days = _span_days(best)
            row[tf] = {"days": round(days), "first": best["first"][:10], "last": best["last"][:10],
                       "spread_share": best["integrity"].get("spread_recorded_share"),
                       "status": "OK" if days >= NEEDS[tf] else "SHORT"}
        coverage[sym] = row
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "datasets": sets, "cross_timeframe": cross,
              "coverage": coverage, "needs_days": NEEDS}
    (out_dir() / "data_audit.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return report


def main() -> None:
    r = run()
    print(f"{'symbol':8} " + " ".join(f"{tf:>34}" for tf in ("M1", "M15", "H1")))
    for sym, row in r["coverage"].items():
        print(f"{sym:8} " + " ".join(f"{(c['status'] + ' ' + str(c['days']) + 'd ' + c.get('first', '') + ' sp=' + str(c.get('spread_share'))):>34}" for c in row.values()))
    issues = {k: {x: v["integrity"][x] for x in ("abnormal_jumps", "spread_spikes", "weekend_bars", "misaligned_timestamps", "flat_share")}
              | {"dup": v.get("duplicates"), "ooo": v.get("out_of_order"), "bad_ohlc": v.get("bad_ohlc"), "long_gaps": (v.get("gaps") or {}).get("long", 0)}
              for k, v in r["datasets"].items()}
    flagged = {k: v for k, v in issues.items() if v["dup"] or v["ooo"] or v["bad_ohlc"] or v["misaligned_timestamps"]
               or v["spread_spikes"] > 20 or v["weekend_bars"] or v["long_gaps"] > 2 or v["flat_share"] > 0.05}
    print("flagged datasets:", len(flagged))
    for k, v in flagged.items():
        print("  ", k, v)
    bad_x = {k: v for k, v in r["cross_timeframe"].items() if (v["mismatch_share"] or 0) > 0.01}
    print("cross-timeframe mismatches > 1%:", bad_x)


if __name__ == "__main__":
    main()
