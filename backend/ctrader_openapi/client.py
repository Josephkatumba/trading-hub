"""Asynchronous JSON-over-WebSocket session with the cTrader Open API (read-only).

Every outgoing message passes ``protocol.assert_read_only``; there is no code path that
builds an order, amend, cancel or close request. Payloads are never logged because the
application-auth and account-auth requests carry secrets.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
from typing import Any, Awaitable, Callable

import websockets

from . import protocol as P

LOGGER = logging.getLogger("trading_hub.ctrader_openapi")
HEARTBEAT_SECONDS = 10
REQUEST_TIMEOUT_SECONDS = 20
HISTORICAL_MIN_INTERVAL = 0.25     # stay well under the broker's historical-request rate limit


class OpenApiError(RuntimeError):
    def __init__(self, code: str | None, description: str | None = None, retry_after: Any = None):
        super().__init__(f"{code}: {description}" if description else str(code))
        self.code, self.description, self.retry_after = code, description, retry_after


class Disconnected(RuntimeError):
    pass


def ws_url(live: bool = False, override: str | None = None) -> str:
    if override:
        return override
    return f"wss://{P.LIVE_HOST if live else P.DEMO_HOST}:{P.JSON_PORT}"


class Session:
    """One WebSocket connection: request/response matching, heartbeats and event dispatch."""

    def __init__(self, url: str, on_event: Callable[[int, dict[str, Any]], Awaitable[None] | None] | None = None):
        self.url = url
        self.on_event = on_event
        self._ws: Any = None
        self._ids = itertools.count(1)
        self._pending: dict[str, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []
        self._last_historical = 0.0
        self.closed = asyncio.Event()
        self.close_reason: str | None = None

    async def __aenter__(self) -> "Session":
        self._ws = await websockets.connect(self.url, open_timeout=20, ping_interval=20, ping_timeout=20,
                                            max_size=32 * 1024 * 1024, close_timeout=5)
        self._tasks = [asyncio.create_task(self._reader(), name="ctrader-reader"),
                       asyncio.create_task(self._heartbeat(), name="ctrader-heartbeat")]
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self, reason: str | None = None) -> None:
        if reason and not self.close_reason:
            self.close_reason = reason
        for t in self._tasks:
            t.cancel()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001 - already closing
                pass
        self._fail_pending(Disconnected(self.close_reason or "connection closed"))
        self.closed.set()

    def _fail_pending(self, exc: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

    async def _send(self, payload_type: int, payload: dict[str, Any], msg_id: str | None = None) -> None:
        P.assert_read_only(payload_type)
        if self._ws is None or self.closed.is_set():
            raise Disconnected(self.close_reason or "not connected")
        message = {"payloadType": payload_type, "payload": payload}
        if msg_id:
            message["clientMsgId"] = msg_id
        await self._ws.send(json.dumps(message, separators=(",", ":")))

    async def request(self, payload_type: int, payload: dict[str, Any] | None = None, *,
                      timeout: float = REQUEST_TIMEOUT_SECONDS, historical: bool = False) -> tuple[int, dict[str, Any]]:
        if historical:
            loop = asyncio.get_running_loop()
            wait = self._last_historical + HISTORICAL_MIN_INTERVAL - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_historical = loop.time()
        msg_id = f"td{next(self._ids)}"
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        try:
            await self._send(payload_type, payload or {}, msg_id)
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(msg_id, None)

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            try:
                await self._send(P.HEARTBEAT_EVENT, {})
            except Exception as exc:  # noqa: BLE001
                await self.close(f"heartbeat failed ({type(exc).__name__})")
                return

    async def _reader(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    msg = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(msg, dict):
                    continue
                ptype = P.as_int(msg.get("payloadType"))
                payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
                msg_id = msg.get("clientMsgId")
                if ptype == P.HEARTBEAT_EVENT:
                    continue
                fut = self._pending.get(msg_id) if msg_id else None
                if fut is not None and not fut.done():
                    if ptype in (P.ERROR_RES, 50):
                        fut.set_exception(OpenApiError(payload.get("errorCode"), payload.get("description"),
                                                       payload.get("retryAfter")))
                    else:
                        fut.set_result((ptype, payload))
                    continue
                if self.on_event is not None:
                    try:
                        result = self.on_event(ptype, payload)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception:  # noqa: BLE001
                        LOGGER.exception("cTrader event handler failed for payloadType %s", ptype)
        except websockets.ConnectionClosed as exc:
            self.close_reason = self.close_reason or f"connection closed ({exc.code})"
        except Exception as exc:  # noqa: BLE001
            self.close_reason = self.close_reason or f"reader failed ({type(exc).__name__})"
        finally:
            self._fail_pending(Disconnected(self.close_reason or "connection closed"))
            self.closed.set()

    # ------------------------------------------------------------------ read-only API calls
    async def application_auth(self, client_id: str, client_secret: str) -> None:
        await self.request(P.APPLICATION_AUTH_REQ, {"clientId": client_id, "clientSecret": client_secret})

    async def accounts_for_token(self, access_token: str) -> dict[str, Any]:
        _, res = await self.request(P.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ, {"accessToken": access_token})
        return res

    async def account_auth(self, account_id: int, access_token: str) -> None:
        await self.request(P.ACCOUNT_AUTH_REQ, {"ctidTraderAccountId": account_id, "accessToken": access_token})

    async def trader(self, account_id: int) -> dict[str, Any]:
        _, res = await self.request(P.TRADER_REQ, {"ctidTraderAccountId": account_id})
        return res.get("trader") or {}

    async def reconcile(self, account_id: int) -> dict[str, Any]:
        _, res = await self.request(P.RECONCILE_REQ, {"ctidTraderAccountId": account_id})
        return res

    async def assets(self, account_id: int) -> list[dict[str, Any]]:
        _, res = await self.request(P.ASSET_LIST_REQ, {"ctidTraderAccountId": account_id})
        return res.get("asset") or []

    async def symbols(self, account_id: int) -> list[dict[str, Any]]:
        _, res = await self.request(P.SYMBOLS_LIST_REQ, {"ctidTraderAccountId": account_id}, timeout=60)
        return res.get("symbol") or []

    async def symbols_by_id(self, account_id: int, symbol_ids: list[int]) -> list[dict[str, Any]]:
        if not symbol_ids:
            return []
        _, res = await self.request(P.SYMBOL_BY_ID_REQ, {"ctidTraderAccountId": account_id, "symbolId": symbol_ids})
        return res.get("symbol") or []

    async def unrealized_pnl(self, account_id: int) -> dict[str, Any]:
        _, res = await self.request(P.GET_POSITION_UNREALIZED_PNL_REQ, {"ctidTraderAccountId": account_id})
        return res

    async def subscribe_spots(self, account_id: int, symbol_ids: list[int]) -> None:
        if symbol_ids:
            await self.request(P.SUBSCRIBE_SPOTS_REQ, {"ctidTraderAccountId": account_id, "symbolId": symbol_ids,
                                                       "subscribeToSpotTimestamp": True})

    async def unsubscribe_spots(self, account_id: int, symbol_ids: list[int]) -> None:
        if symbol_ids:
            await self.request(P.UNSUBSCRIBE_SPOTS_REQ, {"ctidTraderAccountId": account_id, "symbolId": symbol_ids})

    async def trendbars(self, account_id: int, symbol_id: int, period: int, from_ms: int, to_ms: int) -> list[dict[str, Any]]:
        _, res = await self.request(P.GET_TRENDBARS_REQ, {"ctidTraderAccountId": account_id, "symbolId": symbol_id,
                                                          "period": period, "fromTimestamp": from_ms, "toTimestamp": to_ms},
                                    historical=True, timeout=60)
        return res.get("trendbar") or []

    async def deals(self, account_id: int, from_ms: int, to_ms: int, max_rows: int = 1000) -> list[dict[str, Any]]:
        """All deals in [from_ms, to_ms], split into week-long windows and halved when the broker truncates."""
        out: list[dict[str, Any]] = []
        week = 7 * 86400 * 1000
        stack = []
        start = from_ms
        while start < to_ms:
            stack.append((start, min(start + week, to_ms)))
            start += week
        stack.reverse()
        while stack:
            lo, hi = stack.pop()
            _, res = await self.request(P.DEAL_LIST_REQ, {"ctidTraderAccountId": account_id, "fromTimestamp": lo,
                                                          "toTimestamp": hi, "maxRows": max_rows},
                                        historical=True, timeout=60)
            if res.get("hasMore") and hi - lo > 60_000:
                mid = (lo + hi) // 2
                stack.extend([(mid, hi), (lo, mid)])        # process the earlier half first
                continue
            out.extend(res.get("deal") or [])
        return out
