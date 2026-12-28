"""Paper signal record: every Strategy Bank signal of a strategy in a paper stage (PAPER_TESTING, VALIDATION),
with its exact levels, spread, timestamps, quality score, the publication gate's verdict and, once the bank
resolves it, the outcome after commission.

This module only READS the Strategy Bank's own records and WRITES data/publication/paper_signals.jsonl.
It never touches the Telegram outbox, never sends anything and never places orders. It is idempotent: a
sync re-reads the bank log and appends only what is new, so the record is complete whenever it runs
(engine thread when TRADEDEN_PAPER_RECORDER_ENABLED=1, or `python -m publication.cli paper-sync`).

Records (append-only):
  {"record_type": "paper_signal", ...}    written once per bank signal_id
  {"record_type": "paper_outcome", ...}   written once when the bank resolves it
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from publication import gate, scoring, stages, store
from publication.config import PAPER_STAGES, POLICY, Policy, publication_dir

LOGGER = logging.getLogger("trading_hub.publication.paper")
RESOLVED = ("TARGET_HIT", "STOP_HIT", "TIME_EXIT")
# terminal states without a trade result: counted and reported, never dropped and never given an R
NO_RESULT = {"UNAVAILABLE": "UNRESOLVABLE", "NO_HIT": "EXPIRED", "EXPIRED": "EXPIRED", "CANCELLED": "CANCELLED"}
DUPLICATE_WINDOW_S = 15 * 60
SINCE_DEFAULT = "2026-10-19T07:00:00+00:00"     # start of the live forward record; earlier signals are history
BACKFILL_AFTER_H = 2.0                         # a record written later than this after confirmation is a backfill


def paper_file() -> Path:
    return publication_dir() / "paper_signals.jsonl"


def enabled() -> bool:
    return os.getenv("TRADEDEN_PAPER_RECORDER_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")


def _iso(v: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def bank_latest(path: Path) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return latest
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("record_type") == "bank_signal" and r.get("signal_id"):
                latest[r["signal_id"]] = {**latest.get(r["signal_id"], {}), **r}
    return latest


def _canon(rec: dict[str, Any]) -> str:
    return json.dumps({k: v for k, v in rec.items() if k != "hash"}, sort_keys=True, separators=(",", ":"), default=str)


def _last_hash(path: Path) -> str:
    """Hash to chain the next record to: the last record's hash, or (for a file written before the chain
    existed, or an empty one) the SHA-256 of the file's bytes so far, which anchors the legacy records too."""
    import hashlib
    if not path.exists() or path.stat().st_size == 0:
        return hashlib.sha256(b"").hexdigest()
    lines = path.read_bytes().splitlines()
    for raw in reversed(lines):
        try:
            last = json.loads(raw)
        except ValueError:
            continue
        if last.get("hash"):
            return last["hash"]
        break
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _append(path: Path, rec: dict[str, Any]) -> dict[str, Any]:
    """Append with a SHA-256 hash chain: any later edit, deletion or reordering breaks verify()."""
    import hashlib
    rec = {**rec, "prev_hash": _last_hash(path)}
    rec["hash"] = hashlib.sha256((rec["prev_hash"] + _canon(rec)).encode("utf-8")).hexdigest()
    store.append(path, rec)
    return rec


def verify(path: Path | None = None) -> dict[str, Any]:
    """Check the hash chain. Legacy records written before the chain are covered by the first chained
    record's anchor (SHA-256 of all bytes before it)."""
    import hashlib
    path = path or paper_file()
    if not path.exists():
        return {"ok": True, "records": 0, "chained": 0}
    raw = path.read_bytes()
    lines = raw.splitlines(keepends=True)
    prefix = b""
    prev = None
    chained = 0
    for n, line in enumerate(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            return {"ok": False, "records": len(lines), "chained": chained, "first_bad_line": n + 1, "reason": "unparseable line"}
        if not rec.get("hash"):
            if prev is not None:
                return {"ok": False, "records": len(lines), "chained": chained, "first_bad_line": n + 1, "reason": "unchained record after the chain began"}
            prefix += line
            continue
        expect_prev = prev if prev is not None else hashlib.sha256(prefix).hexdigest()
        h = hashlib.sha256((rec.get("prev_hash", "") + _canon(rec)).encode("utf-8")).hexdigest()
        if rec.get("prev_hash") != expect_prev or h != rec["hash"]:
            return {"ok": False, "records": len(lines), "chained": chained, "first_bad_line": n + 1, "reason": "hash mismatch"}
        prev = rec["hash"]
        chained += 1
    return {"ok": True, "records": len(lines), "chained": chained, "legacy_unchained": len(lines) - chained}


def load(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """signal_id -> paper signal with its outcome (if resolved)."""
    out: dict[str, dict[str, Any]] = {}
    for r in store.read(path or paper_file()):
        sid = r.get("signal_id")
        if r.get("record_type") == "paper_signal":
            out[sid] = {**r, "outcome": None}
        elif r.get("record_type") == "paper_outcome" and sid in out:
            out[sid]["outcome"] = r
    return out


def _as_gate_signal(p: dict[str, Any], at: datetime) -> dict[str, Any]:
    """Shape a paper record for gate.decide's duplicate / cooldown / exposure checks (paper scope only), as it
    stood at `at`: an outcome resolved later is not known yet (no look-ahead during a backfill)."""
    o = p.get("outcome") or {}
    t = _iso(o.get("outcome_at"))
    closed = bool(o) and t is not None and t <= at
    return {"signal_id": p["signal_id"], "scope": "paper", "strategy": p["strategy"], "symbol": p["symbol"],
            "direction": p["direction"], "published_at": p["confirmed_at"], "entry": p["entry"],
            "closed": closed, "realized_r": o.get("net_r") if closed else None,
            "events": [{"at": o["outcome_at"]}] if closed else [{"at": p["confirmed_at"]}]}


def sync(bank_path: Path | None = None, out_path: Path | None = None, stage_path: Path | None = None,
         since: str = SINCE_DEFAULT, policy: Policy = POLICY, hist: dict[str, Any] | None = None) -> dict[str, int]:
    from publication.service import candidate_from_bank
    from research.simulate import COMMISSION_PRICE
    from strategy_bank import engine as bank_engine
    bank_path = bank_path or bank_engine.bank_dir() / "signals.jsonl"
    out_path = out_path or paper_file()
    hist = hist if hist is not None else stages.load_hist()
    since_dt = _iso(since)
    have = load(out_path)
    bank = bank_latest(bank_path)
    added = resolved = 0
    rows = sorted((s for s in bank.values() if s.get("entry") is not None and _iso(s.get("confirmed_at"))
                   and _iso(s["confirmed_at"]) >= since_dt), key=lambda s: s["confirmed_at"])
    for s in rows:
        sid = s["signal_id"]
        if sid not in have:
            stage = stages.stage_of(str(s.get("strategy_key")), stage_path)
            if stage not in PAPER_STAGES:
                continue
            c = candidate_from_bank(s)
            at = _iso(s["confirmed_at"])
            tier = ((hist.get(c["strategy"]) or {}).get("evidence") or {}).get("tier")
            a = scoring.score(c, tier, policy, at=at)
            ev = next(x["points"] for x in a["components"] if x["name"] == "evidence")
            prior = {k: _as_gate_signal(p, at) for k, p in have.items() if p.get("policy_pass")}
            d = gate.decide(c, a, stage, prior, at, policy)
            dup = next((k for k, p in have.items() if p["strategy"] == c["strategy"] and p["symbol"] == c["symbol"]
                        and p["direction"] == c["direction"] and not p.get("duplicate_of")
                        and abs((_iso(p["confirmed_at"]) - at).total_seconds()) <= DUPLICATE_WINDOW_S), None)
            rec = {"record_type": "paper_signal", "recorded_at": store.now_iso(), "signal_id": sid,
                   "strategy": c["strategy"], "stage": stage, "symbol": c["symbol"], "direction": c["direction"],
                   "timeframe": c.get("timeframe"), "confirmed_at": s["confirmed_at"], "detected_at": s.get("detected_at"),
                   "entry": s["entry"], "stop_loss": s.get("stop_loss"), "take_profit": s.get("take_profit"),
                   "risk": s.get("risk"), "spread": s.get("spread"), "commission_price": COMMISSION_PRICE.get(str(s.get("symbol"))),
                   "executable": s.get("executable"), "planned_rr": s.get("rr"), "time_exit_at": s.get("time_exit_at"),
                   "score": a["score"], "score_ex_evidence": round((a["score"] - ev) / 95 * 100, 1),
                   "classification": a["classification"], "vetoes": a["vetoes"], "net_rr": a["net_rr"],
                   "cost_share": a["cost_share"], "policy_pass": bool(d["approved"]), "gate_reasons": d["reasons"],
                   "in_design_regime": (s.get("regime") or {}).get("in_design_regime"),
                   "regime": (s.get("regime") or {}).get("regime"),
                   "session": (c.get("features") or {}).get("session"), "scorer": scoring.SCORER_VERSION,
                   "backfilled": (datetime.now(timezone.utc) - at).total_seconds() > BACKFILL_AFTER_H * 3600,
                   "duplicate_of": dup, "missed_entry": s.get("executable") is False}
            if dup:                                       # the same move again: recorded, never counted twice
                rec["policy_pass"] = False
                rec["gate_reasons"] = [f"duplicate of paper signal {dup}", *rec["gate_reasons"]]
            rec = _append(out_path, rec)
            have[sid] = {**rec, "outcome": None}
            added += 1
        p = have[sid]
        if p.get("outcome") is None and s.get("outcome_status") in RESOLVED and s.get("r_multiple") is not None:
            risk = float(s.get("risk") or p.get("risk") or 0.0)
            fee = (float(p.get("commission_price") or 0.0) / risk) if risk > 0 else 0.0
            o = {"record_type": "paper_outcome", "recorded_at": store.now_iso(), "signal_id": sid,
                 "outcome_status": s["outcome_status"], "outcome_at": s.get("outcome_at"),
                 "gross_r": round(float(s["r_multiple"]), 4), "commission_r": round(fee, 4),
                 "net_r": round(float(s["r_multiple"]) - fee, 4), "outcome_method": s.get("outcome_method")}
            p["outcome"] = _append(out_path, o)
            resolved += 1
        elif p.get("outcome") is None and s.get("outcome_status") in NO_RESULT:
            p["outcome"] = _append(out_path, {
                "record_type": "paper_outcome", "recorded_at": store.now_iso(), "signal_id": sid,
                "outcome_status": NO_RESULT[s["outcome_status"]], "bank_status": s["outcome_status"],
                "outcome_at": s.get("outcome_at"), "reason": s.get("outcome_reason"),
                "gross_r": None, "commission_r": None, "net_r": None})
            resolved += 1
    return {"added": added, "resolved": resolved, "total": len(have)}


def summary(path: Path | None = None) -> dict[str, Any]:
    from publication import performance
    recs = list(load(path).values())
    out: dict[str, Any] = {"signals": len(recs), "by_strategy": {}}
    for name in sorted({r["strategy"] for r in recs}):
        mine = [r for r in recs if r["strategy"] == name]
        done = [r for r in mine if r.get("outcome")]
        rs = [r["outcome"]["net_r"] for r in done if r["outcome"].get("net_r") is not None]
        passed = [r["outcome"]["net_r"] for r in done if r.get("policy_pass") and r["outcome"].get("net_r") is not None]
        out["by_strategy"][name] = {"recorded": len(mine), "resolved": len(rs), "open": len(mine) - len(done),
                                    "expired": sum(1 for r in done if r["outcome"]["outcome_status"] in ("EXPIRED", "CANCELLED")),
                                    "unresolvable": sum(1 for r in done if r["outcome"]["outcome_status"] == "UNRESOLVABLE"),
                                    "duplicates": sum(1 for r in mine if r.get("duplicate_of")),
                                    "missed_entries": sum(1 for r in mine if r.get("missed_entry")),
                                    "policy_pass": sum(1 for r in mine if r.get("policy_pass")),
                                    "all": performance.metrics(rs) if rs else None,
                                    "policy_pass_resolved": performance.metrics(passed) if passed else None}
    return out


def report(period: str = "daily", path: Path | None = None, strategy: str | None = None) -> dict[str, Any]:
    """Forward paper performance by EAT day, ISO week or month of the OUTCOME (when the result was known).
    Separate from any backtest: only live paper signals, net of commission, duplicates excluded."""
    from publication import performance
    from publication.config import EAT
    if period not in ("daily", "weekly", "monthly"):
        raise ValueError("period must be daily, weekly or monthly")
    buckets: dict[str, dict[str, Any]] = {}
    for r in load(path).values():
        if strategy and r["strategy"] != strategy:
            continue
        o = r.get("outcome") or {}
        when = _iso(o.get("outcome_at") or r["confirmed_at"]).astimezone(EAT)
        key = when.strftime("%Y-%m-%d") if period == "daily" else f"{when.isocalendar()[0]}-W{when.isocalendar()[1]:02d}" if period == "weekly" else when.strftime("%Y-%m")
        b = buckets.setdefault(key, {"recorded": 0, "rs": [], "gate_rs": [], "no_result": 0, "duplicates": 0, "open": 0})
        b["recorded"] += 1
        if r.get("duplicate_of"):
            b["duplicates"] += 1
            continue
        if not o:
            b["open"] += 1
        elif o.get("net_r") is None:
            b["no_result"] += 1
        else:
            b["rs"].append(o["net_r"])
            if r.get("policy_pass"):
                b["gate_rs"].append(o["net_r"])
    rows = []
    for key in sorted(buckets):
        b = buckets[key]
        m = performance.metrics(b["rs"]) if b["rs"] else {"signals": 0}
        rows.append({"period": key, "recorded": b["recorded"], "resolved": m.get("signals", 0), "open": b["open"],
                     "expired_or_unresolvable": b["no_result"], "duplicates": b["duplicates"], "net_r": m.get("net_r"),
                     "expectancy_r": m.get("expectancy_r"), "win_rate": m.get("win_rate"), "profit_factor": m.get("profit_factor"),
                     "gate_passing_resolved": len(b["gate_rs"]), "gate_passing_net_r": round(sum(b["gate_rs"]), 3)})
    return {"period": period, "source": "forward paper record only (never backtests)", "rows": rows}


def forward_record(strategy: str, path: Path | None = None, policy_pass_only: bool = True) -> dict[str, Any]:
    """The paper record of one strategy in the shape publication.stages expects. By default only signals
    that passed the publication gate count: they are the ones members would have received."""
    from publication import performance
    rows = sorted((r for r in load(path).values() if r["strategy"] == strategy and r.get("outcome")
                   and r["outcome"].get("net_r") is not None and not r.get("duplicate_of")
                   and (r.get("policy_pass") or not policy_pass_only)), key=lambda r: r["outcome"]["outcome_at"] or "")
    rs = [r["outcome"]["net_r"] for r in rows]
    m = performance.metrics(rs) if rs else {"signals": 0}
    return {"resolved": m.get("signals", 0), "expectancy_r": m.get("expectancy_r"), "profit_factor": m.get("profit_factor"),
            "max_drawdown_r": m.get("max_drawdown_r"), "monte_carlo": performance.monte_carlo(rs), "ci95": m.get("ci95"),
            **robustness(rs), **regime_robustness([(r.get("regime"), r["outcome"]["net_r"]) for r in rows]),
            "symbols": sorted({r["symbol"] for r in rows}),
            "first_outcome": rows[0]["outcome"]["outcome_at"] if rows else None,
            "last_outcome": rows[-1]["outcome"]["outcome_at"] if rows else None,
            "source": "paper record" + (" (gate-passing signals)" if policy_pass_only else "")}


RECENT_N = 20
REGIME_MIN_N = 15            # forward signals a market regime needs before its result counts


def regime_robustness(pairs: list[tuple[str | None, float]]) -> dict[str, Any]:
    """Forward result by market regime at confirmation (market_regime.tag, recorded with each paper signal).
    regimes             {label: {"n", "expectancy_r"}} for every labelled regime
    regimes_measured    regimes with >= REGIME_MIN_N signals
    regimes_negative    measured regimes whose expectancy is <= 0
    Signals without a regime label (recorded before 2026-12-21, or UNKNOWN) are not counted here."""
    by: dict[str, list[float]] = {}
    for label, r in pairs:
        if label and label != "UNKNOWN":
            by.setdefault(str(label), []).append(float(r))
    regimes = {k: {"n": len(v), "expectancy_r": round(sum(v) / len(v), 4)} for k, v in sorted(by.items())}
    measured = [k for k, v in regimes.items() if v["n"] >= REGIME_MIN_N]
    return {"regimes": regimes, "regimes_measured": len(measured),
            "regimes_negative": [k for k in measured if regimes[k]["expectancy_r"] <= 0]}


def robustness(rs: list[float]) -> dict[str, Any]:
    """Statistical confidence and stability of a chronological R series:
    p_one_sided  P(mean <= 0), normal approximation of the t statistic (n >= 2)
    recent_expectancy_r  mean of the last RECENT_N results (deterioration check)
    thirds_positive      chronological thirds with a positive mean (stability across conditions)"""
    import math
    n = len(rs)
    out: dict[str, Any] = {"p_one_sided": None, "t_stat": None, "recent_expectancy_r": None, "thirds_positive": None}
    if n >= 2:
        mean = sum(rs) / n
        sd = math.sqrt(sum((x - mean) ** 2 for x in rs) / (n - 1))
        if sd > 0:
            t = mean / (sd / math.sqrt(n))
            out["t_stat"] = round(t, 3)
            out["p_one_sided"] = round(0.5 * math.erfc(t / math.sqrt(2)), 5)
    if n >= RECENT_N:
        out["recent_expectancy_r"] = round(sum(rs[-RECENT_N:]) / RECENT_N, 3)
    if n >= 9:
        k = n // 3
        parts = (rs[:k], rs[k:2 * k], rs[2 * k:])
        out["thirds_positive"] = sum(1 for p in parts if sum(p) / len(p) > 0)
    return out


def run_recorder(stop: threading.Event, interval: float = 60.0) -> None:
    while not stop.is_set():
        try:
            sync()
        except Exception:      # the recorder must never stop the engine
            LOGGER.exception("paper recorder pass failed")
        stop.wait(interval)


def start(stop: threading.Event) -> threading.Thread | None:
    if not enabled():
        return None
    t = threading.Thread(target=run_recorder, args=(stop,), name="tradeden-paper-recorder", daemon=True)
    t.start()
    return t
