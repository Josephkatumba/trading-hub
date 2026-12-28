"""Background service that keeps one cTrader DEMO account's broker data current (read-only).

Runs its own asyncio loop in a daemon thread. Lifecycle per connection:

    application auth -> account auth -> trader, assets, symbols, reconcile, deal history
    -> spot subscriptions for open-position/order symbols -> steady state:
       * unrealised P&L every UNREALIZED_POLL_SECONDS (broker computes it)
       * trader + reconcile on every execution/margin/trader event, and every RESYNC_SECONDS
       * new deals every DEALS_POLL_SECONDS and after every execution event
       * heartbeat every 10 s (client.Session)

Any failure closes the connection; the supervisor reconnects with exponential backoff and
refreshes the OAuth token when it nears expiry or the broker reports it invalid. Live
accounts are refused. When disconnected, ``snapshot()`` reports ``metrics: None`` and keeps
the last broker values only under ``last_known`` with their timestamp.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from typing import Any

import credential_vault
from . import normalize as N
from . import oauth
from . import protocol as P
from .client import Disconnected, OpenApiError, Session, ws_url
from .market import MarketCollector

LOGGER = logging.getLogger("trading_hub.ctrader_openapi")
UNREALIZED_POLL_SECONDS = 2.0
RESYNC_SECONDS = 60.0
DEALS_POLL_SECONDS = 60.0
HISTORY_DAYS = int(os.getenv("CTRADER_HISTORY_DAYS", "400"))
STALE_AFTER_SECONDS = 15.0
MAX_BACKOFF_SECONDS = 120.0
IDLE_RECHECK_SECONDS = 5.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _reporting_tz() -> str:
    try:
        from performance import reporting_timezone
        return reporting_timezone()
    except Exception:  # noqa: BLE001
        return os.getenv("TRADING_HUB_REPORTING_TIMEZONE", "UTC")


class AccountService:
    def __init__(self, url_override: str | None = None, market: MarketCollector | None = None):
        self.market = market                      # optional market data collection on the same connection
        self.market_ids: set[int] = set()
        self.url_override = url_override or os.getenv("CTRADER_OPENAPI_WS_URL")
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._stop = threading.Event()
        self._reset()
        self.health: dict[str, Any] = {
            "state": "stopped", "reason": None, "connected_since": None, "last_message_at": None,
            "last_error": None, "last_error_at": None, "reconnects": 0, "token_refreshes": 0,
            "next_retry_at": None, "started_at": None,
        }
        self.last_known: dict[str, Any] | None = None

    def _reset(self) -> None:
        self.account_id: int | None = None
        self.ctid_account: dict[str, Any] | None = None
        self.trader: dict[str, Any] | None = None
        self.currency: str | None = None
        self.light_symbols: dict[int, dict[str, Any]] = {}
        self.full_symbols: dict[int, dict[str, Any]] = {}
        self.positions_raw: dict[int, dict[str, Any]] = {}
        self.orders_raw: dict[int, dict[str, Any]] = {}
        self.deals_raw: dict[int, dict[str, Any]] = {}
        self.quotes: dict[int, dict[str, Any]] = {}
        self.upnl: dict[int, dict[str, Any]] = {}
        self.upnl_as_of: str | None = None
        self.account_as_of: str | None = None
        self.history_from_ms: int | None = None
        self.deals_synced_to_ms: int | None = None
        self.subscribed: set[int] = set()

    # ------------------------------------------------------------------ thread control
    def start(self, stop: threading.Event | None = None) -> threading.Thread:
        if self._thread and self._thread.is_alive():
            return self._thread
        if stop is not None:
            self._stop = stop
        self.health["started_at"] = _now_iso()
        self._thread = threading.Thread(target=self._run_thread, name="tradeden-ctrader-openapi", daemon=True)
        self._thread.start()
        return self._thread

    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def wake(self) -> None:
        """Re-check credentials/selection now (after OAuth callback or account selection)."""
        loop, ev = self._loop, self._wake
        if loop is not None and ev is not None:
            loop.call_soon_threadsafe(ev.set)

    def _run_thread(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        try:
            loop.run_until_complete(self._supervise())
        except Exception:  # noqa: BLE001
            LOGGER.exception("cTrader Open API service crashed")
            self._set_state("error", "service crashed; restart the engine")
        finally:
            loop.close()
            self._loop = None

    def _set_state(self, state: str, reason: str | None = None) -> None:
        with self._lock:
            self.health["state"], self.health["reason"] = state, reason

    def _error(self, message: str) -> None:
        with self._lock:
            self.health["last_error"], self.health["last_error_at"] = message, _now_iso()

    async def _idle(self, seconds: float) -> None:
        self._wake = self._wake or asyncio.Event()
        self._wake.clear()
        end = time.monotonic() + seconds
        while not self._stop.is_set() and time.monotonic() < end and not self._wake.is_set():
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=min(1.0, max(0.01, end - time.monotonic())))
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------ supervisor
    async def _supervise(self) -> None:
        self._wake = asyncio.Event()
        backoff = 2.0
        while not self._stop.is_set():
            cid, secret, _ = oauth.client_credentials()
            stored = credential_vault.load(oauth.VAULT_ENTRY)
            if not cid or not secret:
                self._set_state("not_configured", "cTrader Open API application credentials are not configured")
                await self._idle(IDLE_RECHECK_SECONDS)
                continue
            if not stored.get("access_token"):
                self._set_state("needs_authorization", "authorise TRADEDEN in cTrader (read-only accounts scope)")
                await self._idle(IDLE_RECHECK_SECONDS)
                continue
            account_id = P.as_int(stored.get("account_id"))
            if account_id is None:
                self._set_state("needs_account_selection", "select your IC Markets demo account")
                await self._idle(IDLE_RECHECK_SECONDS)
                continue
            try:
                stored = await asyncio.to_thread(oauth.refresh)       # no-op unless close to expiry
            except oauth.OAuthError as exc:
                self._error(f"token refresh failed: {exc.code or exc}")
                if exc.code in ("NO_TOKEN",) or (exc.code or "").startswith("ACCESS_DENIED"):
                    self._set_state("needs_authorization", "token refresh failed; authorise again")
                    await self._idle(IDLE_RECHECK_SECONDS)
                    continue
            self._set_state("connecting", None)
            started = time.monotonic()
            try:
                await self._session(cid, secret, stored["access_token"], account_id)
            except OpenApiError as exc:
                self._error(f"{exc.code}: {exc.description or ''}".strip())
                if exc.code in P.TOKEN_ERRORS:
                    try:
                        await asyncio.to_thread(oauth.refresh, True)
                        with self._lock:
                            self.health["token_refreshes"] += 1
                        backoff = 2.0
                        continue
                    except oauth.OAuthError as rexc:
                        self._error(f"token refresh failed: {rexc.code or rexc}")
                        self._set_state("needs_authorization", "access token rejected and refresh failed; authorise again")
                        await self._idle(IDLE_RECHECK_SECONDS)
                        continue
                if exc.code in P.CLIENT_ERRORS:
                    self._set_state("error", "cTrader rejected the application credentials (not activated or wrong id/secret)")
                    await self._idle(60)
                    continue
                if exc.code in ("CH_CTID_TRADER_ACCOUNT_NOT_FOUND", "RET_NO_SUCH_LOGIN", "RET_ACCOUNT_DISABLED"):
                    credential_vault.update(oauth.VAULT_ENTRY, account_id=None)
                    self._set_state("needs_account_selection", f"account unavailable ({exc.code}); select again")
                    continue
            except _Refused as exc:
                self._error(str(exc))
                self._set_state(exc.state, str(exc))
                await self._idle(IDLE_RECHECK_SECONDS * 6)
                continue
            except (Disconnected, OSError, asyncio.TimeoutError) as exc:
                self._error(f"{type(exc).__name__}: {exc}"[:300])
            except Exception as exc:  # noqa: BLE001
                LOGGER.exception("cTrader Open API session failed")
                self._error(f"{type(exc).__name__}"[:300])
            if self._stop.is_set():
                break
            if time.monotonic() - started > 120:
                backoff = 2.0                    # the last session was healthy for a while
            with self._lock:
                self.health["reconnects"] += 1
                self.health["connected_since"] = None
                self.health["next_retry_at"] = datetime.fromtimestamp(time.time() + backoff, tz=timezone.utc).isoformat()
            self._set_state("reconnecting", self.health.get("last_error"))
            await self._idle(backoff)
            with self._lock:
                self.health["next_retry_at"] = None
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
        self._set_state("stopped", None)

    # ------------------------------------------------------------------ one connection
    async def _session(self, cid: str, secret: str, token: str, account_id: int) -> None:
        resync = asyncio.Event()
        deals_due = asyncio.Event()

        async def on_event(ptype: int, payload: dict[str, Any]) -> None:
            with self._lock:
                self.health["last_message_at"] = _now_iso()
            if ptype == P.SPOT_EVENT:
                self._on_spot(payload)
            elif ptype in (P.EXECUTION_EVENT, P.ORDER_ERROR_EVENT):
                resync.set()
                deals_due.set()
            elif ptype in (P.TRADER_UPDATE_EVENT,):
                trader = payload.get("trader")
                if isinstance(trader, dict):
                    with self._lock:
                        self.trader, self.account_as_of = trader, _now_iso()
                resync.set()
            elif ptype in (P.MARGIN_CHANGED_EVENT, P.SYMBOL_CHANGED_EVENT):
                resync.set()
            elif ptype == P.ACCOUNTS_TOKEN_INVALIDATED_EVENT:
                await session.close("access token invalidated by cTrader")
                raise_token[0] = True
            elif ptype in (P.ACCOUNT_DISCONNECT_EVENT, P.CLIENT_DISCONNECT_EVENT):
                await session.close(f"cTrader ended the session ({payload.get('reason') or ptype})")

        raise_token = [False]
        url = ws_url(False, self.url_override)
        async with Session(url, on_event) as session:
            await session.application_auth(cid, secret)
            listing = await session.accounts_for_token(token)
            scope = P.enum_name(listing.get("permissionScope"), P.PERMISSION_SCOPE)
            accounts = listing.get("ctidTraderAccount") or []
            match = next((a for a in accounts if P.as_int(a.get("ctidTraderAccountId")) == account_id), None)
            if match is None:
                raise OpenApiError("CH_CTID_TRADER_ACCOUNT_NOT_FOUND", "selected account is not granted to this token")
            if scope == "SCOPE_TRADE":
                raise _Refused("needs_authorization", "this token carries trading permission; disconnect and "
                                                      "authorise again with the read-only accounts scope")
            if match.get("isLive"):
                credential_vault.update(oauth.VAULT_ENTRY, account_id=None)
                raise _Refused("needs_account_selection", "live accounts are refused; select a DEMO account")
            await session.account_auth(account_id, token)
            with self._lock:
                if self.account_id != account_id:
                    self._reset()
                self.account_id, self.ctid_account, self.subscribed = account_id, match, set()
                self.health["permission_scope"] = scope
            await self._load_static(session, account_id)
            if self.market is not None:
                self.market_ids = self.market.attach(self.light_symbols)
                await self._ensure_symbol_details(session, account_id, self.market_ids)
            await self._resync(session, account_id)
            await self._load_deals(session, account_id, full=self.history_from_ms is None)
            await self._update_spots(session, account_id)
            await self._poll_upnl(session, account_id)
            with self._lock:
                self.health["connected_since"] = _now_iso()
            self._set_state("connected", None)
            last_resync = last_deals = time.monotonic()
            while not self._stop.is_set() and not session.closed.is_set():
                await self._poll_upnl(session, account_id)
                now = time.monotonic()
                if resync.is_set() or now - last_resync > RESYNC_SECONDS:
                    resync.clear()
                    await self._resync(session, account_id)
                    await self._update_spots(session, account_id)
                    last_resync = now
                if deals_due.is_set() or now - last_deals > DEALS_POLL_SECONDS:
                    deals_due.clear()
                    await self._load_deals(session, account_id, full=False)
                    last_deals = now
                await self._collect_market(session, account_id)
                try:
                    await asyncio.wait_for(session.closed.wait(), timeout=UNREALIZED_POLL_SECONDS)
                except asyncio.TimeoutError:
                    pass
            if raise_token[0]:
                raise OpenApiError("CH_ACCESS_TOKEN_INVALID", "access token invalidated")
            if not self._stop.is_set():
                raise Disconnected(session.close_reason or "connection closed")

    async def _load_static(self, session: Session, account_id: int) -> None:
        trader = await session.trader(account_id)
        assets = await session.assets(account_id)
        symbols = await session.symbols(account_id)
        dep = P.as_int(trader.get("depositAssetId"))
        currency = next((a.get("displayName") or a.get("name") for a in assets if P.as_int(a.get("assetId")) == dep), None)
        with self._lock:
            self.trader, self.currency, self.account_as_of = trader, currency, _now_iso()
            self.light_symbols = {P.as_int(s.get("symbolId")): s for s in symbols if P.as_int(s.get("symbolId")) is not None}

    async def _ensure_symbol_details(self, session: Session, account_id: int, ids: set[int]) -> None:
        missing = sorted(i for i in ids if i is not None and i not in self.full_symbols)
        for chunk in range(0, len(missing), 50):
            rows = await session.symbols_by_id(account_id, missing[chunk:chunk + 50])
            with self._lock:
                for s in rows:
                    sid = P.as_int(s.get("symbolId"))
                    if sid is not None:
                        self.full_symbols[sid] = s

    async def _resync(self, session: Session, account_id: int) -> None:
        trader = await session.trader(account_id)
        rec = await session.reconcile(account_id)
        positions = {P.as_int(p.get("positionId")): p for p in rec.get("position") or []}
        orders = {P.as_int(o.get("orderId")): o for o in rec.get("order") or []}
        with self._lock:
            self.trader, self.account_as_of = trader, _now_iso()
            self.positions_raw, self.orders_raw = positions, orders
            self.upnl = {k: v for k, v in self.upnl.items() if k in positions}
        ids = {P.as_int((x.get("tradeData") or {}).get("symbolId")) for x in [*positions.values(), *orders.values()]}
        await self._ensure_symbol_details(session, account_id, ids)

    async def _load_deals(self, session: Session, account_id: int, full: bool) -> None:
        now_ms = int(time.time() * 1000)
        if full or self.deals_synced_to_ms is None:
            reg = P.as_int((self.trader or {}).get("registrationTimestamp")) or 0
            start = max(reg, now_ms - HISTORY_DAYS * 86400 * 1000)
        else:
            start = self.deals_synced_to_ms - 10 * 60 * 1000    # overlap; deduplicated by dealId
        rows = await session.deals(account_id, start, now_ms + 60_000)
        with self._lock:
            for d in rows:
                did = P.as_int(d.get("dealId"))
                if did is not None:
                    self.deals_raw[did] = d
            if full or self.history_from_ms is None:
                self.history_from_ms = start
            self.deals_synced_to_ms = now_ms
        await self._ensure_symbol_details(session, account_id, {P.as_int(d.get("symbolId")) for d in rows})

    async def _collect_market(self, session: Session, account_id: int) -> None:
        if self.market is None:
            return
        try:
            await self.market.step(session, account_id, lambda sid: P.as_int((self.full_symbols.get(sid) or {}).get("digits")))
        except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:     # storage or a malformed bar must not end the session
            LOGGER.exception("cTrader market data collection failed")
            self._error(f"market data: {type(exc).__name__}")

    async def _update_spots(self, session: Session, account_id: int) -> None:
        want = {P.as_int((x.get("tradeData") or {}).get("symbolId"))
                for x in [*self.positions_raw.values(), *self.orders_raw.values()]} - {None} | self.market_ids
        add, drop = sorted(want - self.subscribed), sorted(self.subscribed - want)
        if add:
            try:
                await session.subscribe_spots(account_id, add)
            except OpenApiError as exc:       # quotes are optional; account figures do not depend on them
                self._error(f"spot subscription refused: {exc.code}")
                want -= set(add)
        if drop:
            try:
                await session.unsubscribe_spots(account_id, drop)
            except OpenApiError:
                pass
            with self._lock:
                for sid in drop:
                    self.quotes.pop(sid, None)
        with self._lock:
            self.subscribed = want

    async def _poll_upnl(self, session: Session, account_id: int) -> None:
        if not self.positions_raw:
            with self._lock:
                self.upnl, self.upnl_as_of = {}, _now_iso()
            return
        res = await session.unrealized_pnl(account_id)
        now = _now_iso()
        with self._lock:
            self.upnl, self.upnl_as_of = N.unrealized_map(res, now), now
            self.health["last_message_at"] = now

    def _on_spot(self, payload: dict[str, Any]) -> None:
        sid = P.as_int(payload.get("symbolId"))
        if sid is None:
            return
        digits = P.as_int((self.full_symbols.get(sid) or {}).get("digits"))
        with self._lock:
            q = self.quotes.setdefault(sid, {})
            bid, ask = P.spot_price(payload.get("bid"), digits), P.spot_price(payload.get("ask"), digits)
            if bid is not None:
                q["bid"] = bid
            if ask is not None:
                q["ask"] = ask
            q["time"] = N.iso_ms(payload.get("timestamp")) or _now_iso()
        if self.market is not None and sid in self.market_ids:
            stamp = P.as_int(payload.get("timestamp"))
            self.market.on_spot(sid, bid, ask, stamp / 1000 if stamp else None)

    # ------------------------------------------------------------------ views (thread-safe)
    def _symbols(self) -> dict[int, dict[str, Any]]:
        ids = set(self.full_symbols) | {P.as_int((x.get("tradeData") or {}).get("symbolId"))
                                        for x in [*self.positions_raw.values(), *self.orders_raw.values()]}
        return {i: N.symbol_info(self.light_symbols.get(i), self.full_symbols.get(i)) for i in ids if i is not None}

    def _closed(self, symbols: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
        rows = [N.closed_deal(d, symbols) for d in self.deals_raw.values()]
        return sorted((r for r in rows if r), key=lambda r: r.get("close_time_ms") or 0, reverse=True)

    def _fresh(self) -> bool:
        if self.health["state"] != "connected" or not self.upnl_as_of:
            return False
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(self.upnl_as_of.replace("Z", "+00:00"))).total_seconds()
        except ValueError:
            return False
        return age <= STALE_AFTER_SECONDS

    def status(self) -> dict[str, Any]:
        with self._lock:
            health = dict(self.health)
        state = health["state"]
        if state == "connected" and not self._fresh():
            state = "stale"
        return {
            "source": "ctrader_open_api", "provenance": "broker_reported", "read_only": True,
            "oauth_scope": oauth.SCOPE, "service_running": self.running(), "state": state,
            "connected": state == "connected", "health": health, "token": oauth.token_summary(),
            "account_id": self.account_id,
        }

    def market_status(self) -> dict[str, Any]:
        if self.market is None:
            return {"collecting": False, "instruments_live": 0, "reason": "market data collection is not started"}
        with self._lock:
            connected = self.health["state"] == "connected"
        return self.market.status(connected)

    def snapshot(self, closed_limit: int = 50) -> dict[str, Any]:
        st = self.status()
        with self._lock:
            symbols = self._symbols()
            positions = [N.position(p, symbols, self.quotes, self.upnl, (self.trader or {}).get("moneyDigits"))
                         for p in self.positions_raw.values()]
            orders = [N.order(o, symbols) for o in self.orders_raw.values() if N.is_pending_order(o)]
            metrics = N.account_metrics(self.trader, self.positions_raw.values(), self.upnl)
            closed = self._closed(symbols)
            info = N.account_info(self.trader, self.ctid_account, self.currency) if self.trader else None
            as_of = {"account": self.account_as_of, "unrealized": self.upnl_as_of,
                     "deals_synced": N.iso_ms(self.deals_synced_to_ms)}
            history_from = self.history_from_ms
        pnl = N.pnl_summary(closed, _reporting_tz(), history_from_ms=history_from) if info else None
        live = st["connected"] and metrics is not None
        if live:
            with self._lock:
                self.last_known = {"metrics": metrics, "as_of": as_of, "account": info}
        out = {
            **st, "account": info if live else None,
            # Figures are only reported while the broker connection is live and fresh. Otherwise the most
            # recent broker values are kept apart, under last_known, with their timestamps.
            "metrics": metrics if live else None, "as_of": as_of if live else None,
            "positions": sorted(positions, key=lambda p: p.get("open_time") or "") if live else [],
            "pending_orders": orders if live else [],
            "realized_pnl": pnl if live else None,
            "closed_trades": closed[:closed_limit] if live else [], "closed_trades_total": len(closed) if live else None,
            "symbols": sorted(symbols.values(), key=lambda s: s.get("name") or "") if live else [],
            "last_known": None if live else self.last_known,
            "field_provenance": N.FIELD_PROVENANCE,
        }
        return out

    def closed_trades(self, limit: int = 500, offset: int = 0) -> dict[str, Any]:
        st = self.status()
        with self._lock:
            closed = self._closed(self._symbols())
            history_from = self.history_from_ms
        live = history_from is not None          # historical broker deals stay valid while reconnecting
        return {"source": "ctrader_open_api", "provenance": "broker_reported", "state": st["state"],
                "connected": st["connected"], "history_loaded_from": N.iso_ms(history_from),
                "total": len(closed), "trades": closed[offset:offset + limit] if live else []}


class _Refused(RuntimeError):
    def __init__(self, state: str, message: str):
        super().__init__(message)
        self.state = state


SERVICE = AccountService()


def start(stop: threading.Event, aliases: dict[str, Any] | None = None) -> threading.Thread | None:
    """`aliases` (product symbol -> broker names) turns on market data collection for those instruments."""
    if os.getenv("TRADEDEN_CTRADER_OPENAPI_ENABLED", "1") != "1":
        return None
    if aliases and SERVICE.market is None:
        from storage_config import data_directory
        try:
            SERVICE.market = MarketCollector(aliases, data_directory() / "ctrader" / "market.sqlite3")
        except (OSError, sqlite3.Error):
            LOGGER.exception("cTrader market database unavailable; account link continues without market data")
    return SERVICE.start(stop)


async def list_accounts(url_override: str | None = None) -> dict[str, Any]:
    """Accounts granted to the stored token (short-lived separate connection)."""
    cid, secret, _ = oauth.client_credentials()
    stored = credential_vault.load(oauth.VAULT_ENTRY)
    if not cid or not secret:
        raise oauth.OAuthError("cTrader application credentials are not configured", "NOT_CONFIGURED")
    if not stored.get("access_token"):
        raise oauth.OAuthError("not authorised yet", "NO_TOKEN")
    async with Session(ws_url(False, url_override or os.getenv("CTRADER_OPENAPI_WS_URL"))) as session:
        await session.application_auth(cid, secret)
        res = await session.accounts_for_token(stored["access_token"])
    rows = []
    for a in res.get("ctidTraderAccount") or []:
        rows.append({"ctid_trader_account_id": P.as_int(a.get("ctidTraderAccountId")), "is_live": bool(a.get("isLive")),
                     "trader_login": P.as_int(a.get("traderLogin")), "broker": a.get("brokerTitleShort"),
                     "selectable": not a.get("isLive"),
                     "last_closing_deal_at": N.iso_ms(a.get("lastClosingDealTimestamp")),
                     "last_balance_update_at": N.iso_ms(a.get("lastBalanceUpdateTimestamp"))})
    scope = P.enum_name(res.get("permissionScope"), P.PERMISSION_SCOPE)
    credential_vault.update(oauth.VAULT_ENTRY, accounts=rows)
    return {"permission_scope": scope, "accounts": rows}
