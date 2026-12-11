"""Fake-broker tests for the maintenance M1 refresh (no MT5 connection, no real cache writes)."""
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from .m1_history_refresh import refresh, compare_overlap, gaps, presample, forward, backup_config, terminal_data_dir, engine_state


def bars(times, price=1.0):
    return [{'utc': t, 'time': t, 'open': price, 'high': price + .1, 'low': price - .1, 'close': price, 'spread': .01, 'tick_volume': 1} for t in times]


class M1RefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tradeden_m1_test_')
        self.old = Path(self.tmp.name) / 'old'
        self.old.mkdir()
        meta = {'broker_symbol': 'USTEC', 'tick_size': .01, 'point': .01}
        (self.old / 'manifest.json').write_text(json.dumps({'basis': 'x', 'start': 's', 'end': 'e', 'symbols': {'NAS100': {'meta': meta}}}))
        for tf in ('M15', 'H1', 'H4', 'D1'):
            with gzip.open(self.old / f'NAS100_{tf}.json.gz', 'wt') as f:
                json.dump(bars([0, 900]), f)
        with gzip.open(self.old / 'NAS100_M1.json.gz', 'wt') as f:
            json.dump(bars([600, 660, 720]), f)

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_cache_only_broker_bars_gaps_reported_old_untouched(self):
        calls = []

        def download(mt5, broker, tf, start, end):
            calls.append((broker, tf))
            return bars([0, 60, 120, 600, 660, 720])  # broker gap 180..540 must stay a gap

        before = {p.name: p.read_bytes() for p in self.old.iterdir()}
        out = Path(self.tmp.name) / 'new'
        report = refresh(None, download, ['NAS100'], datetime(2024, 10, 15, tzinfo=timezone.utc), datetime(2026, 10, 20, tzinfo=timezone.utc), out, self.old)
        self.assertEqual(calls, [('USTEC', 'M1')])
        self.assertEqual(report['NAS100']['bars'], 6)
        self.assertEqual(report['NAS100']['gaps_reported_not_filled'], 1)
        self.assertEqual((report['NAS100']['overlap_minutes'], report['NAS100']['differing_minutes']), (3, 0))
        with gzip.open(out / 'NAS100_M1.json.gz', 'rt') as f:
            self.assertEqual([b['utc'] for b in json.load(f)], [0, 60, 120, 600, 660, 720])
        self.assertEqual((out / 'NAS100_H1.json.gz').read_bytes(), before['NAS100_H1.json.gz'])
        self.assertEqual({p.name: p.read_bytes() for p in self.old.iterdir()}, before)
        with self.assertRaises(FileExistsError):  # never overwrites an existing output cache
            refresh(None, download, ['NAS100'], datetime(2024, 10, 15, tzinfo=timezone.utc), datetime(2026, 10, 20, tzinfo=timezone.utc), out, self.old)

    def test_presample_never_overlaps_the_research_window(self):
        end = datetime(2024, 8, 14, tzinfo=timezone.utc)
        inside, after = end.timestamp() - 3600, end.timestamp() + 900
        report = presample(None, lambda m, b, tf, s0, e0: bars([inside, after]), ['NAS100'], datetime(2022, 1, 1, tzinfo=timezone.utc), end,
                           Path(self.tmp.name) / 'pre', self.old, timeframes=('M15', 'H1'))
        with gzip.open(Path(self.tmp.name) / 'pre' / 'NAS100_M15.json.gz', 'rt') as f:
            self.assertEqual([b['utc'] for b in json.load(f)], [inside])
        self.assertEqual(report['NAS100']['M15']['bars'], 1)

    def test_forward_all_timeframes_overlap_checked_old_untouched(self):
        start = datetime(1970, 1, 1, 0, 10, tzinfo=timezone.utc)          # utc 600
        calls = []

        def download(mt5, broker, tf, s0, e0):
            calls.append(tf)
            if tf == 'M1':
                return bars([0, 600, 660, 720, 780, 840])                 # 0 is before the start: dropped
            return bars([0, 900, 1800, 2700])

        before = {p.name: p.read_bytes() for p in self.old.iterdir()}
        out = Path(self.tmp.name) / 'fwd'
        meta = {'broker_symbol': 'USTEC', 'point': .01, 'swap_long': -1.0}
        report = forward(None, download, ['NAS100'], start, datetime(1970, 1, 2, tzinfo=timezone.utc), out, self.old,
                         meta_fn=lambda mt5, broker: meta)
        self.assertEqual(sorted(calls), sorted(['M15', 'H1', 'H4', 'D1', 'M1']))
        m1 = report['NAS100']['M1']
        self.assertEqual((m1['bars'], m1['overlap_bars'], m1['differing_bars'], m1['bars_after_old_cache']), (5, 3, 0, 2))
        m15 = report['NAS100']['M15']
        self.assertEqual((m15['bars'], m15['overlap_bars'], m15['bars_after_old_cache']), (3, 1, 2))
        self.assertEqual(m15['gaps_reported_not_filled'], 0)
        with gzip.open(out / 'NAS100_M1.json.gz', 'rt') as f:
            self.assertEqual([b['utc'] for b in json.load(f)], [600, 660, 720, 780, 840])
        manifest = json.loads((out / 'manifest.json').read_text())
        self.assertEqual(manifest['symbols']['NAS100']['meta'], meta)       # fresh broker spec
        self.assertIn('forward', manifest)
        self.assertEqual({p.name: p.read_bytes() for p in self.old.iterdir()}, before)
        with self.assertRaises(FileExistsError):
            forward(None, download, ['NAS100'], start, datetime(1970, 1, 2, tzinfo=timezone.utc), out, self.old)

    def test_forward_reports_revised_bars(self):
        def download(mt5, broker, tf, s0, e0):
            return bars([600, 660], price=2.0) if tf == 'M1' else bars([900], price=2.0)
        report = forward(None, download, ['NAS100'], datetime(1970, 1, 1, tzinfo=timezone.utc),
                         datetime(1970, 1, 2, tzinfo=timezone.utc), Path(self.tmp.name) / 'fwd2', self.old)
        self.assertEqual(report['NAS100']['M1']['differing_bars'], 2)
        self.assertEqual(report['NAS100']['M15']['differing_bars'], 1)

    def test_config_backup_and_terminal_lookup(self):
        roaming = Path(self.tmp.name) / 'Roaming'
        ic = roaming / 'MetaQuotes' / 'Terminal' / 'AAA'
        other = roaming / 'MetaQuotes' / 'Terminal' / 'BBB'
        for d, origin in ((ic, r'C:\Program Files\MetaTrader 5 IC Markets Global'), (other, r'C:\Program Files\MetaTrader 5 EXNESS')):
            (d / 'config').mkdir(parents=True)
            (d / 'origin.txt').write_bytes(origin.encode('utf-16'))
        (ic / 'config' / 'common.ini').write_bytes('[Charts]\nMaxBars=100000\n'.encode('utf-16'))
        found = terminal_data_dir(r'C:\Program Files\MetaTrader 5 IC Markets Global\terminal64.exe', roaming)
        self.assertEqual(found, ic)
        self.assertIsNone(terminal_data_dir(r'C:\Nowhere\terminal64.exe', roaming))
        before = (ic / 'config' / 'common.ini').read_bytes()
        dest = backup_config(ic, Path(self.tmp.name) / 'backup', stamp='T1')
        self.assertEqual((dest / 'config' / 'common.ini').read_bytes(), before)
        manifest = json.loads((dest / 'BACKUP_MANIFEST.json').read_text())
        self.assertIn('config\\common.ini' if '\\' in next(iter(manifest['files'])) else 'config/common.ini', manifest['files'])
        self.assertEqual((ic / 'config' / 'common.ini').read_bytes(), before)    # source untouched
        with self.assertRaises(FileExistsError):
            backup_config(ic, Path(self.tmp.name) / 'backup', stamp='T1')

    def test_engine_guard_fails_closed(self):
        ctl = Path(self.tmp.name) / 'control.json'
        down = lambda *a: (_ for _ in ()).throw(OSError('refused'))
        nofetch = lambda u: (_ for _ in ()).throw(OSError('no answer'))
        ctl.write_text(json.dumps({'state': 'STOPPED'}))
        self.assertFalse(engine_state(control_file=ctl, connect=down, fetch=nofetch)['running'])
        # a RUNNING intent alone blocks, even if the port and URLs look dead (the 2026-12-03 failure mode)
        ctl.write_text(json.dumps({'state': 'RUNNING'}))
        self.assertTrue(engine_state(control_file=ctl, connect=down, fetch=nofetch)['running'])
        ctl.write_text(json.dumps({'state': 'PAUSED'}))
        self.assertTrue(engine_state(control_file=ctl, connect=down, fetch=nofetch)['running'])
        ctl.write_text('{corrupt')
        self.assertTrue(engine_state(control_file=ctl, connect=down, fetch=nofetch)['running'])
        ctl.write_text(json.dumps({'state': 'STOPPED'}))
        self.assertTrue(engine_state(control_file=ctl, connect=lambda h, p: True, fetch=nofetch)['running'])
        self.assertTrue(engine_state(control_file=ctl, connect=down, fetch=lambda u: True)['running'])
        self.assertFalse(engine_state(control_file=Path(self.tmp.name) / 'missing.json', connect=down, fetch=nofetch)['running'])

    def test_overlap_revision_detected(self):
        self.assertEqual(compare_overlap(bars([60]), bars([60], price=2.0))['differing_minutes'], 1)
        self.assertEqual(gaps(bars([0, 60, 180])), 1)


if __name__ == '__main__':
    unittest.main()
