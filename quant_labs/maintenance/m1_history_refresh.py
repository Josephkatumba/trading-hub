"""Maintenance-window M1 history retrieval into a NEW research cache and dataset.

Run only inside an approved maintenance window (see docs/M1_MAINTENANCE_RUNBOOK.md):
TradeDen stopped, MT5 "Max bars in chart" raised and the terminal restarted.

Safety:
  * refuses while the TradeDen engine answers on 127.0.0.1:8000 (no competing session);
  * refuses unless terminal_info().maxbars >= --min-maxbars (default 1,000,000);
  * downloads broker M1 bars only, through backend/research/history.download (verified time
    normalisation; bars that cannot be normalised are dropped, never guessed);
  * never fills gaps; reports them;
  * writes a new cache folder; M15/H1/H4/D1 files are copied byte-for-byte from the existing
    cache; the existing cache, shared dataset and control-plane settings are not modified;
  * checks that every minute present in both the old and new M1 series is identical;
  * snapshots the new cache as a new content-addressed dataset and prints its ID.
Adopting the new dataset for evaluation is a separate owner decision.

Added 2026-12-21 (owner approval to open the sealed presample for H-B1/H-B2):
  * --presample-only with --presample-timeframes (e.g. H1): fetch only the presample, only those timeframes.
    H-B1/H-B2 are pre-registered on H1 bars (H4/D1 resampled from H1), and 2022 H1 history is within the
    terminal's default max bars, so no M1 refresh and no MaxBars change are needed. The engine must still
    be stopped (same fail-closed guard). Coverage is reported per symbol (first/last bar, gaps).

Added 2026-12-03 (edge research data refresh, docs/DATA_REFRESH_PLAN.md):
  * --forward-start: every timeframe from that date to now into a NEW bars_forward_<UTC> cache, with the
    broker's current symbol/swap spec; bars that overlap the old cache must be identical (reported);
  * --backup-config: copy the IC Markets terminal's config folder to
    %LOCALAPPDATA%\\TradeDen\\mt5_config_backup\\<UTC>\\ with a SHA-256 manifest. It only READS the
    terminal folder, so it may run while the engine runs (step 2 of the plan).
"""
import argparse
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import shutil
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
OLD_CACHE = ROOT / 'backend/data/research/bars'
TERMINAL = r'C:\Program Files\MetaTrader 5 IC Markets Global\terminal64.exe'


CONTROL_FILE = ROOT / 'backend/data/ops/control.json'
ENGINE_URLS = ('http://127.0.0.1:8000/api/ready', 'http://127.0.0.1:8000/api/health')


def engine_state(urls=ENGINE_URLS, host='127.0.0.1', port=8000, control_file=None, connect=None, fetch=None):
    """Fail-closed check that the engine is really down. `running` is True if ANY of these holds:
    the engine port accepts a connection, a fast health URL answers, or the owner control intent
    (backend/data/ops/control.json, or TRADEDEN_CONTROL_FILE) is anything but STOPPED.
    (2026-12-03: the earlier probe of /api/quant-labs/live timed out on a RUNNING engine and reported
    it as stopped, so it is no longer used.)"""
    import os
    import socket
    reasons = []

    def _connect(h, p):
        with socket.create_connection((h, p), timeout=2):
            return True

    def _fetch(u):
        urllib.request.urlopen(u, timeout=5)
        return True

    try:
        if (connect or _connect)(host, port):
            reasons.append(f'port {port} accepts connections')
    except OSError:
        pass
    for url in urls:
        try:
            if (fetch or _fetch)(url):
                reasons.append(f'{url} answers')
        except Exception:
            pass
    path = Path(control_file or os.environ.get('TRADEDEN_CONTROL_FILE') or CONTROL_FILE)
    try:
        state = json.loads(path.read_text(encoding='utf-8')).get('state')
    except FileNotFoundError:
        state = None
    except Exception:
        state = 'UNREADABLE'
    if state not in (None, 'STOPPED'):
        reasons.append(f'owner control state is {state} (STOPPED required)')
    return {'running': bool(reasons), 'reasons': reasons, 'control_state': state}


def engine_running():
    return engine_state()['running']


def load(path):
    with gzip.open(path, 'rt', encoding='utf-8') as f:
        return json.load(f)


def compare_overlap(old, new):
    """Minutes present in both series must be identical (no silent revisions)."""
    old_by = {b['utc']: b for b in old}
    keys = ('open', 'high', 'low', 'close', 'spread')
    overlap = differ = 0
    for b in new:
        o = old_by.get(b['utc'])
        if o is not None:
            overlap += 1
            differ += any(abs(o[k] - b[k]) > 1e-12 for k in keys)
    return {'overlap_minutes': overlap, 'differing_minutes': differ}


def gaps(bars, step=60):
    return sum(1 for a, b in zip(bars, bars[1:]) if b['utc'] - a['utc'] != step)


def refresh(mt5, download, symbols, start, end, out_dir, old_cache=OLD_CACHE):
    """Core procedure with injectable mt5/download (tested with fakes)."""
    out_dir.mkdir(parents=True, exist_ok=False)
    old_manifest = json.loads((old_cache / 'manifest.json').read_text(encoding='utf-8'))
    manifest = {**old_manifest, 'end': end.isoformat(), 'symbols': {}, 'm1_extension': {'requested_start': start.isoformat(), 'at': datetime.now(timezone.utc).isoformat()}}
    report = {}
    for symbol in symbols:
        entry = dict(old_manifest['symbols'][symbol])
        for tf in ('M15', 'H1', 'H4', 'D1'):
            shutil.copy2(old_cache / f'{symbol}_{tf}.json.gz', out_dir / f'{symbol}_{tf}.json.gz')
        bars = download(mt5, entry['meta']['broker_symbol'], 'M1', start, end)
        old = load(old_cache / f'{symbol}_M1.json.gz') if (old_cache / f'{symbol}_M1.json.gz').exists() else []
        with gzip.open(out_dir / f'{symbol}_M1.json.gz', 'wt', encoding='utf-8') as f:
            json.dump(bars, f, separators=(',', ':'))
        entry['M1'] = {'bars': len(bars), 'first': datetime.fromtimestamp(bars[0]['utc'], timezone.utc).isoformat() if bars else None,
                       'last': datetime.fromtimestamp(bars[-1]['utc'], timezone.utc).isoformat() if bars else None}
        manifest['symbols'][symbol] = entry
        report[symbol] = {**entry['M1'], 'previous_bars': len(old), 'gaps_reported_not_filled': gaps(bars), **compare_overlap(old, bars)}
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    return report


PRESAMPLE_END = '2024-08-14'  # first bar of the shared research snapshot; nothing at or after it is fetched


def presample(mt5, download, symbols, start, end, out_dir, old_cache=OLD_CACHE, timeframes=('M15', 'H1', 'H4', 'D1', 'M1')):
    """Genuinely unseen pre-sample history [start, end) for every timeframe, into a separate new cache.
    Bars at or after `end` are dropped so the untouched holdout cannot overlap the exposed research window."""
    out_dir.mkdir(parents=True, exist_ok=False)
    old_manifest = json.loads((old_cache / 'manifest.json').read_text(encoding='utf-8'))
    manifest = {**old_manifest, 'start': start.isoformat(), 'end': end.isoformat(), 'symbols': {},
                'presample': {'purpose': 'untouched holdout before the shared research window', 'excludes_from': end.isoformat()}}
    report, cutoff = {}, end.timestamp()
    for symbol in symbols:
        entry = {'meta': old_manifest['symbols'][symbol]['meta']}
        for tf in timeframes:
            bars = [b for b in download(mt5, entry['meta']['broker_symbol'], tf, start, end) if b['utc'] < cutoff]
            with gzip.open(out_dir / f'{symbol}_{tf}.json.gz', 'wt', encoding='utf-8') as f:
                json.dump(bars, f, separators=(',', ':'))
            entry[tf] = {'bars': len(bars), 'first': datetime.fromtimestamp(bars[0]['utc'], timezone.utc).isoformat() if bars else None,
                         'last': datetime.fromtimestamp(bars[-1]['utc'], timezone.utc).isoformat() if bars else None}
            report.setdefault(symbol, {})[tf] = {**entry[tf], 'gaps_reported_not_filled': gaps(bars, {'M1': 60, 'M15': 900, 'H1': 3600, 'H4': 14400, 'D1': 86400}[tf])}
        manifest['symbols'][symbol] = entry
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    return report


TIMEFRAME_STEP = {'M1': 60, 'M15': 900, 'H1': 3600, 'H4': 14400, 'D1': 86400}


def forward(mt5, download, symbols, start, end, out_dir, old_cache=OLD_CACHE, meta_fn=None,
            timeframes=('M15', 'H1', 'H4', 'D1', 'M1')):
    """Every timeframe from `start` to `end` into a NEW cache. Bars that also exist in the old cache must be
    identical; the report counts overlap, differing bars, gaps (never filled) and bars after the old cache."""
    out_dir.mkdir(parents=True, exist_ok=False)
    old_manifest = json.loads((old_cache / 'manifest.json').read_text(encoding='utf-8'))
    manifest = {**old_manifest, 'start': start.isoformat(), 'end': end.isoformat(), 'symbols': {},
                'forward': {'purpose': 'forward sample after the shared research window', 'overlap_from': start.isoformat(),
                            'research_cache_end': old_manifest.get('end'), 'at': datetime.now(timezone.utc).isoformat()}}
    report, cutoff = {}, start.timestamp()
    for symbol in symbols:
        old_entry = old_manifest['symbols'][symbol]
        broker = old_entry['meta']['broker_symbol']
        entry = {'meta': meta_fn(mt5, broker) if meta_fn else old_entry['meta']}
        for tf in timeframes:
            bars = [b for b in download(mt5, broker, tf, start, end) if b['utc'] >= cutoff]
            with gzip.open(out_dir / f'{symbol}_{tf}.json.gz', 'wt', encoding='utf-8') as f:
                json.dump(bars, f, separators=(',', ':'))
            old_path = old_cache / f'{symbol}_{tf}.json.gz'
            old = load(old_path) if old_path.exists() else []
            old_last = old[-1]['utc'] if old else None
            cmp = compare_overlap(old, bars)
            entry[tf] = {'bars': len(bars), 'first': datetime.fromtimestamp(bars[0]['utc'], timezone.utc).isoformat() if bars else None,
                         'last': datetime.fromtimestamp(bars[-1]['utc'], timezone.utc).isoformat() if bars else None}
            report.setdefault(symbol, {})[tf] = {**entry[tf], 'gaps_reported_not_filled': gaps(bars, TIMEFRAME_STEP[tf]),
                                                 'overlap_bars': cmp['overlap_minutes'], 'differing_bars': cmp['differing_minutes'],
                                                 'bars_after_old_cache': sum(1 for b in bars if old_last is None or b['utc'] > old_last)}
        manifest['symbols'][symbol] = entry
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, indent=1), encoding='utf-8')
    return report


def terminal_data_dir(terminal=TERMINAL, roaming=None):
    """The MetaQuotes data folder whose origin.txt names `terminal`'s install folder (None if not found)."""
    import os
    root = Path(roaming or os.environ.get('APPDATA', '')) / 'MetaQuotes' / 'Terminal'
    want = str(Path(terminal).parent).rstrip('\\/').lower()
    for d in sorted(root.glob('*')):
        origin = d / 'origin.txt'
        if origin.exists():
            raw = origin.read_bytes()
            text = raw.decode('utf-16') if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else raw.decode('utf-8', 'replace')
            if text.strip().rstrip('\\/').lower() == want:
                return d
    return None


def backup_config(data_dir, dest_root, stamp=None):
    """Copy <data_dir>/config to <dest_root>/<stamp>/config with BACKUP_MANIFEST.json (SHA-256 per file).
    Read-only on the terminal; refuses to reuse an existing backup folder."""
    import hashlib
    stamp = stamp or datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    src = Path(data_dir) / 'config'
    if not src.is_dir():
        raise FileNotFoundError(f'no config folder in {data_dir}')
    dest = Path(dest_root) / stamp
    dest.mkdir(parents=True, exist_ok=False)
    shutil.copytree(src, dest / 'config')
    files = {}
    for path in sorted((dest / 'config').rglob('*')):
        if path.is_file():
            original = src / path.relative_to(dest / 'config')
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if hashlib.sha256(original.read_bytes()).hexdigest() != digest:
                raise RuntimeError(f'backup copy differs from the original: {original}')
            files[str(path.relative_to(dest))] = digest
    (dest / 'BACKUP_MANIFEST.json').write_text(json.dumps({'source': str(src), 'created_utc': stamp, 'files': files}, indent=1),
                                               encoding='utf-8')
    return dest


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--start', default='2024-10-15')
    p.add_argument('--min-maxbars', type=int, default=1_000_000)
    p.add_argument('--apply', action='store_true')
    p.add_argument('--presample-start', default=None, help='also fetch untouched pre-sample history from this date (e.g. 2022-01-01) up to 2024-08-14')
    p.add_argument('--forward-start', default=None, help='also fetch every timeframe from this date (e.g. 2026-10-01) to now into a new forward cache')
    p.add_argument('--backup-config', action='store_true', help='only back up the terminal config folder (read-only on MT5; engine may run)')
    p.add_argument('--presample-only', action='store_true', help='fetch only the presample (needs --presample-start); no M1 refresh, no MaxBars minimum')
    p.add_argument('--presample-timeframes', default='M15,H1,H4,D1,M1', help='comma-separated presample timeframes')
    a = p.parse_args()
    if a.backup_config:
        import os
        data_dir = terminal_data_dir()
        if data_dir is None:
            raise SystemExit(f'no MetaQuotes data folder found for {TERMINAL}')
        dest = backup_config(data_dir, Path(os.environ['LOCALAPPDATA']) / 'TradeDen' / 'mt5_config_backup')
        print(json.dumps({'mode': 'CONFIG_BACKUP', 'terminal_data': str(data_dir), 'backup': str(dest)}, indent=1))
        return
    old_manifest = json.loads((OLD_CACHE / 'manifest.json').read_text(encoding='utf-8'))
    symbols = sorted(s for s, v in old_manifest['symbols'].items() if 'meta' in v)
    plan = {'symbols': symbols, 'start': a.start, 'presample_start': a.presample_start, 'forward_start': a.forward_start,
            'engine': engine_state(), 'terminal': TERMINAL, 'terminal_data': str(terminal_data_dir() or 'NOT FOUND')}
    if not a.apply:
        print(json.dumps({'mode': 'PREFLIGHT_ONLY', **plan}, indent=1))
        return
    if plan['engine']['running']:
        raise SystemExit('TradeDen engine is not confirmed stopped (' + '; '.join(plan['engine']['reasons'])
                         + '); stop it with STOP TRADING HUB.bat in the approved maintenance window first')
    sys.path.insert(0, str(ROOT / 'backend'))
    import MetaTrader5 as mt5
    from research.history import download, symbol_meta
    again = engine_state()                       # re-check immediately before connecting
    if again['running']:
        raise SystemExit('TradeDen engine came back: ' + '; '.join(again['reasons']))
    if not mt5.initialize(path=TERMINAL):
        raise SystemExit(f'MT5 initialize failed: {mt5.last_error()}')
    if a.presample_only:
        try:
            if not a.presample_start:
                raise SystemExit('--presample-only needs --presample-start')
            maxbars = mt5.terminal_info().maxbars
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            pre_out = ROOT / f'backend/data/research/bars_presample_{stamp}'
            tfs = tuple(t.strip() for t in a.presample_timeframes.split(',') if t.strip())
            pre_report = presample(mt5, download, symbols, datetime.fromisoformat(a.presample_start).replace(tzinfo=timezone.utc),
                                   datetime.fromisoformat(PRESAMPLE_END).replace(tzinfo=timezone.utc), pre_out, timeframes=tfs)
        finally:
            mt5.shutdown()  # closes this script's IPC connection only
        sys.path.insert(0, str(ROOT))
        from quant_labs.data import snapshot
        result = {'mode': 'PRESAMPLE_ONLY', 'maxbars': maxbars, 'timeframes': list(tfs),
                  'presample': {'cache': str(pre_out), 'dataset': snapshot(pre_out, ROOT / 'quant_labs/state/shared'), 'symbols': pre_report},
                  'adoption': 'sealed research data only; nothing adopted'}
        (pre_out / 'REFRESH_REPORT.json').write_text(json.dumps(result, indent=1), encoding='utf-8')
        print(json.dumps(result, indent=1))
        return
    try:
        maxbars = mt5.terminal_info().maxbars
        if maxbars < a.min_maxbars:
            raise SystemExit(f'terminal maxbars={maxbars} < {a.min_maxbars}; raise "Max. bars in chart" and restart MT5 first')
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        out = ROOT / f'backend/data/research/bars_m1_extended_{stamp}'
        report = refresh(mt5, download, symbols, datetime.fromisoformat(a.start).replace(tzinfo=timezone.utc), datetime.now(timezone.utc), out)
        pre_report, pre_out = None, None
        if a.presample_start:
            pre_out = ROOT / f'backend/data/research/bars_presample_{stamp}'
            pre_report = presample(mt5, download, symbols, datetime.fromisoformat(a.presample_start).replace(tzinfo=timezone.utc),
                                   datetime.fromisoformat(PRESAMPLE_END).replace(tzinfo=timezone.utc), pre_out)
        fwd_report, fwd_out = None, None
        if a.forward_start:
            fwd_out = ROOT / f'backend/data/research/bars_forward_{stamp}'
            fwd_report = forward(mt5, download, symbols, datetime.fromisoformat(a.forward_start).replace(tzinfo=timezone.utc),
                                 datetime.now(timezone.utc), fwd_out, meta_fn=symbol_meta)
    finally:
        mt5.shutdown()  # closes this script's IPC connection only
    sys.path.insert(0, str(ROOT))
    from quant_labs.data import snapshot
    dataset = snapshot(out, ROOT / 'quant_labs/state/shared')
    pre_dataset = snapshot(pre_out, ROOT / 'quant_labs/state/shared') if pre_out else None
    fwd_dataset = snapshot(fwd_out, ROOT / 'quant_labs/state/shared') if fwd_out else None
    result = {'maxbars': maxbars, 'cache': str(out), 'new_dataset': dataset, 'symbols': report,
              'presample': {'cache': str(pre_out), 'dataset': pre_dataset, 'symbols': pre_report} if pre_out else None,
              'forward': {'cache': str(fwd_out), 'dataset': fwd_dataset, 'symbols': fwd_report} if fwd_out else None,
              'adoption': 'NOT ADOPTED: control-plane dataset setting unchanged; owner decision required'}
    (out / 'REFRESH_REPORT.json').write_text(json.dumps(result, indent=1), encoding='utf-8')
    print(json.dumps(result, indent=1))


if __name__ == '__main__':
    main()
