"""Read-only daily series for QUANT, built from the platform's existing bar caches.

  cache   data/research/bars: 16 instruments, D1 2023-08 -> 2026-10, M15 2024-08 -> 2026-10
  long    data/research/v3/bars: gold and four FX majors, D1, used from 2000

Sealed datasets are never read here: they can only be opened through signal_intel.sealed by a
pre-registered trading hypothesis. Returns are close-to-close log returns in percent. r[t], rv[t] and the
bar of day t are known at the close of day t.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from quant_research.models import realised

ASSET_CLASS = {"XAUUSD": "Metals", "XAGUSD": "Metals", "BTCUSD": "Crypto", "ETHUSD": "Crypto",
               "NAS100": "Indices", "US500": "Indices", "GER40": "Indices"}
LONG_SYMBOLS = ("XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "USDCHF")
LONG_START = datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp()
DAY = 86400.0


def asset_class(symbol: str) -> str:
    return ASSET_CLASS.get(symbol, "Forex")


@dataclass
class Daily:
    symbol: str
    source: str
    t: np.ndarray            # bar open, UTC seconds
    close: np.ndarray
    high: np.ndarray
    low: np.ndarray
    spread: np.ndarray       # price units
    r: np.ndarray            # percent log return; r[0] is NaN
    rv: np.ndarray           # 15-minute realised variance, percent squared; NaN when unavailable

    def __len__(self) -> int:
        return len(self.t)


def _long_path(symbol: str) -> Path:
    from research import lab
    return lab.root() / "v3" / "bars" / f"{symbol}_D1.csv.gz"


def files(symbol: str, source: str) -> list[Path]:
    from research import history
    if source == "long":
        return [_long_path(symbol)]
    return [history.cache_dir() / f"{symbol}_{tf}.json.gz" for tf in ("D1", "M15")]


def fingerprint(symbol: str, source: str) -> dict[str, str]:
    """SHA-256 of every file a result depends on."""
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files(symbol, source) if p.exists()}


def build(symbol: str, source: str, t, close, high, low, spread, rv=None) -> Daily:
    close = np.asarray(close, float)
    r = np.r_[np.nan, 100 * np.diff(np.log(close))]
    rv = np.full(len(close), np.nan) if rv is None else rv
    return Daily(symbol, source, np.asarray(t, float), close, np.asarray(high, float), np.asarray(low, float), np.asarray(spread, float), r, rv)


def _cache(symbol: str) -> Daily:
    from research import history
    d1, m15 = history.load(symbol, "D1"), history.load(symbol, "M15")
    if not d1:
        raise FileNotFoundError(f"no cached D1 bars for {symbol}")
    # The bar open when the cache was downloaded is unfinished: keep only days M15 history has passed.
    m_end = m15[-1]["utc"] + 900 if m15 else 0.0
    d1 = [b for b in d1 if b["utc"] + DAY <= m_end]
    t = np.array([b["utc"] for b in d1])
    rv = realised.realised_variance(t, np.array([b["utc"] for b in m15]), np.array([b["close"] for b in m15]), t[-1] + DAY)
    rv[t < m15[0]["utc"]] = np.nan
    return build(symbol, "cache", t, *([b[k] for b in d1] for k in ("close", "high", "low", "spread")), rv)


def _long(symbol: str) -> Daily:
    rows = []
    with gzip.open(_long_path(symbol), "rt", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            day = datetime.fromisoformat(row["broker_date"]).replace(tzinfo=timezone.utc)
            if day.weekday() < 5 and day.timestamp() >= LONG_START:
                rows.append((day.timestamp(), *(float(row[k]) for k in ("close", "high", "low", "spread"))))
    rows.sort()
    return build(symbol, "long", *map(list, zip(*rows)))


def load(symbol: str, source: str = "cache") -> Daily:
    if source == "cache":
        return _cache(symbol)
    if source == "long" and symbol in LONG_SYMBOLS:
        return _long(symbol)
    raise ValueError(f"no {source} daily history for {symbol}")
