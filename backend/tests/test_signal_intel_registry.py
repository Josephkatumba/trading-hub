"""Edge-research Phase 2: hypothesis registry, dedupe index, Obsidian sync and the spread-floor cost model."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from signal_intel import costs, dedupe, obsidian, registry, validation as v


def _spec(**over):
    spec = {"id": "H-T1", "title": "Test momentum idea", "family": "C momentum", "concepts": ["momentum"],
            "mechanism": "flows are slow", "instruments": ["XAUUSD"], "rules": {"signal": "x"},
            "data": {"independent": "2021-2024"}, "pass_criteria": ["p < 0.05"], "max_configs": 2,
            "comparator": "random entries", "novelty": "new span"}
    spec.update(over)
    return spec


NO_MATCH = {"matches": []}
MATCH = {"matches": [{"ref": "edv1:tsmom"}]}


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.reg = registry.Registry(Path(self.tmp.name) / "h.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def test_hash_is_canonical(self):
        a = _spec()
        b = dict(reversed(list(a.items())))
        self.assertEqual(registry.spec_hash(a), registry.spec_hash(b))
        self.assertNotEqual(registry.spec_hash(a), registry.spec_hash(_spec(max_configs=3)))

    def test_full_lifecycle_append_only(self):
        spec = _spec()
        self.reg.queue(spec)
        self.reg.preregister(spec, MATCH, "new span")
        self.reg.start(spec)
        self.reg.verdict(spec, "REJECTED", "r.json", 2, "negative")
        st = self.reg.state("H-T1")
        self.assertEqual((st["status"], st["verdict"], st["configs_evaluated"]), ("verdict", "REJECTED", 2))
        self.assertEqual(len(self.reg.events()), 4)
        self.assertEqual(registry.total_configs(self.reg, prior=10), 12)

    def test_preregister_requires_fields_dedupe_and_novelty(self):
        with self.assertRaises(registry.RegistryError):
            self.reg.preregister(_spec(mechanism=""), NO_MATCH, "")
        with self.assertRaises(registry.RegistryError):
            self.reg.preregister(_spec(), None, "x")
        with self.assertRaises(registry.RegistryError):
            self.reg.preregister(_spec(), MATCH, "  ")
        self.reg.preregister(_spec(), NO_MATCH, "")          # no prior match: novelty optional

    def test_frozen_spec_cannot_change(self):
        spec = _spec()
        self.reg.preregister(spec, NO_MATCH, "")
        changed = _spec(rules={"signal": "y"})
        with self.assertRaises(registry.RegistryError):
            self.reg.start(changed)
        with self.assertRaises(registry.RegistryError):
            self.reg.preregister(changed, NO_MATCH, "")      # same id cannot be re-registered
        self.reg.preregister(_spec(id="H-T1b", supersedes="H-T1", rules={"signal": "y"}), NO_MATCH, "")

    def test_order_and_config_budget(self):
        spec = _spec()
        with self.assertRaises(registry.RegistryError):
            self.reg.start(spec)                              # not pre-registered
        self.reg.preregister(spec, NO_MATCH, "")
        with self.assertRaises(registry.RegistryError):
            self.reg.verdict(spec, "REJECTED", "r", 1, "x")   # not running
        self.reg.start(spec)
        with self.assertRaises(registry.RegistryError):
            self.reg.verdict(spec, "REJECTED", "r", 3, "x")   # more configs than allowed
        with self.assertRaises(registry.RegistryError):
            self.reg.verdict(spec, "GREAT", "r", 1, "x")

    def test_validated_needs_forward_evidence(self):
        spec = _spec()
        self.reg.preregister(spec, NO_MATCH, "")
        self.reg.start(spec)
        for forward in (None, {"trades": 500, "after_forward_start": True, "lower_bound": -0.01},
                        {"trades": 59, "after_forward_start": True, "lower_bound": 0.1},
                        {"trades": 100, "after_forward_start": False, "lower_bound": 0.1}):
            with self.assertRaises(registry.RegistryError):
                self.reg.verdict(spec, "VALIDATED", "r", 1, "x", forward)
        self.reg.verdict(spec, "PROMISING", "r", 1, "historical only")   # PROMISING needs no forward data
        self.assertEqual(self.reg.state("H-T1")["verdict"], "PROMISING")

    def test_withdraw(self):
        spec = _spec()
        with self.assertRaises(registry.RegistryError):
            self.reg.withdraw(spec, "dup")
        self.reg.queue(spec)
        with self.assertRaises(registry.RegistryError):
            self.reg.withdraw(spec, " ")
        self.reg.withdraw(spec, "duplicate of edv1:tsmom", ["edv1:tsmom"])
        self.assertEqual(self.reg.state("H-T1")["status"], "withdrawn")
        with self.assertRaises(registry.RegistryError):
            self.reg.preregister(spec, NO_MATCH, "")

    def test_repo_specs_are_valid(self):
        specs = registry.all_specs()
        ids = [s["id"] for s in specs]
        self.assertEqual(len(ids), len(set(ids)))
        for s in specs:
            if s["id"] in ("H-G1", "H-R1"):
                self.assertEqual(registry.validate_spec(s), [], s["id"])
                self.assertEqual(s["holm_family"], "phase3-2026-12")
        self.assertEqual(sum(registry.load_spec(i)["max_configs"] for i in ("H-G1", "H-R1")),
                         registry.load_spec("H-G1")["family_size"])


class DedupeTests(unittest.TestCase):
    def test_concepts(self):
        self.assertIn("momentum", dedupe.concepts("MACD momentum crosses"))
        self.assertIn("sweep", dedupe.concepts("stop_hunt_pdhl"))
        self.assertIn("breakout", dedupe.concepts("Donchian channel"))

    def test_report_respects_instruments_and_declared_concepts(self):
        index = [dedupe._entry("a:gold_mom", "x", "tsmom", ("XAUUSD",), "NO_EDGE", 10),
                 dedupe._entry("b:btc_mom", "x", "tsmom", ("BTCUSD",), "NO_EDGE", 5),
                 dedupe._entry("c:all_mom", "x", "macd momentum", dedupe.ALL, "REJECTED"),
                 dedupe._entry("d:gold_sweep", "x", "stop hunt", ("XAUUSD",), "NO_EDGE")]
        r = dedupe.report({"id": "H", "title": "compression released", "concepts": ["momentum"],
                           "instruments": ["XAUUSD"]}, index)
        refs = [m["ref"] for m in r["matches"]]
        self.assertEqual(refs[0], "a:gold_mom")               # instrument-specific ranks first
        self.assertIn("c:all_mom", refs)
        self.assertNotIn("b:btc_mom", refs)
        self.assertNotIn("d:gold_sweep", refs)
        self.assertEqual(r["concepts"], ["momentum"])         # declared concepts win over free text
        self.assertEqual(r["prior_trials_matched"], 11)

    def test_real_index_finds_known_duplicates(self):
        index = dedupe.build_index()
        refs = {e["ref"] for e in index}
        self.assertIn("edv1:tsmom", refs)
        self.assertIn("v3:C1_regime_conditional", refs)
        self.assertIn("edv2:H2_sweep_reversal", refs)
        r = dedupe.report(registry.load_spec("H-S1"), index)
        self.assertIn("edv2:H2_sweep_reversal", [m["ref"] for m in r["matches"]])
        r = dedupe.report(registry.load_spec("H-G2"), index)
        self.assertIn("v3:C1_regime_conditional", [m["ref"] for m in r["matches"]])

    def test_vault_search_returns_lines_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.md").write_text("intro\ngold momentum is a lead\nother\n", encoding="utf-8")
            hits = dedupe.search_vault(Path(tmp), ["momentum"])
            self.assertEqual(hits, [{"note": "a", "line": "gold momentum is a lead"}])


class ObsidianTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name) / "TradeDen Research"
        self.folder.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_folder_must_be_explicit(self):
        import os
        old = os.environ.pop(obsidian.ENV, None)
        try:
            with self.assertRaises(ValueError):
                obsidian.research_folder(None)
        finally:
            if old is not None:
                os.environ[obsidian.ENV] = old

    def test_upsert_preserves_manual_text_and_sets_updated(self):
        note = self.folder / "Research Hypotheses.md"
        note.write_text("---\ntype: research\nupdated: 2026-01-01\n---\n# Title\nmanual line\n", encoding="utf-8")
        self.assertEqual(obsidian.upsert_block(self.folder, "Research Hypotheses.md", "registry", "v1", today="2026-12-03"), "updated")
        self.assertEqual(obsidian.upsert_block(self.folder, "Research Hypotheses.md", "registry", "v2", today="2026-12-03"), "updated")
        self.assertEqual(obsidian.upsert_block(self.folder, "Research Hypotheses.md", "registry", "v2", today="2026-12-03"), "unchanged")
        text = note.read_text(encoding="utf-8")
        self.assertIn("manual line", text)
        self.assertIn("updated: 2026-12-03", text)
        self.assertEqual(text.count("tradeden:registry:start"), 1)
        self.assertIn("v2", text)
        self.assertNotIn("v1", text)

    def test_refuses_to_write_outside(self):
        with self.assertRaises(ValueError):
            obsidian.upsert_block(self.folder, "../escape.md", "x", "y")
        self.assertFalse((self.folder.parent / "escape.md").exists())

    def test_sync_creates_notes_and_tables(self):
        spec = _spec()
        state = {"id": "H-T1", "status": "preregistered", "hash": "ab" * 32}
        result = obsidian.sync(self.folder, [spec], {"H-T1": state}, {"H-T1": {"matches": [], "prior_trials_matched": 0}},
                               today="2026-12-03")
        note = self.folder / "Hypotheses" / "H-T1 Test momentum idea.md"
        self.assertEqual(result["Hypotheses/H-T1 Test momentum idea.md"], "created")
        body = note.read_text(encoding="utf-8")
        self.assertTrue(body.startswith("---\ntype: research"))
        self.assertIn("hypothesis_id: H-T1", body)
        self.assertIn("preregistered", body)
        table = (self.folder / "Research Hypotheses.md").read_text(encoding="utf-8")
        self.assertIn("| [[H-T1 Test momentum idea]] | C momentum | XAUUSD | preregistered |", table)
        header = next(line for line in table.splitlines() if line.startswith("| Hypothesis"))
        row = next(line for line in table.splitlines() if line.startswith("| [[H-T1"))
        self.assertEqual(header.count("|"), row.count("|"))      # columns line up
        # second sync changes nothing
        again = obsidian.sync(self.folder, [spec], {"H-T1": state}, {"H-T1": {"matches": [], "prior_trials_matched": 0}},
                              today="2026-12-03")
        self.assertTrue(all(r == "unchanged" for r in again.values()), again)


class CostTests(unittest.TestCase):
    class _Hist:
        symbol = "XAUUSD"
        meta = {"swap_mode": 0}

        def __init__(self):
            self.full = {"M15": [{"utc": 0, "open": 10, "high": 11, "low": 9, "close": 10, "spread": 0.0},
                                 {"utc": 900, "open": 10, "high": 11, "low": 9, "close": 10, "spread": 0.3}],
                         "M1": [{"utc": 0, "spread": 0.05}], "H1": ["untouched"]}
            self.m1_utc = [0]

    def test_floors_from_live_quotes(self):
        rows = [{"symbol": "XAUUSD", "spread": s} for s in (0.1,) * 15 + (0.2,) * 10] + [{"symbol": "BTCUSD", "spread": 5}]
        floors = costs.live_spread_floors(rows)
        self.assertEqual(floors, {"XAUUSD": 0.1})                # BTC has too few quotes

    def test_floored_history_and_entry(self):
        h = self._Hist()
        f = costs.floored_history(h, {"XAUUSD": 0.1})
        self.assertEqual([b["spread"] for b in f.full["M15"]], [0.1, 0.3])
        self.assertEqual(f.full["M1"][0]["spread"], 0.1)
        self.assertEqual(f.full["H1"], ["untouched"])
        self.assertEqual(h.full["M15"][0]["spread"], 0.0)         # the original is not mutated
        self.assertEqual(f.symbol, "XAUUSD")
        long = costs.floored_signal({"direction": "LONG", "index": 0, "entry": 10.0}, f)
        short = costs.floored_signal({"direction": "SHORT", "index": 0, "entry": 10.0}, f)
        self.assertAlmostEqual(long["entry"], 10.1)
        self.assertEqual(short["entry"], 10.0)
        self.assertIs(costs.floored_history(h, {}), h)

    def test_simulate_pays_more_with_floor(self):
        from research.simulate import simulate
        h = self._Hist()
        h.full["M15"] = [{"utc": k * 900, "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0, "spread": 0.0}
                         for k in range(5)] + [{"utc": 4500, "open": 100.0, "high": 103.0, "low": 99.9, "close": 102.0, "spread": 0.0}]
        h.full["M1"] = []
        h.m1_utc = []
        sig = {"direction": "LONG", "index": 1, "entry": 100.0, "stop_loss": 99.0, "take_profit": 102.0, "utc": 900}
        base = simulate(sig, h, financing=False)
        f = costs.floored_history(h, {"XAUUSD": 0.2})
        floored = simulate(costs.floored_signal(sig, f), f, financing=False)
        self.assertEqual(base["outcome"], "TP")
        self.assertLess(floored["r"], base["r"])


class ForwardCutoff(unittest.TestCase):
    def test_specs_reference_the_validation_cutoff(self):
        for i in ("H-G1", "H-R1"):
            self.assertIn("2026-10-19", registry.load_spec(i)["data"]["forward"])
        self.assertEqual(v.MIN_FORWARD_TRADES, 60)


if __name__ == "__main__":
    unittest.main()
