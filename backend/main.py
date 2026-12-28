from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from pathlib import Path
import json
import logging
import os
import threading
import time as monotonic_time
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Query, Request, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from ops import monitor as system_monitor
from ops.control import read_state

load_dotenv()

import market_data
import mt5_terminal
from scanner import analyze_symbol
from strategies import CORE_FIELDS, REGISTRY as STRATEGIES, SHADOW, TRENDLINE, TRENDLINE_V5_SHADOW, MarketInput
from shadow_report import load_shadow_report
from macro import fundamentals_snapshot
from observations import (confirmation_events, record_markets,
                          recent_observations, setup_history, lifecycle_events,
                          record_lifecycle_transition, setup_episodes,
                          latest_broker_symbols, observation_index_stats, outcome_watch_snapshots,
                          performance_observations, snapshots_by_observation_id)
from outcomes import (MARKET_OUTCOMES_FILE, TRADE_OUTCOMES_FILE, append_market_outcome, configured_horizons,
                      derive_market_outcome, list_records, outcomes_for_setup, outcomes_for_setups,
                      present_outcome_keys, record_trade_outcome, resolve_due_market_outcomes)
from analyst import analyze_snapshot
from performance import performance_report, report_end_day, reporting_timezone
from market_time import combined_normalization_status, mt5_epoch_to_utc_iso, normalize_mt5_epoch, utc_iso
from ml_dataset import audit_live_dataset
from strategy_lab import strategy_lab_report
import evaluation
import observations as observation_store
import qualification
from trade_planning import apply_plan
import commercial
from outcome_identity import unique_outcomes
import telegram_notifier
import signal_outcomes
import reports
from strategy_bank import worker as bank_worker
from quant_live import service as quant_live_service
from quant_live.api import router as quant_live_router

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None

LOGGER = logging.getLogger("trading_hub.engine")
DEFAULT_CORS_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173",
                        "http://localhost:4173", "http://127.0.0.1:4173")


def configured_cors_origins() -> list[str]:
    raw = os.getenv("TRADING_HUB_CORS_ORIGINS")
    origins = [part.strip() for part in raw.split(",") if part.strip()] if raw is not None else list(DEFAULT_CORS_ORIGINS)
    for origin in origins:
        parsed = urlsplit(origin)
        if (origin == "*" or parsed.scheme not in {"http", "https"} or not parsed.netloc or
                parsed.path or parsed.query or parsed.fragment):
            raise ValueError("TRADING_HUB_CORS_ORIGINS must contain explicit HTTP(S) origins without paths or wildcards")
    return origins


class LifecycleTransitionRequest(BaseModel):
    to_state: str = Field(min_length=1, max_length=24)
    reason_code: str = Field(default="MANUAL_REVIEW", min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=500)
    metadata: dict[str, Any] = Field(default_factory=dict)


# One MT5 terminal connection is reused across requests. Previously every radar
# poll and health check called initialize()/shutdown(); a health check could
# then shut the connection down in the middle of a concurrent radar scan.
_MT5_LOCK = threading.RLock()
_MT5_SESSION: dict[str, Any] = {"initialized": False, "initializations": 0}


# A terminal may be gone for a moment (LiveUpdate restart, crash, broker maintenance). TradeDen keeps
# running and reattaches by itself; only the owner pauses it (ops.control).
MT5_RETRY_SECONDS = 20.0


def _mt5_state(state: str, detail: str | None = None) -> None:
    """Log a connection transition once, not on every retry."""
    if _MT5_SESSION.get("state") != (state, detail):
        _MT5_SESSION["state"] = (state, detail)
        (LOGGER.info if state == "CONNECTED" else LOGGER.warning)("MT5 %s%s", state, f": {detail}" if detail else "")
        mt5_terminal.log_event(state, detail)


def _mt5_lost(detail: str) -> tuple[bool, str]:
    close_mt5()
    _MT5_SESSION["retry_at"] = monotonic_time.monotonic() + MT5_RETRY_SECONDS
    _mt5_state("LOST", detail)
    return False, f"{detail}; TradeDen stays running and reconnects automatically"


def ensure_mt5() -> tuple[bool, str | None]:
    """Return (connected, error), initializing or re-initializing only when needed.

    Losing the terminal never changes the owner's RUNNING/PAUSED/STOPPED intent. After a loss TradeDen
    reattaches only to a terminal that is already running: it never relaunches one its owner closed.
    """
    if mt5 is None:
        return False, "MetaTrader5 package is unavailable"
    with _MT5_LOCK:
        if read_state()['state'] != 'RUNNING':
            return False, 'Tradeden is paused or stopped; explicitly resume to connect MT5'
        if _MT5_SESSION["initialized"]:
            try:
                terminal = mt5.terminal_info()
                if terminal is None:
                    return _mt5_lost("MT5 terminal closed or restarting")
                # The terminal owns broker reconnection. Reinitializing IPC here can
                # reopen a terminal whose window is in the middle of closing.
                if not getattr(terminal, "connected", True):
                    _mt5_state("BROKER_OFFLINE")
                    return False, 'MT5 broker connection unavailable; waiting for terminal recovery'
                problem = mt5_terminal.identity_error(mt5, terminal)
                if problem:
                    return _mt5_lost(problem)
                _mt5_state("CONNECTED")
                return True, None
            except Exception as exc:
                LOGGER.exception("MT5 liveness check failed")
                return _mt5_lost(f"MT5 liveness check failed ({type(exc).__name__})")
        if monotonic_time.monotonic() < _MT5_SESSION.get('retry_at', 0):
            return False, f'MT5 disconnected; next attempt within {MT5_RETRY_SECONDS:.0f} seconds'
        _MT5_SESSION['retry_at'] = monotonic_time.monotonic() + MT5_RETRY_SECONDS
        if _MT5_SESSION.get("launch_used") and not mt5_terminal.process_running():
            _mt5_state("WAITING_FOR_TERMINAL")
            return False, 'MT5 terminal is not running; open it and TradeDen reconnects automatically'
        _MT5_SESSION["launch_used"] = True
        try:
            connected, error = mt5_terminal.initialize(mt5)
        except Exception as exc:
            LOGGER.exception("MT5 initialization failed")
            connected, error = False, str(exc)
        _MT5_SESSION["initializations"] += 1
        _MT5_SESSION["initialized"] = connected
        if connected:
            _MT5_SESSION['retry_at'] = 0
            _mt5_state("CONNECTED")
            return True, None
        _mt5_state("INIT_FAILED", error)
        return False, error


def close_mt5() -> None:
    with _MT5_LOCK:
        if mt5 is not None and _MT5_SESSION["initialized"]:
            try:
                mt5.shutdown()
            except Exception:
                LOGGER.exception("MT5 shutdown failed")
        _MT5_SESSION["initialized"] = False


def autonomous_market_worker(stop):
    """Observational scans only; reuse the same engine/MT5 session and storage.
    The only scanner: /api/market/radar serves this worker's latest result."""
    while not stop.is_set():
        try:
            market_snapshot()
        except Exception:
            LOGGER.exception("Autonomous observational scan failed")
        stop.wait(WORKER_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if read_state()['state'] != 'RUNNING':
        # Keep the dashboard API available, without starting delivery or scan workers.
        yield
        return
    stop = threading.Event()
    worker = threading.Thread(target=autonomous_market_worker, args=(stop,),
                              name="tradeden-market-scanner", daemon=True)
    worker.start()
    # Telegram alerts run in their own thread (off unless TRADEDEN_TELEGRAM_ALERTS_ENABLED=1),
    # so Telegram delivery can never delay a scan.
    notifier = telegram_notifier.start_notifier(stop)
    # Engine uptime heartbeat (sends nothing) and, when enabled, the authoritative signal
    # outcome resolver and the scheduled Telegram reports: each in its own thread.
    background = [threading.Thread(target=reports.heartbeat_loop, args=(stop,), name="tradeden-heartbeat", daemon=True)]
    if signal_outcomes.enabled():
        fetch = signal_outcomes.mt5_fetch(mt5, ensure_mt5, os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE")) if mt5 else (lambda *a: None)
        background.append(threading.Thread(target=signal_outcomes.run_worker, args=(stop, fetch),
                                           name="tradeden-signal-outcomes", daemon=True))
    if reports.enabled():
        background.append(threading.Thread(target=reports.run_scheduler, args=(stop, report_health), name="tradeden-reports", daemon=True))
    # Strategy Bank (20 experimental strategies): off unless TRADEDEN_STRATEGY_BANK_ENABLED=1; its own
    # thread, its own stores; never sends Telegram unless TRADEDEN_STRATEGY_BANK_TELEGRAM_ENABLED=1 too.
    if bank_worker.enabled() and mt5 is not None:
        background.append(threading.Thread(target=bank_worker.run, args=(stop, mt5, ensure_mt5, mt5_symbol, list(WATCHLIST)),
                                           name="tradeden-strategy-bank", daemon=True))
    # Experimental providers consume this scanner's data; they never open an MT5 session.
    def quant_history(broker, timeframe, start, end):
        with _SCAN_LOCK:
            if mt5 is None:
                return None
            return signal_outcomes.mt5_fetch(mt5, ensure_mt5, os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE"))(broker, timeframe, start, end)
    quant_worker = quant_live_service.start(stop, quant_history)
    # Signal publication (V7): scoring, gate, lifecycle tracking and community Telegram outbox.
    # TRADEDEN_PUBLICATION_ENABLED: 1 = on, 0 = off, unset = starts only once publication is armed (governance below).
    # It reads bars only and has no order capability.
    def publication_bars(symbol, timeframe, start, end):
        broker = mt5_symbol(symbol)
        if broker is None:
            return None
        return quant_history(broker, timeframe, start, end)
    from publication import service as publication_service
    publication_worker = publication_service.start(stop, publication_bars)
    # Paper signal record (reads Strategy Bank records only; no Telegram, no orders). Off unless
    # TRADEDEN_PAPER_RECORDER_ENABLED=1; independent of the publication worker above.
    from publication import paper as publication_paper
    paper_recorder = publication_paper.start(stop)
    # Autonomous strategy governance (daily evidence-based promotion/demotion; starts the publication
    # worker only once publication is armed: PRODUCTION strategy + verified destination + no emergency stop).
    from publication import governance as publication_governance
    governance_worker = publication_governance.start(stop, publication_bars)
    # Gold/Bitcoin intelligence briefings: preview generation only unless separately approved and flagged.
    from market_intel import briefings as intel_briefings
    intel_briefings.start(stop)
    # Read-only cTrader Open API account link (DEMO only, OAuth "accounts" scope); idles until authorised.
    ctrader_account = ctrader_openapi_service.start(stop, {s: SYMBOL_ALIASES.get(s, [s]) for s in WATCHLIST})
    background.append(threading.Thread(target=system_monitor.loop, args=(stop,), name="tradeden-system-monitor", daemon=True))
    for thread in background:
        thread.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=5)
        for thread in [notifier, quant_worker, publication_worker, paper_recorder, governance_worker, ctrader_account, *background]:
            if thread is not None:
                thread.join(timeout=5)
        # Serialize shutdown with scans and browser requests.
        with _SCAN_LOCK:
            close_mt5()


app = FastAPI(title="Trading Hub Market Engine", version="0.3.0", lifespan=lifespan)
commercial.install(app)
from intelligence_chart import router as chart_router
app.include_router(chart_router)
app.include_router(quant_live_router)
from scalper_journal import router as scalper_router
app.include_router(scalper_router)
from research_overview import router as research_router
app.include_router(research_router)
from product.api import router as product_router
app.include_router(product_router)
from intelligence_api import router as intelligence_router
app.include_router(intelligence_router)
from ctrader_openapi.api import router as ctrader_openapi_router
from ctrader_openapi import service as ctrader_openapi_service
app.include_router(ctrader_openapi_router)
from publication.api import router as publication_router
app.include_router(publication_router)
from quant_research.api import router as quant_research_router
app.include_router(quant_research_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=configured_cors_origins(),
    allow_credentials=os.getenv("TRADING_HUB_AUTH_MODE") == "oidc",
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Accept", "Content-Type", "X-CSRF-Token"],
)


@app.get("/api/ready")
def readiness():
    """Cheap monitoring probe: never queries MT5 or rebuilds storage indexes."""
    from fastapi.responses import JSONResponse
    _, scan, freshness = latest_scan()
    completed_status = freshness.get("result_status", scan.get("status"))
    ready = (completed_status == "CONNECTED" and
             freshness["status"] == "FRESH" and scan.get("market_count", 0) > 0)
    database_ready = True
    if os.getenv("TRADING_HUB_AUTH_MODE") == "oidc":
        try:
            database_ready = commercial.store().healthy()
        except Exception:
            database_ready = False
    ready = ready and database_ready
    return JSONResponse(status_code=200 if ready else 503, content={
        "ready": ready, "scan_status": scan.get("status"),
        "age_seconds": freshness["age_seconds"], "database_ready": database_ready, "execution_enabled": False})


@app.get("/api/market/opportunities")
def trade_opportunities():
    """Only current, requalified plans; historical confirmations stay research evidence."""
    markets, _, freshness = latest_scan()
    opportunities = []
    if freshness["status"] == "FRESH":
        for market in markets:
            for plan in market.get("strategies", []):
                if plan.get("trade_qualified") is not True or plan.get("mode") != "LIVE":
                    continue
                current = {**market, **plan, "tick_age_seconds":
                           (market.get("tick_age_seconds") or 0) + (freshness.get("age_seconds") or 0)}
                if market.get("tick_age_seconds") is None:
                    current["tick_age_seconds"] = None
                if (qualification.qualify(current) or {}).get("qualified"):
                    current.pop("strategies", None)
                    opportunities.append({**current, "trade_qualified": True})
    return {"opportunities": opportunities, "execution_enabled": False, "freshness": freshness}

SYMBOL_ALIASES = {
    "XAUUSD": ["XAUUSD", "GOLD"],
    "NAS100": ["NAS100", "US100", "USTEC", "NAS"],
    "US500": ["US500", "SPX500", "SP500"],
    "BTCUSD": ["BTCUSD", "BTCUSDm", "BTCUSD.r"],
    "ETHUSD": ["ETHUSD", "ETHUSDm", "ETHUSD.r"],
    "EURUSD": ["EURUSD"],
    "GBPUSD": ["GBPUSD"],
    "USDJPY": ["USDJPY"],
    "USDCHF": ["USDCHF"],
    "USDCAD": ["USDCAD"],
    "AUDUSD": ["AUDUSD"],
    "NZDUSD": ["NZDUSD"],
    "XAGUSD": ["XAGUSD", "SILVER"],
    "EURJPY": ["EURJPY"],
    "GBPJPY": ["GBPJPY"],
    "GER40": ["GER40", "DE40", "DAX40"],   # IC Markets: DE40
}
# The official Trading Hub market universe (product-facing names; the broker's
# actual symbol is resolved through SYMBOL_ALIASES, e.g. GER40 -> DE40,
# NAS100 -> USTEC). Markets keep the product-facing name as "symbol" and the
# broker's name as "broker_symbol".
OFFICIAL_UNIVERSE = ("XAUUSD", "BTCUSD", "ETHUSD", "EURUSD", "GBPUSD",
                     "GBPJPY", "USDJPY", "NAS100", "US500", "GER40")
# Extra instruments scanned in addition (the former watchlist's other symbols).
# TRADING_HUB_EXTRA_SYMBOLS overrides them: a comma-separated list, or empty
# to scan only the official universe.
DEFAULT_EXTRA_SYMBOLS = ("USDCHF", "USDCAD", "AUDUSD", "NZDUSD", "XAGUSD", "EURJPY")


def configured_watchlist(raw: str | None = None) -> list[str]:
    extras = DEFAULT_EXTRA_SYMBOLS if raw is None else [part.strip().upper() for part in raw.split(",") if part.strip()]
    watchlist = list(OFFICIAL_UNIVERSE)
    for symbol in extras:
        if symbol not in watchlist:
            watchlist.append(symbol)
    return watchlist


WATCHLIST = configured_watchlist(os.getenv("TRADING_HUB_EXTRA_SYMBOLS"))
ENGINE_STARTED = datetime.now(timezone.utc)
_SCAN_LOCK = threading.RLock()          # one scan (and MT5 shutdown) at a time
# Scan status and the latest completed scan result. Guarded by their own lock, so
# readers (/api/health, /api/market/radar) never wait for a scan in progress.
_STATE_LOCK = threading.RLock()
_LAST_SCAN: dict[str, Any] = {"status": "NOT_SCANNED", "started_at": None,
                              "completed_at": None, "market_count": 0, "error": None,
                              "elapsed_ms": None}
_LAST_RESULT: dict[str, Any] = {"markets": [], "sequence": 0, "completed_at": None}
WORKER_INTERVAL_SECONDS = 30
# Radar data older than this is reported STALE (a scan currently takes tens of seconds
# and the worker waits WORKER_INTERVAL_SECONDS between scans).
RADAR_STALE_SECONDS = 180

# The bridge heartbeat file also contains login, server, balance and equity.
# Only these non-identifying fields may leave the engine.
BRIDGE_PUBLIC_FIELDS = ("bridge", "version", "terminal_build", "symbol", "execution_enabled")
BRIDGE_STALE_SECONDS = 60


def mt5_bridge_heartbeat() -> dict[str, Any]:
    """Read the optional MQL5 read-only bridge heartbeat (public-safe summary)."""
    configured = os.getenv("TRADING_HUB_BRIDGE_FILE")
    if configured:
        path = Path(configured)
    else:
        appdata = os.getenv("APPDATA")
        path = Path(appdata) / "MetaQuotes" / "Terminal" / "Common" / "Files" / "trading_hub_heartbeat.json" if appdata else None
    if path is None or not path.exists():
        return {"connected": False, "status": "OFFLINE"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        age = max(0.0, monotonic_time.time() - path.stat().st_mtime)
        status = "CONNECTED" if age <= BRIDGE_STALE_SECONDS else "STALE"
        public = {key: data[key] for key in BRIDGE_PUBLIC_FIELDS if key in data}
        return {"connected": status == "CONNECTED", "status": status, "age_seconds": round(age, 1), **public}
    except Exception as exc:
        return {"connected": False, "status": "UNREADABLE", "error": type(exc).__name__}


def normalize_symbol(symbol: str) -> str:
    return symbol.replace("USDr", "").replace(".r", "").upper()


# Resolved broker symbols, so a scan does not repeat the symbol_select/symbol_info
# probing for every symbol every time. Scoped to the MT5 module and terminal session
# (cleared on reconnect); a symbol whose quote/info later fails is dropped and
# re-resolved; a failed resolution is retried after SYMBOL_RETRY_SECONDS.
SYMBOL_RETRY_SECONDS = 300.0
_SYMBOL_CACHE: dict[str, Any] = {"owner": None, "session": None, "resolved": {}, "missing": {}}
_SYMBOL_LOCK = threading.Lock()


def mt5_symbol(symbol: str) -> str | None:
    if mt5 is None:
        return None
    with _SYMBOL_LOCK:
        if _SYMBOL_CACHE["owner"] is not mt5 or _SYMBOL_CACHE["session"] != _MT5_SESSION["initializations"]:
            _SYMBOL_CACHE.update(owner=mt5, session=_MT5_SESSION["initializations"], resolved={}, missing={})
        if symbol in _SYMBOL_CACHE["resolved"]:
            return _SYMBOL_CACHE["resolved"][symbol]
        retry_at = _SYMBOL_CACHE["missing"].get(symbol)
        if retry_at is not None and monotonic_time.monotonic() < retry_at:
            return None
    actual = resolve_mt5_symbol(symbol)
    with _SYMBOL_LOCK:
        if _SYMBOL_CACHE["owner"] is mt5:
            if actual:
                _SYMBOL_CACHE["resolved"][symbol] = actual
                _SYMBOL_CACHE["missing"].pop(symbol, None)
            else:
                _SYMBOL_CACHE["missing"][symbol] = monotonic_time.monotonic() + SYMBOL_RETRY_SECONDS
    return actual


def forget_mt5_symbol(symbol: str) -> None:
    """Drop a cached resolution (its quote or info failed), so the next scan resolves it again."""
    with _SYMBOL_LOCK:
        _SYMBOL_CACHE["resolved"].pop(symbol, None)


def resolve_mt5_symbol(symbol: str) -> str | None:
    """The broker's name for a product symbol, probed through the terminal (uncached)."""
    if mt5 is None:
        return None

    candidates = SYMBOL_ALIASES.get(symbol, [symbol])

    # Prefer exact broker symbols first. IC Markets' Market Watch commonly
    # exposes clean names such as XAUUSD, USTEC, US500, EURUSD and BTCUSD.
    expanded = []
    for base in candidates:
        for candidate in [base, base + "r", base + ".r", base + "m", base + ".m"]:
            if candidate not in expanded:
                expanded.append(candidate)

    for candidate in expanded:
        try:
            # Selecting the symbol makes the Python MT5 bridge see symbols
            # that are available in the terminal but not currently selected.
            mt5.symbol_select(candidate, True)
            if mt5.symbol_info(candidate) is not None:
                return candidate
        except Exception:
            continue

    # Final fallback: discover the broker's actual symbol by matching the
    # requested base against the terminal's available symbol names.
    try:
        available = mt5.symbols_get() or []
        names = [str(item.name) for item in available]
        for base in candidates:
            base_upper = base.upper()
            matches = [
                name for name in names
                if name.upper() == base_upper
                or name.upper().startswith(base_upper)
                or name.upper().endswith(base_upper)
            ]
            for name in matches:
                try:
                    mt5.symbol_select(name, True)
                    if mt5.symbol_info(name) is not None:
                        return name
                except Exception:
                    continue
    except Exception:
        pass

    return None


_BASIS_WARNED = False


def session_context(rows: list[dict[str, Any]], price: float) -> dict[str, Any]:
    """Session context for the live trendline version. trendline-first-v4 selects the
    London session through the verified MT5 time basis (TRADING_HUB_MT5_SOURCE_TIMEZONE);
    without a basis the London range is unavailable (fail closed). The pre-v4 logic
    (raw epochs read as UTC) is LegacyTrendlineStrategy / session_time.legacy_bar_time."""
    global _BASIS_WARNED
    basis = os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE")
    if not basis and not _BASIS_WARNED:
        _BASIS_WARNED = True
        LOGGER.warning("TRADING_HUB_MT5_SOURCE_TIMEZONE is not set: trendline London session range unavailable")
    return STRATEGIES.get(TRENDLINE).session_context(rows, price, datetime.now(timezone.utc), basis)


_STRATEGY_SETUP_FIELDS = ("setup_id", "observation_id", "lifecycle_state", "episode_suppressed")


def _strategy_entry(result, setup: dict[str, Any] | None) -> dict[str, Any]:
    """One markets[i].strategies[] item: the strategy's decisions and its episode."""
    entry: dict[str, Any] = {"strategy_id": result.strategy_id, "strategy_version": result.strategy_version,
                             "mode": result.mode, "status": "OK" if result.ok else "ERROR"}
    if not result.ok:
        entry["error"] = type(result.error).__name__
        return entry
    entry.update({name: result.core(name) for name in CORE_FIELDS})
    entry["setup_family"] = result.payload.get("setup_family")
    if setup and "qualification" in setup:
        # The executable-price qualification (qualification.py) may have withdrawn the confirmation.
        entry["confirmed"] = setup.get("strategy_valid") is True
        entry["qualification"] = setup["qualification"]
        entry.update({key: setup.get(key) for key in ("entry", "stop_loss", "take_profit", "pattern_strength", "trade_qualified", "plan_evidence")})
        entry["round_trip_cost_price"] = setup["qualification"].get("additional_cost_price")
    entry.update({key: setup[key] for key in _STRATEGY_SETUP_FIELDS if setup and key in setup})
    return entry


def _attach_strategies(scanned: list[tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]]) -> None:
    for market, results, setups in scanned:
        market["strategies"] = [_strategy_entry(result, market if strategy_id == TRENDLINE else setups.get(strategy_id))
                                for strategy_id, result in results.items()]


def market_snapshot() -> list[dict[str, Any]]:
    """Run one full scan and publish it as the latest result. Called by the autonomous
    worker (the only scanner); readers use latest_scan() and never start a scan."""
    with _SCAN_LOCK:
        markets = _market_snapshot()
        with _STATE_LOCK:
            _LAST_RESULT.update(markets=markets, sequence=_LAST_RESULT["sequence"] + 1,
                                completed_at=_LAST_SCAN.get("completed_at"), status=_LAST_SCAN.get("status"))
        return markets


def latest_scan(now: datetime | None = None) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """(markets, scan status, freshness) of the latest completed scan, without scanning."""
    with _STATE_LOCK:
        markets, scan = _LAST_RESULT["markets"], dict(_LAST_SCAN)
        sequence, completed_at = _LAST_RESULT["sequence"], _LAST_RESULT["completed_at"]
        result_status = (_LAST_RESULT.get("status", scan.get("status")) if completed_at else scan.get("status"))
    completed = parse_health_time(completed_at)
    age = max(0.0, ((now or datetime.now(timezone.utc)) - completed).total_seconds()) if completed else None
    freshness = {"sequence": sequence, "completed_at": completed_at, "age_seconds": None if age is None else round(age, 1),
                 "status": "NOT_SCANNED" if age is None else "FRESH" if age <= RADAR_STALE_SECONDS else "STALE",
                 "scanning": scan.get("status") == "SCANNING", "elapsed_ms": scan.get("elapsed_ms"),
                 "source": "autonomous_worker", "interval_seconds": WORKER_INTERVAL_SECONDS,
                 "stale_after_seconds": RADAR_STALE_SECONDS}
    freshness["result_status"] = result_status
    return markets, scan, freshness


# Symbols the latest scan skipped because the terminal's history was behind its live ticks.
LAGGING_HISTORY: dict[str, list[str]] = {}
# M1 is left out: an ask-only tick can open a minute without a bid bar, so M1 lag is not proof.
HISTORY_SECONDS = {"M5": 300, "M15": 900, "H1": 3600, "H4": 14400, "D1": 86400}


def _market_snapshot() -> list[dict[str, Any]]:
    started_clock = datetime.now(timezone.utc)
    started = monotonic_time.perf_counter()
    with _STATE_LOCK:
        _LAST_SCAN.update(status="SCANNING", started_at=utc_iso(started_clock), error=None)
    if mt5 is None:
        with _STATE_LOCK:
            _LAST_SCAN.update(status="MT5_UNAVAILABLE", completed_at=utc_iso(datetime.now(timezone.utc)),
                              market_count=0, error="MetaTrader5 package is unavailable",
                              elapsed_ms=round((monotonic_time.perf_counter() - started) * 1000, 2))
        return []
    initialized, initialize_error = ensure_mt5()
    if not initialized:
        with _STATE_LOCK:
            _LAST_SCAN.update(status="MT5_OFFLINE", completed_at=utc_iso(datetime.now(timezone.utc)),
                              market_count=0, error=initialize_error,
                              elapsed_ms=round((monotonic_time.perf_counter() - started) * 1000, 2))
        return []

    lagging: dict[str, list[str]] = {}
    markets: list[dict[str, Any]] = []
    # Setups of enabled strategies other than trendline; the top-level market
    # fields stay the trendline setup, so these are persisted as their own episodes.
    strategy_markets: list[dict[str, Any]] = []
    scanned: list[tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]] = []
    bars_by_symbol: dict[str, list[dict[str, Any]]] = {}
    # Timeframes to collect: enabled strategies' declared needs + shared H4/D1 context.
    data_plan = market_data.plan_for(STRATEGIES)
    data_plan = market_data.merge_requirements([data_plan, quant_live_service.requirements()])
    strategy_results: dict[str, dict[str, int]] = {}
    try:
        for requested in WATCHLIST:
            actual = mt5_symbol(requested)
            if not actual:
                continue
            tick = mt5.symbol_info_tick(actual)
            info = mt5.symbol_info(actual)
            rates = mt5.copy_rates_from_pos(actual, mt5.TIMEFRAME_M15, 0, 300)
            h1_rates = mt5.copy_rates_from_pos(actual, mt5.TIMEFRAME_H1, 0, 160)
            if not tick or not info:
                forget_mt5_symbol(requested)     # re-resolved on the next scan
            if not tick or not info or rates is None or h1_rates is None:
                continue
            received_at = datetime.now(timezone.utc)
            source_basis = os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE")
            bar_provenance = normalize_mt5_epoch(rates[-1]["time"], source_basis)
            raw_tick_epoch = (float(tick.time_msc) / 1000 if getattr(tick, "time_msc", 0)
                              else float(tick.time) if getattr(tick, "time", 0) else None)
            tick_provenance = normalize_mt5_epoch(raw_tick_epoch, source_basis)
            source_timestamp_quality = combined_normalization_status(bar_provenance, tick_provenance)
            bid = float(tick.bid or 0)
            ask = float(tick.ask or 0)
            raw_last = float(info.last or 0)
            if (bid <= 0 and ask <= 0 and raw_last <= 0):
                continue

            price = (bid + ask) / 2 if bid and ask else float(info.last or bid or ask or 0)
            rows = [{
                "time": float(r["time"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
            } for r in rates]
            # Outcome bars only enter the UTC outcome engine when the MT5 clock
            # basis was explicitly verified. Scanner rows remain untouched.
            normalized_bars = []
            for raw_rate in rates:
                stamp = normalize_mt5_epoch(raw_rate["time"], source_basis)
                if stamp.get("normalization_status") != "VERIFIED":
                    normalized_bars = []
                    break
                normalized_bars.append({"time": datetime.fromisoformat(stamp["normalized_utc"]).timestamp(),
                    "open": float(raw_rate["open"]), "high": float(raw_rate["high"]),
                    "low": float(raw_rate["low"]), "close": float(raw_rate["close"])})
            if normalized_bars:
                bars_by_symbol[normalize_symbol(requested)] = normalized_bars
            higher_rows = [{
                "time": float(r["time"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
            } for r in h1_rates]
            context = session_context(rows, price)
            current_spread = abs(ask - bid) if ask and bid else 0
            # Market context by timeframe (tick_volume kept as the broker reports it).
            # M15/H1 reuse the bars fetched above; the rows/higher_rows the trendline
            # strategy reads are unchanged.
            quant_spreads = quant_live_service.enabled()
            bars, unavailable = market_data.fetch_timeframes(mt5, actual, data_plan, fetched={
                "M15": market_data.bars_from_rates(rates, include_spread=quant_spreads),
                "H1": market_data.bars_from_rates(h1_rates, include_spread=quant_spreads)}, include_spread=quant_spreads)
            # The tick was read before the bars, so a bar series that ends before it is still being
            # synchronised by the terminal and its newest bar is half-built. Skip the symbol until it
            # catches up instead of treating that bar as a closed candle.
            behind = mt5_terminal.history_lag(bars, raw_tick_epoch, HISTORY_SECONDS)
            if behind:
                lagging[normalize_symbol(requested)] = behind
                bars_by_symbol.pop(normalize_symbol(requested), None)
                continue
            if quant_spreads:
                try:
                    mode = getattr(info, "trade_mode", None)
                    full = getattr(mt5, "SYMBOL_TRADE_MODE_FULL", 4)
                    long_only = getattr(mt5, "SYMBOL_TRADE_MODE_LONGONLY", 1)
                    short_only = getattr(mt5, "SYMBOL_TRADE_MODE_SHORTONLY", 2)
                    from quant_live.costs import commission_price
                    quant_live_service.offer(normalize_symbol(requested), actual, bars,
                        {"bid": bid, "ask": ask, "raw_tick_at": raw_tick_epoch, "received_at": received_at.timestamp()},
                        {"point": float(info.point), "tick_size": float(getattr(info, "trade_tick_size", 0) or 0),
                         "tick_size_source": "MT5_SYMBOL_INFO_TRADE_TICK_SIZE",
                         "tradable_long": mode in (full, long_only), "tradable_short": mode in (full, short_only),
                         "commission_price": commission_price(normalize_symbol(requested)), "cost_basis": "assumed research schedule; account charges unverified",
                         "swap_mode": getattr(info, "swap_mode", None), "swap_long": getattr(info, "swap_long", None),
                         "swap_short": getattr(info, "swap_short", None), "swap_rollover3days": getattr(info, "swap_rollover3days", None)},
                        source_basis, normalize_mt5_epoch)
                except Exception:
                    LOGGER.exception("Experimental lab handoff rejected; legacy scan continues")
            # The registry runs the enabled strategies (only trendline). Market fields
            # stay the trendline payload exactly; strategy metadata is not added yet.
            results = STRATEGIES.evaluate(MarketInput(actual, rows, spread=current_spread,
                                                      session_context=context, higher_rows=higher_rows,
                                                      bars=bars, unavailable_timeframes=unavailable))
            tick_utc = tick_provenance.get("normalized_utc") if tick_provenance.get("normalization_status") == "VERIFIED" else None
            tick_age = ((received_at - datetime.fromisoformat(tick_utc)).total_seconds()
                        if tick_utc else None)
            for strategy_id, result in results.items():
                tally = strategy_results.setdefault(strategy_id, {"ok": 0, "error": 0})
                tally["ok" if result.ok else "error"] += 1
            trendline = results[TRENDLINE]
            if trendline.error is not None:
                raise trendline.error
            scan = trendline.payload
            reference = float(rows[-97]["close"]) if len(rows) >= 97 else float(rows[0]["close"])
            change_pct = ((price - reference) / reference * 100) if reference else 0.0
            candle_age = (raw_tick_epoch - float(rates[-1]["time"])) if raw_tick_epoch is not None else None
            source_time = (bar_provenance.get("normalized_utc")
                if source_timestamp_quality == "VERIFIED" else None)
            quote = {
                "symbol": normalize_symbol(requested),
                "broker_symbol": actual,
                "price": price,
                "bid": bid,
                "ask": ask,
                "spread": current_spread,
                "change_pct": change_pct,
            }
            provenance = {
                **context,
                "source_timestamp": source_time,
                "backend_received_at": utc_iso(received_at),
                "tick_age_seconds": tick_age,
                "candle_age_seconds": candle_age,
                "time_provenance": {"bar_open_time": bar_provenance,
                    "tick_time": tick_provenance,
                    "backend_received_at": utc_iso(received_at),
                    "observation_time": None,
                    "source_time_basis": source_basis or "UNVERIFIED",
                    "timezone_normalization_status": source_timestamp_quality,
                    "raw_mt5_tick_time_msc": int(tick.time_msc) if getattr(tick, "time_msc", 0) else None},
                "timeframe": "M15",
                "higher_timeframes": ["H1"],
                "received_bars": len(rows),
                "source": "MT5",
                "timestamp": utc_iso(datetime.now(timezone.utc)),
                "market_data": market_data.summary(bars, unavailable, requested in OFFICIAL_UNIVERSE),
            }
            # The top-level market is the live trendline's result; its strategy_id is stamped so
            # its records are never attributed to the retired "trendline" (v4) by default.
            precision = {"digits": getattr(info, "digits", None), "point": getattr(info, "point", None),
                         "tick_size": getattr(info, "trade_tick_size", None)}
            market = qualification.apply(apply_plan({**quote, **scan, **provenance, **precision, "strategy_id": TRENDLINE}, bars))
            setups: dict[str, dict[str, Any]] = {}
            for strategy_id, result in results.items():
                if strategy_id == TRENDLINE or not result.ok:
                    continue
                strategy = STRATEGIES.get(strategy_id)
                setups[strategy_id] = {**quote, **result.payload, **provenance, **precision, "timeframe": strategy.timeframe,
                    "higher_timeframes": list(strategy.higher_timeframes), "strategy_id": strategy_id,
                    "strategy_version": result.strategy_version, "strategy_mode": result.mode}
                apply_plan(setups[strategy_id], bars)
                qualification.apply(setups[strategy_id])
            markets.append(market)
            strategy_markets.extend(setups.values())
            scanned.append((market, results, setups))
        if lagging != LAGGING_HISTORY:
            LOGGER.warning("MT5 history behind live ticks, symbols skipped this scan: %s", lagging or "none (caught up)")
        LAGGING_HISTORY.clear()
        LAGGING_HISTORY.update(lagging)
    except Exception as exc:
        LOGGER.exception("Market scan failed")
        with _STATE_LOCK:
            _LAST_SCAN.update(status="SCAN_ERROR", completed_at=utc_iso(datetime.now(timezone.utc)),
                              market_count=len(markets), error=str(exc),
                              elapsed_ms=round((monotonic_time.perf_counter() - started) * 1000, 2))
        return []
    try:
        record_markets(markets + strategy_markets)
        confirmations = confirmation_events()
        # Indexed equivalents of the former full-log scans: only snapshots that the
        # resolver can act on are loaded (see observations.outcome_watch_snapshots).
        horizons = configured_horizons()
        snapshots_by_id = snapshots_by_observation_id(str(row.get("observation_id")) for row in confirmations)
        claimed = {str(snapshot.get("observation_id") or "") for snapshot in
                   (snapshots_by_id.get(str(row.get("observation_id"))) for row in confirmations) if snapshot}
        # Keys of the stored outcomes, maintained incrementally (no full read of the outcome file).
        present = present_outcome_keys(MARKET_OUTCOMES_FILE)
        watch_snapshots = outcome_watch_snapshots(claimed, {symbol for symbol, bars in bars_by_symbol.items() if bars},
                                                  present, horizons)
        due = resolve_due_market_outcomes(confirmations, snapshots_by_id, bars_by_symbol,
                                           [], horizons, watch_snapshots=watch_snapshots, present=present)
        for outcome in due:
            append_market_outcome(outcome)
    except Exception as exc:
        LOGGER.exception("Market scan persistence or outcome resolution failed")
        with _STATE_LOCK:
            _LAST_SCAN.update(status="STORAGE_ERROR", completed_at=utc_iso(datetime.now(timezone.utc)),
                              market_count=len(markets), error=str(exc),
                              elapsed_ms=round((monotonic_time.perf_counter() - started) * 1000, 2))
        _attach_strategies(scanned)
        return markets
    _attach_strategies(scanned)
    with _STATE_LOCK:
        _LAST_SCAN.update(status="CONNECTED" if markets else "NO_MARKETS",
                          completed_at=utc_iso(datetime.now(timezone.utc)), market_count=len(markets),
                          error=None, elapsed_ms=round((monotonic_time.perf_counter() - started) * 1000, 2),
                          strategy_results=strategy_results)
    return markets


@app.get("/api/system/status")
def system_status(request: Request):
    """Every component judged by data flow (see ops/monitor.py), not by whether this API answers."""
    if os.getenv("TRADING_HUB_AUTH_MODE", "private") != "private" or not request.client or \
            request.client.host not in ("127.0.0.1", "::1", "testclient"):
        raise HTTPException(403, "Local owner view only")
    return system_monitor.build()


@app.get("/api/health")
def health():
    connected = False
    terminal = None
    account = None
    symbols = 0
    error = None
    bridge = mt5_bridge_heartbeat()

    if mt5 is not None:
        try:
            connected, error = ensure_mt5()
            if connected:
                info = mt5.terminal_info()
                acct = mt5.account_info()
                terminal = {
                    "connected": bool(info),
                    "version": ".".join(map(str, mt5.version() or [])) if mt5.version() else None,
                }
                # Never expose login/server: /api/health is readable by any allowed origin.
                account = {"available": acct is not None}
                symbols = int(mt5.symbols_total() or 0)
        except Exception as exc:
            error = str(exc)

    now = datetime.now(timezone.utc)
    with _STATE_LOCK:                 # never waits for a scan in progress
        scan = dict(_LAST_SCAN)
    last_scan = parse_health_time(scan.get("completed_at"))
    scan_age = max(0.0, (now - last_scan).total_seconds()) if last_scan else None
    freshness = ("UNKNOWN" if scan_age is None else "FRESH" if scan_age <= RADAR_STALE_SECONDS else "STALE")
    data_dir = observation_store.DATA_DIR
    storage = {}
    for name in ("setup_observations.jsonl", "setup_lifecycle.jsonl", "setup_confirmations.jsonl",
                 "market_outcomes.jsonl", "trade_outcomes.jsonl"):
        path = data_dir / name
        try:
            stat = path.stat()
            storage[name] = {"status": "AVAILABLE", "bytes": stat.st_size}
            if name == "setup_observations.jsonl":
                storage[name]["index"] = observation_index_stats()
        except FileNotFoundError:
            storage[name] = {"status": "NOT_CREATED", "bytes": 0}
        except OSError as exc:
            storage[name] = {"status": "UNAVAILABLE", "bytes": None, "error": str(exc)}

    shadow = shadow_diagnostics(scan)
    return {
        "ok": True,
        "status": "CONNECTED" if connected else "DEGRADED",
        "service": "trading-hub-market-engine",
        "engine_version": "0.4.0",
        "strategy": STRATEGIES.get(TRENDLINE).version,
        "strategy_id": TRENDLINE,
        "strategies": [{"strategy_id": item["strategy_id"], "version": item["version"], "status": item["status"]} for item in STRATEGIES.describe()],
        "execution_enabled": False,
        "process_control": read_state(),
        "mt5_available": mt5 is not None,
        "mt5_connected": connected,
        "mt5_status": "CONNECTED" if connected else "OFFLINE" if mt5 is not None else "UNAVAILABLE",
        "scanner_status": "READY" if callable(analyze_symbol) else "UNAVAILABLE",
        "data_freshness": {"status": freshness, "last_scan_at": scan.get("completed_at"),
                           "age_seconds": scan_age, "market_count": scan.get("market_count", 0)},
        "last_scan": scan,
        "source_time_basis": os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE") or "UNVERIFIED",
        "storage": storage,
        "terminal": terminal,
        "account": account,
        "symbols": symbols,
        "bridge": bridge,
        "uptime_started": utc_iso(ENGINE_STARTED),
        "error": error,
        # Additive: SHADOW (observational) strategies and whether the last scan ran them.
        "shadow_strategies": shadow,
        "trendline_v5_shadow": next((item["state"] for item in shadow if item["strategy_id"] == TRENDLINE_V5_SHADOW), "NOT_REGISTERED"),
        "telegram_alerts": telegram_notifier.status(),
        "signal_outcomes": {"enabled": signal_outcomes.enabled(), **signal_outcomes.status()},
        "telegram_reports": reports.status(),
        "strategy_bank": bank_worker.status(),
    }


def shadow_state(strategy_id: str, scan: dict[str, Any]) -> str:
    """RUNNING when the last completed scan evaluated the shadow strategy without errors."""
    tally = (scan.get("strategy_results") or {}).get(strategy_id)
    if not tally:
        return "WAITING_FOR_SCAN"
    if tally.get("error") and not tally.get("ok"):
        return "ERROR"
    return "PARTIAL_ERRORS" if tally.get("error") else "RUNNING"


def shadow_diagnostics(scan: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"strategy_id": item["strategy_id"], "version": item["version"], "mode": item["status"],
             "state": shadow_state(str(item["strategy_id"]), scan),
             "last_scan_results": (scan.get("strategy_results") or {}).get(item["strategy_id"])}
            for item in STRATEGIES.describe() if item["status"] == SHADOW]


def parse_health_time(value: Any) -> datetime | None:
    from market_time import parse_aware_utc
    return parse_aware_utc(value)


@app.get("/api/market/diagnostics/mt5-time")
def mt5_time_diagnostic(symbols: str | None = None, bars: int = 8):
    """Read-only comparison of MT5 bar/tick epochs against the backend UTC clock."""
    from fastapi import HTTPException
    if mt5 is None:
        raise HTTPException(status_code=503, detail="MetaTrader5 package is unavailable")
    if not ensure_mt5()[0]:
        raise HTTPException(status_code=503, detail="MT5 terminal is unavailable")

    before = datetime.now(timezone.utc)
    try:
        broker_symbols: dict[str, str] = {}
        broker_symbols.update(latest_broker_symbols())
        requested = [part.strip().upper() for part in symbols.split(",") if part.strip()] if symbols else [
            symbol for symbol in ("XAUUSD", "EURUSD", "NAS100", "US500")
            if symbol in broker_symbols]
        requested = list(dict.fromkeys(requested))[:8]
        limit = max(3, min(int(bars), 12))
        result = []
        for symbol in requested:
            actual = broker_symbols.get(symbol)
            if not actual:
                continue
            rates = mt5.copy_rates_from_pos(actual, mt5.TIMEFRAME_M15, 0, limit)
            tick = mt5.symbol_info_tick(actual)
            sampled_at = datetime.now(timezone.utc)
            if rates is None:
                result.append({"symbol": symbol, "broker_symbol": actual,
                               "error": "MT5 returned no M15 rates"})
                continue
            candle_rows = []
            source_basis = os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE")
            for rate in rates:
                opened = datetime.fromtimestamp(float(rate["time"]), tz=timezone.utc)
                normalized = normalize_mt5_epoch(rate["time"], source_basis)
                candle_rows.append({"open_epoch": float(rate["time"]),
                    "open_time_utc": utc_iso(opened),
                    "interpreted_source_time": normalized["interpreted_source_time"],
                    "normalized_utc": normalized["normalized_utc"],
                    "normalization_status": normalized["normalization_status"],
                    "normalization_reason": normalized.get("normalization_reason"),
                    "source_time_basis": normalized.get("source_time_basis"),
                    "scheduled_close_utc": utc_iso(opened + timedelta(minutes=15)),
                    "open": float(rate["open"]), "high": float(rate["high"]),
                    "low": float(rate["low"]), "close": float(rate["close"])})
            tick_epoch = float(tick.time_msc) / 1000 if tick and getattr(tick, "time_msc", 0) else float(tick.time) if tick else None
            tick_utc = datetime.fromtimestamp(tick_epoch, tz=timezone.utc) if tick_epoch is not None else None
            tick_normalized = normalize_mt5_epoch(tick_epoch, source_basis)
            latest = max(candle_rows, key=lambda row: row["open_epoch"]) if candle_rows else None
            last_returned = candle_rows[-1] if candle_rows else None
            open_age = (sampled_at - datetime.fromtimestamp(latest["open_epoch"], tz=timezone.utc)).total_seconds() if latest else None
            result.append({"symbol": symbol, "broker_symbol": actual,
                "backend_utc_at_sample": utc_iso(sampled_at),
                "tick_timestamp_utc_epoch_interpretation": utc_iso(tick_utc) if tick_utc else None,
                "raw_tick_epoch": tick_epoch,
                "normalized_tick_utc": tick_normalized["normalized_utc"],
                "tick_normalization_status": tick_normalized["normalization_status"],
                "tick_normalization_reason": tick_normalized.get("normalization_reason"),
                "source_time_basis": tick_normalized.get("source_time_basis"),
                "tick_minus_backend_seconds": (tick_utc - sampled_at).total_seconds() if tick_utc else None,
                "latest_bar": latest,
                "last_returned_bar": last_returned,
                "rates_returned_chronologically": all(candle_rows[i]["open_epoch"] <= candle_rows[i + 1]["open_epoch"]
                                                        for i in range(len(candle_rows) - 1)),
                "latest_bar_open_age_seconds": open_age,
                "latest_bar_expected_close_age_seconds": open_age - 900 if open_age is not None else None,
                "latest_bar_open_to_tick_seconds": (tick_utc - datetime.fromtimestamp(latest["open_epoch"], tz=timezone.utc)).total_seconds()
                                                     if tick_utc and latest else None,
                "candle_timing_note": "MT5 rate time is treated as candle-open epoch; scheduled M15 close is open + 15 minutes.",
                "candles": candle_rows})
        after = datetime.now(timezone.utc)
        return {"diagnostic": "read_only_mt5_time", "source": "MT5",
                "python_utc_before": utc_iso(before), "python_utc_after": utc_iso(after),
                "symbols_requested": requested, "bars_per_symbol_requested": limit,
                  "server_clock_note": "No independent broker-server wall clock is exposed by the current integration; tick epoch is reported separately for comparison.",
                  "source_time_basis": source_basis or "UNVERIFIED",
                "markets": result}
    finally:
        pass  # MT5 connection is reused across requests; see ensure_mt5().


@app.get("/api/market/radar")
def radar():
    """The autonomous worker's latest completed scan; never starts a scan itself.
    `timestamp` is when that scan completed; `scan` says how fresh it is."""
    markets, scan, freshness = latest_scan()
    return {
        "source": "MT5",
        "live": bool(markets),
        "markets": markets,
        "timestamp": freshness["completed_at"] or utc_iso(datetime.now(timezone.utc)),
        "engine_status": ("STALE" if freshness["status"] == "STALE" else
                          freshness.get("result_status") or scan.get("status", "UNKNOWN")),
        "mt5_status": "CONNECTED" if markets else scan.get("status", "UNKNOWN"),
        "error": scan.get("error"),
        "strategy_registry": STRATEGIES.describe(),
        "scan": freshness,
    }


@app.get("/api/market/shadow/trendline-v5")
def trendline_v5_shadow_report():
    """Read-only experiment metrics of the trendline-first-v5 SHADOW strategy (never live, never traded)."""
    with _STATE_LOCK:
        scan = dict(_LAST_SCAN)
    registered = TRENDLINE_V5_SHADOW in STRATEGIES.registered()
    status = shadow_state(TRENDLINE_V5_SHADOW, scan) if registered else "NOT_REGISTERED"
    return load_shadow_report(TRENDLINE_V5_SHADOW, status=status, outcomes=_confirmed_outcomes(confirmation_events()))


@app.get("/api/market/strategies")
def strategy_registry():
    """Registered strategies and their status (LIVE / DISABLED); only LIVE ones produce setups."""
    return {"strategies": STRATEGIES.describe(), "timestamp": utc_iso(datetime.now(timezone.utc))}


@app.get("/api/market/fundamentals")
def fundamentals():
    return fundamentals_snapshot()


@app.get("/api/market/context")
def context():
    markets, _, _ = latest_scan()     # the worker's latest scan; never starts one
    return {
        "live": bool(markets),
        "markets": markets,
        "fundamentals": fundamentals_snapshot(),
        "timestamp": utc_iso(datetime.now(timezone.utc)),
    }

@app.get("/api/market/observations")
def observations(limit: int = Query(default=100, ge=1, le=1000)):
    return {
        "observations": recent_observations(limit),
        "limit": max(1, min(limit, 1000)),
        "timestamp": utc_iso(datetime.now(timezone.utc)),
    }


@app.get("/api/market/setup-episodes")
def setup_episode_feed(bucket: str = Query(default="current", pattern="^(current|confirmed|closed|all)$"),
                       limit: int = Query(default=100, ge=1, le=500), include_shadow: bool = False,
                       per_strategy: bool = False):
    """Persistent Observatory buckets; existing radar and history routes remain unchanged.
    Shadow-mode strategy episodes are only included on request (Strategy Lab review).
    per_strategy: bound each bucket per strategy_id, so one busy strategy cannot push
    another strategy's recent history out of the Garden's memory."""
    episodes = setup_episodes(bucket, limit, include_shadow=include_shadow, per_strategy=per_strategy)
    payload = ({name: [row for row in episodes if row.get("bucket") == name]
                for name in ("current", "confirmed", "closed")} if bucket == "all" else {"episodes": episodes})
    return {"bucket": bucket, **payload,
            "timestamp": utc_iso(datetime.now(timezone.utc))}


@app.get("/api/market/setups/{setup_id}")
def setup_detail(setup_id: str):
    snapshots = setup_history(setup_id)
    return {"setup_id": setup_id, "snapshots": snapshots,
            "lifecycle_events": lifecycle_events(setup_id),
            "confirmation_events": confirmation_events(setup_id),
            "market_outcomes": outcomes_for_setup(setup_id, MARKET_OUTCOMES_FILE),
            "trade_outcomes": list_records(TRADE_OUTCOMES_FILE, setup_id)}


@app.get("/api/market/setups/{setup_id}/history")
def setup_event_history(setup_id: str):
    return {"setup_id": setup_id, "snapshots": setup_history(setup_id),
            "lifecycle_events": lifecycle_events(setup_id),
            "confirmation_events": confirmation_events(setup_id)}


@app.get("/api/market/setups/{setup_id}/lifecycle")
def setup_lifecycle_history(setup_id: str):
    return {"setup_id": setup_id, "lifecycle_events": lifecycle_events(setup_id)}


@app.get("/api/market/setups/{setup_id}/analysis")
def setup_analysis(setup_id: str, observation_id: str | None = None):
    snapshots = [row for row in setup_history(setup_id)
                 if row.get("record_type") == "setup_snapshot"]
    if observation_id:
        snapshot = next((row for row in snapshots if row.get("observation_id") == observation_id), None)
    else:
        snapshot = snapshots[-1] if snapshots else None
    if not snapshot:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Recorded setup snapshot not found")
    return analyze_snapshot(snapshot)


def _stamps(*paths: Path) -> tuple[tuple[str, int | None, int | None], ...]:
    """(path, size, mtime_ns) of each source file; any append changes it."""
    stamps = []
    for path in paths:
        try:
            stat = path.stat()
            stamps.append((str(path), stat.st_size, stat.st_mtime_ns))
        except FileNotFoundError:
            stamps.append((str(path), None, None))
    return tuple(stamps)


class _StampedCache:
    """Read-endpoint results keyed by their arguments and the _stamps() of the files they
    are derived from: an append to any source file yields a new key, i.e. a recompute."""

    def __init__(self, size: int = 16) -> None:
        self._lock = threading.Lock()
        self._items: dict[Any, Any] = {}
        self._size = size

    def get(self, key: Any, build):
        with self._lock:
            if key in self._items:
                return self._items[key]
        value = build()
        with self._lock:
            if len(self._items) >= self._size:
                self._items.clear()
            self._items[key] = value
        return value

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_READ_CACHE = _StampedCache()


def _confirmed_outcomes(confirmations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The market outcomes of the confirmed setups, in file order: every row the reports
    (performance, Strategy Lab, evaluation, shadow report) look up, as str(setup_id)."""
    return outcomes_for_setups((str(row.get("setup_id")) for row in confirmations), MARKET_OUTCOMES_FILE)


@app.get("/api/market/performance")
def setup_performance(request: Request = None, date: str | None = Query(default=None, min_length=10, max_length=10),
                      days: int = Query(default=1, ge=1, le=30)):
    if date:
        try:
            from datetime import date as date_type
            date_type.fromisoformat(date)
        except ValueError as exc:
            from fastapi import HTTPException
            raise HTTPException(status_code=422, detail="date must use YYYY-MM-DD") from exc
    horizons = configured_horizons()
    user = getattr(getattr(request, "state", None), "user", None)
    if os.getenv("TRADING_HUB_AUTH_MODE") == "oidc" and user:
        confirmations = commercial.scope_payload(confirmation_events(), user)
        decisions = snapshots_by_observation_id(str(row.get("observation_id")) for row in confirmations)
        return performance_report(confirmations, _confirmed_outcomes(confirmations),
            commercial.scope_payload(performance_observations(), user), report_date=date,
            days=min(days, commercial.policy(user)["history_days"]), horizons=horizons, decision_snapshots=decisions)
    key = ("performance", report_end_day(date).isoformat(), days, horizons, reporting_timezone(),
           _stamps(observation_store.CONFIRMATIONS_FILE, MARKET_OUTCOMES_FILE, observation_store.LOG_FILE))

    def build() -> dict[str, Any]:
        confirmations = confirmation_events()
        decisions = snapshots_by_observation_id(str(row.get("observation_id")) for row in confirmations)
        return performance_report(confirmations, _confirmed_outcomes(confirmations), performance_observations(),
                                  report_date=date, days=days, horizons=horizons, decision_snapshots=decisions)
    return _READ_CACHE.get(key, build)


@app.get("/api/market/strategy-lab")
def strategy_lab(recent: int = Query(default=25, ge=1, le=200)):
    """Per-strategy setups, confirmations and verified outcomes (read-only; strategies never mixed)."""
    key = ("strategy-lab", recent, _stamps(observation_store.LOG_FILE, observation_store.LIFECYCLE_FILE,
                                          observation_store.CONFIRMATIONS_FILE, MARKET_OUTCOMES_FILE))
    report = _READ_CACHE.get(key, lambda: strategy_lab_report(_confirmed_outcomes(confirmation_events()),
                                                              recent_limit=recent))
    return {**report, "timestamp": utc_iso(datetime.now(timezone.utc))}


_EVALUATION_CACHE: dict[str, Any] = {"key": None, "records": None}
_EVALUATION_LOCK = threading.Lock()


def _evaluation_records() -> list[dict[str, Any]]:
    """Evaluation records, rebuilt only when the confirmation or outcome store changed."""
    files = (observation_store.CONFIRMATIONS_FILE, MARKET_OUTCOMES_FILE)
    key = tuple((str(path), path.stat().st_size, path.stat().st_mtime_ns) if path.exists() else (str(path), None, None)
                for path in files)
    with _EVALUATION_LOCK:
        if _EVALUATION_CACHE["key"] != key:
            confirmations = confirmation_events()
            snapshots = observation_store.snapshots_by_observation_id(str(row.get("observation_id")) for row in confirmations)
            _EVALUATION_CACHE.update(key=key, records=evaluation.setup_records(confirmations, snapshots,
                                                                               _confirmed_outcomes(confirmations)))
        return _EVALUATION_CACHE["records"]


@app.get("/api/market/evaluation")
def historical_evaluation():
    """Verified outcomes of confirmed setups by recorded condition, per strategy (read-only, never mixed)."""
    return {**evaluation.condition_report(_evaluation_records(), STRATEGIES.registered()),
            "timestamp": utc_iso(datetime.now(timezone.utc))}


@app.get("/api/market/setups/{setup_id}/similar")
def similar_setups(setup_id: str):
    """What happened to the same strategy's earlier confirmed setups sharing each of this setup's conditions."""
    confirmation = next(iter(confirmation_events(setup_id)), None)
    snapshot = None
    if confirmation:
        snapshot = observation_store.snapshots_by_observation_id([str(confirmation.get("observation_id"))]).get(
            str(confirmation.get("observation_id")))
    if snapshot is None:
        rows = [row for row in setup_history(setup_id) if row.get("record_type") == "setup_snapshot"]
        snapshot = rows[-1] if rows else None
    if snapshot is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Recorded setup snapshot not found")
    before = str(confirmation.get("confirmed_at")) if confirmation else None
    return {**evaluation.similar_setups(snapshot, _evaluation_records(), before=before),
            "basis": "confirmation snapshot" if confirmation else "latest observation (not confirmed)"}


@app.get("/api/market/ml-dataset/audit")
def ml_dataset_audit():
    """Read-only quality and readiness report; does not write or train."""
    return audit_live_dataset()


@app.post("/api/market/setups/{setup_id}/lifecycle")
def transition_setup(setup_id: str, payload: LifecycleTransitionRequest):
    try:
        return record_lifecycle_transition(setup_id, payload.to_state.upper(),
            payload.reason_code, payload.reason, payload.metadata)
    except ValueError as exc:
        from fastapi import HTTPException
        status = 404 if str(exc) == "Unknown setup_id" else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc


MAX_OUTCOME_SETUP_IDS = 200


@app.get("/api/market/outcomes")
def market_outcomes(setup_id: str | None = None, setup_ids: str | None = None):
    """Market outcomes of one setup (setup_id) or of several (setup_ids, comma-separated, at
    most MAX_OUTCOME_SETUP_IDS), read through the outcome index. Without either, every
    record (a full read of the outcome file: for exports, never for polling)."""
    if os.getenv("TRADING_HUB_AUTH_MODE") == "oidc" and setup_id is None and setup_ids is None:
        raise HTTPException(422, "Select setup IDs for a bounded history read")
    if setup_ids is not None:
        wanted = list(dict.fromkeys(part.strip() for part in setup_ids.split(",") if part.strip()))
        if len(wanted) > MAX_OUTCOME_SETUP_IDS:
            from fastapi import HTTPException
            raise HTTPException(status_code=422, detail=f"at most {MAX_OUTCOME_SETUP_IDS} setup_ids")
        if setup_id:
            wanted = list(dict.fromkeys([setup_id, *wanted]))
        outcomes = outcomes_for_setups(wanted, MARKET_OUTCOMES_FILE, exact=True)
    elif setup_id is not None:
        outcomes = outcomes_for_setup(setup_id, MARKET_OUTCOMES_FILE)
    else:
        outcomes = unique_outcomes(list_records(MARKET_OUTCOMES_FILE))
    if os.getenv("TRADING_HUB_AUTH_MODE") == "oidc":
        outcomes = outcomes[-5000:]
        snapshots = snapshots_by_observation_id(r.get("observation_id") for r in outcomes)
        outcomes = [{**r, "symbol": snapshots[str(r.get("observation_id"))].get("symbol"),
                     "observed_at": snapshots[str(r.get("observation_id"))].get("observed_at")}
                    for r in outcomes if str(r.get("observation_id")) in snapshots]
    return {"outcomes": outcomes, "configured_horizons": configured_horizons()}


@app.get("/api/strategy-bank")
def strategy_bank():
    """The 20-strategy bank: rules, status and statistics from RECORDED signals only ("pending"
    until outcomes exist). Historical backtest results are returned separately and labelled."""
    from strategy_bank import engine as bank_engine, rules as bank_rules
    store = bank_engine.BankStore()
    try:
        linked = bank_engine.linked_production_rows()
    except Exception:
        LOGGER.exception("Strategy bank: linked production statistics unavailable")
        linked = {}
    historical_path = bank_engine.bank_dir() / "historical.json"
    historical = json.loads(historical_path.read_text(encoding="utf-8")) if historical_path.exists() else None
    spec_fields = ("n", "key", "name", "status", "timeframe", "entry", "indicators", "confirmation", "stop", "take_profit",
                   "min_rr", "invalidation", "data", "unsupported_reason")
    return {"strategies": bank_engine.statistics(store, linked),
            "rules": [{k: (list(v) if isinstance(v, tuple) else v) for k, v in spec.items() if k in spec_fields}
                      | {"instruments": list(spec["instruments"])} for spec in bank_rules.SPECS],
            "opportunities": len(store.opportunities), "worker": bank_worker.status(),
            "historical": {"label": "HISTORICAL BACKTEST (simulated, not live results)", "results": historical},
            "notes": ["All bank strategies are EXPERIMENTAL: technical validation (rules implemented correctly) "
                      "is not profitability validation.", "R multiples are hypothetical signal outcomes, not executed trades."]}


_BANK_SIGNAL_FIELDS = ("signal_id", "strategy_key", "strategy_name", "strategy_number", "status", "symbol", "direction",
                       "timeframe", "confirmed_at", "entry", "stop_loss", "take_profit", "rr", "executable", "execution_basis",
                       "time_exit_at", "explanation", "contradictions", "opportunity_id", "alert", "outcome_status",
                       "r_multiple", "outcome_at", "outcome_method", "outcome_reason", "r_basis", "quality")


@app.get("/api/strategy-bank/signals")
def strategy_bank_signals(limit: int = Query(default=200, ge=1, le=1000)):
    """Recent RECORDED Strategy Bank signals (newest first) for the dashboard, read-only: the
    bank's own store, never a scan. Each signal keeps its strategy; `opportunities` lists every
    strategy that independently confirmed the same opportunity (attribution)."""
    from strategy_bank import engine as bank_engine
    store = bank_engine.BankStore()
    rows = sorted(store.signals.values(), key=lambda row: str(row.get("confirmed_at")), reverse=True)[:limit]
    wanted = {row.get("opportunity_id") for row in rows if row.get("opportunity_id")}
    return {"signals": [{key: row.get(key) for key in _BANK_SIGNAL_FIELDS} for row in rows],
            "opportunities": {oid: {"strategies": list(opp.get("strategies") or []), "symbol": opp.get("symbol"),
                                    "direction": opp.get("direction"), "first_confirmed_at": opp.get("first_confirmed_at")}
                              for oid, opp in store.opportunities.items() if oid in wanted},
            "basis": "Recorded bank signals. R multiples are hypothetical signal outcomes, not executed trades.",
            "timestamp": utc_iso(datetime.now(timezone.utc))}


_QUALITY_CACHE: dict[str, Any] = {"at": 0.0, "audit": None}
_QUALITY_SECTIONS = ("generated_at", "label", "method", "data", "folds", "exit_choices", "all_instruments", "target_instruments",
                     "grade_calibration", "random_control", "breakdowns", "strategy_status", "diagnostics", "final_model")


@app.get("/api/signal-quality")
def signal_quality_report():
    """Signal quality dashboard, read-only: (1) the audit of every RECORDED live signal (hypothetical R),
    (2) the HISTORICAL walk-forward comparison of the old engine with the quality-gated engine (simulated,
    out-of-sample, net of costs) and (3) how live bank signals are being graded. Nothing is scanned or changed."""
    import time as time_
    from research import signal_audit
    from signal_quality import lifecycle as quality_lifecycle, live as quality_live
    from strategy_bank import engine as bank_engine
    if _QUALITY_CACHE["audit"] is None or time_.time() - _QUALITY_CACHE["at"] > 300:
        try:
            _QUALITY_CACHE["audit"] = signal_audit.audit()
        except Exception:
            LOGGER.exception("Signal quality: live audit unavailable")
            _QUALITY_CACHE["audit"] = None
        _QUALITY_CACHE["at"] = time_.time()
    from storage_config import data_directory
    research_path = data_directory() / "research" / "quality" / "walk_forward.json"
    research = None
    if research_path.exists():
        try:
            full = json.loads(research_path.read_text(encoding="utf-8"))
            research = {k: full.get(k) for k in _QUALITY_SECTIONS}
        except (OSError, json.JSONDecodeError):
            LOGGER.exception("Signal quality: walk-forward results unreadable")
    store = bank_engine.BankStore()
    graded: dict[str, dict[str, Any]] = {}
    stages: dict[str, int] = {}
    for row in store.signals.values():
        q = row.get("quality") or {}
        grade = q.get("grade") or "UNGRADED"
        cell = graded.setdefault(grade, {"signals": 0, "resolved": 0, "wins": 0, "total_r": 0.0})
        cell["signals"] += 1
        if row.get("outcome_status") in ("TARGET_HIT", "STOP_HIT", "TIME_EXIT") and row.get("r_multiple") is not None:
            cell["resolved"] += 1
            cell["wins"] += float(row["r_multiple"]) > 0
            cell["total_r"] = round(cell["total_r"] + float(row["r_multiple"]), 3)
        stage = quality_lifecycle.stage_of(row)
        stages[stage] = stages.get(stage, 0) + 1
    model_ = quality_live.model()
    return {"live_audit": _QUALITY_CACHE["audit"], "research": research,
            "live_grading": {"mode": quality_live.mode(), "model": (model_.meta if model_ else None),
                             "by_grade": graded, "by_stage": stages},
            "notes": ["Live figures are recorded signal outcomes (hypothetical R), not executed trades.",
                      "Research figures are simulated on MT5 history, out of sample, net of spread, commission, slippage and financing; they are not live results.",
                      "The quality gate runs in shadow mode unless TRADEDEN_QUALITY_GATE=enforce; it never places trades."],
            "timestamp": utc_iso(datetime.now(timezone.utc))}


def report_health() -> dict[str, Any]:
    """System health for the Telegram reports: cheap reads of in-process state, never an MT5 call."""
    with _STATE_LOCK:
        scan = dict(_LAST_SCAN)
    completed = parse_health_time(scan.get("completed_at"))
    age = (datetime.now(timezone.utc) - completed).total_seconds() if completed else None
    bank = bank_worker.status()
    outcome = signal_outcomes.status()
    return {"scanner": f"{scan.get('status')}" + (f", last scan {int(age)}s ago" if age is not None else ""),
            "mt5": "connected" if scan.get("status") == "CONNECTED" else str(scan.get("status") or "unknown").lower(),
            "bank": ("running" if bank.get("running") else "stopped") + (" (Telegram on)" if bank.get("telegram_enabled") else ""),
            "outcomes": "running" if outcome.get("running") else "off"}


@app.get("/api/reports/preview")
def report_preview(kind: str = Query(default="daily", pattern="^(daily|weekly)$")):
    """The daily (since the last 23:00 EAT) or weekly (since Saturday 00:00 EAT) report up to now,
    computed from recorded data. Read-only: nothing is sent or written."""
    now = datetime.now(timezone.utc)
    start, end = reports.latest_daily_window(now) if kind == "daily" else reports.window("weekly", now)
    report, text = reports.build(kind, start, end, reports.Sources(health=report_health), reports.ReportLedger(), on_demand=True)
    return {"report": report, "text": text}


@app.get("/api/market/signal-outcomes")
def authoritative_signal_outcomes(setup_id: str | None = None, include_history: bool = False):
    """One authoritative outcome per confirmed signal (signal_outcomes.py), read-only.
    With setup_id and include_history, every revision (the audit trail)."""
    store = signal_outcomes.OutcomeStore()
    if setup_id:
        rows = store.history(setup_id) if include_history else [r for r in [store.latest(setup_id)] if r]
        return {"outcomes": rows}
    rows = store.all_latest()
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.get("status")] = counts.get(row.get("status"), 0) + 1
    return {"outcomes": rows, "counts": counts, "resolver_version": signal_outcomes.RESOLVER_VERSION}


@app.get("/api/market/trade-outcomes")
def trade_outcomes(setup_id: str | None = None):
    return {"outcomes": list_records(TRADE_OUTCOMES_FILE, setup_id)}


@app.post("/api/market/trade-outcomes")
def create_trade_outcome(payload: dict[str, Any]):
    # Explicit execution/simulation payload only; radar snapshots never create these.
    try:
        if not setup_history(str(payload.get("setup_id", ""))):
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Setup not found")
        return record_trade_outcome(payload)
    except ValueError as exc:
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/market/setups/{setup_id}/market-outcomes/derive")
def derive_setup_market_outcome(setup_id: str, observation_id: str, horizon: str):
    if horizon not in configured_horizons():
        from fastapi import HTTPException
        raise HTTPException(status_code=422, detail="Unsupported horizon")
    snapshot = next((row for row in setup_history(setup_id) if row.get("record_type") == "setup_snapshot" and row.get("observation_id") == observation_id), None)
    if not snapshot:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Setup snapshot not found")
    if (snapshot.get("time_provenance") or {}).get("timezone_normalization_status") != "VERIFIED":
        from fastapi import HTTPException
        raise HTTPException(status_code=409, detail="Snapshot source time is unverified; outcome derivation is quarantined")
    existing = [row for row in outcomes_for_setup(setup_id, MARKET_OUTCOMES_FILE)
                if row.get("observation_id") == observation_id and row.get("horizon") == horizon]
    if existing:
        return existing[-1]
    if not ensure_mt5()[0]:
        from fastapi import HTTPException
        raise HTTPException(status_code=503, detail="MT5 unavailable")
    try:
        actual = mt5_symbol(str(snapshot.get("broker_symbol") or snapshot["symbol"]))
        if not actual:
            from fastapi import HTTPException
            raise HTTPException(status_code=404, detail="Broker symbol unavailable")
        timeframe = str(snapshot.get("timeframe") or "M15")
        tf = getattr(mt5, "TIMEFRAME_" + timeframe, mt5.TIMEFRAME_M15)
        observed = datetime.fromisoformat(snapshot["observed_at"].replace("Z", "+00:00"))
        horizon_minutes = {"15m": 15, "1h": 60, "4h": 240, "24h": 1440}[horizon]
        rates = mt5.copy_rates_range(actual, tf, observed, observed + timedelta(minutes=horizon_minutes))
        source_basis = os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE")
        bars = []
        for rate in (rates or []):
            normalized = normalize_mt5_epoch(rate["time"], source_basis)
            if normalized["normalization_status"] != "VERIFIED":
                bars = []
                break
            bars.append({"time": datetime.fromisoformat(normalized["normalized_utc"]).timestamp(),
                "high": float(rate["high"]), "low": float(rate["low"]), "close": float(rate["close"])})
    finally:
        pass  # MT5 connection is reused across requests; see ensure_mt5().
    outcome = derive_market_outcome(snapshot, horizon, bars, timeframe)
    if outcome is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=409, detail="No post-observation candles available yet")
    append_market_outcome(outcome)
    return outcome
