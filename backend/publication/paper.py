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
                   "session": (c.get("features") or {}).get("session"), "scorer": scoring.SCORER_VERSION,
                   "backfilled": (datetime.now(timezone.utc) - at).total_seconds() > BACKFILL_AFTER_H * 3600}
            store.append(out_path, rec)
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
            store.append(out_path, o)
            p["outcome"] = o
            resolved += 1
    return {"added": added, "resolved": resolved, "total": len(have)}


def summary(path: Path | None = None) -> dict[str, Any]:
    from publication import performance
    recs = list(load(path).values())
    out: dict[str, Any] = {"signals": len(recs), "by_strategy": {}}
    for name in sorted({r["strategy"] for r in recs}):
        mine = [r for r in recs if r["strategy"] == name]
        rs = [r["outcome"]["net_r"] for r in mine if r.get("outcome")]
        passed = [r["outcome"]["net_r"] for r in mine if r.get("outcome") and r.get("policy_pass")]
        out["by_strategy"][name] = {"recorded": len(mine), "resolved": len(rs), "open": len(mine) - len(rs),
                                    "policy_pass": sum(1 for r in mine if r.get("policy_pass")),
                                    "all": performance.metrics(rs) if rs else None,
                                    "policy_pass_resolved": performance.metrics(passed) if passed else None}
    return out


def forward_record(strategy: str, path: Path | None = None, policy_pass_only: bool = True) -> dict[str, Any]:
    """The paper record of one strategy in the shape publication.stages expects. By default only signals
    that passed the publication gate count: they are the ones members would have received."""
    from publication import performance
    rows = sorted((r for r in load(path).values() if r["strategy"] == strategy and r.get("outcome")
                   and (r.get("policy_pass") or not policy_pass_only)), key=lambda r: r["outcome"]["outcome_at"] or "")
    rs = [r["outcome"]["net_r"] for r in rows]
    m = performance.metrics(rs) if rs else {"signals": 0}
    return {"resolved": m.get("signals", 0), "expectancy_r": m.get("expectancy_r"), "profit_factor": m.get("profit_factor"),
            "max_drawdown_r": m.get("max_drawdown_r"), "monte_carlo": performance.monte_carlo(rs), "ci95": m.get("ci95"),
            "source": "paper record" + (" (gate-passing signals)" if policy_pass_only else "")}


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
