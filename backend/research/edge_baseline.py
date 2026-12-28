"""Edge-research Phase 1: the frozen, reproducible baseline and data-quality report.

    python -m research.edge_baseline            writes data/research/signal_intel/baseline-<date>.json
                                                 and data_quality-<date>.json (never overwrites)

What it measures (all with signal_intel.stats.summarize, one metric definition):

  A. Live engine strategies, production replay (data/research/signals/*.jsonl), simulated with
     research/simulate.py through research.v8_live_review.simulate_symbol: production plan net of
     costs, gross (costs x0) and stress (costs x2). One position per strategy and symbol.
  B. Strategy Bank strategies, historical (data/research/quality/dataset.jsonl.gz, production plan
     outcome `base`: r = 1x costs, r2 = 2x costs). One position per strategy and symbol.
  C. Live forward records: engine (signal_outcomes.jsonl, latest revision per setup, LIVE only) and
     bank (strategy_bank/signals.jsonl, latest row per signal). Recorded R excludes commission, so a
     commission-adjusted R (round-trip commission / risk, research/simulate.COMMISSION_PRICE) is also
     given. Split at validation.FORWARD_START: only records after it are a clean sample.

Periods: development (6 folds), holdout (PREVIOUSLY VIEWED, so not independent evidence), forward.
Priority instruments get their own table: XAUUSD, BTCUSD, NAS100, GER40, US500, GBPJPY.

Zero-spread sensitivity: the bar cache records spread 0 on most FX bars and on many BTCUSD bars, so
simulated spread costs are understated there. Each baseline reports the share of trades whose
signal spread was 0, and the expectancy of those trades vs. the rest.

Read-only on every input. The JSON outputs are new, dated files.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import multiprocessing
import subprocess
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research import lab
from signal_intel import data_quality, stats, validation as v

ENGINE = ("trendline_v5", "support_resistance", "trend_momentum", "smc")
PRIORITY = ("XAUUSD", "BTCUSD", "NAS100", "GER40", "US500", "GBPJPY")
RESOLVED_ENGINE = ("TARGET_HIT", "STOP_HIT")
RESOLVED_BANK = ("TARGET_HIT", "STOP_HIT", "TIME_EXIT")


def out_dir() -> Path:
    return lab.root() / "signal_intel"


# ----- shared reporting ------------------------------------------------------------------------

def periods(trades: list[dict[str, Any]], stressed: list[dict[str, Any]] | None = None,
            gross: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    dev = v.window(trades, v.DEV_START, v.DEV_END)
    out: dict[str, Any] = {
        "development": stats.summarize(dev, v.months(v.DEV_START, v.DEV_END)),
        "folds": [{"from": datetime.fromtimestamp(a, timezone.utc).date().isoformat(),
                   **stats.compact(stats.summarize(v.window(trades, a, b), bootstrap=False))} for a, b in v.FOLDS],
        "holdout_viewed": stats.summarize(v.window(trades, v.HOLD_START, v.HOLD_END), v.months(v.HOLD_START, v.HOLD_END)),
    }
    out["positive_folds"] = f"{sum(1 for f in out['folds'] if (f.get('expectancy_r') or 0) > 0)}/{len(v.FOLDS)}"
    if stressed is not None:
        out["development_costs_x2"] = stats.compact(stats.summarize(v.window(stressed, v.DEV_START, v.DEV_END), bootstrap=False))
    if gross is not None:
        g = v.window(gross, v.DEV_START, v.HOLD_END)
        n = v.window(trades, v.DEV_START, v.HOLD_END)
        if g and n:
            out["avg_cost_r"] = round(sum(t["r"] for t in g) / len(g) - sum(t["r"] for t in n) / len(n), 4)
            out["gross_all"] = stats.compact(stats.summarize(g, bootstrap=False))
    return out


def by_symbol(trades: list[dict[str, Any]], symbols: tuple[str, ...] = PRIORITY) -> dict[str, Any]:
    out = {}
    for symbol in symbols:
        rows = [t for t in trades if t["symbol"] == symbol]
        if not rows:
            continue
        out[symbol] = {"development": stats.compact(stats.summarize(v.window(rows, v.DEV_START, v.DEV_END), bootstrap=False)),
                       "holdout_viewed": stats.compact(stats.summarize(v.window(rows, v.HOLD_START, v.HOLD_END), bootstrap=False))}
    return out


def zero_spread(trades: list[dict[str, Any]]) -> dict[str, Any]:
    rows = v.window(trades, v.DEV_START, v.HOLD_END)
    zero = [t for t in rows if not t.get("spread_r")]
    rest = [t for t in rows if t.get("spread_r")]
    return {"share": round(len(zero) / len(rows), 3) if rows else None,
            "zero_spread": stats.compact(stats.summarize(zero, bootstrap=False)),
            "recorded_spread": stats.compact(stats.summarize(rest, bootstrap=False))}


# ----- A. engine replay --------------------------------------------------------------------------

def engine_replay(processes: int) -> dict[str, Any]:
    from research import v8_live_review as v8
    jobs = []
    for strategy_id in ENGINE:
        grouped: dict[str, list] = defaultdict(list)
        for s in lab.load_signals(strategy_id):
            grouped[s["symbol"]].append(s)
        for symbol, signals in grouped.items():
            jobs.append((strategy_id, symbol, signals, ["plan", "gross", "stress_x2"]))
    trades: dict[str, dict[str, list]] = {s: defaultdict(list) for s in ENGINE}
    with multiprocessing.Pool(processes) as pool:
        for strategy_id, _symbol, out in pool.imap_unordered(v8.simulate_symbol, jobs):
            for name, rows in out.items():
                trades[strategy_id][name].extend(rows)
    report = {}
    for strategy_id in ENGINE:
        t = {k: sorted(rows, key=lambda r: r["utc"]) for k, rows in trades[strategy_id].items()}
        report[strategy_id] = {**periods(t["plan"], t["stress_x2"], t["gross"]),
                               "priority_instruments": by_symbol(t["plan"]), "zero_spread_sensitivity": zero_spread(t["plan"])}
    return report


# ----- B. bank historical ------------------------------------------------------------------------

def bank_historical() -> dict[str, Any]:
    path = lab.root() / "quality" / "dataset.jsonl.gz"
    rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            r = json.loads(line)
            base = (r.get("outcomes") or {}).get("base")
            if not base or base.get("r") is None:
                continue
            rows[r["strategy"]].append({"utc": r["utc"], "symbol": r["symbol"], "index": r["index"], "r": base["r"],
                                        "r2": base.get("r2"), "exit_index": base.get("exit_index"),
                                        "exit_utc": base.get("exit_utc")})
    report = {}
    for strategy, signals in sorted(rows.items()):
        signals.sort(key=lambda s: s["utc"])
        busy: dict[str, int] = {}
        kept = []
        for s in signals:                                   # one position per strategy and symbol
            if s["index"] <= busy.get(s["symbol"], -1):
                continue
            busy[s["symbol"]] = s["exit_index"] if s["exit_index"] is not None else s["index"]
            kept.append(s)
        stressed = [{**s, "r": s["r2"]} for s in kept if s.get("r2") is not None]
        report[strategy] = {**periods(kept, stressed), "priority_instruments": by_symbol(kept), "raw_signals": len(signals)}
    return report


# ----- C. live forward ---------------------------------------------------------------------------

def _commission_r(symbol: str, entry: float, stop: float) -> float:
    from research.simulate import COMMISSION_PRICE
    risk = abs(float(entry) - float(stop))
    return COMMISSION_PRICE.get(symbol, 0.0) / risk if risk > 0 else 0.0


def _ts(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def _live_split(trades: list[dict[str, Any]]) -> dict[str, Any]:
    before = [t for t in trades if t["utc"] < v.FORWARD_START]
    after = [t for t in trades if t["utc"] >= v.FORWARD_START]
    adj = [{**t, "r": t["r"] - t["commission_r"]} for t in after]
    return {"before_forward_start": stats.compact(stats.summarize(before, bootstrap=False)),
            "forward": stats.summarize(after), "forward_commission_adjusted": stats.summarize(adj),
            "forward_priority": {s: stats.compact(stats.summarize([t for t in adj if t["symbol"] == s], bootstrap=False))
                                 for s in PRIORITY if any(t["symbol"] == s for t in adj)}}


def live_engine() -> dict[str, Any]:
    latest: dict[str, dict[str, Any]] = {}
    with (lab.root().parent / "signal_outcomes.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            key = row["setup_id"]
            if key not in latest or (row.get("revision") or 0) >= (latest[key].get("revision") or 0):
                latest[key] = row
    by: dict[str, list] = defaultdict(list)
    for row in latest.values():
        if row.get("shadow") or row.get("status") not in RESOLVED_ENGINE or row.get("r_multiple") is None:
            continue
        by[row["strategy_id"]].append({"utc": _ts(row["confirmed_at"]), "symbol": row["symbol"], "r": float(row["r_multiple"]),
                                       "commission_r": _commission_r(row["symbol"], row["entry"], row["stop_loss"])})
    return {k: _live_split(sorted(rows, key=lambda t: t["utc"])) for k, rows in sorted(by.items())}


def live_bank() -> dict[str, Any]:
    from strategy_bank import engine
    by: dict[str, list] = defaultdict(list)
    for row in engine.BankStore().signals.values():
        if row.get("outcome_status") not in RESOLVED_BANK or row.get("r_multiple") is None:
            continue
        by[row["strategy_key"]].append({"utc": _ts(row["confirmed_at"]), "symbol": row["symbol"], "r": float(row["r_multiple"]),
                                        "commission_r": _commission_r(row["symbol"], row["entry"], row["stop_loss"])})
    report = {k: _live_split(sorted(rows, key=lambda t: t["utc"])) for k, rows in sorted(by.items())}
    pooled = sorted((t for rows in by.values() for t in rows), key=lambda t: t["utc"])
    report["_all_bank_strategies"] = _live_split(pooled)
    return report


# ----- provenance --------------------------------------------------------------------------------

def _fingerprint(path: Path) -> dict[str, Any]:
    st = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        digest.update(handle.read(1 << 20))
        if st.st_size > 1 << 20:
            handle.seek(max(0, st.st_size - (1 << 20)))
            digest.update(handle.read())
    return {"bytes": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat(),
            "sha256_head_tail": digest.hexdigest()}


def provenance() -> dict[str, Any]:
    root = lab.root()
    inputs = [root / "signals" / f"{s}.jsonl" for s in ENGINE] + [root / "quality" / "dataset.jsonl.gz",
                                                                   root / "bars" / "manifest.json"]
    repo = Path(__file__).resolve().parents[2]
    def git(*args: str) -> str:
        try:
            return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30).stdout.strip()
        except Exception:
            return ""
    return {"git_head": git("rev-parse", "HEAD"), "git_dirty": git("status", "--porcelain").splitlines(),
            "inputs": {str(p.relative_to(root)): _fingerprint(p) for p in inputs if p.exists()}}


# ----- driver ------------------------------------------------------------------------------------

def _write(name: str, payload: dict[str, Any], force: bool) -> Path:
    folder = out_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if path.exists() and not force:
        raise FileExistsError(f"{path} exists; baselines are never overwritten (use --force for a same-day rerun)")
    path.write_text(json.dumps(payload, indent=1, default=str), encoding="utf-8")
    return path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--processes", type=int, default=12)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    started = time.time()
    day = datetime.now(timezone.utc).date().isoformat()
    cache = data_quality.audit_cache()
    quality = {"generated_at": datetime.now(timezone.utc).isoformat(), "bar_cache": cache,
               "bar_cache_summary": data_quality.summary(cache), "live_stores": data_quality.audit_live_stores()}
    q_path = _write(f"data_quality-{day}.json", quality, args.force)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "periods": {"development": [v.DEV_START, v.DEV_END], "holdout_viewed": [v.HOLD_START, v.HOLD_END],
                    "forward_start": v.FORWARD_START, "embargo_seconds": v.EMBARGO_SECONDS},
        "metric_definitions": "signal_intel/stats.py",
        "provenance": provenance(),
        "engine_replay": engine_replay(args.processes),
        "bank_historical": bank_historical(),
        "live_engine_forward": live_engine(),
        "live_bank_forward": live_bank(),
    }
    report["seconds"] = round(time.time() - started)
    path = _write(f"baseline-{day}.json", report, args.force)
    for sid, r in report["engine_replay"].items():
        d, h = r["development"], r["holdout_viewed"]
        print(f"{sid:20} dev {d.get('expectancy_r')} n={d.get('trades')} | hold {h.get('expectancy_r')} n={h.get('trades')} | "
              f"folds+ {r['positive_folds']} | zero-spread share {r['zero_spread_sensitivity']['share']}")
    for sid, r in report["bank_historical"].items():
        d, h = r["development"], r["holdout_viewed"]
        print(f"bank {sid:22} dev {d.get('expectancy_r')} n={d.get('trades')} ci {d.get('ci95_block')} | hold {h.get('expectancy_r')} n={h.get('trades')}")
    for sid, r in report["live_engine_forward"].items():
        f = r["forward_commission_adjusted"]
        print(f"live {sid:22} forward {f.get('expectancy_r')} n={f.get('trades')} ci {f.get('ci95_block')}")
    f = report["live_bank_forward"]["_all_bank_strategies"]["forward_commission_adjusted"]
    print(f"live bank (all)            forward {f.get('expectancy_r')} n={f.get('trades')} ci {f.get('ci95_block')}")
    print("written", path, q_path, report["seconds"], "s")


if __name__ == "__main__":
    main()
