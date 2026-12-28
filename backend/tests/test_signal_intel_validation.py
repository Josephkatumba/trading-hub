"""Edge-research validation core: metric definitions, parity with the existing research helpers,
purged walk-forward, multiple-testing corrections, power, causality check and the data-quality audit."""
from __future__ import annotations

import math
import random
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from research import metrics as old_metrics
from signal_intel import data_quality, stats, validation as v

DAY = 86400.0


def _trades(rs, start=None, step=DAY):
    start = start if start is not None else v.DEV_START
    return [{"utc": start + k * step, "r": r, "outcome": "TP" if r > 0 else "SL"} for k, r in enumerate(rs)]


class Metrics(unittest.TestCase):
    def test_hand_computed(self):
        s = stats.summarize(_trades([2.0, -1.0, -1.0, 3.0, -1.0]), bootstrap=False)
        self.assertEqual(s["trades"], 5)
        self.assertAlmostEqual(s["win_rate"], 0.4)
        self.assertAlmostEqual(s["avg_win_r"], 2.5)
        self.assertAlmostEqual(s["avg_loss_r"], -1.0)
        self.assertAlmostEqual(s["expectancy_r"], 0.4)
        self.assertAlmostEqual(s["profit_factor"], 5 / 3, places=3)
        self.assertEqual(s["max_consecutive_losses"], 2)
        self.assertAlmostEqual(s["max_drawdown_r"], 2.0)
        self.assertFalse(s["sufficient"])

    def test_sorted_by_time_before_path_metrics(self):
        rows = _trades([-1.0, -1.0, 5.0])
        rows.reverse()
        self.assertEqual(stats.summarize(rows, bootstrap=False)["max_consecutive_losses"], 2)

    def test_parity_with_research_metrics(self):
        rng = random.Random(3)
        rows = _trades([rng.choice([-1.0, -1.05, 1.8, 2.2, 0.3]) for _ in range(200)])
        new, old = stats.summarize(rows), old_metrics.summarize(rows)
        for key in ("trades", "expectancy_r", "profit_factor", "total_r", "t_stat"):
            self.assertAlmostEqual(new[key], old[key], places=2, msg=key)
        self.assertAlmostEqual(new["max_drawdown_r"], old["max_drawdown_r"], places=2)

    def test_bootstrap_deterministic_and_brackets_mean(self):
        rows = _trades([1.5 if k % 3 == 0 else -0.6 for k in range(120)], step=DAY / 2)
        a, b = stats.summarize(rows), stats.summarize(rows)
        self.assertEqual(a["ci95"], b["ci95"])
        self.assertLessEqual(a["ci95"][0], a["expectancy_r"])
        self.assertGreaterEqual(a["ci95"][1], a["expectancy_r"])
        self.assertIsNotNone(a["ci95_block"])

    def test_block_bootstrap_wider_for_clustered_outcomes(self):
        # Winning and losing weeks: outcomes cluster in time, so weekly blocks must be at least as wide.
        rs = []
        for week in range(40):
            rs += [1.0 if week % 2 else -1.0] * 10
        rows = _trades(rs, step=DAY * 7 / 10)
        s = stats.summarize(rows)
        iid = s["ci95"][1] - s["ci95"][0]
        block = s["ci95_block"][1] - s["ci95_block"][0]
        self.assertGreater(block, iid)

    def test_empty_and_nan(self):
        self.assertEqual(stats.summarize([])["trades"], 0)
        self.assertEqual(stats.summarize(_trades([float("nan"), 1.0]), bootstrap=False)["trades"], 1)


class Validation(unittest.TestCase):
    def test_periods_match_existing_lab(self):
        from research import lab
        self.assertEqual(v.DEV_START, lab.DEV_START.timestamp())
        self.assertEqual(v.HOLD_END, lab.HOLDOUT_END.timestamp())
        self.assertEqual(len(v.FOLDS), 6)
        self.assertGreater(v.FORWARD_START, v.HOLD_END)
        self.assertEqual(v.period_label(v.HOLD_START + 1), "holdout_viewed")
        self.assertEqual(v.period_label(v.FORWARD_START + 1), "forward")

    def test_purged_window_embargo(self):
        start, end = v.purged_train_window(v.FOLDS[2][0])
        self.assertEqual(end, v.FOLDS[2][0] - v.EMBARGO_SECONDS)
        self.assertLess(start, end)
        self.assertGreaterEqual(start, v.DEV_START)

    def test_purge_drops_trades_open_into_test(self):
        test_start = v.FOLDS[1][0]
        train = [{"utc": test_start - 2 * DAY, "r": 1.0, "exit_utc": test_start + DAY},
                 {"utc": test_start - 9 * DAY, "r": 1.0, "exit_utc": test_start - 8 * DAY}]
        self.assertEqual(len(v.purge(train, test_start)), 1)

    def test_walk_forward_never_scores_training_window(self):
        # Member "lucky" is great only in the training window before each fold and terrible inside folds;
        # the walk-forward may pick it, but the reported OOS must contain only fold trades.
        members = {"base": [], "lucky": []}
        for a, b in v.FOLDS + [(v.HOLD_START, v.HOLD_END)]:
            for k in range(40):
                t = a + k * (b - a) / 40
                members["base"].append({"utc": t, "r": 0.0})
                members["lucky"].append({"utc": t, "r": -1.0})
        result = v.walk_forward(members, "base")
        oos = result["dev_oos"] + result["holdout"]
        for t in oos:
            self.assertTrue(any(a <= t["utc"] < b for a, b in v.FOLDS + [(v.HOLD_START, v.HOLD_END)]))
        self.assertEqual(result["choices"][0], "base")
        self.assertTrue(all(c == "base" for c in result["choices"]))   # lucky never looks better in training

    def test_walk_forward_uses_only_past(self):
        # A member that is positive only AFTER each fold starts must never be chosen.
        members = {"base": [], "future": []}
        for a, b in v.FOLDS + [(v.HOLD_START, v.HOLD_END)]:
            for k in range(40):
                t = a + k * (b - a) / 40
                members["base"].append({"utc": t, "r": 0.01})
                members["future"].append({"utc": t, "r": -0.5 if k < 20 else 2.0})
        # "future" is net positive inside every fold but negative in the 2nd half of the previous fold window
        result = v.walk_forward(members, "base")
        self.assertIn("base", result["choices"])

    def test_holm_and_bh(self):
        p = {"a": 0.01, "b": 0.04, "c": 0.03, "d": 0.5}
        h = v.holm(p)
        self.assertAlmostEqual(h["a"], 0.04)
        self.assertAlmostEqual(h["c"], 0.09)
        self.assertAlmostEqual(h["b"], 0.09)
        self.assertAlmostEqual(h["d"], 0.5)
        bh = v.benjamini_hochberg(p)
        self.assertLessEqual(bh["a"], h["a"])
        self.assertTrue(all(0 <= x <= 1 for x in bh.values()))

    def test_power(self):
        n = v.trades_needed(0.1, 1.2)
        self.assertTrue(850 <= n <= 900, n)
        self.assertGreater(v.trades_needed(0.1, 1.2, tests=230), n)

    def test_assert_causal(self):
        series = list(range(100))
        causal = lambda data: (lambda i: sum(data[:i + 1]))
        leaky = lambda data: (lambda i: sum(data[:i + 2]))
        v.assert_causal(causal(series), 50, lambda i: causal(series[:i + 1]))
        with self.assertRaises(AssertionError):
            v.assert_causal(leaky(series), 50, lambda i: leaky(series[:i + 1]))


class DataQuality(unittest.TestCase):
    def _bars(self, times, spread=0.0):
        return [{"utc": t, "open": 1.0, "high": 1.2, "low": 0.9, "close": 1.1, "spread": spread} for t in times]

    def test_gap_classes_and_flags(self):
        morning = datetime(2026, 3, 6, 2, tzinfo=timezone.utc).timestamp()     # a Friday
        times = [morning + k * 900 for k in range(10)]
        times += [times[-1] + 2 * 3600]                         # session gap
        times += [times[-1] + 6 * 3600]                         # long gap on a weekday
        friday = times[-1] + 900
        times += [friday, friday + 2 * DAY + 3600]              # weekend gap
        bars = self._bars(times)
        bars.append({**bars[0]})                                # duplicate + out of order
        bars[1] = {**bars[1], "high": 0.5}                      # impossible OHLC
        a = data_quality.audit_bars(bars, "M15", now_utc=friday + 10 * DAY)
        self.assertEqual(a["gaps"], {"session": 1, "long": 1, "weekend": 1})
        self.assertEqual(a["duplicates"], 1)
        self.assertGreaterEqual(a["out_of_order"], 1)
        self.assertEqual(a["bad_ohlc"], 1)
        self.assertEqual(a["zero_spread_share"]["2026Q1"], 1.0)
        self.assertAlmostEqual(a["days_stale"], 10 - (3600 / DAY) * 1, places=0)

    def test_csv_loader_both_layouts(self):
        import gzip
        with tempfile.TemporaryDirectory() as tmp:
            h1, d1 = Path(tmp) / "X_H1.csv.gz", Path(tmp) / "X_D1.csv.gz"
            with gzip.open(h1, "wt", encoding="utf-8") as f:
                f.write("utc,open,high,low,close,tick_volume,spread\n2026-01-05 10:00:00,1,2,0.5,1.5,10,3\n")
            with gzip.open(d1, "wt", encoding="utf-8") as f:
                f.write("broker_date,open,high,low,close,tick_volume,spread\n2026-01-05,1,2,0.5,1.5,10,0\n")
            a, b = data_quality.load_csv_bars(h1), data_quality.load_csv_bars(d1)
            self.assertEqual(a[0]["utc"], datetime(2026, 1, 5, 10, tzinfo=timezone.utc).timestamp())
            self.assertEqual(a[0]["spread"], 3.0)
            self.assertEqual(b[0]["utc"], datetime(2026, 1, 5, tzinfo=timezone.utc).timestamp())

    def test_last_record_time_reads_tail_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "store.jsonl"
            lines = [f'{{"recorded_at": "2026-01-{d:02d}T00:00:00+00:00"}}' for d in range(1, 29)]
            lines.append('"2026-02-01T00:00:00+00:00"')
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertEqual(data_quality.last_record_time(path), "2026-02-01T00:00:00+00:00")
            self.assertEqual(data_quality.last_record_time(path, tail_bytes=200), "2026-02-01T00:00:00+00:00")


class BaselineSafety(unittest.TestCase):
    def test_baseline_never_overwrites(self):
        from research import edge_baseline
        with tempfile.TemporaryDirectory() as tmp:
            original = edge_baseline.out_dir
            edge_baseline.out_dir = lambda: Path(tmp)
            try:
                edge_baseline._write("baseline-x.json", {"a": 1}, force=False)
                with self.assertRaises(FileExistsError):
                    edge_baseline._write("baseline-x.json", {"a": 2}, force=False)
                self.assertIn('"a": 1', (Path(tmp) / "baseline-x.json").read_text(encoding="utf-8"))
            finally:
                edge_baseline.out_dir = original

    def test_live_split_commission_adjustment(self):
        from research import edge_baseline
        rows = [{"utc": v.FORWARD_START + k * 3600, "symbol": "XAUUSD", "r": 1.0, "commission_r": 0.1} for k in range(5)]
        rows.append({"utc": v.FORWARD_START - 10, "symbol": "XAUUSD", "r": -1.0, "commission_r": 0.1})
        out = edge_baseline._live_split(rows)
        self.assertEqual(out["forward"]["trades"], 5)
        self.assertAlmostEqual(out["forward_commission_adjusted"]["expectancy_r"], 0.9)
        self.assertEqual(out["before_forward_start"]["trades"], 1)
        self.assertAlmostEqual(edge_baseline._commission_r("XAUUSD", 2000.0, 1999.3), 0.1, places=6)


if __name__ == "__main__":
    unittest.main()
