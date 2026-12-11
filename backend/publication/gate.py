"""Publication gate: strategy stage, quality threshold, frequency, cooldown, duplicates, correlated
exposure and loss limits. Pure: decides from the candidate, its assessment and the signal store.

There is no minimum number of signals. A day with nothing that qualifies publishes nothing.
Counters are kept per scope: community (PRODUCTION strategies) and paper (PAPER_TESTING /
VALIDATION), so paper tracking follows the same policy without using the community's quota.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from publication.config import COMMUNITY_STAGES, EAT, PAPER_STAGES, POLICY, Policy, fx_legs, group_of


def scope_for(stage: str) -> str | None:
    if stage in COMMUNITY_STAGES:
        return "community"
    if stage in PAPER_STAGES:
        return "paper"
    return None


def _t(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def decide(candidate: dict[str, Any], assessment: dict[str, Any], stage: str,
           existing: dict[str, dict[str, Any]], now: datetime | None = None,
           policy: Policy = POLICY, suspended_until: dict[str, str] | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    reasons: list[str] = []
    scope = scope_for(stage)
    if scope is None:
        reasons.append(f"strategy stage {stage}: not allowed to publish (PRODUCTION) or paper-track (PAPER_TESTING/VALIDATION)")
    reasons += [f"veto: {v}" for v in assessment.get("vetoes", [])]
    if assessment["score"] < policy.publish_min_score:
        reasons.append(f"score {assessment['score']:.0f} below {policy.publish_min_score} ({assessment['classification']})")
    if reasons:
        return {"approved": False, "scope": scope, "reasons": reasons}

    sym, direction, strat = candidate["symbol"].upper(), candidate["direction"], candidate.get("strategy")
    mine = [s for s in existing.values() if s.get("scope") == scope]
    today = now.astimezone(EAT).date()
    week_start = today - timedelta(days=today.weekday())
    published_today = [s for s in mine if _t(s["published_at"]).astimezone(EAT).date() == today]
    if len(published_today) >= policy.max_per_day:
        reasons.append(f"daily limit reached ({len(published_today)}/{policy.max_per_day})")
    if sum(1 for s in published_today if s.get("strategy") == strat) >= policy.max_per_strategy_per_day:
        reasons.append(f"strategy limit reached for today ({policy.max_per_strategy_per_day})")
    last = max((_t(s["published_at"]) for s in mine), default=None)
    if last and now - last < timedelta(minutes=policy.platform_cooldown_min):
        reasons.append(f"platform cooldown: last signal {int((now - last).total_seconds() // 60)} min ago (< {policy.platform_cooldown_min})")
    for s in mine:
        if s["symbol"].upper() != sym:
            continue
        age = now - _t(s["published_at"])
        if age < timedelta(hours=policy.symbol_cooldown_h):
            reasons.append(f"symbol cooldown: {sym} signal {s['signal_id']} {age.total_seconds() / 3600:.1f} h ago")
            break
    open_ = [s for s in mine if not s.get("closed")]
    for s in open_:
        if s["symbol"].upper() == sym:
            reasons.append(f"duplicate/conflict: {s['signal_id']} on {sym} ({s['direction']}) is still open")
            break
    for s in mine:
        if (s["symbol"].upper() == sym and s["direction"] == direction
                and now - _t(s["published_at"]) < timedelta(hours=policy.duplicate_window_h)):
            reasons.append(f"duplicate: same move already published as {s['signal_id']}")
            break
    grp = group_of(sym)
    if grp:
        same = [s for s in open_ if group_of(s["symbol"]) == grp and s["direction"] == direction]
        if len(same) >= policy.max_open_per_group:
            reasons.append(f"correlated exposure: {grp} already has {', '.join(s['signal_id'] for s in same)} open {direction}")
    legs = fx_legs(sym, direction)
    for cur, sign in legs:
        for s in open_:
            if (cur, sign) in fx_legs(s["symbol"], s["direction"]):
                reasons.append(f"correlated exposure: {'long' if sign > 0 else 'short'} {cur} already open via {s['signal_id']}")
                break
    day_r = sum(s.get("realized_r") or 0 for s in mine if s.get("closed")
                and _t(s["events"][-1]["at"]).astimezone(EAT).date() == today) if mine else 0.0
    week_r = sum(s.get("realized_r") or 0 for s in mine if s.get("closed")
                 and _t(s["events"][-1]["at"]).astimezone(EAT).date() >= week_start) if mine else 0.0
    if day_r <= policy.daily_loss_limit_r:
        reasons.append(f"daily loss limit: {day_r:+.2f}R today (limit {policy.daily_loss_limit_r}R)")
    if week_r <= policy.weekly_loss_limit_r:
        reasons.append(f"weekly loss limit: {week_r:+.2f}R this week (limit {policy.weekly_loss_limit_r}R)")
    if suspended_until and strat in suspended_until and now < _t(suspended_until[strat]):
        reasons.append(f"strategy paused until {suspended_until[strat]}")
    return {"approved": not reasons, "scope": scope, "reasons": reasons}


def pick_best(candidates: list[tuple[dict[str, Any], dict[str, Any]]]) -> tuple[list, list]:
    """Correlated candidates for the same move in one batch (same symbol and direction, or the same
    correlation group and direction) count once: the highest score is kept, the others are merged."""
    keep: dict[tuple[str, str], tuple[dict[str, Any], dict[str, Any]]] = {}
    merged = []
    for cand, assess in sorted(candidates, key=lambda x: -x[1]["score"]):
        key = (group_of(cand["symbol"]) or cand["symbol"].upper(), cand["direction"])
        if key in keep:
            merged.append((cand, assess, keep[key][0].get("candidate_id")))
        else:
            keep[key] = (cand, assess)
    return list(keep.values()), merged
