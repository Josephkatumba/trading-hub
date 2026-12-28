"""Sealed-data guard and structure-only audit for the refreshed caches."""
from __future__ import annotations

import gzip
import json
import re
import tempfile
import unittest
from pathlib import Path

from signal_intel import data_quality, registry, sealed

BACKEND = Path(__file__).resolve().parents[1]


def _cache(folder: Path, symbols=("BTCUSD", "ETHUSD", "NAS100")) -> None:
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({"symbols": {s: {"meta": {}} for s in symbols}}), encoding="utf-8")
    bars = [{"utc": 1641024000.0 + 900 * k, "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "spread": 0.0}
            for k in range(10)]
    for s in symbols:
        with gzip.open(folder / f"{s}_M15.json.gz", "wt", encoding="utf-8") as f:
            json.dump(bars, f)


def _spec(**over):
    spec = {"id": "H-T9", "title": "crypto test", "family": "F", "mechanism": "m", "instruments": ["BTCUSD"],
            "rules": {"x": "y"}, "data": {"independent": "presample", "sealed": ["presample-2022"]},
            "pass_criteria": ["p"], "max_configs": 1, "comparator": "c", "holm_family": "phase4-crypto"}
    spec.update(over)
    return spec


class SealedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.folder = root / "bars_presample_X"
        _cache(self.folder)
        self.reg = registry.Registry(root / "h.jsonl")
        self.store = sealed.SealedStore(root / "sealed.jsonl", self.reg)
        self.store.seal("presample-2022", self.folder)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, spec):
        self.reg.preregister(spec, {"matches": []}, "")
        self.reg.start(spec)

    def test_seal_records_groups_and_refuses_twice(self):
        info = self.store.dataset("presample-2022")
        self.assertEqual(info["groups"], ["crypto", "indices"])
        with self.assertRaises(sealed.SealError):
            self.store.seal("presample-2022", self.folder)

    def test_open_requires_running_declared_hypothesis(self):
        spec = _spec()
        with self.assertRaises(sealed.SealError):                # not registered
            self.store.open_bars("presample-2022", "BTCUSD", "M15", spec)
        self.reg.preregister(spec, {"matches": []}, "")
        with self.assertRaises(sealed.SealError):                # pre-registered but not running
            self.store.open_bars("presample-2022", "BTCUSD", "M15", spec)
        self.reg.start(spec)
        bars = self.store.open_bars("presample-2022", "BTCUSD", "M15", spec)
        self.assertEqual(len(bars), 10)
        opens = [e for e in self.store.events() if e["event"] == "open"]
        self.assertEqual((opens[0]["hypothesis"], opens[0]["family"], opens[0]["group"]), ("H-T9", "phase4-crypto", "crypto"))

    def test_undeclared_or_changed_spec_refused(self):
        spec = _spec(id="H-T8", data={"independent": "x"})
        self._run(spec)
        with self.assertRaises(sealed.SealError):
            self.store.open_bars("presample-2022", "BTCUSD", "M15", spec)
        spec2 = _spec(id="H-T7")
        self._run(spec2)
        with self.assertRaises(sealed.SealError):
            self.store.open_bars("presample-2022", "BTCUSD", "M15", {**spec2, "max_configs": 9})

    def test_group_budget_one_family(self):
        a = _spec(id="H-A")
        b = _spec(id="H-B", holm_family="phase5-other")
        c = _spec(id="H-C")                                      # same family as H-A: allowed
        for s in (a, b, c):
            self._run(s)
        self.store.open_bars("presample-2022", "BTCUSD", "M15", a)
        self.store.open_bars("presample-2022", "ETHUSD", "M15", c)
        with self.assertRaises(sealed.SealError):
            self.store.open_bars("presample-2022", "BTCUSD", "M15", b)
        self.store.open_bars("presample-2022", "NAS100", "M15", b)   # another group is still unspent

    def test_tampered_manifest_and_unknown_symbol(self):
        spec = _spec()
        self._run(spec)
        with self.assertRaises(sealed.SealError):
            self.store.open_bars("presample-2022", "XAUUSD", "M15", spec)   # metals not in this dataset
        (self.folder / "manifest.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(sealed.SealError):
            self.store.open_bars("presample-2022", "BTCUSD", "M15", spec)

    def test_structure_audit_has_no_performance_fields(self):
        audit = self.store.structure_audit("presample-2022", now_utc=1700000000.0)
        for symbol, tfs in audit.items():
            for tf, fields in tfs.items():
                self.assertLessEqual(set(fields), data_quality.STRUCTURE_FIELDS, (symbol, tf))
        self.assertEqual(audit["BTCUSD"]["M15"]["bars"], 10)
        self.assertEqual([e["event"] for e in self.store.events()][-1], "structure_audit")


class SealCliTests(unittest.TestCase):
    def test_seal_and_structure_audit_commands(self):
        import contextlib, io
        from unittest import mock
        from signal_intel import research_cli
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            folder = root / "fetched"
            _cache(folder)
            reg = registry.Registry(root / "h.jsonl")
            path = root / "sealed.jsonl"
            real = sealed.SealedStore
            with mock.patch.object(research_cli.registry, "Registry", lambda: reg), \
                 mock.patch.object(sealed, "SealedStore", lambda registry=None: real(path, registry)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(research_cli.main(["seal", "presample-test", "--folder", str(folder)]), 0)
                    self.assertEqual(research_cli.main(["seal-audit", "presample-test"]), 0)
                self.assertIn("sealed presample-test", out.getvalue())
                with self.assertRaises(sealed.SealError):
                    research_cli.main(["seal", "presample-test", "--folder", str(folder)])
            self.assertEqual([e["event"] for e in real(path, reg).events()], ["seal", "structure_audit"])


class NoDirectPresampleAccess(unittest.TestCase):
    def test_research_code_never_names_presample_folders(self):
        allowed = {"signal_intel/sealed.py"}
        pattern = re.compile(r"bars_presample")
        offenders = []
        for path in list((BACKEND / "research").rglob("*.py")) + list((BACKEND / "signal_intel").rglob("*.py")):
            rel = path.relative_to(BACKEND).as_posix()
            if rel not in allowed and pattern.search(path.read_text(encoding="utf-8", errors="replace")):
                offenders.append(rel)
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
