"""Live-vs-replay check: matching, uptime classification and level differences (pure functions)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from research import edge_live_replay as lr


def sig(t, sid="trendline_v5", sym="XAUUSD", d="LONG", entry=100.0, sl=99.0, tp=102.0):
    return {"utc": float(t), "strategy_id": sid, "symbol": sym, "direction": d, "entry": entry, "stop_loss": sl,
            "take_profit": tp, "setup_id": f"s{t}"}


class Matching(unittest.TestCase):
    def test_nearest_within_tolerance_and_keys(self):
        live = [sig(1000), sig(5000, d="SHORT"), sig(9000, sym="BTCUSD")]
        replay = [sig(1500), sig(1200), sig(5300, d="LONG"), sig(20000)]
        pairs, live_only, replay_only = lr.match(live, replay, 900)
        self.assertEqual([(a["utc"], b["utc"]) for a, b in pairs], [(1000.0, 1200.0)])   # nearest wins
        self.assertEqual(len(live_only), 2)                                           # direction / symbol differ
        self.assertEqual(sorted(r["utc"] for r in replay_only), [1500.0, 5300.0, 20000.0])

    def test_each_replay_signal_used_once(self):
        pairs, live_only, _ = lr.match([sig(1000), sig(1100)], [sig(1050)], 900)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(len(live_only), 1)

    def test_level_diffs_in_risk_units(self):
        d = lr.level_diffs([(sig(0, entry=100.1, sl=99.0, tp=102.0), sig(0))])
        self.assertAlmostEqual(d["entry"]["median_r"], 0.1)
        self.assertEqual(d["stop_loss"]["median_r"], 0.0)


class Uptime(unittest.TestCase):
    def test_heartbeats_then_activity_then_unknown(self):
        beats = [10000.0 + 60 * k for k in range(10)]
        self.assertTrue(lr.engine_up(10200, beats))
        self.assertFalse(lr.engine_up(20000, beats))                     # after the beats stop: down
        self.assertIsNone(lr.engine_up(100, beats))                      # before heartbeats, no activity
        self.assertTrue(lr.engine_up(100, beats, activity=[1000.0]))     # activity within 30 min
        self.assertFalse(lr.engine_up(100, beats, activity=[5000.0]))

    def test_lifecycle_activity_parses_occurred_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lc.jsonl"
            path.write_text("\n".join(json.dumps({"occurred_at": t, "x": 1}) for t in
                                      ("2026-10-05T01:00:00+00:00", "2026-10-06T01:00:00+00:00")) + "\n", encoding="utf-8")
            times = lr.lifecycle_activity(path, 0, lr._ts("2026-10-06T00:00:00+00:00"))
            self.assertEqual(times, [lr._ts("2026-10-05T01:00:00+00:00")])

    def test_compare_splits_replay_only_by_uptime(self):
        live = [sig(1000)]
        replay = [sig(1000), sig(50000), sig(90000)]
        out = lr.compare(live, replay, beats=[49900.0, 49960.0, 50020.0], activity=())
        r = out["trendline_v5"]
        self.assertEqual((r["matched"], r["replay_only"]), (1, 2))
        self.assertEqual(r["replay_only_by_uptime"], {"engine_up": 1, "engine_down": 1})


if __name__ == "__main__":
    unittest.main()
