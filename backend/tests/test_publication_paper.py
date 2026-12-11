"""Paper signal record (publication/paper.py), strategy leaderboard (publication/leaderboard.py) and the
independent out-of-sample requirement in publication/stages.py."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from publication import leaderboard, paper, stages, store

GOOD = {"htf_h4": "with", "htf_d1": "with", "structure": "with", "extension": "pullback", "room": "clear",
        "target_vs_level": "clear", "macd": "with_rising", "di": "with", "rsi": "50-65", "atr_ratio": "0.75-1",
        "stop_atr": "1-2", "regime_trend": "with", "session": "LONDON", "tick_activity": "normal", "regime": "TRENDING"}


def bank(sid, strategy="s_paper", at="2026-12-11T09:00:00+00:00", symbol="XAUUSD", outcome=None, r=None, tp=2030.0,
         outcome_at="2026-12-11T12:00:00+00:00"):
    rec = {"record_type": "bank_signal", "signal_id": sid, "strategy_key": strategy, "symbol": symbol, "direction": "LONG",
           "timeframe": "H1", "confirmed_at": at, "entry": 2000.0, "stop_loss": 1990.0, "take_profit": tp, "risk": 10.0,
           "spread": 0.2, "executable": True, "rr": 3.0, "quality": {"features": dict(GOOD), "expected_r": 0.05},
           "regime": {"in_design_regime": True}}
    if outcome:
        rec.update({"outcome_status": outcome, "r_multiple": r, "outcome_at": outcome_at})
    return rec


class PaperTests(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = Path(self._d.name)
        self._env = mock.patch.dict(os.environ, {"TRADING_HUB_DATA_DIR": str(self.root)})
        self._env.start()
        self.bank = self.root / "bank.jsonl"
        self.out = self.root / "paper.jsonl"
        self.stages = self.root / "stages.jsonl"
        for name, to in (("s_paper", "PAPER_TESTING"), ("s_exp", "EXPERIMENTAL")):
            store.append(self.stages, {"record_type": "strategy_stage", "strategy": name, "from": "RESEARCH", "to": to,
                                       "by": "test", "reason": "t", "evidence": {}, "at": "2026-12-11T00:00:00+00:00"})

    def tearDown(self):
        self._env.stop()
        self._d.cleanup()

    def write(self, *recs):
        with self.bank.open("a", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")

    def sync(self):
        return paper.sync(self.bank, self.out, self.stages, since="2026-12-01T00:00:00+00:00", hist={})

    def test_records_only_paper_stage_strategies_with_levels(self):
        self.write(bank("a"), bank("b", strategy="s_exp"), bank("old", at="2026-11-01T09:00:00+00:00"))
        self.assertEqual(self.sync()["added"], 1)
        rec = paper.load(self.out)["a"]
        for k in ("entry", "stop_loss", "take_profit", "spread", "confirmed_at", "score", "policy_pass", "vetoes"):
            self.assertIn(k, rec)
        self.assertEqual(rec["stage"], "PAPER_TESTING")
        self.assertIsNone(rec["outcome"])

    def test_idempotent_and_outcome_after_commission(self):
        self.write(bank("a"))
        self.sync()
        self.assertEqual(self.sync(), {"added": 0, "resolved": 0, "total": 1})
        self.write(bank("a", outcome="STOP_HIT", r=-1.0))
        self.assertEqual(self.sync()["resolved"], 1)
        self.assertEqual(self.sync()["resolved"], 0)
        o = paper.load(self.out)["a"]["outcome"]
        self.assertLess(o["net_r"], -1.0)            # commission makes a full stop worse than -1R
        self.assertEqual(o["gross_r"], -1.0)

    def test_low_reward_risk_never_passes_the_gate(self):
        self.write(bank("lo", tp=2008.0))            # ~0.8R target: below the 1.5 net R:R publication floor
        self.sync()
        rec = paper.load(self.out)["lo"]
        self.assertFalse(rec["policy_pass"])
        self.assertTrue(any("R:R" in v for v in rec["vetoes"]))

    def test_gate_is_causal_during_backfill(self):
        # two same-symbol signals: the second is blocked by the first (open at the time), even though the
        # first is known to have closed LATER than the second was confirmed
        self.write(bank("a", outcome="TARGET_HIT", r=3.0, outcome_at="2026-12-11T15:00:00+00:00"),
                   bank("b", at="2026-12-11T10:00:00+00:00"))
        self.sync()
        recs = paper.load(self.out)
        self.assertTrue(recs["a"]["policy_pass"])
        self.assertFalse(recs["b"]["policy_pass"])

    def test_forward_record_counts_gate_passing_only(self):
        self.write(bank("a", outcome="TARGET_HIT", r=3.0), bank("lo", at="2026-12-12T09:00:00+00:00", tp=2008.0,
                                                              outcome="TARGET_HIT", r=0.8, outcome_at="2026-12-12T11:00:00+00:00"))
        self.sync()
        self.assertEqual(paper.forward_record("s_paper", self.out)["resolved"], 1)
        self.assertEqual(paper.forward_record("s_paper", self.out, policy_pass_only=False)["resolved"], 2)

    def test_recorder_off_by_default_and_never_touches_outbox(self):
        with mock.patch.dict(os.environ, {"TRADEDEN_PAPER_RECORDER_ENABLED": ""}):
            self.assertFalse(paper.enabled())
            self.assertIsNone(paper.start(mock.Mock()))
        self.write(bank("a"))
        with mock.patch("publication.telegram_channel.enqueue") as enq:
            self.sync()
        enq.assert_not_called()


class PaperIntegrityTests(PaperTests):
    def test_hash_chain_detects_tampering(self):
        self.write(bank("a", outcome="STOP_HIT", r=-1.0))
        self.sync()
        self.assertTrue(paper.verify(self.out)["ok"])
        lines = self.out.read_text(encoding="utf-8").splitlines()
        lines[1] = lines[1].replace('"gross_r": -1.0', '"gross_r": 1.0')
        self.out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        v = paper.verify(self.out)
        self.assertFalse(v["ok"])
        self.assertEqual(v["first_bad_line"], 2)

    def test_chain_anchors_legacy_records(self):
        store.append(self.out, {"record_type": "paper_signal", "signal_id": "legacy", "strategy": "s_paper", "symbol": "X",
                                "direction": "LONG", "confirmed_at": "2026-12-10T09:00:00+00:00", "entry": 1})
        self.write(bank("a"))
        self.sync()
        self.assertTrue(paper.verify(self.out)["ok"])
        raw = self.out.read_text(encoding="utf-8").replace('"symbol": "X"', '"symbol": "Y"')
        self.out.write_text(raw, encoding="utf-8")
        self.assertFalse(paper.verify(self.out)["ok"])

    def test_duplicates_expiry_and_unresolvable_are_counted_not_scored(self):
        self.write(bank("a", outcome="TARGET_HIT", r=3.0), bank("dup", at="2026-12-11T09:10:00+00:00", outcome="TARGET_HIT", r=3.0),
                   bank("exp", at="2026-12-12T09:00:00+00:00", outcome="NO_HIT", outcome_at="2026-12-13T09:00:00+00:00"),
                   bank("un", at="2026-12-13T09:00:00+00:00", outcome="UNAVAILABLE", outcome_at="2026-12-13T10:00:00+00:00"))
        self.sync()
        recs = paper.load(self.out)
        self.assertEqual(recs["dup"]["duplicate_of"], "a")
        self.assertFalse(recs["dup"]["policy_pass"])
        self.assertEqual(recs["exp"]["outcome"]["outcome_status"], "EXPIRED")
        self.assertIsNone(recs["un"]["outcome"]["net_r"])
        b = paper.summary(self.out)["by_strategy"]["s_paper"]
        self.assertEqual((b["resolved"], b["expired"], b["unresolvable"], b["duplicates"]), (2, 1, 1, 1))
        self.assertEqual(paper.forward_record("s_paper", self.out, policy_pass_only=False)["resolved"], 1)

    def test_period_reports(self):
        self.write(bank("a", outcome="STOP_HIT", r=-1.0), bank("b", at="2026-12-20T09:00:00+00:00", outcome="TARGET_HIT", r=3.0,
                                                               outcome_at="2026-12-20T12:00:00+00:00"))
        self.sync()
        d = paper.report("daily", self.out)["rows"]
        self.assertEqual([r["period"] for r in d], ["2026-12-11", "2026-12-20"])
        w = paper.report("weekly", self.out)["rows"]
        self.assertEqual(len(w), 2)
        m = paper.report("monthly", self.out)["rows"]
        self.assertEqual(m[0]["resolved"], 2)
        with self.assertRaises(ValueError):
            paper.report("hourly", self.out)


class StageIndependentTests(unittest.TestCase):
    HIST = {"evidence": {"tier": "RESEARCH"}, "performance": {
        "all_periods": {"trades": 400}, "test": {"trades": 100, "expectancy_r": 0.1}, "development": {"expectancy_r": 0.1},
        "walk_forward": [{"expectancy_r": 0.1}, {"expectancy_r": 0.1}, {"expectancy_r": 0.1}]}}
    FWD = {"resolved": 40, "expectancy_r": 0.2, "max_drawdown_r": 3}

    def test_rejected_independent_test_blocks_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            store.append(p, {"record_type": "strategy_stage", "strategy": "x", "from": "RESEARCH", "to": "PAPER_TESTING",
                             "by": "t", "reason": "t", "evidence": {}, "at": "2026-12-11T00:00:00+00:00"})
            bad = {"verdict": "REJECTED", "expectancy_r": -0.08, "trades": 1400, "source": "H-M1"}
            r = stages.check("x", "VALIDATION", self.HIST, self.FWD, path=p, independent=bad)
            self.assertTrue(any("independent out-of-sample test REJECTED" in f for f in r["failed"]))
            r2 = stages.check("x", "VALIDATION", self.HIST, self.FWD, path=p, independent=None)
            self.assertFalse(any("independent" in f for f in r2["failed"]))


class DemotionTests(unittest.TestCase):
    def test_demotion_always_allowed_promotion_still_checked(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            store.append(p, {"record_type": "strategy_stage", "strategy": "x", "from": "RESEARCH", "to": "PAPER_TESTING",
                             "by": "t", "reason": "t", "evidence": {}, "at": "2026-12-11T00:00:00+00:00"})
            r = stages.transition("x", "EXPERIMENTAL", "t", "rejected out of sample", path=p, independent={})
            self.assertTrue(r["changed"])
            self.assertEqual(stages.stage_of("x", p), "EXPERIMENTAL")
            self.assertFalse(stages.check("x", "VALIDATION", None, None, path=p, independent={})["allowed"])


class LeaderboardTests(unittest.TestCase):
    def test_ranking_and_verdicts(self):
        def h(dev, test):
            return {"name": "n", "performance": {"development": {"expectancy_r": dev, "trades": 300},
                                                 "test": {"expectancy_r": test, "trades": 100},
                                                 "all_periods": {"trades": 400, "expectancy_r": (dev + test) / 2}}}
        hist = {"good": h(0.1, 0.08), "bad": h(-0.1, -0.2), "mixed": h(0.05, -0.02), "oosfail": h(0.1, 0.1)}
        ind = {"good": {"expectancy_r": 0.05, "ci95": [-0.01, 0.1], "verdict": "PROMISING"},
               "oosfail": {"expectancy_r": -0.08, "ci95": [-0.13, -0.02], "verdict": "REJECTED"}}
        fwd = {"bad": [-1.0] * 40}
        board = leaderboard.build(hist, ind, fwd, {"by_strategy": {}}, {})
        v = {r["strategy"]: r["verdict"] for r in board["strategies"]}
        self.assertEqual(v["good"], "CANDIDATE")
        self.assertEqual(v["bad"], "ABANDON")
        self.assertEqual(v["oosfail"], "ABANDON")
        self.assertEqual(v["mixed"], "WEAK")
        self.assertEqual(board["strategies"][0]["strategy"], "good")
        self.assertEqual(next(r for r in board["strategies"] if r["strategy"] == "good")["evidence_floor_r"], 0.05)


if __name__ == "__main__":
    unittest.main()
