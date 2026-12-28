"""cTrader collector import: QA checks on a synthetic collector folder (no cTrader, no broker)."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine import ctrader_data as cd  # noqa: E402


def bar(t, o=100.0, h=101.0, low=99.0, c=100.5, v=10):
    return {"t": t, "o": o, "h": h, "l": low, "c": c, "v": v}


def write(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write((r if isinstance(r, str) else json.dumps(r)) + "\n")


class ImportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.col, self.out = root / "collector", root / "out"
        write(self.col / "events.jsonl", [{"v": "tdc-1.0", "event": "start", "is_live": False, "account": "*****056",
                                          "broker": "IC Markets", "symbols": "XAUUSD=XAUUSD,NAS100=USTEC", "missing": "ETHUSD"}])
        day = self.col / "bars" / "XAUUSD" / "M1-20261203.jsonl"
        write(day, [
            bar("2026-12-03T10:00:00.000Z"),
            bar("2026-12-03T10:01:00.000Z"),
            bar("2026-12-03T10:02:00.000Z", h=99.5),               # high below close: dropped
            bar("2026-12-03T10:03:00.000"),                       # no zone: dropped
            bar("2026-12-03T10:04:30.000Z"),                      # not minute aligned: dropped
            '{"t": "2026-12-03T10:05:00.000Z", "o": 1',            # half-written line
            bar("2026-12-03T10:05:00.000Z"),
            bar("2026-12-03T21:00:00.000Z"),                      # 10:05 -> 21:00 intraday gap: unexplained
            bar("2026-12-03T22:05:00.000Z"),                      # daily break
            bar("2026-12-03T10:00:00.000Z"),                      # restart re-backfill: identical duplicate
            bar("2026-12-03T10:01:00.000Z", c=100.9),             # conflicting duplicate: last wins
            bar("2027-01-01T00:00:00.000Z"),                      # future: dropped
        ])
        write(self.col / "bars" / "XAUUSD" / "M1-20261207.jsonl", [bar("2026-12-07T00:00:00.000Z")])  # weekend gap
        write(self.col / "deals.jsonl", [
            {"closing_deal_id": 1, "position_id": 9, "symbol": "XAUUSD", "side": "buy", "entry_time": "2026-12-03T10:00:00.000Z",
             "close_time": "2026-12-03T10:05:00.000Z", "net": -0.08},
            {"closing_deal_id": 1, "position_id": 9, "symbol": "XAUUSD", "side": "buy", "entry_time": "2026-12-03T10:00:00.000Z",
             "close_time": "2026-12-03T10:05:00.000Z", "net": -0.08},
        ])
        self.now = pd.Timestamp("2026-12-08 00:00")
        self.m = cd.import_collector(self.col, out_dir=self.out, now=self.now)
        self.q = self.m["symbols"]["XAUUSD"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_bad_rows_dropped_and_counted(self):
        self.assertEqual(self.q["dropped_ohlc_inconsistent"], 1)
        self.assertEqual(self.q["dropped_non_utc_or_bad_time"], 1)
        self.assertEqual(self.q["dropped_not_minute_aligned"], 1)
        self.assertEqual(self.q["dropped_future_time"], 1)
        self.assertEqual(self.q["unparseable_lines"], 1)

    def test_duplicates_resolved_last_wins(self):
        self.assertEqual(self.q["duplicate_rows_identical"], 1)
        self.assertEqual(self.q["duplicate_times_conflicting"], 1)
        df = pd.read_csv(self.out / "XAUUSD_M1.csv.gz", parse_dates=["time"])
        self.assertTrue(df["time"].is_unique and df["time"].is_monotonic_increasing)
        self.assertEqual(float(df.loc[df["time"] == pd.Timestamp("2026-12-03 10:01"), "close"].iat[0]), 100.9)
        self.assertEqual(self.q["clean_bars"], 6)

    def test_gap_classification(self):
        self.assertEqual(self.q["gaps_unexplained"], 1)
        self.assertEqual(self.q["gaps_daily_break"], 1)
        self.assertEqual(self.q["gaps_weekend"], 1)
        self.assertEqual(self.q["gaps_short"], 1)        # 10:01 -> 10:05 after the dropped bars
        self.assertEqual(self.q["unexplained_gaps"][0]["after"], "2026-12-03T10:05:00Z")

    def test_crypto_weekend_gap_is_not_excused(self):
        self.assertEqual(cd.classify_gap(pd.Timestamp("2026-12-05 12:00"), 600, crypto=True), "unexplained")
        self.assertEqual(cd.classify_gap(pd.Timestamp("2026-12-05 12:00"), 600, crypto=False), "weekend")

    def test_manifest_mapping_and_deals(self):
        self.assertEqual(self.q["broker_symbol"], "XAUUSD")
        self.assertEqual(self.m["collector"]["missing_symbols"], ["ETHUSD"])
        self.assertEqual(self.m["deals"]["deals"], 1)
        self.assertEqual(self.m["deals"]["duplicate_deals"], 1)
        self.assertTrue((self.out / "manifest.json").exists())

    def test_loader_matches_engine_frame(self):
        df = cd.load_m1_ctrader("XAUUSD", data_dir=self.out)
        self.assertEqual(list(df.columns), ["time", "open", "high", "low", "close", "spread_px"])
        self.assertTrue((df["spread_px"] == 0.08).all())

    def test_live_account_refused(self):
        write(self.col / "events.jsonl", [{"event": "start", "is_live": True, "symbols": ""}])
        with self.assertRaises(RuntimeError):
            cd.import_collector(self.col, out_dir=self.out, now=self.now)


if __name__ == "__main__":
    unittest.main()
