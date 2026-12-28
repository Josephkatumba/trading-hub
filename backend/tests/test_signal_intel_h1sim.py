"""H1 research simulator (Phase 3): fills, costs, gates, one position, causality, comparator, paired bootstrap."""
from __future__ import annotations

import math
import random
import unittest
from datetime import datetime, timezone

from signal_intel import h1sim, validation as v

T0 = datetime(2022, 3, 7, tzinfo=timezone.utc).timestamp()      # a Monday


def bar(k, o, h, l, c, spread=0.0):
    return {"utc": T0 + 3600 * k, "open": o, "high": h, "low": l, "close": c, "spread": spread, "tick_volume": 0}


def flat(n, price=100.0, spread=0.0, start=0):
    return [bar(start + k, price, price + 0.1, price - 0.1, price, spread) for k in range(n)]


NOCOST = h1sim.Costs("TEST", {}, financing=False, commission=0.0)


class Fills(unittest.TestCase):
    def test_long_target_and_stop(self):
        bars = flat(3) + [bar(3, 100, 102.5, 99.9, 102)]
        r = h1sim.simulate(bars, 0, True, 99.0, 102.0, NOCOST)
        self.assertEqual(r["outcome"], "TP")
        self.assertAlmostEqual(r["r"], 2.0)
        bars = flat(3) + [bar(3, 100, 100.2, 98.5, 99)]
        r = h1sim.simulate(bars, 0, True, 99.0, 102.0, NOCOST)
        self.assertEqual(r["outcome"], "SL")
        self.assertAlmostEqual(r["r"], -1.0)

    def test_both_touched_counts_as_stop(self):
        bars = flat(2) + [bar(2, 100, 103, 98, 100)]
        r = h1sim.simulate(bars, 0, True, 99.0, 102.0, NOCOST)
        self.assertEqual(r["outcome"], "SL_BOTH")
        self.assertAlmostEqual(r["r"], -1.0)

    def test_gap_fills_at_open(self):
        bars = flat(2) + [bar(2, 97, 97.5, 96.5, 97)]
        r = h1sim.simulate(bars, 0, True, 99.0, 102.0, NOCOST)
        self.assertEqual(r["outcome"], "SL")
        self.assertAlmostEqual(r["r"], -3.0)
        bars = flat(2) + [bar(2, 104, 105, 103.5, 104)]
        self.assertAlmostEqual(h1sim.simulate(bars, 0, True, 99.0, 102.0, NOCOST)["r"], 4.0)

    def test_short_pays_spread_on_exit_and_slips(self):
        bars = [bar(0, 100, 100.05, 99.95, 100, 0.2)] + [bar(1, 100, 100.85, 99.9, 100.5, 0.2)]
        costs = h1sim.Costs("TEST", {}, financing=False, commission=0.0)
        r = h1sim.simulate(bars, 0, False, 101.0, 98.0, costs)
        # ask high = 100.85 + 0.2 >= 101 -> stop, slipped 0.1 beyond
        self.assertEqual(r["outcome"], "SL")
        self.assertAlmostEqual(r["r"], -1.1)

    def test_time_exit_and_open(self):
        bars = flat(5)
        r = h1sim.simulate(bars, 0, True, 99.0, 102.0, NOCOST, max_bars=3)
        self.assertEqual(r["outcome"], "TIMEOUT")
        self.assertEqual(r["exit_index"], 2)
        self.assertEqual(h1sim.simulate(bars, 2, True, 99.0, 102.0, NOCOST, max_bars=10)["outcome"], "OPEN")

    def test_costs_floor_multiplier_and_commission(self):
        c = h1sim.Costs("XAUUSD", {}, floor_bp=2.5, financing=False)
        b = {"close": 4000.0, "spread": 0.05}
        self.assertAlmostEqual(c.spread(b), 1.0)                 # 2.5 bp of 4000
        self.assertAlmostEqual(h1sim.Costs("XAUUSD", {}, floor_abs=0.1, financing=False).spread(b), 0.1)
        c2 = h1sim.Costs("XAUUSD", {}, floor_abs=0.1, multiplier=2.0, financing=False)
        self.assertAlmostEqual(c2.spread(b), 0.2)
        self.assertAlmostEqual(c2.fee(), 0.14)
        bars = flat(2, 100.0) + [bar(2, 100, 102.5, 99.9, 102)]
        base = h1sim.simulate(bars, 0, True, 99.0, 102.0, NOCOST)["r"]
        costly = h1sim.simulate(bars, 0, True, 99.0, 102.0, h1sim.Costs("TEST", {}, floor_abs=0.1, commission=0.05, financing=False))["r"]
        self.assertLess(costly, base)

    def test_financing_uses_research_simulate(self):
        meta = {"swap_mode": 1, "swap_long": -100.0, "swap_short": 0.0, "point": 0.01, "swap_rollover3days": 3}
        c = h1sim.Costs("XAUUSD", meta, commission=0.0)
        self.assertGreater(c.swap(True, 2000.0, T0, T0 + 2 * 86400), 0)
        self.assertEqual(c.swap(False, 2000.0, T0, T0 + 2 * 86400), 0)

    def test_invalid_plan(self):
        self.assertEqual(h1sim.simulate(flat(3), 0, True, 101.0, 102.0, NOCOST)["outcome"], "INVALID_PLAN")


class Signals(unittest.TestCase):
    def _bars(self, n=1500, seed=5):
        rng = random.Random(seed)
        price, out = 1.10, []
        for k in range(n):
            o = price
            price *= math.exp(rng.gauss(0.0002, 0.003))
            hi, lo = max(o, price) * (1 + abs(rng.gauss(0, 0.001))), min(o, price) * (1 - abs(rng.gauss(0, 0.001)))
            out.append(bar(k, o, hi, lo, price, 0.00002))
        return out

    def _ctx(self, bars):
        from strategy_bank import rules
        return rules.Ctx("EURUSD", {"H1": bars, "H4": h1sim.resample(bars, 14400)})

    def test_resample(self):
        bars = self._bars(12)
        h4 = h1sim.resample(bars, 14400)
        self.assertEqual(len(h4), 3)
        self.assertEqual(h4[0]["open"], bars[0]["open"])
        self.assertEqual(h4[0]["close"], bars[3]["close"])
        self.assertEqual(h4[0]["high"], max(b["high"] for b in bars[:4]))

    def test_signals_are_causal(self):
        from strategy_bank import rules
        bars = self._bars()
        full = self._ctx(bars)
        found = list(h1sim.signal_indices(full, rules.macd_momentum, 0, float("inf")))
        self.assertTrue(found)
        for i, d in found[:15]:
            cut = self._ctx(bars[:i + 1])
            d2 = rules.macd_momentum(cut, i, "H1")
            self.assertIsNotNone(d2, f"signal at {i} needs future bars")
            self.assertEqual((d.direction, d.stop_atr), (d2.direction, d2.stop_atr))

    def test_regime_label_is_causal(self):
        import market_regime
        bars = self._bars(1200)
        labels = market_regime.label_array(self._ctx(bars), "H1")
        for i in (400, 700, 1000):
            self.assertEqual(labels[i], market_regime.label_array(self._ctx(bars[:i + 1]), "H1")[i])

    def test_one_position_and_gates(self):
        from strategy_bank import rules
        bars = self._bars()
        ctx = self._ctx(bars)
        costs = h1sim.Costs("EURUSD", {}, financing=False)
        out = h1sim.run_rule(ctx, bars, rules.macd_momentum, costs, 0, float("inf"))
        trades = out["trades"]
        self.assertTrue(trades)
        for prev, nxt in zip(trades, trades[1:]):
            self.assertGreater(nxt["utc"], prev["exit_utc"])
        self.assertTrue(all(abs(t["stop_atr"] - 1.5) < 1e-6 for t in trades))
        # an absurd spread floor rejects everything through the 25% gate
        wide = h1sim.Costs("EURUSD", {}, floor_abs=1.0, financing=False)
        out = h1sim.run_rule(ctx, bars, rules.macd_momentum, wide, 0, float("inf"))
        self.assertEqual(out["trades"], [])
        self.assertIn("spread above 25% of risk", out["rejected"])

    def test_keep_filter_and_bank_gates(self):
        from strategy_bank import rules
        bars = self._bars()
        ctx = self._ctx(bars)
        costs = h1sim.Costs("EURUSD", {}, financing=False)
        allowed = h1sim.run_rule(ctx, bars, rules.breakout, costs, 0, float("inf"), gates="bank", min_rr=1.5)
        none = h1sim.run_rule(ctx, bars, rules.breakout, costs, 0, float("inf"), gates="bank", min_rr=1.5,
                              keep=lambda i, d: False)
        self.assertEqual(none["trades"], [])
        self.assertGreater(none["rejected"]["filtered"], 0)
        self.assertTrue(allowed["trades"])


class Comparator(unittest.TestCase):
    def test_random_comparator_matches_months_and_is_deterministic(self):
        import numpy as np
        bars = flat(24 * 60, 100.0)                          # flat market: random entries time out near 0
        atr = np.full(len(bars), 0.5)
        trades = [{"utc": bars[100]["utc"], "direction": "LONG"}, {"utc": bars[1000]["utc"], "direction": "SHORT"}]
        a = h1sim.random_comparator(trades, bars, atr, NOCOST, draws=50)
        b = h1sim.random_comparator(trades, bars, atr, NOCOST, draws=50)
        self.assertEqual(a["means"], b["means"])
        self.assertEqual(a["draws"], 50)
        self.assertLess(abs(a["mean"]), 0.05)

    def test_block_diff(self):
        a = [{"utc": v.DEV_START + k * 86400, "r": 0.5} for k in range(100)]
        b = [{"utc": v.DEV_START + k * 86400, "r": -0.5} for k in range(100)]
        d = h1sim.block_diff(a, b)
        self.assertAlmostEqual(d["diff"], 1.0)
        self.assertEqual(d["p_le_0"], 0.0)
        self.assertGreater(h1sim.block_diff(b, a)["p_le_0"], 0.9)


if __name__ == "__main__":
    unittest.main()
