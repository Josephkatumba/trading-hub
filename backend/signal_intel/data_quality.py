"""Read-only data-quality audit of the research bar cache and the live stores.

Bar cache (data/research/bars/<SYMBOL>_<TF>.json.gz): for every symbol and timeframe, coverage,
staleness, duplicate or out-of-order times, impossible OHLC, zero-spread share by quarter (a zero
spread understates costs), and gaps classified as
  session  <= 3 hours (daily maintenance or session breaks)
  weekend  the gap spans a Saturday (or Sunday for crypto with a broker pause)
  long     anything else longer than 3 hours (missing data)

Live stores: size and the time of the last record, read from the file tail only (the 7 GB and 3 GB
stores are never read whole).

Nothing is written except by the caller (research/edge_baseline.py writes the JSON report).
"""
from __future__ import annotations

import gzip
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from storage_config import data_directory

TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600, "H4": 14400, "D1": 86400}
SESSION_GAP = 3 * 3600
LIVE_STORES = ("setup_observations.jsonl", "market_outcomes.jsonl", "setup_lifecycle.jsonl", "setup_confirmations.jsonl",
               "signal_outcomes.jsonl", "strategy_bank/signals.jsonl", "engine_heartbeat.jsonl")
TIME_FIELDS = ("recorded_at", "observed_at", "occurred_at", "resolved_at", "confirmed_at", "at", "timestamp", "time")


def bars_dir() -> Path:
    return data_directory() / "research" / "bars"


def _iso(utc: float | None) -> str | None:
    return datetime.fromtimestamp(utc, timezone.utc).isoformat() if utc is not None else None


def _quarter(utc: float) -> str:
    d = datetime.fromtimestamp(utc, timezone.utc)
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def _spans_weekend(a: float, b: float) -> bool:
    day = 86400
    t = a
    while t < b:
        if datetime.fromtimestamp(t, timezone.utc).weekday() in (5, 6):
            return True
        t += day / 4
    return False


def _holiday(utc: float) -> bool:
    """Christmas / New Year closures (Dec 24 -> Jan 2), when brokers close or thin out every market."""
    d = datetime.fromtimestamp(utc, timezone.utc)
    return (d.month == 12 and d.day >= 23) or (d.month == 1 and d.day <= 2)


def audit_bars(bars: list[dict[str, Any]], timeframe: str, now_utc: float) -> dict[str, Any]:
    step = TF_SECONDS[timeframe]
    if not bars:
        return {"bars": 0}
    times = [float(b["utc"]) for b in bars]
    duplicates = len(times) - len(set(times))
    out_of_order = sum(1 for a, b in zip(times, times[1:]) if b <= a)
    bad_ohlc = sum(1 for b in bars if not (b["low"] <= min(b["open"], b["close"]) <= max(b["open"], b["close"]) <= b["high"]))
    gaps = Counter()
    long_gaps: list[tuple[float, float]] = []
    for a, b in zip(times, times[1:]):
        delta = b - a
        if delta <= step:
            continue
        if delta <= SESSION_GAP:
            gaps["session"] += 1
        elif _spans_weekend(a, b):
            gaps["weekend"] += 1
        elif _holiday(a):
            gaps["holiday"] += 1
        else:
            gaps["long"] += 1
            long_gaps.append((a, delta))
    zero = defaultdict(lambda: [0, 0])
    for b in bars:
        q = _quarter(float(b["utc"]))
        zero[q][1] += 1
        if not b.get("spread"):
            zero[q][0] += 1
    long_gaps.sort(key=lambda g: -g[1])
    return {
        "bars": len(bars), "first": _iso(times[0]), "last": _iso(times[-1]),
        "days_stale": round((now_utc - times[-1]) / 86400, 1),
        "duplicates": duplicates, "out_of_order": out_of_order, "bad_ohlc": bad_ohlc,
        "gaps": dict(gaps), "largest_long_gaps": [{"at": _iso(a), "hours": round(d / 3600, 1)} for a, d in long_gaps[:3]],
        "zero_spread_share": {q: round(z / n, 3) for q, (z, n) in sorted(zero.items())},
    }


def load_bars(path: Path) -> list[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return json.load(handle)


STRUCTURE_FIELDS = {"bars", "first", "last", "days_stale", "duplicates", "out_of_order", "bad_ohlc", "gaps",
                    "largest_long_gaps", "zero_spread_share"}


def audit_cache(now_utc: float | None = None, symbols: tuple[str, ...] | None = None,
                folder: Path | None = None) -> dict[str, Any]:
    """Structure-only audit of a bar cache folder (default: the main research cache). The output holds only
    STRUCTURE_FIELDS (no returns, no indicators), so it may be run on a sealed dataset."""
    now_utc = now_utc or datetime.now(timezone.utc).timestamp()
    root = Path(folder) if folder is not None else bars_dir()
    report: dict[str, Any] = {}
    for path in sorted(root.glob("*_*.json.gz")):
        symbol, tf = path.name[:-len(".json.gz")].rsplit("_", 1)
        if tf not in TF_SECONDS or (symbols and symbol not in symbols):
            continue
        report.setdefault(symbol, {})[tf] = audit_bars(load_bars(path), tf, now_utc)
    return report


EXTRA_CACHES = ("research/edge_v2/bars", "research/v3/bars")      # CSV histories left by earlier programmes


def load_csv_bars(path: Path) -> list[dict[str, Any]]:
    """utc,open,high,low,close,tick_volume,spread (utc as 'YYYY-MM-DD HH:MM:SS', UTC)."""
    import csv
    rows = []
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for r in csv.DictReader(handle):
            if "utc" in r:
                t = datetime.strptime(r["utc"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
            else:                                    # D1 files: broker trading date (midnight UTC used as a label)
                t = datetime.strptime(r["broker_date"][:10], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
            rows.append({"utc": t, "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]),
                         "close": float(r["close"]), "spread": float(r.get("spread") or 0)})
    return rows


def audit_extra_caches(now_utc: float | None = None) -> dict[str, Any]:
    """The same audit for the CSV histories of edge-discovery V2 and V3 (read-only)."""
    now_utc = now_utc or datetime.now(timezone.utc).timestamp()
    out: dict[str, Any] = {}
    for rel in EXTRA_CACHES:
        for path in sorted((data_directory() / rel).glob("*_*.csv.gz")):
            symbol, tf = path.name[:-len(".csv.gz")].rsplit("_", 1)
            if tf in TF_SECONDS:
                out[f"{rel}/{path.name}"] = {"symbol": symbol, "timeframe": tf, **audit_bars(load_csv_bars(path), tf, now_utc)}
    return out


def last_record_time(path: Path, tail_bytes: int = 262144) -> str | None:
    """The latest timestamp field among the complete lines in the file's tail."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        handle.seek(max(0, size - tail_bytes))
        chunk = handle.read().decode("utf-8", errors="replace")
    best = None
    for line in chunk.splitlines()[1:] if size > tail_bytes else chunk.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, str) and row[:4].isdigit():      # e.g. the heartbeat store: bare timestamps
            best = max(best, row) if best else row
            continue
        if not isinstance(row, dict):
            continue
        for field in TIME_FIELDS:
            value = row.get(field)
            if isinstance(value, str) and value[:4].isdigit():
                best = max(best, value) if best else value
                break
    return best


def audit_live_stores() -> dict[str, Any]:
    base = data_directory()
    out = {}
    for name in LIVE_STORES:
        path = base / name
        if not path.exists():
            out[name] = {"exists": False}
            continue
        out[name] = {"exists": True, "bytes": path.stat().st_size, "last_record": last_record_time(path)}
    return out


def summary(cache: dict[str, Any]) -> dict[str, Any]:
    """Headline facts per timeframe across symbols."""
    per_tf: dict[str, dict[str, Any]] = {}
    for symbol, tfs in cache.items():
        for tf, a in tfs.items():
            s = per_tf.setdefault(tf, {"symbols": 0, "earliest_first": None, "latest_first": None, "earliest_last": None,
                                       "long_gaps": 0, "bad_ohlc": 0, "duplicates": 0})
            s["symbols"] += 1
            for key, field, fn in (("earliest_first", "first", min), ("latest_first", "first", max), ("earliest_last", "last", min)):
                s[key] = a[field] if s[key] is None else fn(s[key], a[field])
            s["long_gaps"] += a["gaps"].get("long", 0)
            s["bad_ohlc"] += a["bad_ohlc"]
            s["duplicates"] += a["duplicates"]
    return per_tf


if __name__ == "__main__":
    print(json.dumps(summary(audit_cache()), indent=1))
    print(json.dumps(audit_live_stores(), indent=1))
    os._exit(0)


# ----- V8 integrity checks ------------------------------------------------------------------------------
# Content checks beyond structure: timestamp alignment, abnormal prices, spread anomalies, session alignment
# and cross-timeframe consistency. They read prices, so never run them on a sealed dataset.

CRYPTO = ("BTCUSD", "ETHUSD")


def integrity(bars: list[dict[str, Any]], timeframe: str, symbol: str = "") -> dict[str, Any]:
    """Counts of suspicious bars. Nothing is repaired or filled: missing spread or volume stays missing."""
    import math
    import statistics
    step = TF_SECONDS[timeframe]
    if len(bars) < 3:
        return {"bars": len(bars)}
    # H4/D1 follow the broker's day (17:00 New York), so they are offset from UTC multiples by design
    misaligned = sum(1 for b in bars if float(b["utc"]) % step) if step <= 3600 else None
    rets = [abs(math.log(b2["close"] / b1["close"])) for b1, b2 in zip(bars, bars[1:]) if b1["close"] > 0 and b2["close"] > 0]
    med = statistics.median([r for r in rets if r > 0] or [0.0])
    jump_cut = max(25 * med, 0.01 if timeframe in ("M1", "M15") else 0.03)
    jumps = [(bars[k + 1]["utc"], r) for k, r in enumerate(rets) if r > jump_cut]
    ranges = [(b["high"] - b["low"]) / b["close"] for b in bars if b["close"] > 0]
    med_rng = statistics.median([r for r in ranges if r > 0] or [0.0])
    wide = sum(1 for r in ranges if med_rng and r > 40 * med_rng)
    flat = sum(1 for b in bars if b["high"] == b["low"])
    spreads = [float(b.get("spread") or 0) for b in bars]
    nz = [s for s in spreads if s > 0]
    med_sp = statistics.median(nz) if nz else None
    spike_hours = [datetime.fromtimestamp(float(b["utc"]), timezone.utc).hour for b in bars
                   if med_sp and float(b.get("spread") or 0) > 20 * med_sp]
    rollover_spikes = sum(1 for h in spike_hours if h in (20, 21, 22, 23))
    spread_spikes = len(spike_hours) - rollover_spikes          # outside the daily rollover widening
    negative_spread = sum(1 for s in spreads if s < 0)
    weekend = 0
    if symbol.upper() not in CRYPTO:
        for b in bars:
            d = datetime.fromtimestamp(float(b["utc"]), timezone.utc)
            if d.weekday() == 5 or (d.weekday() == 6 and d.hour < 20):
                weekend += 1
    hours = Counter(datetime.fromtimestamp(float(b["utc"]), timezone.utc).hour for b in bars) if step < 86400 else Counter()
    return {"bars": len(bars), "misaligned_timestamps": misaligned, "abnormal_jumps": len(jumps),
            "largest_jumps": [{"at": _iso(t), "log_return": round(r, 4)} for t, r in sorted(jumps, key=lambda x: -x[1])[:3]],
            "abnormal_ranges": wide, "flat_bars": flat, "flat_share": round(flat / len(bars), 4),
            "spread_recorded_share": round(len(nz) / len(bars), 4), "median_spread": med_sp,
            "spread_spikes": spread_spikes, "rollover_spread_spikes": rollover_spikes, "negative_spread": negative_spread, "weekend_bars": weekend,
            "hours_covered": len(hours)}


def cross_timeframe(lower: list[dict[str, Any]], higher: list[dict[str, Any]], higher_tf: str, tol: float) -> dict[str, Any]:
    """Aggregate `lower` into `higher_tf` buckets and compare closes/highs/lows with `higher` where both
    are complete. A mismatch beyond `tol` (price units) suggests a timestamp or feed inconsistency."""
    step = TF_SECONDS[higher_tf]
    agg: dict[float, dict[str, float]] = {}
    for b in lower:
        k = float(b["utc"]) - float(b["utc"]) % step
        a = agg.get(k)
        if a is None:
            agg[k] = {"high": b["high"], "low": b["low"], "close": b["close"]}
        else:
            a["high"], a["low"], a["close"] = max(a["high"], b["high"]), min(a["low"], b["low"]), b["close"]
    compared = mism = 0
    for h in higher:
        a = agg.get(float(h["utc"]))
        if a is None:
            continue
        compared += 1
        if max(abs(a["close"] - h["close"]), abs(a["high"] - h["high"]), abs(a["low"] - h["low"])) > tol:
            mism += 1
    return {"compared": compared, "mismatched": mism, "mismatch_share": round(mism / compared, 4) if compared else None}
