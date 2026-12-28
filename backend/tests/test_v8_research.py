"""V8 research helpers: data integrity checks, FDR control, clustered errors, priority ranking, score calibration."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from signal_intel import data_quality as dq


def bars(n=200, start=datetime(2025, 1, 6, tzinfo=timezone.utc).timestamp(), step=900, spread=0.0001):
    out = []
    p = 1.1
    for k in range(n):
        out.append({"utc": start + k * step, "open": p, "high": p + 0.0005, "low": p - 0.0005, "close": p + 0.0001, "spread": spread})
        p += 0.0001
    return out


class IntegrityTests(unittest.TestCase):
    def test_clean_series(self):
        r = dq.integrity(bars(), "M15", "EURUSD")
        self.assertEqual((r["misaligned_timestamps"], r["abnormal_jumps"], r["negative_spread"], r["weekend_bars"]), (0, 0, 0, 0))

    def test_detects_problems(self):
        b = bars()
        b[10]["utc"] += 7                                  # misaligned
        b[50]["close"] *= 1.2                              # abnormal jump
        b[60]["spread"] = -1                               # negative spread
        b[70]["spread"] = 0.01                             # spike (100x median), at 17:30 UTC -> not rollover
        b.append({**b[-1], "utc": datetime(2025, 1, 11, 12, tzinfo=timezone.utc).timestamp()})   # Saturday
        r = dq.integrity(b, "M15", "EURUSD")
        self.assertEqual(r["misaligned_timestamps"], 1)
        self.assertGreaterEqual(r["abnormal_jumps"], 1)
        self.assertEqual(r["negative_spread"], 1)
        self.assertEqual(r["spread_spikes"], 1)
        self.assertEqual(r["weekend_bars"], 1)
        self.assertEqual(dq.integrity(b, "M15", "BTCUSD")["weekend_bars"], 0)

    def test_h4_offsets_not_flagged(self):
        b = bars(step=14400, start=datetime(2025, 1, 6, 1, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(dq.integrity(b, "H4")["misaligned_timestamps"])

    def test_holiday_gap_classified(self):
        b = bars(10, start=datetime(2025, 12, 24, 10, tzinfo=timezone.utc).timestamp())
        b.append({**b[-1], "utc": b[-1]["utc"] + 26 * 3600})
        self.assertEqual(dq.audit_bars(b, "M15", b[-1]["utc"])["gaps"].get("holiday"), 1)

    def test_cross_timeframe(self):
        m15 = bars(8, start=datetime(2025, 1, 6, 10, tzinfo=timezone.utc).timestamp())
        h1 = [{"utc": m15[0]["utc"], "high": max(x["high"] for x in m15[:4]), "low": min(x["low"] for x in m15[:4]), "close": m15[3]["close"]},
              {"utc": m15[4]["utc"], "high": 9.0, "low": min(x["low"] for x in m15[4:]), "close": m15[7]["close"]}]
        r = dq.cross_timeframe(m15, h1, "H1", tol=1e-6)
        self.assertEqual((r["compared"], r["mismatched"]), (2, 1))


class DiscoveryStatsTests(unittest.TestCase):
    def test_bh(self):
        from research.v8_discovery import bh
        p = {"a": 0.001, "b": 0.01, "c": 0.04, "d": 0.5, "e": 0.9}
        self.assertEqual(bh(p, 0.10), {"a", "b", "c"})
        self.assertEqual(bh({"x": 0.2, "y": 0.6}, 0.10), set())

    def test_clustered_se_counts_days(self):
        from research.v8_discovery import clustered
        r = clustered([(1, 1.0), (1, 1.0), (2, -1.0), (2, -1.0)])
        self.assertEqual((r["n"], r["days"], r["mean"]), (4, 2, 0.0))
        self.assertGreater(r["se"], 0)


class PriorityTests(unittest.TestCase):
    def test_blocked_directions_rank_last(self):
        from research.v8_priorities import rank
        rows = rank()
        blocked = [r for r in rows if r["status"].startswith("blocked")]
        self.assertTrue(blocked)
        self.assertTrue(all(r["scores"]["data"] == 1 for r in blocked))
        first_blocked = rows.index(blocked[0])
        self.assertTrue(all(r["status"].startswith("blocked") for r in rows[first_blocked:]))


class CalibrationTests(unittest.TestCase):
    def test_score_band_reads_independent_results(self):
        from publication import calibration
        with tempfile.TemporaryDirectory() as d:
            Path(d, "phase5-2026-12-11.json").write_text(json.dumps({
                "score_bands": {">=80": {"trades": 100, "expectancy_r": -0.06}},
                "score_verdicts": {"B_publish_80": {"verdict": "NOT_SUPPORTED"}}}), encoding="utf-8")
            calibration._bands.cache_clear()
            b = calibration.score_band(85, Path(d))
            self.assertEqual((b["band"], b["independent_expectancy_r"], b["validated"]), (">=80", -0.06, False))
            self.assertIn("not supported", b["note"])
            calibration._bands.cache_clear()
            self.assertIsNone(calibration.score_band(85, Path(d) / "missing")["independent_expectancy_r"])


if __name__ == "__main__":
    unittest.main()
