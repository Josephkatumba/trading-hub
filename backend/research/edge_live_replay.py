"""Live-vs-replay check: does the production replay reproduce what the live engine actually confirmed?

    python -m research.edge_live_replay                         # main cache only (2026-10-05 -> cache end)
    python -m research.edge_live_replay --bars <forward cache>  # after the data refresh: up to the window

For the four LIVE engine strategies at their CURRENT versions, the production replay (research/replay.py,
evaluated at each M15 bar open with production planning and qualification) is run over the window and
compared with the live confirmations in setup_confirmations.jsonl of the same versions:

  matched      same strategy, symbol and direction, live confirmation within +/- TOLERANCE of the replay bar
  live_only    the engine confirmed and the replay did not
  replay_only  the replay confirmed and the engine did not; split into engine_down (no heartbeat within
               HEARTBEAT_GAP of that time, when heartbeats exist) and engine_up
For matched pairs, entry/stop/target differences are reported in units of the replay's risk.

The replay is a simplification (it sees one evaluation per M15 bar; the engine scans every 30 s on the
forming bar and checks live quote freshness), so 100% agreement is not expected. The point is to measure
the gap BEFORE forward data is used as evidence, and to catch data or code drift. Read-only on every input.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import json
import multiprocessing
import re
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from research import lab
from research.edge_baseline import ENGINE, _write

TOLERANCE = 900.0
LOOSE_TOLERANCE = 3600.0
HEARTBEAT_GAP = 300.0
OCCURRED_AT = re.compile(r'"occurred_at"\s*:\s*"([^"]+)"')
ACTIVITY_GAP = 1800.0        # without heartbeats: the engine counts as up within 30 min of a lifecycle event
DEFAULT_START = datetime(2026, 10, 5, tzinfo=timezone.utc).timestamp()   # every live strategy at its current version


def _ts(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def current_versions() -> dict[str, str]:
    from research import experiments
    return {s: experiments.strategy(s).version for s in ENGINE}


def merged_bars(symbol: str, extra: list[Path]) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Main-cache bars with each extra cache folder appended (bars after the last cached bar only)."""
    from research import history
    meta = history.manifest().get("symbols", {}).get(symbol, {}).get("meta") or {}
    frames = {tf: history.load(symbol, tf) for tf in ("M15", "H1", "H4", "D1", "M1")}
    for folder in extra:
        for tf in frames:
            path = folder / f"{symbol}_{tf}.json.gz"
            if not path.exists():
                continue
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                new = json.load(handle)
            last = frames[tf][-1]["utc"] if frames[tf] else float("-inf")
            frames[tf] = frames[tf] + [b for b in new if b["utc"] > last]
    return meta, frames


def replay_symbol(args: tuple[str, list[str], float, float, list[str]]) -> tuple[str, list[dict[str, Any]], float | None]:
    symbol, strategy_ids, start, end, extra = args
    from research import experiments
    from research.replay import SymbolHistory, signals
    meta, frames = merged_bars(symbol, [Path(p) for p in extra])
    hist = SymbolHistory(symbol, meta, frames)
    out = []
    for sid in strategy_ids:
        for s in signals(hist, experiments.strategy(sid), start, end):
            out.append({k: s[k] for k in ("utc", "symbol", "strategy_id", "direction", "entry", "stop_loss", "take_profit")})
    last = frames["M15"][-1]["utc"] + 900 if frames["M15"] else None
    return symbol, out, last


def live_confirmations(versions: dict[str, str], start: float, end: float) -> list[dict[str, Any]]:
    base = lab.root().parent
    plans: dict[str, dict[str, Any]] = {}
    with (base / "signal_outcomes.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            prev = plans.get(row["setup_id"])
            if prev is None or (row.get("revision") or 0) >= (prev.get("revision") or 0):
                plans[row["setup_id"]] = row
    out = []
    with (base / "setup_confirmations.jsonl").open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            sid = row.get("strategy_id")
            if sid not in versions or row.get("strategy_version") != versions[sid] or row.get("shadow") is True:
                continue
            t = _ts(row["confirmed_at"])
            if start <= t < end:
                plan = plans.get(row["setup_id"]) or {}
                out.append({"utc": t, "symbol": row["symbol"], "strategy_id": sid, "direction": row.get("direction"),
                            "setup_id": row["setup_id"], "entry": plan.get("entry"), "stop_loss": plan.get("stop_loss"),
                            "take_profit": plan.get("take_profit")})
    return out


def heartbeats(path: Path) -> list[float]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as handle:
        return sorted(_ts(json.loads(line)) for line in handle if line.strip())


def lifecycle_activity(path: Path, start: float, end: float) -> list[float]:
    """Times of lifecycle events (any setup) in [start, end): an uptime proxy before heartbeats existed."""
    out = []
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            found = OCCURRED_AT.search(line)
            if not found:
                continue
            t = _ts(found.group(1))
            if start <= t < end:
                out.append(t)
    return sorted(out)


def _near(times: list[float], t: float, gap: float) -> bool:
    k = bisect.bisect_left(times, t)
    return any(abs(times[j] - t) <= gap for j in (k - 1, k) if 0 <= j < len(times))


def engine_up(t: float, beats: list[float], activity: list[float] = ()) -> bool | None:
    """Heartbeats decide where they exist; before them, lifecycle activity within ACTIVITY_GAP is the proxy;
    None when neither source covers `t`."""
    if beats and t >= beats[0] - HEARTBEAT_GAP:
        return _near(beats, t, HEARTBEAT_GAP)
    if activity:
        return _near(list(activity), t, ACTIVITY_GAP)
    return None


def match(live: list[dict[str, Any]], replay: list[dict[str, Any]], tolerance: float) -> tuple[list, list, list]:
    """Greedy nearest-in-time matching per (strategy, symbol, direction). Returns (pairs, live_only, replay_only)."""
    pool: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for r in replay:
        pool[(r["strategy_id"], r["symbol"], r["direction"])].append(r)
    used: set[int] = set()
    pairs, live_only = [], []
    for row in sorted(live, key=lambda x: x["utc"]):
        cands = [r for r in pool[(row["strategy_id"], row["symbol"], row["direction"])]
                 if id(r) not in used and abs(r["utc"] - row["utc"]) <= tolerance]
        if cands:
            best = min(cands, key=lambda r: abs(r["utc"] - row["utc"]))
            used.add(id(best))
            pairs.append((row, best))
        else:
            live_only.append(row)
    replay_only = [r for r in replay if id(r) not in used]
    return pairs, live_only, replay_only


def level_diffs(pairs: list[tuple[dict[str, Any], dict[str, Any]]]) -> dict[str, Any]:
    out: dict[str, list[float]] = {"entry": [], "stop_loss": [], "take_profit": []}
    for live, rep in pairs:
        try:
            risk = abs(float(rep["entry"]) - float(rep["stop_loss"]))
        except (TypeError, ValueError):
            continue
        if not risk > 0:
            continue
        for k in out:
            if live.get(k) is not None and rep.get(k) is not None:
                out[k].append(abs(float(live[k]) - float(rep[k])) / risk)
    return {k: {"n": len(v), "median_r": round(statistics.median(v), 4) if v else None,
                "share_within_0.1r": round(sum(x <= 0.1 for x in v) / len(v), 3) if v else None} for k, v in out.items()}


def compare(live: list[dict[str, Any]], replay: list[dict[str, Any]], beats: list[float],
            activity: list[float] = ()) -> dict[str, Any]:
    report: dict[str, Any] = {}
    for sid in sorted({r["strategy_id"] for r in live} | {r["strategy_id"] for r in replay}):
        lv = [r for r in live if r["strategy_id"] == sid]
        rp = [r for r in replay if r["strategy_id"] == sid]
        pairs, live_only, replay_only = match(lv, rp, TOLERANCE)
        loose_pairs, _, _ = match(lv, rp, LOOSE_TOLERANCE)
        state = lambda t: {True: "engine_up", False: "engine_down", None: "uptime_unknown"}[engine_up(t, beats, activity)]
        up = Counter(state(r["utc"]) for r in replay_only)
        replay_up = [r for r in rp if state(r["utc"]) == "engine_up"]
        report[sid] = {"live": len(lv), "replay": len(rp), "matched": len(pairs),
                       "match_rate_of_live": round(len(pairs) / len(lv), 3) if lv else None,
                       "match_rate_of_live_within_1h": round(len(loose_pairs) / len(lv), 3) if lv else None,
                       "live_only": len(live_only), "replay_only": len(replay_only), "replay_only_by_uptime": dict(up),
                       "replay_while_engine_up": len(replay_up),
                       "share_of_replay_while_up_confirmed_live": round(sum(1 for _, r in pairs if state(r["utc"]) == "engine_up")
                                                                        / len(replay_up), 3) if replay_up else None,
                       "levels": level_diffs(pairs),
                       "examples_live_only": [{k: x[k] for k in ("utc", "symbol", "direction", "setup_id")} for x in live_only[:5]],
                       "examples_replay_only": [{k: x[k] for k in ("utc", "symbol", "direction")} for x in replay_only[:5]]}
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bars", action="append", default=[], help="extra cache folder(s), e.g. a bars_forward_<UTC> cache")
    parser.add_argument("--start", type=float, default=DEFAULT_START)
    parser.add_argument("--processes", type=int, default=8)
    args = parser.parse_args()
    started = time.time()
    versions = current_versions()
    symbols = lab.SYMBOLS
    jobs = [(s, list(ENGINE), args.start, float("inf"), args.bars) for s in symbols]
    replay, lasts = [], []
    with multiprocessing.Pool(args.processes) as pool:
        for _symbol, rows, last in pool.imap_unordered(replay_symbol, jobs):
            replay.extend(rows)
            if last:
                lasts.append(last)
    end = min(lasts)                                   # compare only where every symbol has bars
    replay = [r for r in replay if r["utc"] < end]
    live = live_confirmations(versions, args.start, end)
    beats = heartbeats(lab.root().parent / "engine_heartbeat.jsonl")
    activity = lifecycle_activity(lab.root().parent / "setup_lifecycle.jsonl", args.start - ACTIVITY_GAP, end + ACTIVITY_GAP)
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "versions": versions, "extra_caches": args.bars,
              "window": [datetime.fromtimestamp(args.start, timezone.utc).isoformat(), datetime.fromtimestamp(end, timezone.utc).isoformat()],
              "tolerance_seconds": TOLERANCE, "heartbeats_from": datetime.fromtimestamp(beats[0], timezone.utc).isoformat() if beats else None,
              "uptime_proxy": "heartbeats where present, else lifecycle events within 30 min",
              "strategies": compare(live, replay, beats, activity), "seconds": None}
    report["seconds"] = round(time.time() - started)
    path = _write(f"live_replay-{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H%M')}.json", report, False)
    print("window", report["window"], "versions", versions)
    for sid, r in report["strategies"].items():
        print(f"{sid:20} live {r['live']:4} replay {r['replay']:4} matched {r['matched']:4} ({r['match_rate_of_live']}, 1h {r['match_rate_of_live_within_1h']}) "
              f"live_only {r['live_only']} replay_only {r['replay_only']} {r['replay_only_by_uptime']} | replay while up {r['replay_while_engine_up']} "
              f"of which confirmed live {r['share_of_replay_while_up_confirmed_live']} | stop diff {r['levels']['stop_loss']}")
    print("written", path, report["seconds"], "s")


if __name__ == "__main__":
    main()
