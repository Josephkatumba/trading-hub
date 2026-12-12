"""Long-history research harness (T-037): 15 years of H1 bid AND ask candles.

Data: Dukascopy monthly H1 candle files (BID and ASK), decoded once into one .npz per instrument
under $TRADEDEN_LONG_HISTORY_DIR (default <data dir>/research/long_history). Times are UTC.

Execution model (pre-registered in research/T037_PREREGISTRATION.md):
  decide on CLOSED bars only (H1, H4 or D1; D1 and H4 close on the 17:00 New York rollover grid)
  enter at the next H1 open        LONG at the ask, SHORT at the bid
  exits                            LONG on bid prices, SHORT on ask prices
  gap                              a bar opening beyond a level fills at that open
  stop and target in one H1 bar    STOP (pessimistic; no intrabar data)
  stop slippage                    0.5 x that bar's spread
  commission                       research.simulate.COMMISSION_PRICE (round trip, price units)
  financing                        a flat annual rate of price per rollover held (both sides charged)
  management                       at each close of the decision timeframe a strategy may move its stop
                                   or ask for an exit, which fills at the next H1 open
Results are in R (planned |entry - stop|), net of every cost.
"""
from __future__ import annotations

import lzma
import math
import os
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import numpy as np

UTC = timezone.utc
NEW_YORK = ZoneInfo("America/New_York")
TF_HOURS = {"H1": 1, "H4": 4, "D1": 24}

DUKASCOPY = {
    "EURUSD": "EURUSD", "GBPUSD": "GBPUSD", "USDJPY": "USDJPY", "USDCHF": "USDCHF", "USDCAD": "USDCAD",
    "AUDUSD": "AUDUSD", "NZDUSD": "NZDUSD", "EURJPY": "EURJPY", "GBPJPY": "GBPJPY",
    "XAUUSD": "XAUUSD", "XAGUSD": "XAGUSD", "US500": "USA500IDXUSD", "NAS100": "USATECHIDXUSD",
    "GER40": "DEUIDXEUR", "BTCUSD": "BTCUSD", "ETHUSD": "ETHUSD",
}
FX = ("EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD", "EURJPY", "GBPJPY")
METALS = ("XAUUSD", "XAGUSD")
INDICES = ("NAS100", "US500", "GER40")
CRYPTO = ("BTCUSD", "ETHUSD")
SYMBOLS = FX + METALS + INDICES + CRYPTO

FINANCING_PER_YEAR = {**{s: 0.010 for s in FX}, **{s: 0.025 for s in METALS},
                      **{s: 0.040 for s in INDICES}, **{s: 0.150 for s in CRYPTO}}
STOP_SLIPPAGE_SPREADS = 0.5

TRAIN = (datetime(2012, 1, 1, tzinfo=UTC), datetime(2019, 1, 1, tzinfo=UTC))
VALID = (TRAIN[1], datetime(2022, 1, 1, tzinfo=UTC))
TEST = (VALID[1], datetime(2026, 11, 1, tzinfo=UTC))
PERIODS = {"train": TRAIN, "validation": VALID, "test": TEST}
FULL = (TRAIN[0], TEST[1])


def data_dir() -> Path:
    env = os.getenv("TRADEDEN_LONG_HISTORY_DIR")
    if env:
        return Path(env)
    from storage_config import data_directory
    return data_directory() / "research" / "long_history"


# ----- data -----------------------------------------------------------------------------------------------

def decode_month(blob: bytes, year: int, month0: int, scale: float) -> np.ndarray:
    """Dukascopy candle file -> rows (utc, open, high, low, close, volume). File order is
    (seconds from month start, open, close, low, high, volume), prices as integers / scale."""
    if not blob:
        return np.empty((0, 6))
    n = len(blob) // 24
    start = datetime(year, month0 + 1, 1, tzinfo=UTC).timestamp()
    rows = np.empty((n, 6))
    for k, (t, o, c, lo, hi, v) in enumerate(struct.iter_unpack(">5if", blob[: n * 24])):
        rows[k] = (start + t, o / scale, hi / scale, lo / scale, c / scale, v)
    return rows


def price_scale(symbol: str) -> float:
    if symbol in ("USDJPY", "EURJPY", "GBPJPY"):
        return 1e3
    if symbol in FX:
        return 1e5
    if symbol in ("BTCUSD", "ETHUSD"):
        return 1e1
    return 1e3                                                     # metals and index CFDs


def build(raw_dir: Path, symbol: str, out_dir: Path | None = None) -> Path:
    """Merge the monthly BID/ASK files of one instrument into <out>/<symbol>.npz. Bars where either
    side has zero volume (no trading: weekends, holidays) or ask < bid are dropped."""
    out_dir = out_dir or data_dir()
    sides = {}
    for side in ("BID", "ASK"):
        parts = []
        for path in sorted(raw_dir.glob(f"{symbol}_*_{side}.bin")):
            _, y, m, _ = path.stem.split("_")
            blob = path.read_bytes()
            if blob[:3] == b"\xfd7z" or blob[:1] == b"]":
                blob = lzma.decompress(blob)
            parts.append(decode_month(blob, int(y), int(m), price_scale(symbol)))
        sides[side] = np.concatenate(parts) if parts else np.empty((0, 6))
    bid, ask = sides["BID"], sides["ASK"]
    common, ib, ia = np.intersect1d(bid[:, 0], ask[:, 0], return_indices=True)
    bid, ask = bid[ib], ask[ia]
    keep = (bid[:, 5] > 0) & (ask[:, 5] > 0) & (ask[:, 1] >= bid[:, 1]) & (ask[:, 4] >= bid[:, 4])
    bid, ask = bid[keep], ask[keep]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{symbol}.npz"
    np.savez_compressed(path, utc=bid[:, 0], bo=bid[:, 1], bh=bid[:, 2], bl=bid[:, 3], bc=bid[:, 4],
                        ao=ask[:, 1], ah=ask[:, 2], al=ask[:, 3], ac=ask[:, 4], vol=bid[:, 5])
    return path


def decode_year(blob: bytes, year: int, scale: float) -> np.ndarray:
    """Dukascopy yearly DAY candle file (offsets from 1 Jan 00:00 UTC) -> rows like decode_month."""
    if not blob:
        return np.empty((0, 6))
    n = len(blob) // 24
    start = datetime(year, 1, 1, tzinfo=UTC).timestamp()
    rows = np.empty((n, 6))
    for k, (t, o, c, lo, hi, v) in enumerate(struct.iter_unpack(">5if", blob[: n * 24])):
        rows[k] = (start + t, o / scale, hi / scale, lo / scale, c / scale, v)
    return rows


def _fold_sundays(rows: np.ndarray) -> np.ndarray:
    """Merge each Sunday (UTC) stub bar of a 5-day market into the following Monday bar."""
    keep = np.ones(len(rows), dtype=bool)
    for k in range(len(rows) - 1):
        if datetime.fromtimestamp(rows[k, 0], UTC).weekday() == 6 and rows[k + 1, 0] - rows[k, 0] <= 86400:
            rows[k + 1, 1] = rows[k, 1]
            rows[k + 1, 2] = max(rows[k, 2], rows[k + 1, 2])
            rows[k + 1, 3] = min(rows[k, 3], rows[k + 1, 3])
            rows[k + 1, 5] += rows[k, 5]
            keep[k] = False
    return rows[keep]


def build_daily(raw_dir: Path, symbol: str, out_dir: Path | None = None) -> Path:
    """Yearly DAY candles (BID/ASK) -> <out>/<symbol>_D1.npz, same keys as build(). The day grid is
    Dukascopy's 00:00 UTC (not the 17:00 New York rollover); Sunday stubs fold into Monday."""
    out_dir = out_dir or data_dir()
    sides = {}
    for side in ("BID", "ASK"):
        parts = [decode_year(p.read_bytes(), int(p.stem.split("_")[1]), price_scale(symbol))
                 for p in sorted(raw_dir.glob(f"{symbol}_*_{side}.bin"))]
        rows = np.concatenate(parts) if parts else np.empty((0, 6))
        rows = rows[rows[:, 5] > 0]
        sides[side] = rows if symbol in CRYPTO else _fold_sundays(rows.copy())
    bid, ask = sides["BID"], sides["ASK"]
    _, ib, ia = np.intersect1d(bid[:, 0], ask[:, 0], return_indices=True)
    bid, ask = bid[ib], ask[ia]
    keep = (ask[:, 1] >= bid[:, 1]) & (ask[:, 4] >= bid[:, 4])
    bid, ask = bid[keep], ask[keep]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{symbol}_D1.npz"
    np.savez_compressed(path, utc=bid[:, 0], bo=bid[:, 1], bh=bid[:, 2], bl=bid[:, 3], bc=bid[:, 4],
                        ao=ask[:, 1], ah=ask[:, 2], al=ask[:, 3], ac=ask[:, 4], vol=bid[:, 5])
    return path


# Conservative all-in spread assumptions for daily data without quotes (price units, or a fraction of
# price for crypto): roughly 2-3x typical raw-account spreads, before the separate commission.
YAHOO_SPREAD = {"EURUSD": 0.00010, "GBPUSD": 0.00015, "USDJPY": 0.012, "USDCHF": 0.00015, "USDCAD": 0.00015,
                "AUDUSD": 0.00012, "NZDUSD": 0.00018, "EURJPY": 0.018, "GBPJPY": 0.025}
# Metals, indices and crypto scale with price over 25 years (e.g. gold 0.0001 = $0.36 at $3,600).
YAHOO_SPREAD_FRACTION = {"XAUUSD": 0.0001, "XAGUSD": 0.0007, "US500": 0.0001, "NAS100": 0.0001, "GER40": 0.0001,
                         "BTCUSD": 0.0006, "ETHUSD": 0.0010}
YAHOO_SYMBOL = {"EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "JPY=X", "USDCHF": "CHF=X", "USDCAD": "CAD=X",
                "AUDUSD": "AUDUSD=X", "NZDUSD": "NZDUSD=X", "EURJPY": "EURJPY=X", "GBPJPY": "GBPJPY=X",
                "XAUUSD": "GC=F", "XAGUSD": "SI=F", "US500": "^GSPC", "NAS100": "^NDX", "GER40": "^GDAXI",
                "BTCUSD": "BTC-USD", "ETHUSD": "ETH-USD"}


def clean_daily(o: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray) -> tuple[np.ndarray, ...]:
    """Repair public daily data: highs/lows must contain open and close, and a bar whose range exceeds
    6x the median range of the previous 20 bars (a known Yahoo FX artefact) is clamped to its body
    plus that median range. Returns (o, h, l, c, n_clamped)."""
    h = np.maximum.reduce([h, o, c])
    l = np.minimum.reduce([l, o, c])
    rng = h - l
    clamped = 0
    for i in range(20, len(c)):
        med = np.median(rng[i - 20:i])
        if med > 0 and rng[i] > 6 * med:
            top, bot = max(o[i], c[i]), min(o[i], c[i])
            h[i], l[i] = top + med / 2, bot - med / 2
            rng[i] = h[i] - l[i]
            clamped += 1
    return o, h, l, c, clamped


def build_yahoo(json_path: Path, symbol: str, out_dir: Path | None = None) -> tuple[Path, int]:
    """Yahoo chart JSON -> <out>/<symbol>_D1.npz (keys as build()); ask = bid + the spread model.
    Bar times are the trading DATE at 00:00 UTC."""
    import json as _json
    res = _json.loads(json_path.read_text())["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    t = np.array(res["timestamp"], dtype=float)
    cols = [np.array([np.nan if v is None else v for v in q[k]], dtype=float) for k in ("open", "high", "low", "close")]
    ok = np.all([np.isfinite(x) & (x > 0) for x in cols], axis=0)
    t, (o, h, l, c) = t[ok], [x[ok] for x in cols]
    day = (t + 12 * 3600) // 86400 * 86400                      # Yahoo stamps are local-session; keep the date
    _, first = np.unique(day[::-1], return_index=True)          # one bar per date (the last reported)
    keep = np.sort(len(day) - 1 - first)
    day, o, h, l, c = day[keep], o[keep], h[keep], l[keep], c[keep]
    o, h, l, c, clamped = clean_daily(o, h, l, c)
    sp = c * YAHOO_SPREAD_FRACTION[symbol] if symbol in YAHOO_SPREAD_FRACTION else np.full(len(c), YAHOO_SPREAD[symbol])
    out_dir = out_dir or data_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{symbol}_D1.npz"
    np.savez_compressed(path, utc=day, bo=o, bh=h, bl=l, bc=c, ao=o + sp, ah=h + sp, al=l + sp, ac=c + sp,
                        vol=np.ones(len(c)))
    return path, clamped


def _ny_offset_hours(utc: np.ndarray) -> np.ndarray:
    """Hours to add to UTC to get New York local time, per timestamp (DST aware)."""
    days = np.unique((utc // 86400).astype(np.int64))
    table = {int(d): NEW_YORK.utcoffset(datetime.fromtimestamp(d * 86400 + 43200, UTC).replace(tzinfo=None)).total_seconds() / 3600
             for d in days}
    return np.array([table[int(d)] for d in (utc // 86400).astype(np.int64)])


@dataclass
class Frame:
    """Bid OHLC bars of one timeframe plus, per bar, the index of its LAST H1 bar."""
    utc: np.ndarray            # open time of the first H1 bar in the bar
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    last_h1: np.ndarray        # H1 index of the bar's final hour (the bar is closed after it)
    spread: np.ndarray         # ask-bid at the bar's close

    def __len__(self) -> int:
        return len(self.close)


@dataclass
class History:
    symbol: str
    h1: dict[str, np.ndarray]
    frames: dict[str, Frame] = field(default_factory=dict)
    tf_end: dict[str, np.ndarray] = field(default_factory=dict)  # per H1 index: index of the tf bar it closes, else -1
    base: str = "H1"           # execution-bar timeframe of the `h1` arrays ("D1" when only daily data exists)

    @property
    def spread(self) -> np.ndarray:
        return self.h1["ao"] - self.h1["bo"]


def load(symbol: str, directory: Path | None = None, base: str = "H1") -> History:
    """base="H1": hourly execution bars, H4/D1 on the New York grid. base="D1": daily bars only (UTC
    grid); they are both the execution bars (`h1` arrays) and the only decision frame "D1"."""
    if base == "D1":
        z = np.load((directory or data_dir()) / f"{symbol}_D1.npz")
        bars = {k: z[k] for k in z.files}
        hist = History(symbol, bars, base="D1")
        n = len(bars["utc"])
        hist.frames["D1"] = Frame(bars["utc"], bars["bo"], bars["bh"], bars["bl"], bars["bc"], np.arange(n),
                                  bars["ac"] - bars["bc"])
        hist.tf_end["D1"] = np.arange(n)
        return hist
    z = np.load((directory or data_dir()) / f"{symbol}.npz")
    h1 = {k: z[k] for k in z.files}
    hist = History(symbol, h1)
    utc = h1["utc"]
    ny_hours = (utc + _ny_offset_hours(utc) * 3600) / 3600.0
    # Trading day = the 24h starting 17:00 New York; H4 slots start at 17, 21, 1, 5, 9, 13 NY.
    day_key = np.floor((ny_hours - 17) / 24).astype(np.int64)
    h4_key = np.floor((ny_hours - 17) / 4).astype(np.int64)
    hist.frames["H1"] = Frame(utc, h1["bo"], h1["bh"], h1["bl"], h1["bc"], np.arange(len(utc)), h1["ac"] - h1["bc"])
    for tf, key in (("H4", h4_key), ("D1", day_key)):
        starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
        ends = np.r_[starts[1:] - 1, len(utc) - 1]
        hist.frames[tf] = Frame(utc[starts], h1["bo"][starts], np.maximum.reduceat(h1["bh"], starts),
                                np.minimum.reduceat(h1["bl"], starts), h1["bc"][ends], ends, h1["ac"][ends] - h1["bc"][ends])
    for tf, fr in hist.frames.items():
        m = np.full(len(utc), -1, dtype=np.int64)
        m[fr.last_h1] = np.arange(len(fr))
        hist.tf_end[tf] = m
    return hist


def as_bank_bars(fr: Frame) -> list[dict[str, Any]]:
    """Frame -> the bar dicts strategy_bank.rules.Ctx expects (bid prices, UTC open time)."""
    return [{"utc": float(fr.utc[i]), "time": float(fr.utc[i]), "open": float(fr.open[i]), "high": float(fr.high[i]),
             "low": float(fr.low[i]), "close": float(fr.close[i]), "tick_volume": 0} for i in range(len(fr))]


# ----- indicators (causal) --------------------------------------------------------------------------------

def ema(x: np.ndarray, n: int) -> np.ndarray:
    out = np.empty_like(x, dtype=float)
    k = 2.0 / (n + 1)
    acc = x[0]
    for i, v in enumerate(x):
        acc = acc + k * (v - acc) if i else v
        out[i] = acc
    return out


def sma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        c = np.cumsum(np.insert(x.astype(float), 0, 0.0))
        out[n - 1:] = (c[n:] - c[:-n]) / n
    return out


def atr(fr: Frame, n: int = 14) -> np.ndarray:
    prev = np.r_[fr.close[0], fr.close[:-1]]
    tr = np.maximum(fr.high - fr.low, np.maximum(abs(fr.high - prev), abs(fr.low - prev)))
    out = np.full(len(tr), np.nan)
    if len(tr) > n:
        out[n] = tr[1:n + 1].mean()
        for i in range(n + 1, len(tr)):
            out[i] = (out[i - 1] * (n - 1) + tr[i]) / n
    return out


def rsi(c: np.ndarray, n: int) -> np.ndarray:
    d = np.diff(c, prepend=c[0])
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    au, ad = up[1:n + 1].mean(), dn[1:n + 1].mean()
    for i in range(n, len(c)):
        if i > n:
            au, ad = (au * (n - 1) + up[i]) / n, (ad * (n - 1) + dn[i]) / n
        out[i] = 100.0 if ad == 0 else 100 - 100 / (1 + au / ad)
    return out


def rolling_max(x: np.ndarray, n: int) -> np.ndarray:
    """Max of x[i-n+1 .. i] (inclusive of i)."""
    from numpy.lib.stride_tricks import sliding_window_view
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = sliding_window_view(x, n).max(axis=1)
    return out


def rolling_min(x: np.ndarray, n: int) -> np.ndarray:
    from numpy.lib.stride_tricks import sliding_window_view
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        out[n - 1:] = sliding_window_view(x, n).min(axis=1)
    return out


# ----- simulation -------------------------------------------------------------------------------------------

@dataclass
class Signal:
    symbol: str
    tf: str
    bar: int                   # decision-timeframe bar that has just closed
    long: bool
    stop: float | None = None          # absolute stop (bid-based level), or
    stop_dist: float | None = None     # distance from the entry
    target: float | None = None        # absolute target, or
    target_r: float | None = None      # multiple of risk; None and no target = no fixed target
    max_bars: int | None = None        # time exit after this many decision-timeframe closes
    manage: Callable[["Trade", int], None] | None = None   # called at each decision-tf close
    tag: str = ""


@dataclass
class Trade:
    sig: Signal
    entry: float
    stop: float
    target: float
    risk: float
    entry_h1: int
    exit_request: bool = False
    bars_held: int = 0
    extreme: float = 0.0       # best close since entry (bid for LONG, ask for SHORT) at tf closes


def _rollovers(symbol: str, t0: float, t1: float) -> int:
    """Financing nights between two instants: 17:00 New York crossings; FX/metals/indices pay
    weekdays only with triple Wednesday, crypto pays every day."""
    if t1 <= t0:
        return 0
    from datetime import timedelta
    a = datetime.fromtimestamp(t0, UTC).astimezone(NEW_YORK)
    b = datetime.fromtimestamp(t1, UTC).astimezone(NEW_YORK)
    nights, day = 0, a.date()
    while day <= b.date():
        boundary = datetime(day.year, day.month, day.day, 17, tzinfo=NEW_YORK)
        if a < boundary <= b:
            wd = boundary.weekday()
            if symbol in CRYPTO:
                nights += 1
            elif wd < 5:
                nights += 3 if wd == 2 else 1
        day += timedelta(days=1)
    return nights


def simulate(hist: History, sig: Signal, commission: dict[str, float], cost_multiplier: float = 1.0,
             max_h1: int = 24 * 400) -> dict[str, Any] | None:
    """One signal -> trade result dict, or None when it cannot be entered (no next bar, bad levels)."""
    h = hist.h1
    fr = hist.frames[sig.tf]
    j = int(fr.last_h1[sig.bar]) + 1               # first H1 bar after the decision close
    n = len(h["utc"])
    if j >= n or h["utc"][j] - h["utc"][j - 1] > 5 * 86400:
        return None
    spread0 = (h["ao"][j] - h["bo"][j]) * cost_multiplier
    long = sig.long
    entry = h["bo"][j] + spread0 if long else h["bo"][j]
    stop = sig.stop if sig.stop is not None else (entry - sig.stop_dist if long else entry + sig.stop_dist)
    risk = (entry - stop) if long else (stop - entry)
    if not (risk > 0) or not math.isfinite(risk):
        return None
    if sig.target is not None:
        target = sig.target
    elif sig.target_r is not None:
        target = entry + sig.target_r * risk if long else entry - sig.target_r * risk
    else:
        target = math.inf if long else -math.inf
    if (long and target <= entry) or (not long and target >= entry):
        return None
    tr = Trade(sig, entry, stop, target, risk, j, extreme=entry)
    fee = commission.get(hist.symbol, 0.0) * cost_multiplier
    end_tf = hist.tf_end[sig.tf]
    outcome, exit_price, k = None, None, j
    for k in range(j, min(n, j + max_h1)):
        sp = (h["ao"][k] - h["bo"][k]) * cost_multiplier
        o = h["bo"][k] + (0 if long else sp)               # exit-side price at the open
        if k > j:
            if tr.exit_request:
                outcome, exit_price = "EXIT", o
                break
            if (long and o <= tr.stop) or (not long and o >= tr.stop):
                outcome, exit_price = "STOP", o
                break
            if (long and o >= tr.target) or (not long and o <= tr.target):
                outcome, exit_price = "TARGET", o
                break
        hi = h["bh"][k] + (0 if long else sp)
        lo = h["bl"][k] + (0 if long else sp)
        stop_hit = lo <= tr.stop if long else hi >= tr.stop
        target_hit = hi >= tr.target if long else lo <= tr.target
        if stop_hit:                                    # also when both: pessimistic
            slip = STOP_SLIPPAGE_SPREADS * sp
            outcome, exit_price = "STOP", (tr.stop - slip) if long else (tr.stop + slip)
            break
        if target_hit:
            outcome, exit_price = "TARGET", tr.target
            break
        m = end_tf[k]
        if m >= 0:                                       # a decision-timeframe bar closed at this hour
            tr.bars_held += 1
            close_exit = h["bc"][k] if long else h["ac"][k] + (cost_multiplier - 1) * (h["ac"][k] - h["bc"][k])
            tr.extreme = max(tr.extreme, close_exit) if long else min(tr.extreme, close_exit)
            if sig.manage is not None:
                sig.manage(tr, int(m))
            if sig.max_bars is not None and tr.bars_held >= sig.max_bars:
                tr.exit_request = True
    else:
        return {"outcome": "OPEN", "r": None}
    if outcome is None:
        return {"outcome": "OPEN", "r": None}
    sign = 1 if long else -1
    nights = _rollovers(hist.symbol, h["utc"][j], h["utc"][k])
    fin = nights * FINANCING_PER_YEAR.get(hist.symbol, 0.02) / 360.0 * entry * cost_multiplier
    if outcome == "STOP" and tr.stop != stop:
        outcome = "TRAIL"
    r = (sign * (exit_price - entry) - fee - fin) / risk
    return {"symbol": hist.symbol, "tag": sig.tag, "long": long, "entry_utc": float(h["utc"][j]),
            "exit_utc": float(h["utc"][k]), "outcome": outcome, "r": float(r), "risk": float(risk),
            "cost_r": float((spread0 + fee + fin) / risk), "nights": nights, "exit_h1": k}


def run(hist: History, signals: list[Signal], commission: dict[str, float], cost_multiplier: float = 1.0) -> list[dict[str, Any]]:
    """Simulate signals in time order with one open position per (tag, symbol)."""
    out, busy_until = [], {}
    for sig in sorted(signals, key=lambda s: hist.frames[s.tf].last_h1[s.bar]):
        decided_h1 = int(hist.frames[sig.tf].last_h1[sig.bar])
        if decided_h1 < busy_until.get(sig.tag, -1):
            continue
        res = simulate(hist, sig, commission, cost_multiplier)
        if res is None or res.get("r") is None:
            continue
        busy_until[sig.tag] = res["exit_h1"]
        out.append(res)
    return out


# ----- statistics -------------------------------------------------------------------------------------------

def in_window(trades: list[dict[str, Any]], window: tuple[datetime, datetime]) -> list[dict[str, Any]]:
    a, b = window[0].timestamp(), window[1].timestamp()
    return [t for t in trades if a <= t["entry_utc"] < b]


def _month(t: float) -> int:
    d = datetime.fromtimestamp(t, UTC)
    return d.year * 12 + d.month - 1


def stats(trades: list[dict[str, Any]], seed: int = 7, boot: int = 2000) -> dict[str, Any]:
    r = np.array([t["r"] for t in trades], dtype=float)
    n = len(r)
    if n == 0:
        return {"trades": 0, "expectancy_r": None}
    wins, losses = r[r > 0].sum(), -r[r < 0].sum()
    eq = np.cumsum(r)
    dd = float((np.maximum.accumulate(np.r_[0, eq])[1:] - eq).max())
    # Monthly block bootstrap: resample calendar months of trades (keeps within-month clustering).
    months = np.array([_month(t["entry_utc"]) for t in trades])
    uniq = np.unique(months)
    sums = np.array([r[months == m].sum() for m in uniq])
    counts = np.array([(months == m).sum() for m in uniq])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(uniq), size=(boot, len(uniq)))
    means = sums[idx].sum(axis=1) / np.maximum(counts[idx].sum(axis=1), 1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    p = float((means <= 0).mean())
    years = {}
    for t in trades:
        y = datetime.fromtimestamp(t["entry_utc"], UTC).year
        years[y] = years.get(y, 0.0) + t["r"]
    return {"trades": n, "win_rate": round(float((r > 0).mean()), 3), "expectancy_r": round(float(r.mean()), 4),
            "ci95": [round(float(lo), 4), round(float(hi), 4)], "p_one_sided": round(p, 4),
            "profit_factor": round(float(wins / losses), 3) if losses > 0 else None, "total_r": round(float(r.sum()), 1),
            "max_dd_r": round(dd, 1), "avg_cost_r": round(float(np.mean([t["cost_r"] for t in trades])), 4),
            "years_positive": f"{sum(v > 0 for v in years.values())}/{len(years)}",
            "by_year": {y: round(v, 1) for y, v in sorted(years.items())}}


def holm(pvalues: dict[str, float]) -> dict[str, float]:
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m, running, out = len(items), 0.0, {}
    for rank, (key, p) in enumerate(items):
        running = max(running, min(1.0, (m - rank) * p))
        out[key] = round(running, 4)
    return out
