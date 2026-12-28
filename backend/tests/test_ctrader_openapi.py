"""Read-only cTrader Open API account link: vault, guard, normalisation, service and API.

The service tests run against a local fake Open API WebSocket server, so no network,
broker or real credential is used. Every message the client sends is recorded and checked
against the trading request types.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import websockets  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import credential_vault  # noqa: E402
from ctrader_openapi import normalize as N  # noqa: E402
from ctrader_openapi import oauth  # noqa: E402
from ctrader_openapi import protocol as P  # noqa: E402
from ctrader_openapi import service as S  # noqa: E402
from ctrader_openapi.client import Session  # noqa: E402

NOW_MS = lambda: int(time.time() * 1000)  # noqa: E731


class VaultCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"TRADEDEN_CREDENTIALS_DIR": self.tmp.name,
                                                "TRADING_HUB_REPORTING_TIMEZONE": "UTC",
                                                "CTRADER_CLIENT_ID": "", "CTRADER_CLIENT_SECRET": ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()


@unittest.skipUnless(credential_vault.available(), "DPAPI vault requires Windows")
class CredentialVaultTests(VaultCase):
    def test_round_trip_is_encrypted_at_rest(self):
        credential_vault.save("ctrader_openapi", {"access_token": "tok-SECRET-123", "client_secret": "cs-XYZ"})
        raw = (Path(self.tmp.name) / "ctrader_openapi.bin").read_bytes()
        self.assertNotIn(b"tok-SECRET-123", raw)
        self.assertNotIn(b"cs-XYZ", raw)
        self.assertEqual(credential_vault.load("ctrader_openapi")["access_token"], "tok-SECRET-123")

    def test_update_merges_and_none_removes(self):
        credential_vault.save("ctrader_openapi", {"a": 1, "b": 2})
        credential_vault.update("ctrader_openapi", b=None, c=3)
        self.assertEqual(credential_vault.load("ctrader_openapi"), {"a": 1, "c": 3})

    def test_describe_never_returns_values(self):
        credential_vault.save("ctrader_openapi", {"access_token": "tok-SECRET-123"})
        self.assertNotIn("tok-SECRET-123", json.dumps(credential_vault.describe("ctrader_openapi")))

    def test_corrupt_file_loads_as_empty(self):
        Path(self.tmp.name).mkdir(exist_ok=True)
        (Path(self.tmp.name) / "ctrader_openapi.bin").write_bytes(b"not encrypted")
        self.assertEqual(credential_vault.load("ctrader_openapi"), {})

    def test_rejects_path_traversal_names(self):
        with self.assertRaises(ValueError):
            credential_vault.load("../evil")


class ReadOnlyGuardTests(unittest.TestCase):
    def test_trading_requests_are_refused(self):
        for ptype in (2106, 2108, 2109, 2110, 2111, 2169, 9999):
            with self.assertRaises(P.ReadOnlyViolation):
                P.assert_read_only(ptype)

    def test_read_requests_are_allowed(self):
        for ptype in (P.TRADER_REQ, P.RECONCILE_REQ, P.DEAL_LIST_REQ, P.SUBSCRIBE_SPOTS_REQ, P.HEARTBEAT_EVENT):
            P.assert_read_only(ptype)

    def test_session_refuses_before_touching_the_socket(self):
        async def run():
            s = Session("ws://unused")
            s._ws = mock.AsyncMock()
            with self.assertRaises(P.ReadOnlyViolation):
                await s._send(2106, {"ctidTraderAccountId": 1})
            s._ws.send.assert_not_called()
        asyncio.run(run())

    def test_oauth_uses_view_only_scope(self):
        url = oauth.authorize_url("cid", "st")
        self.assertIn("scope=accounts", url)
        self.assertNotIn("trading", url)


class NormalizeTests(unittest.TestCase):
    symbols = {41: N.symbol_info({"symbolId": 41, "symbolName": "XAUUSD"},
                                 {"symbolId": 41, "digits": 2, "lotSize": 10000, "minVolume": 100, "stepVolume": 100})}

    def test_money_and_price_scaling(self):
        self.assertEqual(P.money(10053099944, 8), 100.53099944)
        self.assertEqual(P.money("123456", 2), 1234.56)
        self.assertEqual(P.spot_price(123000), 1.23)
        self.assertIsNone(P.money(None, 2))

    def test_enums_accept_numbers_and_names(self):
        self.assertEqual(P.enum_name(1, P.TRADE_SIDE), "BUY")
        self.assertEqual(P.enum_name("SELL", P.TRADE_SIDE), "SELL")
        self.assertEqual(P.enum_name("2", P.TRADE_SIDE), "SELL")

    def test_symbol_volume_information(self):
        s = self.symbols[41]
        self.assertEqual(s["lot_size_units"], 100)
        self.assertEqual(s["min_volume_lots"], 0.01)

    def test_metrics_need_unrealized_for_every_position(self):
        trader = {"balance": 1000000, "moneyDigits": 2}
        positions = [{"positionId": 5, "usedMargin": 4000, "moneyDigits": 2}]
        self.assertIsNone(N.account_metrics(trader, positions, {})["equity"])
        m = N.account_metrics(trader, positions, {5: {"gross": 15.0, "net": 13.1}})
        self.assertEqual((m["balance"], m["equity"], m["used_margin"], m["free_margin"]),
                         (10000.0, 10013.1, 40.0, 9973.1))
        self.assertIsNone(N.account_metrics(None, positions, {}))

    def test_closed_deal_net_and_side(self):
        d = N.closed_deal({"dealId": 1, "positionId": 4, "symbolId": 41, "tradeSide": "SELL", "dealStatus": 2,
                           "executionPrice": 1992.5, "executionTimestamp": NOW_MS(),
                           "closePositionDetail": {"entryPrice": 1990, "grossProfit": 2500, "swap": -10,
                                                   "commission": -70, "balance": 1002420, "moneyDigits": 2,
                                                   "closedVolume": 1000}}, self.symbols)
        self.assertEqual(d["net_profit"], 24.2)
        self.assertEqual(d["position_side"], "BUY")
        self.assertEqual(d["volume_lots"], 0.1)
        self.assertIsNone(N.closed_deal({"dealId": 2, "dealStatus": 2}, self.symbols))   # opening deal

    def test_pending_orders_exclude_protective_orders(self):
        self.assertTrue(N.is_pending_order({"orderType": "LIMIT", "orderStatus": 1}))
        self.assertFalse(N.is_pending_order({"orderType": 4, "orderStatus": 1}))
        self.assertFalse(N.is_pending_order({"orderType": "STOP", "closingOrder": True}))

    def test_pnl_periods_use_local_calendar(self):
        now = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)    # Thursday
        ms = lambda dt: int(dt.timestamp() * 1000)               # noqa: E731
        closed = [{"close_time_ms": ms(now - timedelta(hours=1)), "net_profit": 10.0},
                  {"close_time_ms": ms(datetime(2026, 12, 7, 9, tzinfo=timezone.utc)), "net_profit": -4.0},
                  {"close_time_ms": ms(datetime(2026, 12, 1, 9, tzinfo=timezone.utc)), "net_profit": 5.0},
                  {"close_time_ms": ms(datetime(2026, 11, 20, 9, tzinfo=timezone.utc)), "net_profit": 100.0}]
        p = N.pnl_summary(closed, "UTC", now=now, history_from_ms=ms(datetime(2026, 11, 1, tzinfo=timezone.utc)))
        self.assertEqual((p["today"]["net"], p["week"]["net"], p["month"]["net"], p["loaded"]["net"]),
                         (10.0, 6.0, 11.0, 111.0))
        self.assertEqual(p["week_start"], "2026-12-07")
        self.assertTrue(p["complete"]["month"])
        partial = N.pnl_summary(closed, "UTC", now=now, history_from_ms=ms(datetime(2026, 12, 5, tzinfo=timezone.utc)))
        self.assertFalse(partial["complete"]["month"])
        self.assertTrue(partial["complete"]["week"])


# --------------------------------------------------------------------------- fake Open API server
async def _serve(handler, port):
    return await websockets.serve(handler, "127.0.0.1", port)


class FakeOpenApi:
    """Minimal JSON Open API endpoint for one demo account."""

    def __init__(self, live=False, accepted_tokens=("tok-1",), scope="SCOPE_VIEW"):
        self.live, self.accepted, self.scope = live, set(accepted_tokens), scope
        self.received: list[int] = []
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.server = None
        self.connections = 0
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.ready.wait(10)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.server = self.loop.run_until_complete(_serve(self._handler, 0))
        self.port = self.server.sockets[0].getsockname()[1]
        self.ready.set()
        self.loop.run_forever()

    def stop(self):
        async def close():
            self.server.close()
            await self.server.wait_closed()
        asyncio.run_coroutine_threadsafe(close(), self.loop).result(10)
        self.loop.call_soon_threadsafe(self.loop.stop)

    @property
    def url(self):
        return f"ws://127.0.0.1:{self.port}"

    async def _handler(self, ws):
        self.connections += 1
        now = NOW_MS()
        async for raw in ws:
            msg = json.loads(raw)
            t, payload, mid = msg["payloadType"], msg.get("payload", {}), msg.get("clientMsgId")
            self.received.append(t)
            reply = lambda pt, body: ws.send(json.dumps({"payloadType": pt, "payload": body, "clientMsgId": mid}))  # noqa: E731
            if t == P.HEARTBEAT_EVENT:
                continue
            if t == P.APPLICATION_AUTH_REQ:
                await reply(2101, {})
            elif t == P.GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ:
                if payload.get("accessToken") not in self.accepted:
                    await reply(2142, {"errorCode": "CH_ACCESS_TOKEN_INVALID", "description": "invalid"})
                    continue
                await reply(2150, {"permissionScope": self.scope, "ctidTraderAccount": [
                    {"ctidTraderAccountId": 111, "isLive": self.live, "traderLogin": 9000, "brokerTitleShort": "IC Markets"}]})
            elif t == P.ACCOUNT_AUTH_REQ:
                await reply(2103, {"ctidTraderAccountId": 111})
            elif t == P.TRADER_REQ:
                await reply(2122, {"trader": {"ctidTraderAccountId": 111, "balance": 1000000, "moneyDigits": 2,
                                              "depositAssetId": 15, "leverageInCents": 50000, "brokerName": "IC Markets",
                                              "traderLogin": 9000, "accountType": "HEDGED",
                                              "registrationTimestamp": now - 20 * 86400000}})
            elif t == P.ASSET_LIST_REQ:
                await reply(2113, {"asset": [{"assetId": 15, "name": "USD", "displayName": "USD"}]})
            elif t == P.SYMBOLS_LIST_REQ:
                await reply(2115, {"symbol": [{"symbolId": 41, "symbolName": "XAUUSD"}]})
            elif t == P.SYMBOL_BY_ID_REQ:
                await reply(2117, {"symbol": [{"symbolId": 41, "digits": 2, "pipPosition": 1, "lotSize": 10000,
                                               "minVolume": 100, "stepVolume": 100, "maxVolume": 10000000}]})
            elif t == P.RECONCILE_REQ:
                await reply(2125, {"position": [{"positionId": 5, "tradeData": {"symbolId": 41, "volume": 1000,
                                                 "tradeSide": "BUY", "openTimestamp": now - 3600000},
                                                 "price": 2000.5, "swap": -120, "commission": -70, "usedMargin": 4000,
                                                 "moneyDigits": 2, "positionStatus": 1}],
                                   "order": [{"orderId": 9, "tradeData": {"symbolId": 41, "volume": 1000, "tradeSide": 2},
                                              "orderType": "LIMIT", "orderStatus": 1, "limitPrice": 2050.0},
                                             {"orderId": 10, "tradeData": {"symbolId": 41, "volume": 1000, "tradeSide": 2},
                                              "orderType": "STOP_LOSS_TAKE_PROFIT", "orderStatus": 1, "positionId": 5}]})
            elif t == P.DEAL_LIST_REQ:
                lo, hi = payload["fromTimestamp"], payload["toTimestamp"]
                deal_t = now - 60_000
                deals = [{"dealId": 77, "positionId": 4, "orderId": 3, "symbolId": 41, "tradeSide": "SELL",
                          "dealStatus": "FILLED", "executionPrice": 1992.5, "executionTimestamp": deal_t,
                          "volume": 1000, "filledVolume": 1000,
                          "closePositionDetail": {"entryPrice": 1990.0, "grossProfit": 2500, "swap": -10,
                                                  "commission": -70, "balance": 1000000, "moneyDigits": 2,
                                                  "closedVolume": 1000}}] if lo <= deal_t <= hi else []
                await reply(2134, {"deal": deals, "hasMore": False})
            elif t == P.SUBSCRIBE_SPOTS_REQ:
                await reply(2128, {})
                await ws.send(json.dumps({"payloadType": 2131, "payload": {"ctidTraderAccountId": 111, "symbolId": 41,
                                                                            "bid": 200100000, "ask": 200130000,
                                                                            "timestamp": NOW_MS()}}))
            elif t == P.GET_TRENDBARS_REQ:
                seconds = {1: 60, 7: 900, 9: 3600, 10: 14400, 12: 86400}[payload["period"]]
                end = payload["toTimestamp"] // 1000 // seconds * seconds
                bar = {"low": 200000000, "deltaOpen": 10000, "deltaHigh": 50000, "deltaClose": 30000, "volume": 7}
                await reply(2138, {"trendbar": [{**bar, "utcTimestampInMinutes": (end - i * seconds) // 60} for i in (2, 1, 0)]})
            elif t == P.UNSUBSCRIBE_SPOTS_REQ:
                await reply(2130, {})
            elif t == P.GET_POSITION_UNREALIZED_PNL_REQ:
                await reply(2188, {"moneyDigits": 2, "positionUnrealizedPnL": [
                    {"positionId": 5, "grossUnrealizedPnL": 1500, "netUnrealizedPnL": 1310}]})
            else:
                await reply(2142, {"errorCode": "UNSUPPORTED", "description": str(t)})


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


@unittest.skipUnless(credential_vault.available(), "DPAPI vault requires Windows")
class ServiceTests(VaultCase):
    def setUp(self):
        super().setUp()
        credential_vault.save(oauth.VAULT_ENTRY, {"client_id": "cid", "client_secret": "csecret", "access_token": "tok-1",
                                                  "refresh_token": "ref-1", "expires_at": int(time.time()) + 20 * 86400,
                                                  "scope": "accounts", "account_id": 111})
        self.stop = threading.Event()

    def tearDown(self):
        self.stop.set()
        super().tearDown()

    def _start(self, fake):
        svc = S.AccountService(url_override=fake.url)
        svc.start(self.stop)
        return svc

    def test_market_data_is_collected_persisted_and_survives_a_restart(self):
        from ctrader_openapi.market import TIMEFRAMES, MarketCollector, MarketStore
        fake = FakeOpenApi()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = Path(folder) / "market.sqlite3"
            svc = S.AccountService(url_override=fake.url, market=MarketCollector({"XAUUSD": ["GOLD"], "NAS100": ["USTEC"]}, path))
            try:
                svc.start(self.stop)
                self.assertTrue(wait_for(lambda: svc.market_status()["instruments_live"] == 1
                                         and len(svc.market.store.coverage()) == len(TIMEFRAMES)), svc.market_status())
                status = svc.market_status()
                self.assertEqual(status["instruments_missing"], ["NAS100"])
                self.assertEqual((status["quotes"]["XAUUSD"]["bid"], status["quotes"]["XAUUSD"]["ask"]), (2001.0, 2001.3))
                self.assertFalse(set(fake.received) & P.TRADING_REQUESTS)
            finally:
                self.stop.set()
                svc._thread.join(15)
                fake.stop()
            rows = MarketStore(path).candles("XAUUSD", "M15")
            self.assertEqual(len(rows), 2)                                            # the forming bar is never stored
            self.assertEqual([rows[-1][k] for k in ("open", "high", "low", "close")], [2000.1, 2000.5, 2000.0, 2000.3])
            self.assertLessEqual(rows[-1]["utc"] + 900, time.time())

    def test_live_snapshot_from_broker_and_never_sends_trading_requests(self):
        fake = FakeOpenApi()
        try:
            svc = self._start(fake)
            self.assertTrue(wait_for(lambda: svc.snapshot()["metrics"] is not None and svc.snapshot()["positions"]
                                     and svc.snapshot()["positions"][0]["bid"] is not None), svc.status())
            snap = svc.snapshot()
            m = snap["metrics"]
            self.assertEqual((m["balance"], m["equity"], m["unrealized_net_pnl"], m["used_margin"], m["free_margin"]),
                             (10000.0, 10013.1, 13.1, 40.0, 9973.1))
            self.assertEqual(snap["account"]["currency"], "USD")
            self.assertEqual(snap["account"]["leverage"], "1:500")
            self.assertFalse(snap["account"]["is_live"])
            pos = snap["positions"][0]
            self.assertEqual((pos["symbol"], pos["side"], pos["volume_lots"], pos["current_price"]),
                             ("XAUUSD", "BUY", 0.1, 2001.0))
            self.assertEqual([o["order_id"] for o in snap["pending_orders"]], [9])
            self.assertEqual(snap["closed_trades"][0]["net_profit"], 24.2)
            self.assertEqual(snap["realized_pnl"]["today"]["net"], 24.2)
            self.assertEqual(snap["provenance"], "broker_reported")
            self.assertEqual(snap["health"]["permission_scope"], "SCOPE_VIEW")
            self.assertFalse(set(fake.received) & P.TRADING_REQUESTS)
            self.assertTrue(set(fake.received) <= P.READ_ONLY_REQUESTS)
            dumped = json.dumps(snap)
            for secret in ("tok-1", "ref-1", "csecret"):
                self.assertNotIn(secret, dumped)
        finally:
            fake.stop()

    def test_disconnect_withholds_figures_then_reconnects(self):
        fake = FakeOpenApi()
        svc = self._start(fake)
        try:
            self.assertTrue(wait_for(lambda: svc.snapshot()["metrics"] is not None))
            port = fake.port
        finally:
            fake.stop()
        self.assertTrue(wait_for(lambda: svc.status()["state"] in ("reconnecting", "connecting")))
        snap = svc.snapshot()
        self.assertIsNone(snap["metrics"])
        self.assertEqual(snap["positions"], [])
        self.assertEqual(snap["last_known"]["metrics"]["balance"], 10000.0)
        self.assertGreaterEqual(svc.status()["health"]["reconnects"], 1)
        # A new server on the same port: the supervisor reconnects by itself.
        fake2 = FakeOpenApi.__new__(FakeOpenApi)
        fake2.live, fake2.accepted, fake2.scope, fake2.received, fake2.connections = False, {"tok-1"}, "SCOPE_VIEW", [], 0
        fake2.loop, fake2.ready = asyncio.new_event_loop(), threading.Event()

        def run():
            asyncio.set_event_loop(fake2.loop)
            fake2.server = fake2.loop.run_until_complete(_serve(fake2._handler, port))
            fake2.port = port
            fake2.ready.set()
            fake2.loop.run_forever()
        threading.Thread(target=run, daemon=True).start()
        fake2.ready.wait(10)
        try:
            self.assertTrue(wait_for(lambda: svc.snapshot()["metrics"] is not None, timeout=40), svc.status())
        finally:
            fake2.stop()

    def test_invalid_token_is_refreshed_and_stored_encrypted(self):
        fake = FakeOpenApi(accepted_tokens=("tok-2",))
        body = {"accessToken": "tok-2", "refreshToken": "ref-2", "expiresIn": 2628000}
        try:
            with mock.patch.object(oauth, "_token_request", return_value=body) as tr:
                svc = self._start(fake)
                self.assertTrue(wait_for(lambda: svc.snapshot()["metrics"] is not None), svc.status())
            self.assertEqual(tr.call_args.args[0]["grant_type"], "refresh_token")
            self.assertEqual(credential_vault.load(oauth.VAULT_ENTRY)["access_token"], "tok-2")
            self.assertEqual(svc.status()["health"]["token_refreshes"], 1)
        finally:
            fake.stop()

    def test_live_account_is_refused(self):
        fake = FakeOpenApi(live=True)
        try:
            svc = self._start(fake)
            self.assertTrue(wait_for(lambda: svc.status()["state"] == "needs_account_selection"), svc.status())
            self.assertNotIn(P.ACCOUNT_AUTH_REQ, fake.received)
            self.assertIsNone(svc.snapshot()["metrics"])
        finally:
            fake.stop()

    def test_trading_scope_token_is_refused(self):
        fake = FakeOpenApi(scope="SCOPE_TRADE")
        try:
            svc = self._start(fake)
            self.assertTrue(wait_for(lambda: svc.status()["state"] == "needs_authorization"), svc.status())
            self.assertNotIn(P.ACCOUNT_AUTH_REQ, fake.received)
        finally:
            fake.stop()

    def test_unconfigured_states(self):
        credential_vault.delete(oauth.VAULT_ENTRY)
        svc = S.AccountService(url_override="ws://127.0.0.1:9")
        svc.start(self.stop)
        self.assertTrue(wait_for(lambda: svc.status()["state"] == "not_configured"))
        credential_vault.save(oauth.VAULT_ENTRY, {"client_id": "cid", "client_secret": "s"})
        svc.wake()
        self.assertTrue(wait_for(lambda: svc.status()["state"] == "needs_authorization"))
        self.assertIsNone(svc.snapshot()["metrics"])


@unittest.skipUnless(credential_vault.available(), "DPAPI vault requires Windows")
class ApiTests(VaultCase):
    def setUp(self):
        super().setUp()
        from ctrader_openapi.api import router
        app = FastAPI()
        app.include_router(router)
        self.client = TestClient(app)

    def test_status_reports_no_secrets(self):
        credential_vault.save(oauth.VAULT_ENTRY, {"client_id": "cid", "client_secret": "csecret",
                                                  "access_token": "tok-1", "refresh_token": "ref-1"})
        body = self.client.get("/api/broker/ctrader/status").text
        self.assertNotIn("csecret", body)
        self.assertNotIn("tok-1", body)
        self.assertNotIn("ref-1", body)
        self.assertIn('"oauth_scope":"accounts"', body)

    def test_oauth_start_requires_configuration_then_redirects_with_view_scope(self):
        r = self.client.get("/api/broker/ctrader/oauth/start", follow_redirects=False)
        self.assertEqual(r.status_code, 200)
        self.assertIn("not configured", r.text)
        credential_vault.save(oauth.VAULT_ENTRY, {"client_id": "cid", "client_secret": "csecret"})
        r = self.client.get("/api/broker/ctrader/oauth/start?return_to=http://127.0.0.1:5173/%23/settings",
                            follow_redirects=False)
        self.assertEqual(r.status_code, 302)
        self.assertIn("scope=accounts", r.headers["location"])
        self.assertIn("state=", r.headers["location"])
        self.assertNotIn("csecret", r.headers["location"])

    def test_callback_rejects_unknown_state(self):
        r = self.client.get("/api/broker/ctrader/oauth/callback?code=abc&state=forged")
        self.assertIn("expired", r.text)
        self.assertNotIn("access_token", credential_vault.load(oauth.VAULT_ENTRY))

    def test_callback_escapes_reflected_text(self):
        state = oauth.new_state('http://127.0.0.1:5173/"><script>x</script>')
        r = self.client.get("/api/broker/ctrader/oauth/callback", params={"state": state, "error": "<script>alert(1)</script>"})
        self.assertNotIn("<script>", r.text)

    def test_return_to_rejects_foreign_origin(self):
        from ctrader_openapi.api import _safe_return
        self.assertIsNone(_safe_return("https://evil.example/x"))
        self.assertEqual(_safe_return("http://127.0.0.1:5173/"), "http://127.0.0.1:5173/")

    def test_select_requires_json_and_refuses_live(self):
        credential_vault.save(oauth.VAULT_ENTRY, {"accounts": [
            {"ctid_trader_account_id": 1, "is_live": True, "trader_login": 1},
            {"ctid_trader_account_id": 2, "is_live": False, "trader_login": 2}]})
        r = self.client.post("/api/broker/ctrader/select", content="ctid_trader_account_id=2",
                             headers={"content-type": "text/plain"})
        self.assertIn(r.status_code, (415, 422))
        self.assertEqual(self.client.post("/api/broker/ctrader/select", json={"ctid_trader_account_id": 1}).status_code, 422)
        self.assertEqual(self.client.post("/api/broker/ctrader/select", json={"ctid_trader_account_id": 2}).status_code, 200)
        self.assertEqual(credential_vault.load(oauth.VAULT_ENTRY)["account_id"], 2)

    def test_disconnect_forgets_tokens_but_keeps_app_credentials(self):
        credential_vault.save(oauth.VAULT_ENTRY, {"client_id": "cid", "client_secret": "s", "access_token": "t",
                                                  "refresh_token": "r", "account_id": 2})
        self.assertEqual(self.client.post("/api/broker/ctrader/disconnect", json={}).status_code, 200)
        stored = credential_vault.load(oauth.VAULT_ENTRY)
        self.assertEqual(sorted(stored), ["client_id", "client_secret"])

    def test_remote_clients_are_refused(self):
        from ctrader_openapi.api import _local_only
        req = mock.Mock()
        req.client.host = "10.0.0.5"
        with self.assertRaises(Exception):
            _local_only(req)

    def test_safety_endpoint(self):
        body = self.client.get("/api/broker/ctrader/safety").json()
        self.assertEqual(body["oauth_scope"], "accounts")
        self.assertIn(2106, body["blocked_trading_request_types"])


if __name__ == "__main__":
    unittest.main()
