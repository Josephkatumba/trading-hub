"""Import cTrader M1 history written by the TradeDen Collector cBot into the research data folder.

    cd ctrader_scalper
    python -m engine.ctrader_data                 # import every collected symbol, print the QA summary
    python -m engine.ctrader_data XAUUSD EURUSD   # only these

Source: ``cbot/TradeDenCollector.cs`` (data only, no order code) running in cTrader desktop. It writes
``<collector>/bars/<SYMBOL>/M1-YYYYMMDD.jsonl`` (one closed M1 bar per line, ``{"t","o","h","l","c","v"}``), where
``t`` is the bar OPEN time in UTC (the cBot runs with ``TimeZone = UTC``) and prices are cTrader BID prices.
Deals come from ``deals.jsonl``. This module only reads those files; it never talks to cTrader.

Output (``data/ctrader/``, git-ignored like all market data in this folder):
    <SYMBOL>_M1.csv.gz    time (UTC, naive), open, high, low, close, tick_volume: clean, sorted, unique
    deals.csv             closed demo deals (account data: stays local)
    manifest.json         provenance, symbol mapping, coverage and every QA count

Nothing is repaired or invented. Bars that fail a check are dropped and counted; gaps are reported, not filled.
The bars have no spread column: ``load_m1_ctrader`` applies the instrument's conservative spread floor, so
results on this data must not be read as spread-aware.
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from .market import DATA_DIR, INSTRUMENTS

OUT_DIR = DATA_DIR / "ctrader"
CRYPTO = {"BTCUSD", "ETHUSD"}
SOURCE = "cTrader desktop via TradeDenCollector cBot (tdc-1.0), bars/<SYMBOL>/M1-*.jsonl"


def collector_dir() -> Path | None:
    """Same search order as backend/ctrader_feed.py (CTRADER_COLLECTOR_DIR, OneDrive Documents, Documents)."""
    import os

    env = os.getenv("CTRADER_COLLECTOR_DIR")
    home = Path.home()
    for c in ([Path(env)] if env else []) + [home / "OneDrive" / "Documents" / "TradeDenScalper" / "collector",
                                            home / "Documents" / "TradeDenScalper" / "collector"]:
        if c.is_dir():
            return c
    return None


def _jsonl(path: Path) -> tuple[list[dict[str, Any]], int]:
    rows, bad = [], 0
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                bad += 1           # e.g. a line the cBot is writing right now
                continue
            if isinstance(rec, dict):
                rows.append(rec)
            else:
                bad += 1
    return rows, bad


def _utc(value: Any) -> pd.Timestamp | None:
    """Parse a collector timestamp. Only explicit UTC ('Z' or +00:00) is accepted."""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not (s.endswith("Z") or s.endswith("+00:00")):
        return None
    try:
        t = pd.Timestamp(s)
    except ValueError:
        return None
    if t.tzinfo is None or t.utcoffset() != pd.Timedelta(0):
        return None
    return t.tz_convert("UTC").tz_localize(None)


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def classify_gap(start: pd.Timestamp, minutes: float, crypto: bool) -> str:
    """Label a gap between two consecutive bars (start = open time of the bar before the gap).

    weekend        : FX/metals/indices gap that spans Saturday (normal market close)
    daily_break    : starts 20:00-23:00 UTC and is at most 2 h (IC Markets' daily rollover pause, DST shifts it)
    short          : at most 5 missing minutes (illiquid minutes produce no bar in cTrader)
    unexplained    : anything else; reported for review, never filled
    """
    end = start + pd.Timedelta(minutes=minutes)
    if not crypto:
        days = pd.date_range(start.normalize(), end.normalize(), freq="D")
        if any(d.dayofweek == 5 for d in days):
            return "weekend"
    if 20 <= start.hour <= 23 and minutes <= 120:
        return "daily_break"
    if minutes <= 6:
        return "short"
    return "unexplained"


def load_symbol_bars(sym_dir: Path, now: pd.Timestamp | None = None) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Read every M1 file of one symbol, run the checks, return (clean bars, qa)."""
    now = now if now is not None else pd.Timestamp.now(tz="UTC").tz_localize(None)
    symbol = sym_dir.name.upper()
    crypto = symbol in CRYPTO
    qa: Counter[str] = Counter()
    rows: list[tuple] = []
    seq = 0
    for f in sorted(sym_dir.glob("M1-*.jsonl")):
        qa["files"] += 1
        recs, bad = _jsonl(f)
        qa["unparseable_lines"] += bad
        file_day = f.stem.split("-", 1)[1]
        prev_t = None
        for r in recs:
            qa["raw_rows"] += 1
            t = _utc(r.get("t"))
            if t is None:
                qa["dropped_non_utc_or_bad_time"] += 1
                continue
            o, h, low, c = (_num(r.get(k)) for k in ("o", "h", "l", "c"))
            if None in (o, h, low, c):
                qa["dropped_missing_price"] += 1
                continue
            if t.second or t.microsecond:
                qa["dropped_not_minute_aligned"] += 1
                continue
            if t.strftime("%Y%m%d") != file_day:
                qa["file_day_mismatch"] += 1          # kept; the timestamp is authoritative
            if prev_t is not None and t <= prev_t:
                qa["out_of_order_or_repeat_in_file"] += 1   # restarts re-append the backfill: expected, deduped below
            prev_t = t
            if min(o, h, low, c) <= 0 or h < max(o, c) or low > min(o, c) or h < low:
                qa["dropped_ohlc_inconsistent"] += 1
                continue
            if t > now:
                qa["dropped_future_time"] += 1
                continue
            v = _num(r.get("v"))
            rows.append((t, o, h, low, c, v if v is not None else float("nan"), seq))
            seq += 1

    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "tick_volume", "seq"])
    if df.empty:
        return df.drop(columns="seq"), {"symbol": symbol, **qa, "clean_bars": 0}

    dup_mask = df.duplicated("time", keep=False)
    if dup_mask.any():
        grp = df[dup_mask].groupby("time")[["open", "high", "low", "close"]].nunique()
        qa["duplicate_rows_identical"] = int(df.duplicated(["time", "open", "high", "low", "close"]).sum())
        qa["duplicate_times_conflicting"] = int((grp.max(axis=1) > 1).sum())
    # keep the last written record for a time (a later backfill sees the final, closed bar)
    df = df.sort_values(["time", "seq"]).drop_duplicates("time", keep="last").drop(columns="seq").reset_index(drop=True)
    qa["zero_tick_volume_bars"] = int((df["tick_volume"] == 0).sum())

    gaps = df["time"].diff().dt.total_seconds().div(60).iloc[1:]
    gap_rows = []
    for i, m in gaps[gaps > 1].items():
        start = df["time"].iat[i - 1]
        kind = classify_gap(start, m, crypto)
        qa[f"gaps_{kind}"] += 1
        if kind == "unexplained":
            gap_rows.append({"after": start.isoformat() + "Z", "missing_minutes": int(m - 1)})
    expected_open = df["time"].iat[-1] - df["time"].iat[0]
    out = {
        "symbol": symbol, **{k: int(v) for k, v in sorted(qa.items())},
        "clean_bars": int(len(df)),
        "first_bar_utc": df["time"].iat[0].isoformat() + "Z",
        "last_bar_utc": df["time"].iat[-1].isoformat() + "Z",
        "span_days": round(expected_open.total_seconds() / 86400, 2),
        "unexplained_gaps": gap_rows[:50],
        "price_min": float(df["low"].min()), "price_max": float(df["high"].max()),
    }
    return df, out


def load_deals(folder: Path) -> tuple[pd.DataFrame, dict[str, Any]]:
    path = folder / "deals.jsonl"
    if not path.exists():
        return pd.DataFrame(), {"present": False}
    recs, bad = _jsonl(path)
    keep = ("closing_deal_id", "position_id", "symbol", "side", "volume_units", "quantity_lots", "entry_time",
            "entry_price", "close_time", "close_price", "gross", "commission", "swap", "net", "balance_after",
            "label", "source")
    df = pd.DataFrame([{k: r.get(k) for k in keep} for r in recs])
    qa: dict[str, Any] = {"present": True, "raw_rows": len(recs), "unparseable_lines": bad}
    if df.empty:
        return df, {**qa, "deals": 0}
    for col in ("entry_time", "close_time"):
        parsed = df[col].map(_utc)
        qa[f"bad_{col}"] = int(parsed.isna().sum())
        df[col] = parsed
    before = len(df)
    df = df.drop_duplicates("closing_deal_id", keep="last").sort_values("close_time").reset_index(drop=True)
    qa["duplicate_deals"] = before - len(df)
    qa["close_before_entry"] = int((df["close_time"] < df["entry_time"]).sum())
    qa["deals"] = int(len(df))
    if len(df):
        qa["first_close_utc"] = df["close_time"].min().isoformat() + "Z"
        qa["last_close_utc"] = df["close_time"].max().isoformat() + "Z"
        qa["symbols"] = dict(Counter(df["symbol"].astype(str)))
    return df, qa


def _start_event(folder: Path) -> dict[str, Any]:
    p = folder / "events.jsonl"
    if not p.exists():
        return {}
    starts = [r for r in _jsonl(p)[0] if r.get("event") == "start"]
    return starts[-1] if starts else {}


def import_collector(folder: Path | None = None, symbols: Iterable[str] | None = None,
                     out_dir: Path = OUT_DIR, now: pd.Timestamp | None = None) -> dict[str, Any]:
    folder = collector_dir() if folder is None else folder
    if folder is None or not (folder / "bars").is_dir():
        raise FileNotFoundError("no collector output found; start the TradeDenCollector cBot in cTrader first")
    wanted = {s.upper() for s in symbols} if symbols else None
    start = _start_event(folder)
    if start.get("is_live") is True:
        raise RuntimeError("collector last ran on a LIVE account; refusing to import (demo data only)")
    mapping = dict(x.split("=", 1) for x in str(start.get("symbols") or "").split(",") if "=" in x)
    out_dir.mkdir(parents=True, exist_ok=True)
    per_symbol = {}
    for sym_dir in sorted(p for p in (folder / "bars").iterdir() if p.is_dir()):
        sym = sym_dir.name.upper()
        if wanted and sym not in wanted:
            continue
        df, qa = load_symbol_bars(sym_dir, now=now)
        qa["broker_symbol"] = mapping.get(sym)
        qa["mapping_check"] = "ok" if mapping.get(sym) else "no start event for this symbol"
        if len(df):
            df.to_csv(out_dir / f"{sym}_M1.csv.gz", index=False, date_format="%Y-%m-%d %H:%M:%S")
        per_symbol[sym] = qa
    deals, deals_qa = load_deals(folder)
    if len(deals):
        deals.to_csv(out_dir / "deals.csv", index=False, date_format="%Y-%m-%d %H:%M:%S")
    manifest = {
        "source": SOURCE,
        "imported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "collector": {"version": start.get("v"), "run_id": start.get("run_id"), "broker": start.get("broker"),
                      "is_live": start.get("is_live"), "account_masked": start.get("account"),
                      "missing_symbols": [s for s in str(start.get("missing") or "").split(",") if s]},
        "timeframe": "M1", "timezone": "UTC (bar open time)", "price_side": "bid",
        "symbols": per_symbol, "deals": deals_qa,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return manifest


def load_m1_ctrader(symbol: str, data_dir: Path = OUT_DIR) -> pd.DataFrame:
    """Imported cTrader M1 bars in the engine's frame (time UTC naive, OHLC, spread_px).

    The collector records no spread, so spread_px is the instrument's spread floor (engine.market.INSTRUMENTS).
    Symbols without an instrument spec get NaN, which the simulator must not be run on.
    """
    df = pd.read_csv(data_dir / f"{symbol.upper()}_M1.csv.gz", parse_dates=["time"])
    inst = INSTRUMENTS.get(symbol.upper())
    df["spread_px"] = inst.spread_floor if inst else float("nan")
    return df[["time", "open", "high", "low", "close", "spread_px"]]


def summary_lines(manifest: dict[str, Any]) -> list[str]:
    lines = [f"source: {manifest['source']}", f"collector: {manifest['collector']}"]
    for sym, q in manifest["symbols"].items():
        gaps = {k[5:]: v for k, v in q.items() if k.startswith("gaps_")}
        dropped = {k[8:]: v for k, v in q.items() if k.startswith("dropped_")}
        lines.append(f"{sym:7} ({q.get('broker_symbol')}): {q['clean_bars']} bars "
                     f"{q.get('first_bar_utc')} -> {q.get('last_bar_utc')}  gaps {gaps}  dropped {dropped}  "
                     f"dup identical {q.get('duplicate_rows_identical', 0)} conflicting {q.get('duplicate_times_conflicting', 0)}")
    lines.append(f"deals: {manifest['deals']}")
    return lines


if __name__ == "__main__":
    m = import_collector(symbols=sys.argv[1:] or None)
    print("\n".join(summary_lines(m)))
    print(f"written to {OUT_DIR}")
