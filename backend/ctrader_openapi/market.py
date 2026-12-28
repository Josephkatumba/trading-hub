"""cTrader market data collector: live quotes and closed candles, persisted (read-only).

Runs inside the account service's connection (service.AccountService), so it shares its
authentication, token refresh and reconnection. For every watched instrument it

  * resolves the broker's symbol id from the product name's aliases (NAS100 -> USTEC, GER40 -> DE40);
  * subscribes to spot quotes and keeps the latest bid/ask with the broker's timestamp;
  * backfills closed candles, then fetches each newly closed candle from the broker.

Storage: <data>/ctrader/market.sqlite3, separate from the MT5 stores, because the two brokers' prices are
not interchangeable. Trendbar timestamps are true UTC instants (minutes since the epoch): no broker time
basis is involved and none is applied. Each candle keeps its origin: LIVE when it was received within two
bar lengths of its close, otherwise HISTORICAL (backfill). One row per symbol/timeframe/open time; if the
broker later reports different prices, the previous values are kept in candle_conflicts.

Nothing here can trade: every request passes protocol.assert_read_only.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from . import protocol as P
from .client import OpenApiError, Session

LOGGER = logging.getLogger("trading_hub.ctrader_openapi.market")
# timeframe: (ProtoOATrendbarPeriod, seconds, backfill seconds); backfills stay inside the API's per-request range.
TIMEFRAMES: dict[str, tuple[int, int, int]] = {
    "M1": (1, 60, 3 * 86400), "M15": (7, 900, 30 * 86400), "H1": (9, 3600, 120 * 86400),
    "H4": (10, 14400, 240 * 86400), "D1": (12, 86400, 360 * 86400)}
SETTLE_SECONDS = 3.0               # wait after a bar closes before asking for it
REQUESTS_PER_STEP = 6              # keeps the account's own polling responsive
OVERLAP_BARS = 3                   # re-read the newest stored bars: detects corrections and repairs short gaps
QUOTE_FRESH_SECONDS = 60.0
QUOTE_WRITE_SECONDS = 5.0
RETRY_SECONDS = 30.0


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def decode_trendbar(raw: Mapping[str, Any], digits: int | None) -> dict[str, Any] | None:
    """ProtoOATrendbar -> prices. `low` is absolute, the others are deltas from it, all in 1/100000."""
    low, minutes = P.as_int(raw.get("low")), P.as_int(raw.get("utcTimestampInMinutes"))
    if low is None or minutes is None:
        return None

    def price(delta: str) -> float | None:
        return P.spot_price(low + (P.as_int(raw.get(delta)) or 0), digits)
    return {"utc": minutes * 60, "open": price("deltaOpen"), "high": price("deltaHigh"), "low": P.spot_price(low, digits),
            "close": price("deltaClose"), "volume": P.as_int(raw.get("volume"))}


def invalid_reason(bar: Mapping[str, Any], seconds: int, now: float) -> str | None:
    o, h, low, c = (bar[k] for k in ("open", "high", "low", "close"))
    if any(v is None or v <= 0 for v in (o, h, low, c)):
        return "non_positive_price"
    if h < max(o, c) or low > min(o, c):
        return "inconsistent_ohlc"
    if bar["utc"] > now:
        return "future"
    if bar["utc"] + seconds > now:
        return "forming"
    return None


class MarketStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as c:
            c.executescript("""PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS candles(symbol TEXT,tf TEXT,utc INTEGER,open REAL,high REAL,low REAL,close REAL,
              volume INTEGER,origin TEXT,received REAL,PRIMARY KEY(symbol,tf,utc));
            CREATE TABLE IF NOT EXISTS candle_conflicts(seq INTEGER PRIMARY KEY AUTOINCREMENT,symbol TEXT,tf TEXT,utc INTEGER,
              open REAL,high REAL,low REAL,close REAL,replaced_at REAL);
            CREATE TABLE IF NOT EXISTS quotes(symbol TEXT PRIMARY KEY,broker_symbol TEXT,bid REAL,ask REAL,tick_at REAL,received REAL);
            """)

    @contextmanager
    def db(self):
        c = sqlite3.connect(self.path, timeout=5)
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def add(self, symbol: str, tf: str, bars: Iterable[Mapping[str, Any]], now: float) -> dict[str, int]:
        seconds = TIMEFRAMES[tf][1]
        tally = {"inserted": 0, "duplicate": 0, "corrected": 0, "rejected": 0}
        with self.db() as c:
            for b in bars:
                reason = invalid_reason(b, seconds, now)
                if reason:
                    tally["rejected"] += reason != "forming"
                    continue
                old = c.execute("SELECT open,high,low,close FROM candles WHERE symbol=? AND tf=? AND utc=?",
                                (symbol, tf, b["utc"])).fetchone()
                values = (b["open"], b["high"], b["low"], b["close"])
                if old is None:
                    origin = "LIVE" if now - (b["utc"] + seconds) <= 2 * seconds else "HISTORICAL"
                    c.execute("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (symbol, tf, b["utc"], *values, b.get("volume"), origin, now))
                    tally["inserted"] += 1
                elif tuple(old) == values:
                    tally["duplicate"] += 1
                else:
                    c.execute("INSERT INTO candle_conflicts(symbol,tf,utc,open,high,low,close,replaced_at) VALUES(?,?,?,?,?,?,?,?)",
                              (symbol, tf, b["utc"], *tuple(old), now))
                    c.execute("UPDATE candles SET open=?,high=?,low=?,close=?,volume=?,received=? WHERE symbol=? AND tf=? AND utc=?",
                              (*values, b.get("volume"), now, symbol, tf, b["utc"]))
                    tally["corrected"] += 1
        return tally

    def last_open(self, symbol: str, tf: str) -> int | None:
        with self.db() as c:
            return c.execute("SELECT max(utc) FROM candles WHERE symbol=? AND tf=?", (symbol, tf)).fetchone()[0]

    def save_quotes(self, rows: list[tuple]) -> None:
        with self.db() as c:
            c.executemany("INSERT OR REPLACE INTO quotes VALUES(?,?,?,?,?,?)", rows)

    def candles(self, symbol: str, tf: str, limit: int = 500) -> list[dict[str, Any]]:
        with self.db() as c:
            rows = c.execute("SELECT utc,open,high,low,close,volume,origin FROM candles WHERE symbol=? AND tf=? ORDER BY utc DESC LIMIT ?",
                             (symbol, tf, max(1, min(int(limit), 5000)))).fetchall()
        return [{**dict(r), "time": _iso(r["utc"])} for r in reversed(rows)]

    def coverage(self) -> list[dict[str, Any]]:
        with self.db() as c:
            rows = c.execute("SELECT symbol,tf,count(*) n,sum(origin='LIVE') live,max(utc) last FROM candles GROUP BY symbol,tf").fetchall()
        return [{"symbol": r["symbol"], "timeframe": r["tf"], "candles": r["n"], "live": r["live"], "last_open": _iso(r["last"])} for r in rows]


class MarketCollector:
    """One instance per service. `attach` after account auth, then `step` from the session loop."""

    def __init__(self, aliases: Mapping[str, Iterable[str]], path: Path, clock: Callable[[], float] = time.time):
        self.aliases = {k: tuple(v) for k, v in aliases.items()}
        self.store, self.clock = MarketStore(path), clock
        self._lock = threading.RLock()
        self.ids: dict[str, int] = {}                 # product symbol -> broker symbol id
        self.names: dict[str, str] = {}
        self.quotes: dict[str, dict[str, Any]] = {}
        self._due: dict[tuple[str, str], float] = {}
        self._quotes_saved = 0.0
        self.counters = {"ticks": 0, "rejected_ticks": 0, "inserted": 0, "duplicate": 0, "corrected": 0, "rejected": 0, "requests": 0}
        self.last_error: str | None = None
        self.last_candle_at: float | None = None

    # ------------------------------------------------------------- session side (service event loop)
    def attach(self, light_symbols: Mapping[int, Mapping[str, Any]]) -> set[int]:
        """Resolve product names to this account's symbol ids. Exact alias matches only: never guesses."""
        by_name = {str(s.get("symbolName", "")).upper(): i for i, s in light_symbols.items() if s.get("enabled", True)}
        with self._lock:
            self.ids, self.names = {}, {}
            for product, names in self.aliases.items():
                hit = next((n for n in (product, *names) if n.upper() in by_name), None)
                if hit:
                    self.ids[product], self.names[product] = by_name[hit.upper()], hit
            now = self.clock()
            self._due = {(s, tf): now for tf in TIMEFRAMES for s in self.ids}
            return set(self.ids.values())

    def on_spot(self, symbol_id: int, bid: float | None, ask: float | None, tick_at: float | None) -> None:
        with self._lock:
            product = next((s for s, i in self.ids.items() if i == symbol_id), None)
            if product is None:
                return
            now, previous = self.clock(), self.quotes.get(product, {})
            stamp = tick_at if tick_at else now
            # An event carries only the side that changed.
            bid, ask = bid if bid is not None else previous.get("bid"), ask if ask is not None else previous.get("ask")
            if ((bid is not None and bid <= 0) or (ask is not None and ask <= 0) or (bid and ask and ask < bid)
                    or stamp < previous.get("tick_at", 0) or stamp > now + 60):
                self.counters["rejected_ticks"] += 1
                return
            self.quotes[product] = {"bid": bid, "ask": ask, "tick_at": stamp, "received": now}
            self.counters["ticks"] += 1

    def _next_due(self, tf: str, now: float) -> float:
        # H4 and D1 bars open at the broker's session hour, not on a UTC multiple, so look hourly.
        seconds = min(TIMEFRAMES[tf][1], 3600)
        return (now - SETTLE_SECONDS) // seconds * seconds + seconds + SETTLE_SECONDS

    async def step(self, session: Session, account_id: int, digits: Callable[[int], int | None]) -> int:
        """Fetch a few due candle series; returns how many requests were sent."""
        now = self.clock()
        with self._lock:
            due = sorted((at, key) for key, at in self._due.items() if at <= now)[:REQUESTS_PER_STEP]
        for _, (symbol, tf) in due:
            period, seconds, backfill = TIMEFRAMES[tf]
            last = self.store.last_open(symbol, tf)
            start = max(now - backfill, last - OVERLAP_BARS * seconds) if last else now - backfill
            self.counters["requests"] += 1
            try:
                raw = await session.trendbars(account_id, self.ids[symbol], period, int(start * 1000), int(now * 1000))
            except OpenApiError as exc:
                self.last_error = f"{symbol} {tf}: {exc.code}"
                with self._lock:
                    self._due[(symbol, tf)] = now + RETRY_SECONDS
                continue
            bars = [b for b in (decode_trendbar(r, digits(self.ids[symbol])) for r in raw) if b]
            tally = self.store.add(symbol, tf, bars, now)
            with self._lock:
                for key, value in tally.items():
                    self.counters[key] += value
                if tally["inserted"]:
                    self.last_candle_at = now
                self._due[(symbol, tf)] = self._next_due(tf, now)
        self._save_quotes(now)
        return len(due)

    def _save_quotes(self, now: float) -> None:
        if now - self._quotes_saved < QUOTE_WRITE_SECONDS:
            return
        with self._lock:
            rows = [(s, self.names.get(s), q["bid"], q["ask"], q["tick_at"], q["received"]) for s, q in self.quotes.items()]
        if rows:
            self.store.save_quotes(rows)
        self._quotes_saved = now

    # ------------------------------------------------------------- views (any thread)
    def status(self, connected: bool) -> dict[str, Any]:
        now = self.clock()
        with self._lock:
            quotes = {s: {"broker_symbol": self.names.get(s), "bid": q["bid"], "ask": q["ask"], "tick_at": _iso(q["tick_at"]),
                          "age_seconds": round(now - q["received"], 1),
                          "fresh": connected and now - q["received"] <= QUOTE_FRESH_SECONDS} for s, q in self.quotes.items()}
            return {"collecting": connected and bool(self.ids), "instruments_resolved": len(self.ids),
                    "instruments_missing": sorted(set(self.aliases) - set(self.ids)) if self.ids else [],
                    "instruments_live": sum(q["fresh"] for q in quotes.values()), "quotes": quotes,
                    "counters": dict(self.counters), "last_candle_stored_at": _iso(self.last_candle_at),
                    "last_error": self.last_error, "database": str(self.store.path)}
