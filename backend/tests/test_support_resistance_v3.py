"""sr-levels-v3 (SHADOW research version) and the V8 review's statistics helpers.

v3 must confirm a strict subset of v2 (the LIVE rules, unchanged): SR_BOUNCE only, never on an entry
bar opening 00:00-07:00 UTC, and never when the entry-bar time cannot be verified (fail closed).
"""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sr_fixtures as f  # noqa: E402

import strategies  # noqa: E402
from research import v8_live_review as review  # noqa: E402
from strategies import LIVE, SHADOW, MarketInput, SupportResistanceStrategy  # noqa: E402
from strategies.support_resistance_v3 import (V3_STRATEGY_ID, V3_VERSION,  # noqa: E402
                                              SupportResistanceV3ShadowStrategy, v3_filter)


def market(m15, h1=None):
    bars = {"M15": m15, "H1": h1 if h1 is not None else f.range_h1()}
    return MarketInput("SYN", [dict(b) for b in m15], bars=bars)


def at_hour(hour):
    return lambda row: datetime(2026, 11, 2, hour, 15, tzinfo=timezone.utc)


class SrV3FilterTests(unittest.TestCase):
    def test_bounce_in_london_confirms_exactly_like_v2(self):
        m = market(f.support_ending("bounce"))
        v2 = SupportResistanceStrategy().evaluate(m)
        v3 = SupportResistanceV3ShadowStrategy(bar_time=at_hour(9)).evaluate(m)
        self.assertTrue(v2["strategy_valid"])
        self.assertTrue(v3["strategy_valid"])
        self.assertEqual(v3["strategy_version"], V3_VERSION)
        for key in ("state", "direction", "setup_family", "entry", "stop_loss", "take_profit", "rr", "score"):
            self.assertEqual(v3[key], v2[key], key)
        self.assertEqual(v3["strategy_evidence"]["v3_filter"]["blocked"], [])

    def test_asia_entry_bar_does_not_confirm(self):
        v3 = SupportResistanceV3ShadowStrategy(bar_time=at_hour(3)).evaluate(market(f.support_ending("bounce")))
        self.assertFalse(v3["strategy_valid"])
        self.assertEqual(v3["state"], "DEVELOPING")
        self.assertEqual(v3["strategy_evidence"]["v3_filter"]["blocked"], ["asia_session_excluded"])
        self.assertIsNotNone(v3["stop_loss"])                      # the plan is kept for review

    def test_hour_seven_is_allowed(self):
        v3 = SupportResistanceV3ShadowStrategy(bar_time=at_hour(7)).evaluate(market(f.support_ending("bounce")))
        self.assertTrue(v3["strategy_valid"])

    def test_break_retest_never_confirms(self):
        m15, h1 = f.break_retest()
        v2 = SupportResistanceStrategy().evaluate(market(m15, h1))
        v3 = SupportResistanceV3ShadowStrategy(bar_time=at_hour(10)).evaluate(market(m15, h1))
        self.assertTrue(v2["strategy_valid"])
        self.assertEqual(v2["setup_family"], "SR_BREAK_RETEST")
        self.assertFalse(v3["strategy_valid"])
        self.assertIn("break_retest_excluded", v3["strategy_evidence"]["v3_filter"]["blocked"])

    def test_unverifiable_time_fails_closed(self):
        v3 = SupportResistanceV3ShadowStrategy(bar_time=lambda row: None).evaluate(market(f.support_ending("bounce")))
        self.assertFalse(v3["strategy_valid"])
        self.assertIn("entry_time_unverified", v3["strategy_evidence"]["v3_filter"]["blocked"])

    def test_no_basis_configured_fails_closed(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"TRADING_HUB_MT5_SOURCE_TIMEZONE": ""}):
            v3 = SupportResistanceV3ShadowStrategy().evaluate(market(f.support_ending("bounce")))
        self.assertFalse(v3["strategy_valid"])

    def test_filter_does_not_mutate_the_v2_payload(self):
        payload = {"strategy_valid": True, "state": "CONFIRMING", "setup_family": "SR_BREAK_RETEST", "reason": "x",
                   "strategy_evidence": {"a": 1}}
        out = v3_filter(payload, datetime(2026, 1, 1, 10, tzinfo=timezone.utc))
        self.assertTrue(payload["strategy_valid"])
        self.assertEqual(payload["strategy_evidence"], {"a": 1})
        self.assertFalse(out["strategy_valid"])

    def test_live_v2_registration_is_unchanged_and_v3_is_not_live(self):
        registry = strategies.build_default_registry()
        self.assertEqual(registry.mode("support_resistance"), LIVE)
        self.assertEqual(registry.get("support_resistance").version, "sr-levels-v2")
        self.assertNotIn(V3_STRATEGY_ID, registry.live())
        if V3_STRATEGY_ID in registry.registered():
            self.assertEqual(registry.mode(V3_STRATEGY_ID), SHADOW)

    def test_v3_runs_in_shadow_mode_alongside_v2_without_changing_it(self):
        registry = strategies.StrategyRegistry()
        registry.register(SupportResistanceStrategy(), enabled=True, mode=LIVE)
        registry.register(SupportResistanceV3ShadowStrategy(bar_time=at_hour(3)), enabled=True, mode=SHADOW)
        results = registry.evaluate(market(f.support_ending("bounce")))
        self.assertEqual(registry.live(), ["support_resistance"])
        self.assertTrue(results["support_resistance"].confirmed)
        self.assertEqual(results["support_resistance"].payload["strategy_version"], "sr-levels-v2")
        self.assertEqual(results[V3_STRATEGY_ID].mode, SHADOW)
        self.assertFalse(results[V3_STRATEGY_ID].confirmed)          # Asia entry bar: blocked


class SrV3PlanningTests(unittest.TestCase):
    def test_executable_plan_is_identical_to_v2(self):
        from trade_planning import apply_plan
        m = market(f.support_ending("bounce"))
        quote = {"symbol": "SYN", "bid": 100.0, "ask": 100.02, "tick_size": 0.01, "point": 0.01}
        v2 = apply_plan({**quote, **SupportResistanceStrategy().evaluate(m), "strategy_id": "support_resistance"}, m.bars)
        v3 = apply_plan({**quote, **SupportResistanceV3ShadowStrategy(bar_time=at_hour(9)).evaluate(m),
                         "strategy_id": V3_STRATEGY_ID}, m.bars)
        for key in ("entry", "stop_loss", "take_profit", "invalidation_hint"):
            self.assertEqual(v3[key], v2[key], key)
        self.assertEqual(v3["plan_evidence"]["basis"], v2["plan_evidence"]["basis"])


class ReviewStatisticsTests(unittest.TestCase):
    def trades(self, rs, start=review.DEV_START):
        return [{"utc": start + i * 3600, "r": r, "symbol": "A", "family": "F", "session": "x"} for i, r in enumerate(rs)]

    def test_stats(self):
        s = review.stats(self.trades([2.0, -1.0, -1.0, 2.0]))
        self.assertEqual(s["trades"], 4)
        self.assertAlmostEqual(s["expectancy_r"], 0.5)
        self.assertAlmostEqual(s["profit_factor"], 2.0)
        self.assertAlmostEqual(s["max_dd_r"], 2.0)
        self.assertAlmostEqual(s["win_rate"], 0.5)

    def test_holm_is_monotone_and_capped(self):
        adj = review.holm({"a": 0.01, "b": 0.04, "c": 0.5})
        self.assertAlmostEqual(adj["a"], 0.03)
        self.assertAlmostEqual(adj["b"], 0.08)
        self.assertAlmostEqual(adj["c"], 0.5)
        self.assertEqual(review.holm({"a": 0.9, "b": 0.9})["a"], 1.0)

    def test_walk_forward_never_uses_the_fold_it_scores(self):
        # Member "late" is great only inside the holdout; it must not be chosen for the holdout on that basis.
        early = self.trades([1.0] * 40, start=review.HOLD_START - 100 * 86400)
        good_before = [{**t, "r": 1.0} for t in early]
        bad_before = [{**t, "r": -1.0} for t in early]
        hold_good = self.trades([5.0] * 10, start=review.HOLD_START)
        hold_bad = self.trades([-5.0] * 10, start=review.HOLD_START)
        members = {"plan": good_before + hold_bad, "late": bad_before + hold_good}
        _, hold, chosen = review.walk_forward(members, "plan")
        self.assertEqual(chosen[-1], "plan")
        self.assertTrue(all(t["r"] == -5.0 for t in hold))

    def test_session_buckets(self):
        self.assertEqual(review.session(6 * 3600 + 59 * 60), "Asia 00-07")
        self.assertEqual(review.session(7 * 3600), "London 07-12")
        self.assertEqual(review.session(22 * 3600), "Rollover/late 21-24")

    def test_fade_mirrors_the_plan_and_pays_the_spread(self):
        o = review._overrides({"entry": 100.0, "stop_loss": 99.0, "take_profit": 103.0, "direction": "LONG", "spread": 0.1},
                              {"fade": True})
        self.assertEqual(o["direction"], "SHORT")
        self.assertAlmostEqual(o["entry"], 99.9)
        self.assertEqual((o["stop_loss"], o["take_profit"]), (103.0, 99.0))

    def test_fixed_target_override(self):
        o = review._overrides({"entry": 100.0, "stop_loss": 101.0, "take_profit": 95.0, "direction": "SHORT"}, {"target_r": 1.5})
        self.assertAlmostEqual(o["take_profit"], 98.5)


if __name__ == "__main__":
    unittest.main()
