"""Autonomous governance: evidence-only promotion, revocation, suspension, owner holds, audit + report,
and the publication safety layer (emergency stop, Telegram verification, send guard, data quality)."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from publication import governance, paper, safety, stages, store, telegram_channel

NOW = datetime(2026, 12, 11, 19, 30, tzinfo=timezone.utc)      # 22:30 EAT
HIST = {"performance": {"all_periods": {"trades": 500, "expectancy_r": 0.1}, "development": {"expectancy_r": 0.1},
                        "test": {"trades": 80, "expectancy_r": 0.08}},
        "evidence": {"tier": "VALIDATED", "checks": {"walk_forward": {"pass": True}}}}
IND_OK = {"verdict": "PROMISING", "expectancy_r": 0.21, "trades": 140, "source": "H-test"}


def fwd(rs):
    from publication import performance
    m = performance.metrics(rs)
    return {"resolved": m["signals"], "expectancy_r": m["expectancy_r"], "profit_factor": m["profit_factor"],
            "max_drawdown_r": m["max_drawdown_r"], "ci95": m["ci95"], "monte_carlo": performance.monte_carlo(rs),
            **paper.robustness(rs),
            **paper.regime_robustness([("TRENDING" if i % 2 else "RANGING", r) for i, r in enumerate(rs)])}


GOOD = [1.6, -1.0, 1.4, 0.9, -1.0, 1.5, 1.2, -1.0, 1.3, 0.8] * 7        # 70 signals, clearly positive
BAD = [-1.0, -1.0, 0.5, -1.0, -0.8, 0.4] * 6                            # 36 signals, clearly negative


class Env(unittest.TestCase):
    def setUp(self):
        self._d = tempfile.TemporaryDirectory()
        self.root = Path(self._d.name)
        self._env = mock.patch.dict(os.environ, {"TRADING_HUB_DATA_DIR": str(self.root)})
        self._env.start()
        for k in ("TRADEDEN_PUBLICATION_EMERGENCY_STOP", "TRADEDEN_COMMUNITY_TELEGRAM_MODE", "TRADEDEN_COMMUNITY_CHAT_ID",
                  "TRADEDEN_AUTONOMOUS_PROMOTION", "TRADEDEN_PUBLICATION_ENABLED"):
            os.environ.pop(k, None)
        self.sp = self.root / "stages.jsonl"
        self.gp = self.root / "gov.jsonl"

    def tearDown(self):
        self._env.stop()
        self._d.cleanup()

    def stage(self, name, to):
        store.append(self.sp, {"record_type": "strategy_stage", "strategy": name, "from": "RESEARCH", "to": to, "by": "t",
                               "reason": "t", "evidence": {}, "at": "2026-11-01T00:00:00+00:00"})

    def run_gov(self, forward, independent=None, dry_run=False):
        return governance.run(NOW, dry_run=dry_run, stage_path=self.sp, out_path=self.gp, hist={"s": HIST, "bollinger_reversion": HIST},
                              independent=independent if independent is not None else {"s": IND_OK, "bollinger_reversion": IND_OK},
                              forward=lambda n: forward.get(n, {"resolved": 0}))


class GovernanceTests(Env):
    def test_promotes_one_step_per_run_only_on_full_evidence(self):
        self.stage("s", "VALIDATION")
        r = self.run_gov({"s": fwd(GOOD)})
        row = r["rows"][0]
        self.assertEqual((row["action"], row["from"], row["to"]), ("promoted", "VALIDATION", "PRODUCTION"), row["failed"])
        self.assertEqual(stages.stage_of("s", self.sp), "PRODUCTION")
        last = stages.current(self.sp)["s"]
        self.assertEqual(last["by"], "governance")
        audit = store.read(self.gp)[-1]
        for k in ("strategy", "from", "to", "qualifying_signals", "historical", "forward", "independent", "at", "passed"):
            self.assertIn(k, audit)
        self.assertIsNotNone(audit["forward"]["p_one_sided"])

    def test_rejects_with_reasons_when_sample_too_small(self):
        self.stage("s", "VALIDATION")
        row = self.run_gov({"s": fwd(GOOD[:40])})["rows"][0]
        self.assertEqual(row["action"], "rejected")
        self.assertTrue(any(">= 60" in f for f in row["failed"]))
        self.assertEqual(stages.stage_of("s", self.sp), "VALIDATION")

    def test_rejected_independent_blocks_production(self):
        self.stage("s", "VALIDATION")
        row = self.run_gov({"s": fwd(GOOD)}, independent={"s": {"verdict": "REJECTED", "expectancy_r": -0.1}})["rows"][0]
        self.assertEqual(row["action"], "rejected")

    def test_owner_hold_never_promoted(self):
        self.stage("bollinger_reversion", "VALIDATION")
        row = self.run_gov({"bollinger_reversion": fwd(GOOD)})["rows"][0]
        self.assertEqual(row["action"], "held")
        self.assertEqual(stages.stage_of("bollinger_reversion", self.sp), "VALIDATION")

    def test_production_revoked_on_deterioration(self):
        self.stage("s", "PRODUCTION")
        row = self.run_gov({"s": fwd(GOOD + [-1.0] * 25)})["rows"][0]
        self.assertEqual((row["action"], row["to"]), ("demoted", "VALIDATION"))
        self.assertTrue(any("deterioration" in f for f in row["failed"]))
        self.assertEqual(stages.stage_of("s", self.sp), "VALIDATION")

    def test_paper_strategy_suspended_when_significantly_negative(self):
        self.stage("s", "PAPER_TESTING")
        row = self.run_gov({"s": fwd(BAD)})["rows"][0]
        self.assertEqual(row["action"], "suspended")
        self.assertEqual(stages.stage_of("s", self.sp), "SUSPENDED")
        self.assertEqual(self.run_gov({"s": fwd(GOOD)})["rows"][0]["action"], "held")   # never auto-reactivated

    def test_dry_run_changes_nothing(self):
        self.stage("s", "VALIDATION")
        self.assertEqual(self.run_gov({"s": fwd(GOOD)}, dry_run=True)["rows"][0]["action"], "promoted")
        self.assertEqual(stages.stage_of("s", self.sp), "VALIDATION")
        self.assertEqual(store.read(self.gp), [])

    def test_autonomy_switch_off_holds(self):
        self.stage("s", "VALIDATION")
        with mock.patch.dict(os.environ, {"TRADEDEN_AUTONOMOUS_PROMOTION": "0"}):
            self.assertEqual(self.run_gov({"s": fwd(GOOD)})["rows"][0]["action"], "held")

    def test_daily_report_lists_changes(self):
        self.stage("s", "VALIDATION")
        self.stage("bollinger_reversion", "VALIDATION")
        self.run_gov({"s": fwd(GOOD), "bollinger_reversion": fwd(GOOD)})
        rep = governance.report("2026-12-11", path=self.gp, stage_path=self.sp, write=False)
        self.assertEqual([r["strategy"] for r in rep["promoted"]], ["s"])
        self.assertEqual([r["strategy"] for r in rep["held"]], ["bollinger_reversion"])
        self.assertIn("Approved and promoted (1)", governance.markdown(rep))

    def test_due_once_per_day_after_2230_eat(self):
        self.assertFalse(governance._due(NOW - timedelta(minutes=1), None))
        self.assertTrue(governance._due(NOW, None))
        self.assertFalse(governance._due(NOW, "2026-12-11"))


class Fake:
    def __init__(self, status="administrator", can_post=True, kind="channel"):
        self.sent = []
        self.status, self.can_post, self.kind = status, can_post, kind

    def call(self, method, payload):
        if method == "getMe":
            return {"id": 7, "is_bot": True, "username": "tradeden_bot"}
        if method == "getChatMember":
            return {"status": self.status, "can_post_messages": self.can_post}
        raise AssertionError(method)

    def get_chat(self, chat):
        return {"type": self.kind, "title": "TradeDen"}

    def send(self, chat, text):
        self.sent.append(text)
        return {"message_id": 42}

    def close(self):
        pass


class SafetyTests(Env):
    def test_emergency_stop_switch_and_env(self):
        self.assertFalse(safety.emergency_stop()["active"])
        safety.set_emergency_stop(True, "t", "drill")
        self.assertTrue(safety.emergency_stop()["active"])
        safety.set_emergency_stop(False, "t")
        self.assertFalse(safety.emergency_stop()["active"])
        with mock.patch.dict(os.environ, {"TRADEDEN_PUBLICATION_EMERGENCY_STOP": "1"}):
            self.assertTrue(safety.emergency_stop()["active"])

    def test_verification_requires_rights_and_test_message(self):
        env = {"TRADEDEN_COMMUNITY_CHAT_ID": "-1001234567890", "TRADEDEN_COMMUNITY_BOT_TOKEN": "123:abc"}
        with mock.patch.dict(os.environ, env):
            self.assertFalse(safety.verify_telegram(False, "t", Fake())["ok"])           # no test message yet
            self.assertFalse(safety.telegram_verified())
            self.assertFalse(safety.verify_telegram(True, "t", Fake(can_post=False))["ok"])
            f = Fake()
            rec = safety.verify_telegram(True, "t", f)
            self.assertTrue(rec["ok"])
            self.assertEqual(len(f.sent), 1)
            self.assertNotIn("123:abc", str(rec))
            self.assertTrue(safety.telegram_verified())
            from publication.config import telegram_mode
            self.assertEqual(telegram_mode(), "production")                                # auto mode, verified
        with mock.patch.dict(os.environ, {**env, "TRADEDEN_COMMUNITY_CHAT_ID": "-100999"}):
            self.assertFalse(safety.telegram_verified())                                   # destination changed
        from publication.config import telegram_mode
        self.assertEqual(telegram_mode(), "dry_run")

    def test_send_guard_only_production_signals(self):
        sigs = {"a": {"scope": "community", "stage_at_publication": "PRODUCTION", "strategy": "s"},
                "b": {"scope": "paper", "stage_at_publication": "VALIDATION", "strategy": "s"}}
        prod = {"s": {"to": "PRODUCTION"}}
        self.assertTrue(safety.may_send({"kind": "signal", "signal_id": "a"}, sigs, prod)[0])
        self.assertFalse(safety.may_send({"kind": "signal", "signal_id": "b"}, sigs, prod)[0])
        self.assertFalse(safety.may_send({"kind": "signal", "signal_id": "a"}, sigs, {"s": {"to": "VALIDATION"}})[0])
        self.assertTrue(safety.may_send({"kind": "update", "signal_id": "a"}, sigs, {"s": {"to": "SUSPENDED"}})[0])
        self.assertFalse(safety.may_send({"kind": "summary_daily"}, sigs, {"s": {"to": "VALIDATION"}})[0])

    def test_emergency_stop_halts_delivery(self):
        telegram_channel.enqueue("k1", "test", "hello")
        safety.set_emergency_stop(True, "t", "drill")
        c = telegram_channel.deliver(lambda: Fake(), mode="test", sleep=lambda s: None)
        self.assertEqual((c["halted"], c["sent"]), (1, 0))
        self.assertEqual(telegram_channel.outbox()["k1"]["status"], "queued")

    def test_production_delivery_blocks_non_production_signal(self):
        telegram_channel.enqueue("signal:zz", "signal", "x", "zz")
        with mock.patch.dict(os.environ, {"TRADEDEN_COMMUNITY_CHAT_ID": "-100123"}):
            c = telegram_channel.deliver(lambda: Fake(), mode="production", sleep=lambda s: None)
        self.assertEqual((c["blocked"], c["sent"]), (1, 0))

    def test_data_quality(self):
        rows = [{"at": NOW.isoformat(), "vetoes": ["stale quote"]}] * 15 + [{"at": NOW.isoformat(), "vetoes": []}] * 10
        self.assertFalse(safety.data_quality(rows, NOW)["ok"])
        self.assertTrue(safety.data_quality(rows[10:], NOW)["ok"])

    def test_permission_only_verification_posts_nothing(self):
        env = {"TRADEDEN_COMMUNITY_CHAT_ID": "-1001234567890", "TRADEDEN_COMMUNITY_BOT_TOKEN": "123:abc"}
        from publication.config import telegram_mode
        with mock.patch.dict(os.environ, env):
            f = Fake(can_post=False)
            self.assertFalse(safety.verify_telegram(False, "t", f, permissions_only=True)["ok"])   # rights still required
            for bad in (Fake(status="member"), Fake(kind="private")):
                self.assertFalse(safety.verify_telegram(False, "t", bad, permissions_only=True)["ok"])
            f = Fake()
            rec = safety.verify_telegram(True, "t", f, permissions_only=True)   # --send-test is overridden
            self.assertTrue(rec["ok"])
            self.assertEqual((f.sent, rec["method"]), ([], "permissions_only"))
            self.assertTrue(safety.telegram_verified())
            self.assertEqual(telegram_mode(), "production")
        self.assertEqual(telegram_mode(), "dry_run")                       # no community chat: never production

    def test_status_not_armed_without_production_and_verification(self):
        st = safety.status(decisions=[], stage_path=self.sp)
        self.assertFalse(st["armed"])
        self.assertTrue(any("PRODUCTION" in r for r in st["reasons"]))
        self.assertTrue(any("not configured or not verified" in r for r in st["reasons"]))

    def test_regime_robustness_stats(self):
        r = paper.regime_robustness([("TRENDING", 1.0)] * 20 + [("RANGING", -0.5)] * 16 + [("BREAKOUT", 2.0)] * 3
                                    + [(None, 5.0)] * 10 + [("UNKNOWN", 5.0)] * 10)
        self.assertEqual(r["regimes_measured"], 2)                 # BREAKOUT has too few; unlabelled ignored
        self.assertEqual(r["regimes_negative"], ["RANGING"])
        self.assertEqual(r["regimes"]["BREAKOUT"]["n"], 3)

    def test_production_revoked_when_a_regime_turns_negative(self):
        f = {**fwd(GOOD), "regimes_negative": ["RANGING"]}
        self.assertTrue(any("regime robustness lost" in x for x in governance.revocation_reasons("s", f, IND_OK)))
        self.assertFalse(any("regime" in x for x in governance.revocation_reasons("s", fwd(GOOD), IND_OK)))

    def test_robustness_stats(self):
        r = paper.robustness(GOOD)
        self.assertLess(r["p_one_sided"], 0.05)
        self.assertEqual(r["thirds_positive"], 3)
        self.assertGreater(r["recent_expectancy_r"], 0)


if __name__ == "__main__":
    unittest.main()
