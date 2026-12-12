"""T-037 evidence-based alert gate."""
from __future__ import annotations

import os
import unittest
from unittest import mock

import alert_gate
from strategy_bank import rules


class EvaluateTest(unittest.TestCase):
    def test_needs_enough_resolved_signals(self):
        d = alert_gate.evaluate([2.0, -1.0] * 20)                 # 40 < 60
        self.assertFalse(d["allowed"])
        self.assertIn("40/60", d["reason"])

    def test_negative_expectancy_is_muted(self):
        d = alert_gate.evaluate([2.0, -1.0, -1.0, -1.0] * 20)     # E = -0.25R
        self.assertFalse(d["allowed"])
        self.assertIn("expectancy", d["reason"])

    def test_small_edge_below_threshold_is_muted(self):
        d = alert_gate.evaluate([1.0, -1.0] * 30 + [0.5] * 2)     # E ~ +0.016R
        self.assertFalse(d["allowed"])

    def test_forward_edge_alerts(self):
        d = alert_gate.evaluate([2.0, -1.0, -1.0] * 10 + [2.0, -1.0] * 20)   # E = +0.36R, PF 1.71
        self.assertTrue(d["allowed"])
        self.assertEqual(d["evidence"]["resolved"], 70)


class GateTest(unittest.TestCase):
    def setUp(self):
        self.now = [0.0]
        self.calls = [0]

        def source():
            self.calls[0] += 1
            return {"good": [2.0, -1.0] * 40, "bad": [2.0, -1.0, -1.0, -1.0] * 20}
        self.gate = alert_gate.Gate(source, ttl=60, clock=lambda: self.now[0])

    def test_off_by_default_changes_nothing(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(alert_gate.MODE_ENV, None)
            self.assertTrue(self.gate.decide("bad")["allowed"])
            self.assertTrue(self.gate.decide("unknown")["allowed"])
        self.assertEqual(self.calls[0], 0)                        # no store read when off

    def test_evidence_mode(self):
        with mock.patch.dict(os.environ, {alert_gate.MODE_ENV: "evidence"}):
            self.assertTrue(self.gate.decide("good")["allowed"])
            self.assertFalse(self.gate.decide("bad")["allowed"])
            self.assertFalse(self.gate.decide("unknown")["allowed"])   # no record = no alert

    def test_cache_refreshes(self):
        with mock.patch.dict(os.environ, {alert_gate.MODE_ENV: "evidence"}):
            self.gate.decide("good"); self.gate.decide("bad")
            self.assertEqual(self.calls[0], 1)
            self.now[0] = 61
            self.gate.decide("good")
            self.assertEqual(self.calls[0], 2)

    def test_unreadable_store_fails_closed(self):
        def broken():
            raise OSError("store unavailable")
        gate = alert_gate.Gate(broken)
        with mock.patch.dict(os.environ, {alert_gate.MODE_ENV: "evidence"}):
            self.assertFalse(gate.decide("good")["allowed"])


class BankWiringTest(unittest.TestCase):
    def test_experimental_bank_strategy_needs_evidence_in_evidence_mode(self):
        spec = rules.BY_KEY["donchian"]
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(alert_gate.MODE_ENV, None)
            self.assertTrue(rules.alerting(spec))
        with mock.patch.dict(os.environ, {alert_gate.MODE_ENV: "evidence"}), \
                mock.patch.object(alert_gate.BANK, "records", return_value={}):
            self.assertFalse(rules.alerting(spec))
        with mock.patch.dict(os.environ, {alert_gate.MODE_ENV: "evidence"}), \
                mock.patch.object(alert_gate.BANK, "records", return_value={"donchian": [2.0, -1.0] * 40}):
            self.assertTrue(rules.alerting(spec))


if __name__ == "__main__":
    unittest.main()
