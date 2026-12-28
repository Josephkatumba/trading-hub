"""V7 publication pipeline: scoring, gate, lifecycle, tracking with partial exits, performance,
strategy stages, monitor, Telegram outbox (dry-run / test / retries / duplicates) and API."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import httpx

from publication import gate, monitor, performance, scoring, signals, stages, store, telegram_channel, tracking
from publication.config import POLICY, fx_legs
from publication.service import Pipeline, candidate_from_bank

TOKEN = "123456789:AAHfakeTokenForTestsOnly_abcdefghijk"
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)   # 12:00 EAT, Thursday

GOOD = {"htf_h4": "with", "htf_d1": "with", "structure": "with", "extension": "pullback", "room": "clear",
        "target_vs_level": "clear", "macd": "with_rising", "di": "with", "rsi": "50-65", "atr_ratio": "0.75-1",
        "stop_atr": "1-2", "regime_trend": "with", "session": "LONDON", "tick_activity": "normal", "regime": "TRENDING"}


def cand(**kw):
    c = {"candidate_id": "c1", "source": "test", "strategy": "s_a", "symbol": "XAUUSD", "direction": "LONG",
         "timeframe": "M15", "entry": 2000.0, "stop": 1990.0, "targets": [2030.0], "spread": 0.2,
         "commission_price": 0.1, "quote_age_s": 1, "features": dict(GOOD), "quality": {"expected_r": 0.05},
         "regime": {"in_design_regime": True}, "reason": "pullback in uptrend", "confirmed_at": NOW.isoformat()}
    c.update(kw)
    return c


class Tmp(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = Path(self._d.name)
        self._env = mock.patch.dict(os.environ, {"TRADING_HUB_DATA_DIR": str(self.root)})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._d.cleanup()


class ScoringTests(Tmp):
    def test_strong_setup_scores_high_with_transparent_components(self):
        a = scoring.score(cand(), "VALIDATED", at=NOW)
        self.assertGreaterEqual(a["score"], 90)
        self.assertEqual(a["classification"], "EXCEPTIONAL")
        self.assertEqual(sum(c["max"] for c in a["components"]), 100)
        self.assertEqual(a["vetoes"], [])
        self.assertIn("news risk (no calendar connected)", a["not_measured"])

    def test_classification_bands(self):
        self.assertEqual(scoring.classify(90), "EXCEPTIONAL")
        self.assertEqual(scoring.classify(85), "HIGH_QUALITY")
        self.assertEqual(scoring.classify(72), "WATCHLIST")
        self.assertEqual(scoring.classify(69.9), "REJECT")

    def test_counter_trend_chasing_setup_rejected(self):
        bad = dict(GOOD, htf_h4="against", htf_d1="against", structure="against", extension=">=2.5", macd="against",
                   di="against", rsi=">=75", room="<0.5R", target_vs_level="beyond_level", session="LATE_US")
        a = scoring.score(cand(features=bad), "SUSPENDED", at=NOW)
        self.assertLess(a["score"], 70)
        self.assertFalse(a["publishable_quality"])

    def test_vetoes(self):
        self.assertTrue(any("net R:R" in v for v in scoring.score(cand(targets=[2012.0]), at=NOW)["vetoes"]))
        self.assertTrue(any("costs" in v for v in scoring.score(cand(spread=3.0), at=NOW)["vetoes"]))
        self.assertTrue(any("levels" in v for v in scoring.score(cand(stop=2005.0), at=NOW)["vetoes"]))
        self.assertTrue(any("levels" in v for v in scoring.score(cand(targets=[]), at=NOW)["vetoes"]))
        self.assertTrue(any("quote" in v for v in scoring.score(cand(quote_age_s=900), at=NOW)["vetoes"]))
        self.assertTrue(any("features" in v for v in scoring.score(cand(features={}), at=NOW)["vetoes"]))
        a = scoring.score(cand(targets=[2012.0]), "VALIDATED", at=NOW)
        self.assertFalse(a["publishable_quality"])     # vetoed whatever the score

    def test_news_blackout_veto(self):
        path = self.root / "news.json"
        path.write_text(json.dumps([{"at": NOW.isoformat(), "currencies": ["USD"], "title": "US CPI", "minutes": 30}]))
        a = scoring.score(cand(), "VALIDATED", at=NOW + timedelta(minutes=10), news_path=path)
        self.assertIn("news blackout: US CPI", a["vetoes"])
        a = scoring.score(cand(), "VALIDATED", at=NOW + timedelta(hours=2), news_path=path)
        self.assertEqual(a["vetoes"], [])

    def test_net_rr_includes_costs(self):
        g = scoring.geometry(cand())
        self.assertAlmostEqual(g["net_rr"], (30 - 0.3) / (10 + 0.3))


def sig_row(sid, symbol="XAUUSD", direction="LONG", at=NOW, scope="community", strategy="s_a", closed=False, r=None):
    return {"signal_id": sid, "symbol": symbol, "direction": direction, "published_at": at.isoformat(), "scope": scope,
            "strategy": strategy, "closed": closed, "realized_r": r,
            "events": [{"state": "STOP_LOSS_HIT" if closed else "ACTIVE", "at": at.isoformat()}]}


class GateTests(unittest.TestCase):
    def setUp(self):
        self.a = {"score": 92, "classification": "EXCEPTIONAL", "vetoes": []}

    def test_only_production_publishes_and_paper_stages_track(self):
        self.assertTrue(gate.decide(cand(), self.a, "PRODUCTION", {}, NOW)["approved"])
        d = gate.decide(cand(), self.a, "PAPER_TESTING", {}, NOW)
        self.assertEqual((d["approved"], d["scope"]), (True, "paper"))
        for st in ("RESEARCH", "EXPERIMENTAL", "SUSPENDED"):
            self.assertFalse(gate.decide(cand(), self.a, st, {}, NOW)["approved"])

    def test_score_threshold(self):
        d = gate.decide(cand(), {**self.a, "score": 79, "classification": "WATCHLIST"}, "PRODUCTION", {}, NOW)
        self.assertFalse(d["approved"])

    def test_daily_limit_and_no_minimum(self):
        ex = {f"s{i}": sig_row(f"s{i}", sym, at=NOW - timedelta(hours=2 + i), strategy=f"x{i}", closed=True, r=0.5)
              for i, sym in enumerate(("EURUSD", "BTCUSD", "NAS100"))}
        d = gate.decide(cand(symbol="GBPJPY"), self.a, "PRODUCTION", ex, NOW)
        self.assertTrue(any("daily limit" in r for r in d["reasons"]))

    def test_cooldowns_duplicates_and_conflicts(self):
        ex = {"s1": sig_row("s1", at=NOW - timedelta(minutes=30))}
        reasons = gate.decide(cand(), self.a, "PRODUCTION", ex, NOW)["reasons"]
        self.assertTrue(any("platform cooldown" in r for r in reasons))
        self.assertTrue(any("symbol cooldown" in r for r in reasons))
        self.assertTrue(any("still open" in r for r in reasons))
        ex = {"s1": sig_row("s1", direction="SHORT", at=NOW - timedelta(hours=5))}
        self.assertTrue(any("conflict" in r for r in gate.decide(cand(), self.a, "PRODUCTION", ex, NOW)["reasons"]))

    def test_strategy_limit(self):
        ex = {"s1": sig_row("s1", "EURUSD", at=NOW - timedelta(hours=3), closed=True, r=1.0)}
        self.assertTrue(any("strategy limit" in r for r in gate.decide(cand(), self.a, "PRODUCTION", ex, NOW)["reasons"]))

    def test_correlated_exposure(self):
        ex = {"s1": sig_row("s1", "BTCUSD", at=NOW - timedelta(hours=5), strategy="z")}
        self.assertTrue(any("CRYPTO" in r for r in gate.decide(cand(symbol="ETHUSD"), self.a, "PRODUCTION", ex, NOW)["reasons"]))
        ex = {"s1": sig_row("s1", "EURUSD", at=NOW - timedelta(hours=5), strategy="z")}   # long EUR, short USD
        d = gate.decide(cand(symbol="USDJPY", direction="SHORT"), self.a, "PRODUCTION", ex, NOW)   # short USD
        self.assertTrue(any("short USD" in r for r in d["reasons"]))
        self.assertEqual(fx_legs("EURUSD", "LONG"), [("EUR", 1), ("USD", -1)])

    def test_daily_loss_limit(self):
        ex = {f"s{i}": sig_row(f"s{i}", s, at=NOW - timedelta(hours=3 + i), strategy=f"k{i}", closed=True, r=-1.05)
              for i, s in enumerate(("EURUSD", "US500"))}
        self.assertTrue(any("daily loss limit" in r for r in gate.decide(cand(), self.a, "PRODUCTION", ex, NOW)["reasons"]))

    def test_paper_scope_does_not_use_community_quota(self):
        ex = {f"p{i}": sig_row(f"p{i}", s, at=NOW - timedelta(hours=2 + i), scope="paper", strategy=f"k{i}", closed=True, r=0.1)
              for i, s in enumerate(("EURUSD", "BTCUSD", "NAS100"))}
        self.assertTrue(gate.decide(cand(), self.a, "PRODUCTION", ex, NOW)["approved"])

    def test_pick_best_merges_correlated_candidates(self):
        a1, a2 = {"score": 85}, {"score": 91}
        keep, merged = gate.pick_best([(cand(candidate_id="x", symbol="BTCUSD"), a1), (cand(candidate_id="y", symbol="ETHUSD"), a2)])
        self.assertEqual([k[0]["candidate_id"] for k in keep], ["y"])
        self.assertEqual(merged[0][2], "y")


def published(root, **kw):
    c = cand(**kw)
    a = scoring.score(c, "VALIDATED", at=NOW)
    s = signals.build(c, a, "community", "PRODUCTION", now=NOW)
    path = root / "signals.jsonl"
    signals.record(s, path)
    return signals.load(path)[s["signal_id"]], path


def bar(minutes, o, h, l, c, spread=0.0):
    return {"time": (NOW + timedelta(minutes=minutes)).timestamp(), "seconds": 900, "open": o, "high": h, "low": l, "close": c, "spread": spread}


class LifecycleTests(Tmp):
    def test_signal_format_and_levels(self):
        s, _ = published(self.root)
        self.assertEqual(s["state"], "ACTIVE")
        # a single-target strategy is published with exactly its validated exit: no invented TP1, no partials
        self.assertEqual((s["tp1"], s["tp2"], s["tp3"]), (2030.0, None, None))
        self.assertEqual((s["rr"]["main"], s["exit_plan"]["fractions"], s["exit_plan"]["breakeven_after_tp1"]), (3.0, [1.0], False))
        msg = signals.signal_message(s)
        self.assertIn("Take Profit: <b>2030.00</b> (3.0R)", msg)
        self.assertIn("the stop is not moved", msg)
        self.assertNotIn("Take Profit 2", msg)
        two, _ = published(self.root, targets=[2010.0, 2030.0])
        self.assertEqual((two["tp1"], two["tp2"], two["exit_plan"]["fractions"]), (2010.0, 2030.0, [0.5, 0.5]))
        msg2 = signals.signal_message(two)
        self.assertIn("move stop to entry after TP1", msg2)
        for part in ("Instrument: <b>XAUUSD", "Direction: <b>BUY", "Entry Zone", "Stop Loss", "Take Profit",
                     "Risk-to-Reward", "Timeframe", "Higher Timeframe Bias: Bullish", "Strategy", "Setup checklist", "not a probability", "Strategy evidence",
                     "Reason for Entry", "Invalidation", "Risk warning", "EAT"):
            self.assertIn(part, msg)
        self.assertIn("10 Dec 2026, 12:00 EAT", msg)

    def test_unreliable_levels_refused(self):
        with self.assertRaises(ValueError):
            signals.build(cand(stop=2001.0, targets=[1990.0]), {"score": 90, "classification": "X", "components": []}, "community", "PRODUCTION")

    def test_transitions_are_validated_and_append_only(self):
        s, path = published(self.root)
        with self.assertRaises(signals.TransitionError):
            signals.transition(s, "TP2_HIT", 2030, "skip", path=path)       # a single-target signal has no TP2
        signals.transition(s, "STOP_LOSS_HIT", 1990, "stop", realized_r=-1.0, path=path)
        with self.assertRaises(signals.TransitionError):
            signals.transition(s, "TP1_HIT", 2010, "after close", path=path)
        lines = (path).read_text().splitlines()
        self.assertEqual(len(lines), 4)           # signal + NEW + ACTIVE + STOP; nothing rewritten
        self.assertEqual(signals.load(path)[s["signal_id"]]["realized_r"], -1.0)


class TrackingTests(Tmp):
    def test_tp1_then_breakeven_stop_is_not_a_full_win(self):
        s, path = published(self.root, targets=[2010.0, 2030.0])
        tracking.advance(s, [bar(0, 2000, 2011, 1999, 2008), bar(15, 2008, 2009, 1999.5, 2000)], path)
        s = signals.load(path)[s["signal_id"]]
        self.assertEqual(s["state"], "STOP_LOSS_HIT")
        cost_r = 0.1 / 10          # commission only: the spread is paid through the ask/bid fills
        self.assertAlmostEqual(s["realized_r"], 0.5 * 1.0 - cost_r, places=3)
        rep = performance.report([s])
        self.assertEqual(rep["overall"]["signals"], 1)
        self.assertLess(rep["overall"]["avg_r"], 1.0)

    def test_full_target_and_partial_exits(self):
        s, path = published(self.root, targets=[2010.0, 2030.0])
        tracking.advance(s, [bar(0, 2000, 2035, 1999, 2031)], path)
        s = signals.load(path)[s["signal_id"]]
        self.assertEqual(s["state"], "TP2_HIT")
        self.assertTrue(s["closed"])
        self.assertAlmostEqual(s["realized_r"], 0.5 * 1 + 0.5 * 3 - 0.01, places=3)

    def test_single_target_matches_the_paper_record(self):
        s, path = published(self.root)
        tracking.advance(s, [bar(0, 2000, 2011, 1999, 2008)], path)          # 1R: nothing happens, no partial exit
        self.assertEqual(signals.load(path)[s["signal_id"]]["state"], "ACTIVE")
        s = signals.load(path)[s["signal_id"]]
        tracking.advance(s, [bar(15, 2008, 2031, 2005, 2029)], path)
        s = signals.load(path)[s["signal_id"]]
        self.assertEqual((s["state"], s["closed"]), ("TP1_HIT", True))
        # paper record: bank r_multiple (3.0, ask entry / bid exit) minus commission 0.1 / risk 10
        self.assertAlmostEqual(s["realized_r"], 3.0 - 0.1 / 10, places=4)
        ev = s["events"][-1]
        self.assertIn("Take profit hit — signal closed", signals.update_message(s, ev))
        self.assertNotIn("moves to entry", signals.update_message(s, ev))

    def test_stop_and_ambiguity(self):
        s, path = published(self.root)
        tracking.advance(s, [bar(0, 2000, 2031, 1989, 1995)], path)        # touches TP and SL: stop first
        s = signals.load(path)[s["signal_id"]]
        self.assertEqual(s["state"], "STOP_LOSS_HIT")
        self.assertTrue(s["events"][-1]["ambiguous"])
        self.assertAlmostEqual(s["realized_r"], -1.01, places=3)

    def test_short_exits_at_ask(self):
        s, path = published(self.root, direction="SHORT", stop=2010.0, targets=[1970.0])
        tracking.advance(s, [bar(0, 2000, 2009.6, 1995, 1998, spread=0.5)], path)   # ask high 2010.1 >= stop
        self.assertEqual(signals.load(path)[s["signal_id"]]["state"], "STOP_LOSS_HIT")

    def test_pending_fill_expiry_and_cancel(self):
        c = dict(entry_type="PENDING", entry_zone=[1998.0, 2000.0], entry=1999.0, stop=1990.0, targets=[2019.0])
        s, path = published(self.root, **c)
        self.assertEqual(s["state"], "WAITING_FOR_ENTRY")
        tracking.advance(s, [bar(0, 2003, 2004, 2001, 2002), bar(15, 2002, 2003, 1999.5, 2001)], path)
        s2 = signals.load(path)[s["signal_id"]]
        self.assertEqual(s2["state"], "ACTIVE")
        self.assertEqual(s2["events"][-1]["price"], 2000.0)       # worse edge of the zone
        s, path = published(self.root, **c)
        tracking.advance(s, [bar(200, 2003, 2004, 2001, 2002)], path)
        self.assertEqual(signals.load(path)[s["signal_id"]]["state"], "EXPIRED")
        s, path = published(self.root, **c)
        tracking.advance(s, [bar(0, 2003, 2020, 2001, 2015)], path)     # the target 2019 reached without entry
        self.assertEqual(signals.load(path)[s["signal_id"]]["state"], "CANCELLED")

    def test_restart_does_not_reapply_bars(self):
        s, path = published(self.root, targets=[2010.0, 2030.0])
        bars = [bar(0, 2000, 2011, 2001, 2008), bar(15, 2008, 2009, 2003, 2005)]
        tracking.advance(s, bars, path)
        again = signals.load(path)[s["signal_id"]]
        self.assertEqual(tracking.advance(again, bars, path), [])
        self.assertEqual(signals.load(path)[s["signal_id"]]["state"], "TP1_HIT")

    def test_time_exit(self):
        s, path = published(self.root)
        tracking.advance(s, [bar(60 * 48, 2004, 2006, 2002, 2005)], path)
        s = signals.load(path)[s["signal_id"]]
        self.assertEqual(s["state"], "EXPIRED")
        self.assertAlmostEqual(s["realized_r"], 0.5 - 0.01, places=3)

    def test_strategy_time_exit_is_used(self):
        s, path = published(self.root, time_exit_at=(NOW + timedelta(hours=2)).isoformat())
        self.assertEqual(s["hold_until"], (NOW + timedelta(hours=2)).isoformat())
        self.assertIn("closes at market", signals.signal_message(s))
        tracking.advance(s, [bar(90, 2004, 2006, 2002, 2005)], path)        # closes 01:45 after: still open
        self.assertEqual(signals.load(path)[s["signal_id"]]["state"], "ACTIVE")
        s = signals.load(path)[s["signal_id"]]
        tracking.advance(s, [bar(105, 2005, 2007, 2003, 2006)], path)       # bar closing at the time exit
        s = signals.load(path)[s["signal_id"]]
        self.assertEqual(s["state"], "EXPIRED")
        self.assertAlmostEqual(s["realized_r"], 0.6 - 0.01, places=3)


class PerformanceTests(unittest.TestCase):
    def test_metrics(self):
        m = performance.metrics([1.0, -1.0, 2.0, -1.0, -1.0, 0.0])
        self.assertEqual((m["wins"], m["losses"], m["breakeven"]), (2, 3, 1))
        self.assertEqual(m["net_r"], 0.0)
        self.assertEqual(m["profit_factor"], 1.0)
        self.assertEqual(m["max_consecutive_losses"], 2)
        self.assertEqual(m["max_drawdown_r"], 2.0)

    def test_monte_carlo_deterministic(self):
        mc = performance.monte_carlo([1.0, -1.0] * 10)
        self.assertEqual(mc, performance.monte_carlo([1.0, -1.0] * 10))
        self.assertGreater(mc["p_drawdown_10r"], 0)


HIST_GOOD = {"performance": {"all_periods": {"trades": 500}, "development": {"expectancy_r": 0.1}, "test": {"trades": 80, "expectancy_r": 0.08}},
             "evidence": {"tier": "VALIDATED", "checks": {"walk_forward": {"pass": True}}}}
HIST_BAD = {"performance": {"all_periods": {"trades": 900}, "development": {"expectancy_r": -0.2}, "test": {"trades": 200, "expectancy_r": -0.3}},
            "evidence": {"tier": "SUSPENDED", "checks": {}}}


class StageTests(Tmp):
    def test_promotion_requires_evidence_and_owner_approval(self):
        p = self.root / "st.jsonl"
        self.assertEqual(stages.stage_of("x", p), "RESEARCH")
        self.assertFalse(stages.transition("x", "PRODUCTION", "t", "skip", HIST_GOOD, path=p)["changed"])
        self.assertTrue(stages.transition("x", "EXPERIMENTAL", "t", "implemented", path=p)["changed"])
        self.assertTrue(stages.transition("x", "PAPER_TESTING", "t", "hist ok", HIST_GOOD, path=p)["changed"])
        weak = {"resolved": 12, "expectancy_r": 0.4, "max_drawdown_r": 2}
        self.assertFalse(stages.transition("x", "VALIDATION", "t", "small sample", HIST_GOOD, weak, path=p)["changed"])
        fwd = {"resolved": 80, "expectancy_r": 0.12, "profit_factor": 1.3, "max_drawdown_r": 5,
               "monte_carlo": {"p_drawdown_10r": 0.05}}
        self.assertTrue(stages.transition("x", "VALIDATION", "t", "paper ok", HIST_GOOD, fwd, path=p)["changed"])
        ind = {"verdict": "PROMISING", "expectancy_r": 0.2, "trades": 150, "source": "H-test"}
        r = stages.transition("x", "PRODUCTION", "t", "thin forward stats", HIST_GOOD, fwd, owner_approved=True, path=p, independent=ind)
        self.assertFalse(r["changed"])          # V8 policy: p-value, recent window and thirds are required too
        fwd = {**fwd, "p_one_sided": 0.01, "recent_expectancy_r": 0.1, "thirds_positive": 3}
        r = stages.check("x", "PRODUCTION", HIST_GOOD, fwd, path=p, independent=ind, governance=True)
        self.assertFalse(r["allowed"])          # regime robustness is required (2026-12-21)
        self.assertTrue(any(x.startswith("regime robustness: 0 market regimes") for x in r["failed"]), r["failed"])
        one = stages.check("x", "PRODUCTION", HIST_GOOD, {**fwd, "regimes_measured": 1, "regimes_negative": []},
                           path=p, independent=ind, governance=True)
        self.assertFalse(one["allowed"])        # a single regime is not robustness
        neg = stages.check("x", "PRODUCTION", HIST_GOOD, {**fwd, "regimes_measured": 3, "regimes_negative": ["RANGING"]},
                           path=p, independent=ind, governance=True)
        self.assertFalse(neg["allowed"])
        fwd = {**fwd, "regimes_measured": 2, "regimes_negative": []}
        r = stages.transition("x", "PRODUCTION", "t", "no approval", HIST_GOOD, fwd, path=p, independent=ind)
        self.assertFalse(r["changed"])
        self.assertIn("approval: owner, or autonomous governance with every requirement above passed", r["failed"])
        self.assertFalse(stages.transition("x", "PRODUCTION", "t", "no independent", HIST_GOOD, fwd, path=p,
                                           independent={"verdict": "REJECTED", "expectancy_r": -0.1}, governance=True)["changed"])
        self.assertTrue(stages.transition("x", "PRODUCTION", "t", "approved", HIST_GOOD, fwd, path=p, independent=ind, governance=True)["changed"])

    def test_negative_strategy_cannot_be_promoted_and_seed_never_reaches_production(self):
        p = self.root / "st.jsonl"
        recs = stages.seed({"bad": HIST_BAD, "good": HIST_GOOD}, {"live_neg": {"n": 30, "ci95": [-0.9, -0.2]}}, path=p)
        got = {r["strategy"]: r["to"] for r in recs}
        self.assertEqual(got, {"bad": "SUSPENDED", "good": "PAPER_TESTING", "live_neg": "SUSPENDED"})
        self.assertFalse(stages.check("bad", "PAPER_TESTING", HIST_BAD, None, path=p)["allowed"])
        self.assertEqual(stages.seed({"bad": HIST_BAD}, {}, path=p), [])       # existing records untouched

    def test_monitor_suspends_on_negative_rolling_expectancy(self):
        p = self.root / "st.jsonl"
        stages._record("m", "PAPER_TESTING", "t", "x", None, p)
        rows = {f"s{i}": {"strategy": "m", "closed": True, "realized_r": -1.0 if i % 3 else 1.0,
                          "events": [{"state": "ACTIVE", "at": (NOW + timedelta(hours=i)).isoformat()},
                                     {"state": "STOP_LOSS_HIT", "at": (NOW + timedelta(hours=i, minutes=5)).isoformat()}]}
                for i in range(15)}
        flags = monitor.run(rows, [], stage_path=p)
        self.assertTrue(any(f["flag"] == "declining_expectancy" for f in flags["m"]))
        self.assertEqual(stages.stage_of("m", p), "SUSPENDED")


class FakeTelegram:
    def __init__(self, responses=None):
        self.sent, self.responses = [], list(responses or [])

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if self.responses:
            status = self.responses.pop(0)
            if status != 200:
                return httpx.Response(status, json={"ok": False, "description": f"err {status}"})
        self.sent.append(body)
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.sent), "invite_link": "https://t.me/+abc"}})

    def factory(self):
        return lambda: telegram_channel.ChannelClient(TOKEN, transport=httpx.MockTransport(self.handler))


class TelegramTests(Tmp):
    def test_dry_run_sends_nothing(self):
        fake = FakeTelegram()
        telegram_channel.enqueue("signal:1", "signal", "hello")
        counts = telegram_channel.deliver(fake.factory(), mode="dry_run", sleep=lambda s: None)
        self.assertEqual(counts["dry_run"], 1)
        self.assertEqual(fake.sent, [])
        self.assertEqual(telegram_channel.outbox()["signal:1"]["status"], "dry_run")

    def test_default_mode_is_dry_run_and_production_needs_approval_flag(self):
        from publication.config import telegram_mode
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TELEGRAM_MODE": "production"}):
            self.assertEqual(telegram_mode(), "dry_run")
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TELEGRAM_MODE": "production", "TRADEDEN_COMMUNITY_PRODUCTION_APPROVED": "1"}):
            self.assertEqual(telegram_mode(), "production")
        os.environ.pop("TRADEDEN_COMMUNITY_TELEGRAM_MODE", None)
        self.assertEqual(telegram_mode(), "dry_run")

    def test_test_mode_sends_to_test_chat_once(self):
        fake = FakeTelegram()
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TEST_CHAT_ID": "-100123", "TRADEDEN_COMMUNITY_CHAT_ID": "-100999"}):
            telegram_channel.enqueue("signal:1", "signal", "<b>hi</b>")
            self.assertTrue(telegram_channel.enqueue("signal:1", "signal", "again")["duplicate"])
            telegram_channel.deliver(fake.factory(), mode="test", sleep=lambda s: None)
            telegram_channel.deliver(fake.factory(), mode="test", sleep=lambda s: None)
        self.assertEqual(len(fake.sent), 1)
        self.assertEqual(fake.sent[0]["chat_id"], "-100123")
        self.assertEqual(fake.sent[0]["parse_mode"], "HTML")
        log = store.read(telegram_channel.log_file())
        self.assertNotIn(TOKEN, json.dumps(log))

    def test_uncertain_send_is_never_retried(self):
        fake = FakeTelegram([500])                      # HTTP 5xx: Telegram may have posted it
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TEST_CHAT_ID": "-100123"}):
            telegram_channel.enqueue("k", "signal", "x")
            self.assertEqual(telegram_channel.deliver(fake.factory(), mode="test", sleep=lambda s: None)["unknown"], 1)
            self.assertEqual(telegram_channel.outbox()["k"]["status"], "unknown")
            later = datetime.now(timezone.utc).timestamp() + 4000
            telegram_channel.deliver(fake.factory(), mode="test", now=later, sleep=lambda s: None)
        self.assertEqual(fake.sent, [])                 # never resent automatically

        def timeout(request):
            raise httpx.ReadTimeout("read timed out", request=request)
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TEST_CHAT_ID": "-100123"}):
            telegram_channel.enqueue("k3", "signal", "z")
            c = telegram_channel.deliver(lambda: telegram_channel.ChannelClient(TOKEN, transport=httpx.MockTransport(timeout)),
                                         mode="test", sleep=lambda s: None)
        self.assertEqual(c["unknown"], 1)
        self.assertEqual(telegram_channel.outbox()["k3"]["status"], "unknown")

    def test_connection_failure_is_retried(self):
        calls = []

        def refuse(request):
            calls.append(1)
            raise httpx.ConnectError("refused", request=request)
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TEST_CHAT_ID": "-100123"}):
            telegram_channel.enqueue("k", "signal", "x")
            c = telegram_channel.deliver(lambda: telegram_channel.ChannelClient(TOKEN, transport=httpx.MockTransport(refuse)),
                                         mode="test", sleep=lambda s: None)
        self.assertEqual((c["retry"], telegram_channel.outbox()["k"]["status"]), (1, "queued"))

    def test_test_mode_messages_carry_the_test_label(self):
        fake = FakeTelegram()
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TEST_CHAT_ID": "-100123", "TRADEDEN_COMMUNITY_CHAT_ID": "-100999"}):
            telegram_channel.enqueue("signal:1", "signal", "<b>hi</b>")
            telegram_channel.deliver(fake.factory(), mode="test", sleep=lambda s: None)
        self.assertTrue(fake.sent[0]["text"].startswith(telegram_channel.TEST_LABEL))
        self.assertEqual(telegram_channel.outbox()["signal:1"]["text"], "<b>hi</b>")    # stored text unchanged

    def test_retry_then_success_and_final_failure(self):
        fake = FakeTelegram([429, 200])
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TEST_CHAT_ID": "-100123"}):
            telegram_channel.enqueue("k", "signal", "x")
            self.assertEqual(telegram_channel.deliver(fake.factory(), mode="test", sleep=lambda s: None)["retry"], 1)
            self.assertEqual(telegram_channel.outbox()["k"]["status"], "queued")
            later = datetime.now(timezone.utc).timestamp() + 400
            self.assertEqual(telegram_channel.deliver(fake.factory(), mode="test", now=later, sleep=lambda s: None)["sent"], 1)
            fake2 = FakeTelegram([400])
            telegram_channel.enqueue("k2", "signal", "y")
            self.assertEqual(telegram_channel.deliver(fake2.factory(), mode="test", sleep=lambda s: None)["failed"], 1)
            self.assertEqual(telegram_channel.outbox()["k2"]["status"], "failed")

    def test_crash_mid_send_is_never_resent_automatically(self):
        telegram_channel.enqueue("k", "signal", "x")
        telegram_channel._update("k", None, status="sending", attempts=1)
        self.assertEqual(telegram_channel.recover_after_restart(), ["k"])
        fake = FakeTelegram()
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_TEST_CHAT_ID": "-1"}):
            telegram_channel.deliver(fake.factory(), mode="test", sleep=lambda s: None)
        self.assertEqual(fake.sent, [])
        telegram_channel.resolve_unknown("k", True, "admin")
        self.assertEqual(telegram_channel.outbox()["k"]["status"], "sent")

    def test_invites_and_members(self):
        fake = FakeTelegram()
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_CHAT_ID": "-100999"}):
            client = fake.factory()()
            rec = telegram_channel.create_invite("Alice", "admin", 24, 1, False, client=client)
            self.assertEqual(rec["invite_link"], "https://t.me/+abc")
            telegram_channel.revoke_invite(rec["invite_link"], "admin", client=client)
            self.assertTrue(telegram_channel.invites()[0]["revoked"])
            telegram_channel.member_action("remove", 42, "admin", client=client)
        methods = [s.get("invite_link") or s.get("user_id") for s in fake.sent]
        self.assertIn(42, methods)
        self.assertEqual(len(store.read(telegram_channel.audit_file())), 3)


class PipelineTests(Tmp):
    def _pipe(self):
        hist = {"s_a": HIST_GOOD}
        p = Pipeline(hist=hist, root=self.root)
        return p

    def test_end_to_end_paper_and_rejections_logged(self):
        p = self._pipe()
        stages._record("s_a", "PAPER_TESTING", "t", "x", None, p.stage_path)
        res = p.consider([cand(), cand(candidate_id="c2", strategy="s_b")], NOW)
        self.assertEqual(res[0]["outcome"], "paper")
        self.assertEqual(res[1]["outcome"], "rejected")
        self.assertTrue(any("RESEARCH" in r for r in res[1]["reasons"]))
        self.assertEqual(telegram_channel.outbox(p.outbox_path), {})     # paper never reaches Telegram

    def test_community_with_manual_approval(self):
        p = self._pipe()
        stages._record("s_a", "PRODUCTION", "t", "x", None, p.stage_path)
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_MANUAL_APPROVAL": "1"}):
            res = p.consider([cand()], NOW)
        self.assertEqual(res[0]["outcome"], "awaiting_approval")
        apr = next(iter(p.approvals()))
        out = p.resolve_approval(apr, True, "admin", NOW + timedelta(minutes=2))
        self.assertEqual(out["status"], "approved")
        box = telegram_channel.outbox(p.outbox_path)
        self.assertIn(f"signal:{out['signal_id']}", box)
        with self.assertRaises(ValueError):
            p.resolve_approval(apr, True, "admin", NOW + timedelta(minutes=3))

    def test_tracking_queues_updates_referencing_original(self):
        p = self._pipe()
        stages._record("s_a", "PRODUCTION", "t", "x", None, p.stage_path)
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_MANUAL_APPROVAL": "0"}):
            res = p.consider([cand()], NOW)
        sid = res[0]["signal_id"]
        bars = lambda sym, tf, a, b: [{"utc": (NOW + timedelta(minutes=0)).timestamp(), "open": 2000, "high": 2031, "low": 1999, "close": 2029, "spread": 0}]
        p.track(bars, NOW + timedelta(hours=1))
        box = telegram_channel.outbox(p.outbox_path)
        updates = [r for r in box.values() if r["kind"] == "update"]
        self.assertEqual(len(updates), 1)
        self.assertIn(f"Original signal: {sid}", updates[0]["text"])

    def test_replayed_candidate_is_not_decided_or_published_twice(self):
        p = self._pipe()
        stages._record("s_a", "PRODUCTION", "t", "x", None, p.stage_path)
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_MANUAL_APPROVAL": "0"}):
            first = p.consider([cand(), cand()], NOW)                     # same id twice in one batch
            self.assertEqual([r["outcome"] for r in first], ["published"])
            # restart: a fresh pipeline re-reads part of the bank log (cursor saved after the decision)
            again = Pipeline(hist={"s_a": HIST_GOOD}, root=self.root).consider([cand()], NOW + timedelta(minutes=5))
        self.assertEqual(again, [])
        self.assertEqual(len(p.signals()), 1)
        self.assertEqual(len([k for k in telegram_channel.outbox(p.outbox_path) if k.startswith("signal:")]), 1)
        self.assertEqual(len(store.read(self.root / "decisions.jsonl")), 1)

    def test_daily_summary_reports_no_signals(self):
        key, text = self._pipe().summary_message("daily", NOW)
        self.assertIn("No setup met the publication standard", text)
        self.assertEqual(key, "summary:daily:2026-12-10")

    def test_bank_adapter(self):
        c = candidate_from_bank({"signal_id": "b1", "strategy_key": "k", "symbol": "XAUUSD", "direction": "LONG", "timeframe": "H1",
                                 "entry": 1.0, "stop_loss": 0.9, "take_profit": 1.2, "executable": False,
                                 "time_exit_at": "2026-12-10T12:00:00+00:00",
                                 "quality": {"features": {"htf_h4": "with"}, "expected_r": 0.1}})
        self.assertEqual((c["targets"], c["time_exit_at"]), ([1.2], "2026-12-10T12:00:00+00:00"))
        self.assertTrue(any("quote" in v for v in scoring.score(c, at=NOW)["vetoes"]))


class SafetyTests(unittest.TestCase):
    def test_no_order_capability(self):
        root = Path(__file__).resolve().parents[1] / "publication"
        text = "\n".join(p.read_text(encoding="utf-8") for p in root.glob("*.py"))
        for forbidden in ("order_send", "OrderSend", "ProtoOANewOrderReq", "place_order", "ctrader_scalper", "quant_live.execution"):
            self.assertNotIn(forbidden, text)


class ApiTests(Tmp):
    def test_admin_endpoints_fail_closed(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from publication.api import router
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)
        os.environ.pop("TRADEDEN_ADMIN_TOKEN", None)
        self.assertEqual(client.post("/api/publication/telegram/test").status_code, 503)
        with mock.patch.dict(os.environ, {"TRADEDEN_ADMIN_TOKEN": "secret-admin"}):
            self.assertEqual(client.post("/api/publication/telegram/test", headers={"X-TradeDen-Admin": "wrong"}).status_code, 403)
            r = client.post("/api/publication/telegram/test", headers={"X-TradeDen-Admin": "secret-admin"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["status"], "dry_run")
        ov = client.get("/api/publication/overview").json()
        self.assertEqual(ov["telegram_mode"], "dry_run")
        self.assertIn("no order capability", ov["execution"])
        for path in ("signals", "decisions", "performance", "strategies", "telegram"):
            self.assertEqual(client.get(f"/api/publication/{path}").status_code, 200, path)


if __name__ == "__main__":
    unittest.main()
