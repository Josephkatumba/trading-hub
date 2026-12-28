"""Regression tests for the 2026-12-14 recovery (docs/SYSTEM_RECOVERY_2026-12-14.md)."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

import httpx  # noqa: E402
import main  # noqa: E402
import mt5_terminal  # noqa: E402
from ctrader_openapi.market import MarketCollector, MarketStore  # noqa: E402
from ops import monitor  # noqa: E402
from quant_live.adapter import from_collector  # noqa: E402
from quant_live.fixtures import ASOF, normalizer, raw_fixture, snapshot  # noqa: E402
from quant_live.runtime import Runtime, register_codex  # noqa: E402
from quant_live.store import Store  # noqa: E402
from strategy_bank import worker as bank  # noqa: E402
from telegram_notifier import TelegramClient, TelegramError  # noqa: E402


class HalfBuiltCandleTests(unittest.TestCase):
    def test_lagging_history_is_detected_only_when_a_newer_tick_proves_it(self):
        bars = {"M15": [{"time": 900}], "H1": [{"time": 0}]}
        seconds = {"M15": 900, "H1": 3600}
        self.assertEqual(mt5_terminal.history_lag(bars, 1799, seconds), [])
        self.assertEqual(mt5_terminal.history_lag(bars, 1800, seconds), ["M15"])
        self.assertEqual(mt5_terminal.history_lag(bars, None, seconds), [])

    def test_bar_is_not_closed_by_the_wall_clock_when_ticks_stopped(self):
        frames, quote, meta = raw_fixture()
        def newest(tick_at):
            data = from_collector("EURUSD", "EURUSD", frames, {**quote, "raw_tick_at": tick_at}, meta, "UTC", normalizer)
            return data["frames"]["M15"][-1]["utc"] + 900
        self.assertEqual(newest(ASOF), ASOF)
        self.assertEqual(newest(ASOF - 300), ASOF - 900)      # last tick came before the bar ended

    def test_scan_skips_a_symbol_whose_history_is_behind(self):
        from test_market_data import FakeBroker, run_scan
        broker = FakeBroker({"XAUUSD": "XAUUSD", "EURUSD": "EURUSD"}, bars_from={"EURUSD": "XAUUSD"})
        plain = broker.symbol_info_tick
        def tick(name):
            value = plain(name)
            if name == "EURUSD":
                value.time = broker.fixtures[name]["rows"][-1]["time"] + 5000
            return value
        broker.symbol_info_tick = tick
        self.addCleanup(main.LAGGING_HISTORY.clear)
        markets, _ = run_scan(broker, watchlist=["XAUUSD", "EURUSD"])
        self.assertEqual([m["symbol"] for m in markets], ["XAUUSD"])
        self.assertIn("EURUSD", main.LAGGING_HISTORY)

    def test_bank_waits_for_the_new_bar(self):
        class Broker:
            TIMEFRAME_M15, TIMEFRAME_H1, TIMEFRAME_H4, TIMEFRAME_D1 = 900, 3600, 14400, 86400
            opened, tick = 900_000, 900_010
            def symbol_info_tick(self, _): return SimpleNamespace(time_msc=self.tick * 1000, time=self.tick)
            def copy_rates_from_pos(self, _s, tf, _a, _b): return [{"time": self.opened // tf * tf}]
        b = Broker()
        self.assertEqual(bank.history_state(b, "X", 900_000, "UTC"), "READY")
        b.tick += 900
        self.assertEqual(bank.history_state(b, "X", 900_900, "UTC"), "LAGGING")
        b.tick = 900_899
        self.assertEqual(bank.history_state(b, "X", 900_900, "UTC"), "NO_TICK")


class EvaluationTests(unittest.TestCase):
    def test_old_quote_leaves_the_bar_for_the_next_snapshot_and_alert_models_run_first(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            store = Store(folder)
            register_codex(store)
            ran = []
            runtime = Runtime(store, lambda s, m, d: ran.append(m["key"]) or {"status": "COMPLETE", "decisions": []})
            data = snapshot()
            runtime.process({**data, "quote": {**data["quote"], "tick_at": ASOF - 31}}, ASOF)
            self.assertEqual(ran, [])
            runtime.process({**data, "quote": {**data["quote"], "tick_at": ASOF + 10}}, ASOF + 10)
            runtime.process(data, ASOF + 20)
            self.assertEqual(ran, ["compression_escape"])     # evaluated exactly once
            model = store.models()[0]
            many = [{**model, "key": f"m{i:02}", "alert_enabled": int(i in (11, 12))} for i in range(13)]
            ran.clear()
            runtime.providers = {"codex": SimpleNamespace(models=lambda: many)}
            with mock.patch.object(store, "model", side_effect=lambda *a: model):
                for i in range(2):
                    runtime.process({**data, "frames": {**data["frames"]}}, ASOF + 21 + i)
            self.assertEqual(ran[:2], ["m11", "m12"])
            self.assertEqual(sorted(ran), [m["key"] for m in many])          # the others still rotate


class TelegramTests(unittest.TestCase):
    def failure(self, handler):
        client = TelegramClient("123:" + "a" * 30, transport=httpx.MockTransport(handler))
        with self.assertRaises(TelegramError) as caught:
            client.send_message("1", "x")
        return caught.exception.not_sent

    def test_only_certain_non_delivery_may_be_resent(self):
        def error(kind):
            def handler(request): raise kind("x", request=request)
            return handler
        self.assertTrue(self.failure(error(httpx.ConnectError)))
        self.assertTrue(self.failure(error(httpx.ConnectTimeout)))
        self.assertFalse(self.failure(error(httpx.ReadTimeout)))
        self.assertTrue(self.failure(lambda r: httpx.Response(429, json={"ok": False})))
        self.assertFalse(self.failure(lambda r: httpx.Response(500, json={"ok": False})))


class CTraderStoreTests(unittest.TestCase):
    def test_duplicates_corrections_gaps_and_origin(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            store = MarketStore(Path(folder) / "m.sqlite3")
            bar = lambda t, c=1.5: {"utc": t, "open": 1.0, "high": 2.0, "low": 0.5, "close": c, "volume": 1}  # noqa: E731
            now = 900 * 1000 + 10
            first = store.add("X", "M15", [bar(0), bar(now - 910), bar(now - 10), {**bar(900), "low": 1.2}], now)
            self.assertEqual(first, {"inserted": 2, "duplicate": 0, "corrected": 0, "rejected": 1})
            self.assertEqual(store.add("X", "M15", [bar(0), bar(now - 910, 1.6)], now)["corrected"], 1)
            rows = store.candles("X", "M15")
            self.assertEqual([r["origin"] for r in rows], ["HISTORICAL", "LIVE"])
            self.assertEqual(rows[-1]["close"], 1.6)

    def test_quotes_reject_crossed_future_and_out_of_order_ticks(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            c = MarketCollector({"NAS100": ["USTEC"]}, Path(folder) / "m.sqlite3", clock=lambda: 1000.0)
            c.attach({7: {"symbolName": "USTEC"}, 8: {"symbolName": "USTEC.X"}})
            c.on_spot(7, 10.0, 11.0, 990.0)
            c.on_spot(7, 10.5, None, 995.0)
            for bid, ask, at in ((12.0, None, 996.0), (10.0, 11.0, 980.0), (10.0, 11.0, 5000.0)):
                c.on_spot(7, bid, ask, at)
            q = c.status(True)["quotes"]["NAS100"]
            self.assertEqual((q["bid"], q["ask"], c.counters["rejected_ticks"]), (10.5, 11.0, 3))
            self.assertEqual(c.status(False)["instruments_live"], 0)


class MonitorTests(unittest.TestCase):
    def test_connected_api_without_fresh_quotes_is_down(self):
        fresh = {"age_seconds": 5, "completed_at": "x"}
        noon = datetime(2026, 12, 14, 12, tzinfo=timezone.utc).timestamp()
        with mock.patch.object(monitor.time, "time", return_value=noon):
            state = lambda age, f=fresh, lag=None: monitor.market_data_component(  # noqa: E731
                [{"symbol": "XAUUSD", "tick_age_seconds": age}], f, lag or {})["state"]
            self.assertEqual(state(2), monitor.OK)
            self.assertEqual(state(9000), monitor.DOWN)
            self.assertEqual(state(-7200), monitor.DOWN)       # a timezone error must not look live
            self.assertEqual(state(2, {"age_seconds": 900}), monitor.DOWN)
            self.assertEqual(state(2, lag={"EURUSD": ["M15"]}), monitor.WAITING)

    def test_transitions_are_logged_once(self):
        with tempfile.TemporaryDirectory() as folder:
            status = lambda s: {"checked_at": "t", "components": {"mt5": {"state": s, "reason": None}}}  # noqa: E731
            states = {}
            for s in ("OK", "OK", "DOWN", "OK"):
                states = monitor.record(status(s), states, Path(folder))
            lines = [json.loads(x) for x in (Path(folder) / "system_events.jsonl").read_text().splitlines()]
            self.assertEqual([x["to"] for x in lines], ["OK", "DOWN", "OK"])

    def test_every_required_component_is_reported(self):
        with mock.patch.object(main, "mt5", None):
            status = monitor.build()
        self.assertEqual(set(status["components"]), {"mt5", "market_data", "ctrader", "strategies", "signals", "telegram", "workers", "api"})
        self.assertEqual(status["status"], monitor.DOWN)
        self.assertFalse(any(t.name == "tradeden-market-scanner" for t in threading.enumerate()))


if __name__ == "__main__":
    unittest.main()
