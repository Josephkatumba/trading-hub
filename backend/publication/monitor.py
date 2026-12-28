"""Continuous monitoring of strategies that publish or paper-track.

Flags (each with the measured value):
  declining_expectancy   rolling expectancy of the last N resolved signals below 0 (N = policy window,
                         needs >= policy.monitor_min_resolved)                       -> SUSPEND
  drawdown               current drawdown from the equity peak above policy.max_drawdown_r -> SUSPEND
  abnormal_frequency     more than policy.max_signals_per_week candidates passing the score in 7 days -> flag
  data_quality           > 20% of the last 50 candidates vetoed for stale quotes / data problems -> flag
  regime_shift           < 30% of the last 30 candidates in the strategy's design regime -> flag
Suspension is automatic (fail-safe); abnormal frequency in PRODUCTION revokes production eligibility.
Re-activation is never automatic from SUSPENDED (publication.stages).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from publication import stages
from publication.config import POLICY, Policy


def _t(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def evaluate(strategy: str, signals: Iterable[dict[str, Any]], decisions: Iterable[dict[str, Any]],
             policy: Policy = POLICY, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    flags = []
    closed = sorted([s for s in signals if s.get("strategy") == strategy and s.get("closed") and s.get("realized_r") is not None
                     and any(e["state"] == "ACTIVE" for e in s.get("events", []))], key=lambda s: s["events"][-1]["at"])
    rs = [float(s["realized_r"]) for s in closed]
    recent = rs[-policy.monitor_window:]
    if len(recent) >= policy.monitor_min_resolved and sum(recent) / len(recent) < 0:
        flags.append({"flag": "declining_expectancy", "severity": "suspend",
                      "value": round(sum(recent) / len(recent), 3), "detail": f"last {len(recent)} resolved signals"})
    peak = run = 0.0
    for r in rs:
        run += r
        peak = max(peak, run)
    if peak - run > policy.max_drawdown_r:
        flags.append({"flag": "drawdown", "severity": "suspend", "value": round(peak - run, 2),
                      "detail": f"current drawdown above {policy.max_drawdown_r}R"})
    mine = [d for d in decisions if d.get("strategy") == strategy]
    week = [d for d in mine if d.get("score", 0) >= policy.publish_min_score and now - _t(d["at"]) < timedelta(days=7)]
    if len(week) > policy.max_signals_per_week:
        flags.append({"flag": "abnormal_frequency", "severity": "warn", "value": len(week),
                      "detail": f"> {policy.max_signals_per_week} qualifying candidates in 7 days"})
    last50 = mine[-50:]
    dq = [d for d in last50 if any("quote" in v or "data quality" in v for v in d.get("vetoes", []))]
    if len(last50) >= 20 and len(dq) / len(last50) > 0.2:
        flags.append({"flag": "data_quality", "severity": "warn", "value": round(len(dq) / len(last50), 2),
                      "detail": "share of recent candidates vetoed for stale or bad data"})
    last30 = [d for d in mine[-30:] if d.get("in_design_regime") is not None]
    if len(last30) >= 20 and sum(1 for d in last30 if d["in_design_regime"]) / len(last30) < 0.3:
        flags.append({"flag": "regime_shift", "severity": "warn",
                      "value": round(sum(1 for d in last30 if d["in_design_regime"]) / len(last30), 2),
                      "detail": "market has moved out of the strategy's design regime"})
    return flags


def run(signals: dict[str, dict[str, Any]], decisions: list[dict[str, Any]], policy: Policy = POLICY,
        stage_path=None) -> dict[str, Any]:
    """Evaluate every strategy currently PAPER_TESTING / VALIDATION / PRODUCTION; suspend on severe flags."""
    out = {}
    for name, rec in stages.current(stage_path).items():
        if rec["to"] not in ("PAPER_TESTING", "VALIDATION", "PRODUCTION"):
            continue
        flags = evaluate(name, signals.values(), decisions, policy)
        severe = [f for f in flags if f["severity"] == "suspend"]
        abnormal = [f for f in flags if f["flag"] == "abnormal_frequency"]
        if not severe and abnormal and rec["to"] == "PRODUCTION":
            # abnormal signal behaviour revokes production eligibility (back to VALIDATION, keeps paper-tracking)
            stages._record(name, "VALIDATION", "monitor", f"production revoked: abnormal signal frequency {abnormal[0]['value']} in 7 days",
                           {"flags": flags}, stage_path)
        if severe:
            stages.suspend(name, "; ".join(f"{f['flag']} {f['value']}" for f in severe), by="monitor",
                           evidence={"flags": flags}, path=stage_path)
        out[name] = flags
    return out
