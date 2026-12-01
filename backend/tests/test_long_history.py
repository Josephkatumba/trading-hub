"""T-037 long-history harness: decoding, timeframe grid, fills, costs, causality."""
from __future__ import annotations

import struct
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from research import long_history as lh

UTC = timezone.utc


def _month_blob(rows):
    return b"".join(struct.pack(">5if", *r) for r in rows)


def synthetic(symbol="EURUSD", hours=24 * 60, start=datetime(2020, 1, 6, tzinfo=UTC), drift=0.0, spread=0.0001):
    """A weekday-only H1 history with a known path, written as an npz in a temp dir."""
    t0 = start.timestamp()
    utc, price = [], 1.1
    rng = np.random.default_rng(3)
    for k in range(hours):
        t = t0 + k * 3600
        ny = datetime.fromtimestamp(t, UTC).astimezone(lh.NEW_YORK)
        # FX week: Sunday 17:00 -> Friday 17:00 New York
        if (ny.weekday() == 4 and ny.hour >= 17) or ny.weekday() == 5 or (ny.weekday() == 6 and ny.hour < 17):
            continue
        utc.append(t)
    n = len(utc)
    close = 1.1 + np.cumsum(rng.normal(drift, 0.0005, n))
    open_ = np.r_[1.1, close[:-1]]
    high = np.maximum(open_, close) + 0.0003
    low = np.minimum(open_, close) - 0.0003
    d = Path(tempfile.mkdtemp())
    np.savez_compressed(d / f"{symbol}.npz", utc=np.array(utc), bo=open_, bh=high, bl=low, bc=close,
                        ao=open_ + spread, ah=high + spread, al=low + spread, ac=close + spread, vol=np.ones(n))
    return lh.load(symbol, d)


class DecodeTest(unittest.TestCase):
    def test_decode_orders_fields_and_scales(self):
        blob = _month_blob([(0, 110374, 110300, 110200, 110500, 12.5), (3600, 110300, 110400, 110250, 110450, 3.0)])
        rows = lh.decode_month(blob, 2024, 0, 1e5)
        self.assertEqual(rows[0, 0], datetime(2024, 1, 1, tzinfo=UTC).timestamp())
        # (utc, open, high, low, close, volume)
        self.assertAlmostEqual(rows[0, 1], 1.10374)
        self.assertAlmostEqual(rows[0, 2], 1.10500)
        self.assertAlmostEqual(rows[0, 3], 1.10200)
        self.assertAlmostEqual(rows[0, 4], 1.10300)
        self.assertEqual(rows[1, 0] - rows[0, 0], 3600)

    def test_build_drops_no_trade_bars(self):
        raw = Path(tempfile.mkdtemp())
        rows = [(0, 100000, 100000, 100000, 100000, 0.0), (3600, 100000, 100100, 99900, 100200, 5.0)]
        ask = [(t, o + 10, c + 10, lo + 10, hi + 10, v) for (t, o, c, lo, hi, v) in rows]
        (raw / "EURUSD_2021_02_BID.bin").write_bytes(_month_blob(rows))
        (raw / "EURUSD_2021_02_ASK.bin").write_bytes(_month_blob(ask))
        path = lh.build(raw, "EURUSD", raw)
        z = np.load(path)
        self.assertEqual(len(z["utc"]), 1)
        self.assertAlmostEqual(float(z["ao"][0] - z["bo"][0]), 0.0001)


class DailyTest(unittest.TestCase):
    def test_year_file_offsets_and_sunday_fold(self):
        sun = datetime(2021, 1, 3, tzinfo=UTC).timestamp() - datetime(2021, 1, 1, tzinfo=UTC).timestamp()
        rows = [(int(sun), 100000, 100050, 99950, 100100, 1.0),              # Sunday stub
                (int(sun) + 86400, 100050, 100200, 99900, 100150, 9.0)]       # Monday
        raw = Path(tempfile.mkdtemp())
        (raw / "EURUSD_2021_BID.bin").write_bytes(_month_blob(rows))
        (raw / "EURUSD_2021_ASK.bin").write_bytes(_month_blob([(t, o + 5, c + 5, lo + 5, hi + 5, v) for t, o, c, lo, hi, v in rows]))
        lh.build_daily(raw, "EURUSD", raw)
        h = lh.load("EURUSD", raw, base="D1")
        self.assertEqual(len(h.frames["D1"]), 1)                                # Sunday merged into Monday
        self.assertEqual(datetime.fromtimestamp(h.h1["utc"][0], UTC).weekday(), 0)
        self.assertAlmostEqual(h.frames["D1"].open[0], 1.0)                     # Sunday's open
        self.assertAlmostEqual(h.frames["D1"].high[0], 1.0015)
        self.assertAlmostEqual(h.frames["D1"].low[0], 0.999)


class GridTest(unittest.TestCase):
    def test_d1_bars_close_on_new_york_rollover(self):
        h = synthetic()
        d1 = h.frames["D1"]
        for k in d1.last_h1[1:-1]:
            close_utc = datetime.fromtimestamp(h.h1["utc"][k] + 3600, UTC).astimezone(lh.NEW_YORK)
            self.assertEqual(close_utc.hour, 17)
        # every H1 bar belongs to exactly one D1 and one H4 bar
        self.assertEqual(int((h.tf_end["D1"] >= 0).sum()), len(d1))
        self.assertEqual(int((h.tf_end["H4"] >= 0).sum()), len(h.frames["H4"]))

    def test_d1_ohlc_aggregates_its_hours(self):
        h = synthetic()
        d1, h1 = h.frames["D1"], h.frames["H1"]
        m = 5
        lo, hi = (d1.last_h1[m - 1] + 1), d1.last_h1[m]
        self.assertAlmostEqual(d1.high[m], h1.high[lo:hi + 1].max())
        self.assertAlmostEqual(d1.low[m], h1.low[lo:hi + 1].min())
        self.assertAlmostEqual(d1.open[m], h1.open[lo])
        self.assertAlmostEqual(d1.close[m], h1.close[hi])


class SimulateTest(unittest.TestCase):
    def setUp(self):
        self.h = synthetic()

    def test_long_enters_at_ask_of_next_bar(self):
        sig = lh.Signal("EURUSD", "H1", 100, True, stop_dist=0.002, target_r=1.0, tag="t")
        res = lh.simulate(self.h, sig, {})
        self.assertAlmostEqual(res["cost_r"] > 0, True)
        entry = self.h.h1["ao"][101]
        self.assertGreater(res["exit_h1"], 100)
        if res["outcome"] == "TARGET":
            self.assertAlmostEqual(res["r"] * res["risk"], 0.002 * 1.0 - res["nights"] * 0.01 / 360 * entry, places=6)

    def test_same_bar_stop_and_target_is_a_stop(self):
        h = self.h
        k = 201
        h.h1["bh"][k] += 0.05; h.h1["ah"][k] += 0.05
        h.h1["bl"][k] -= 0.05; h.h1["al"][k] -= 0.05
        sig = lh.Signal("EURUSD", "H1", 200, True, stop_dist=0.01, target_r=1.0, tag="t")
        res = lh.simulate(h, sig, {})
        self.assertEqual(res["outcome"], "STOP")
        self.assertLess(res["r"], -1.0)

    def test_short_exits_on_ask(self):
        h = self.h
        sig = lh.Signal("EURUSD", "H1", 300, False, stop_dist=0.003, target_r=1.0, tag="t", max_bars=1)
        res = lh.simulate(h, sig, {})
        self.assertIn(res["outcome"], ("EXIT", "STOP", "TARGET"))
        if res["outcome"] == "EXIT":
            k = res["exit_h1"]
            exit_price = h.h1["ao"][k]
            entry = h.h1["bo"][301]
            fin = res["nights"] * 0.01 / 360 * entry
            self.assertAlmostEqual(res["r"], ((entry - exit_price) - fin) / res["risk"], places=6)

    def test_costs_double_under_stress(self):
        sig = lh.Signal("EURUSD", "H1", 400, True, stop_dist=0.004, max_bars=24, tag="t")
        a = lh.simulate(self.h, sig, {"EURUSD": 0.00007})
        b = lh.simulate(self.h, sig, {"EURUSD": 0.00007}, cost_multiplier=2.0)
        self.assertAlmostEqual(b["cost_r"], 2 * a["cost_r"], delta=1e-3)

    def test_manage_sees_only_closed_bars(self):
        seen = []

        def manage(tr, m):
            # the D1 bar m must be closed at the H1 bar being simulated
            seen.append(m)
        sig = lh.Signal("EURUSD", "D1", 10, True, stop_dist=0.05, max_bars=3, manage=manage, tag="t")
        lh.simulate(self.h, sig, {})
        self.assertEqual(seen, [11, 12, 13])

    def test_one_position_per_tag(self):
        sigs = [lh.Signal("EURUSD", "H1", i, True, stop_dist=0.01, max_bars=48, tag="t") for i in range(100, 110)]
        trades = lh.run(self.h, sigs, {})
        self.assertEqual(len(trades), 1)


class FinancingTest(unittest.TestCase):
    def test_wednesday_triple_and_weekend(self):
        ny = lh.NEW_YORK
        t0 = datetime(2024, 3, 12, 12, tzinfo=ny).timestamp()          # Tuesday noon
        t1 = datetime(2024, 3, 14, 12, tzinfo=ny).timestamp()          # Thursday noon
        self.assertEqual(lh._rollovers("EURUSD", t0, t1), 1 + 3)
        self.assertEqual(lh._rollovers("BTCUSD", t0, t1), 2)
        f0 = datetime(2024, 3, 15, 12, tzinfo=ny).timestamp()          # Friday noon -> Monday noon
        f1 = datetime(2024, 3, 18, 12, tzinfo=ny).timestamp()
        self.assertEqual(lh._rollovers("EURUSD", f0, f1), 1)
        self.assertEqual(lh._rollovers("ETHUSD", f0, f1), 3)


class StatsTest(unittest.TestCase):
    def test_holm_is_monotone(self):
        adj = lh.holm({"a": 0.01, "b": 0.04, "c": 0.03})
        self.assertEqual(adj["a"], 0.03)
        self.assertEqual(adj["c"], 0.06)
        self.assertEqual(adj["b"], 0.06)

    def test_stats_ci_contains_mean(self):
        trades = [{"r": r, "entry_utc": datetime(2020, 1 + i % 12, 1, tzinfo=UTC).timestamp(), "cost_r": 0.01}
                  for i, r in enumerate([1, -1, 2, -1, 0.5, -0.5] * 20)]
        s = lh.stats(trades)
        self.assertLessEqual(s["ci95"][0], s["expectancy_r"])
        self.assertGreaterEqual(s["ci95"][1], s["expectancy_r"])


if __name__ == "__main__":
    unittest.main()
