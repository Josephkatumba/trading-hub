"""/api/publication/* — signal publication, strategy lifecycle, performance and Telegram community.

Read endpoints are open like the rest of the local engine API. Every action endpoint needs the
header X-TradeDen-Admin equal to TRADEDEN_ADMIN_TOKEN; with no token configured they are refused
(fail closed). No endpoint here can place, modify or close a trade.
"""
from __future__ import annotations

import os
import secrets
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel

from publication import monitor, performance, stages, store, telegram_channel
from publication.config import POLICY, EAT, enabled, manual_approval, telegram_mode
from publication.service import Pipeline, decisions_file

router = APIRouter(prefix="/api/publication")
_PIPE: dict[str, Pipeline] = {}


def pipe() -> Pipeline:
    if "p" not in _PIPE:
        _PIPE["p"] = Pipeline()
    return _PIPE["p"]


def admin(token: str | None) -> str:
    expected = os.getenv("TRADEDEN_ADMIN_TOKEN", "").strip()
    if not expected:
        raise HTTPException(503, "Admin actions are disabled: TRADEDEN_ADMIN_TOKEN is not configured")
    if not token or not secrets.compare_digest(token.strip(), expected):
        raise HTTPException(403, "Admin token required")
    return "admin"


def _public(s: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in s.items() if k != "components"} | {"events": s.get("events", [])}


@router.get("/overview")
def overview() -> dict[str, Any]:
    p = pipe()
    sigs = p.signals()
    decisions = store.read(decisions_file())
    today = datetime.now(timezone.utc).astimezone(EAT).date()
    todays = [d for d in decisions if datetime.fromisoformat(d["at"]).astimezone(EAT).date() == today]
    box = telegram_channel.outbox()
    return {
        "enabled": enabled(), "telegram_mode": telegram_mode(), "manual_approval": manual_approval(),
        "execution": "disabled: the publication system has no order capability",
        "policy": POLICY.__dict__,
        "today": {"candidates": len(todays), "by_outcome": dict(Counter(d["outcome"] for d in todays)),
                  "published": sum(1 for s in sigs.values() if s["scope"] == "community"
                                   and datetime.fromisoformat(s["published_at"]).astimezone(EAT).date() == today)},
        "stages": dict(Counter(r["to"] for r in stages.current().values())),
        "open_signals": [_public(s) for s in sigs.values() if not s.get("closed")],
        "pending_approvals": [a for a in p.approvals().values() if a["status"] == "pending"],
        "recent_decisions": decisions[-60:][::-1],
        "outbox": dict(Counter(r.get("status") for r in box.values())),
    }


@router.get("/signals")
def list_signals(scope: str | None = None, limit: int = Query(200, le=2000)) -> dict[str, Any]:
    rows = [s for s in pipe().signals().values() if scope is None or s["scope"] == scope]
    rows.sort(key=lambda s: s["published_at"], reverse=True)
    return {"signals": rows[:limit]}


@router.get("/decisions")
def list_decisions(outcome: str | None = None, strategy: str | None = None, limit: int = Query(200, le=5000)) -> dict[str, Any]:
    rows = [d for d in store.read(decisions_file()) if (outcome is None or d["outcome"] == outcome)
            and (strategy is None or d.get("strategy") == strategy)]
    return {"decisions": rows[-limit:][::-1], "total": len(rows)}


@router.get("/performance")
def perf(scope: str = "community") -> dict[str, Any]:
    return performance.report(pipe().signals().values(), None if scope == "all" else scope)


@router.get("/strategies")
def strategies() -> dict[str, Any]:
    p = pipe()
    sigs = list(p.signals().values())
    decisions = store.read(decisions_file())
    from publication import paper
    from publication.leaderboard import independent_results
    ind = independent_results()
    out = []
    for name, rec in sorted(stages.current().items()):
        fwd = paper.forward_record(name)
        nxt = stages.NEXT.get(rec["to"])
        out.append({"strategy": name, "stage": rec["to"], "since": rec["at"], "reason": rec["reason"], "by": rec["by"],
                    "tier": p.tier(name), "forward": fwd, "flags": monitor.evaluate(name, sigs, decisions),
                    "next_stage": nxt, "independent": ind.get(name),
                    "next_check": stages.check(name, nxt, p.hist.get(name), fwd, independent=ind.get(name), governance=True) if nxt else None})
    return {"strategies": out}


@router.get("/paper")
def paper_record(strategy: str | None = None, limit: int = Query(200, le=5000)) -> dict[str, Any]:
    from publication import paper
    rows = [r for r in paper.load().values() if strategy is None or r["strategy"] == strategy]
    rows.sort(key=lambda r: r["confirmed_at"], reverse=True)
    return {"summary": paper.summary(), "signals": rows[:limit], "recorder_enabled": paper.enabled()}


@router.get("/paper/report")
def paper_report(period: str = "daily", strategy: str | None = None) -> dict[str, Any]:
    from publication import paper
    try:
        return {**paper.report(period, strategy=strategy), "integrity": paper.verify()}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.get("/leaderboard")
def strategy_leaderboard() -> dict[str, Any]:
    from publication import leaderboard
    return leaderboard.build()


@router.get("/telegram")
def telegram_status() -> dict[str, Any]:
    box = telegram_channel.outbox()
    return {
        "mode": telegram_mode(), "manual_approval": manual_approval(),
        "configured": {"bot_token": bool(telegram_channel.token()),
                       "community_chat": bool(os.getenv("TRADEDEN_COMMUNITY_CHAT_ID")),
                       "test_chat": bool(os.getenv("TRADEDEN_COMMUNITY_TEST_CHAT_ID"))},
        "outbox": dict(Counter(r.get("status") for r in box.values())),
        "recent": sorted(box.values(), key=lambda r: r.get("created_at", ""), reverse=True)[:50],
        "delivery_log": store.read(telegram_channel.log_file())[-100:][::-1],
        "invites": [{**i, "invite_link": i["invite_link"]} for i in telegram_channel.invites()],
    }


class ApprovalBody(BaseModel):
    approve: bool


@router.post("/approvals/{approval_id}")
def resolve(approval_id: str, body: ApprovalBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    try:
        return pipe().resolve_approval(approval_id, body.approve, who)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


class CancelBody(BaseModel):
    reason: str
    price: float | None = None


@router.post("/signals/{signal_id}/cancel")
def cancel(signal_id: str, body: CancelBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    try:
        return pipe().cancel(signal_id, body.reason, who, body.price)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


class StageBody(BaseModel):
    target: str
    reason: str
    owner_approved: bool = False


@router.post("/strategies/{name}/stage")
def set_stage(name: str, body: StageBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    from publication import paper
    p = pipe()
    fwd = paper.forward_record(name)
    try:
        res = stages.transition(name, body.target, who, body.reason, p.hist.get(name), fwd, body.owner_approved)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not res["changed"]:
        raise HTTPException(409, {"message": "evidence requirements not met", **res})
    return res


@router.get("/governance")
def governance_view(date: str | None = None) -> dict[str, Any]:
    """Autonomous governance: publication safety status and the daily report (approved, rejected,
    demoted, suspended strategies with their evidence)."""
    from publication import governance, safety
    return {"status": safety.status(), "report": governance.report(date, write=False)}


class GovernanceRunBody(BaseModel):
    dry_run: bool = True


@router.post("/governance/run")
def governance_run(body: GovernanceRunBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    admin(x_tradeden_admin)
    from publication import governance
    r = governance.run(dry_run=body.dry_run)
    if not body.dry_run:
        governance.report()
    return r


class EmergencyBody(BaseModel):
    active: bool
    reason: str = ""


@router.post("/emergency-stop")
def emergency(body: EmergencyBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    """Stopping is allowed without the admin token (fail-safe direction); lifting the stop needs it."""
    from publication import safety
    who = admin(x_tradeden_admin) if not body.active else ("admin" if x_tradeden_admin else "dashboard")
    return safety.set_emergency_stop(body.active, who, body.reason)


class VerifyBody(BaseModel):
    send_test: bool = False


@router.post("/telegram/verify")
def telegram_verify(body: VerifyBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    from publication import safety
    rec = safety.verify_telegram(body.send_test, who)
    return {k: v for k, v in rec.items() if k != "fingerprint"}


@router.post("/telegram/test")
def test_message(x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    mode = telegram_mode()
    stamp = datetime.now(timezone.utc).astimezone(EAT).strftime("%d %b %Y, %H:%M:%S EAT")
    rec = telegram_channel.enqueue(f"test:{stamp}", "test",
                                   f"TradeDen community test message ({mode} mode), {stamp}. No signal.")
    telegram_channel.audit("test_message", who, {"mode": mode})
    counts = telegram_channel.deliver()
    return {"mode": mode, "queued": rec["key"], "delivery": counts,
            "status": telegram_channel.outbox().get(rec["key"], {}).get("status")}


class InviteBody(BaseModel):
    name: str
    expire_hours: float | None = 72
    member_limit: int | None = 1
    join_request: bool = False


@router.post("/telegram/invites")
def create_invite(body: InviteBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    try:
        return telegram_channel.create_invite(body.name, who, body.expire_hours, body.member_limit, body.join_request)
    except Exception as exc:
        raise HTTPException(502, f"invite not created: {exc}") from None


class RevokeBody(BaseModel):
    invite_link: str


@router.post("/telegram/invites/revoke")
def revoke(body: RevokeBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    try:
        return telegram_channel.revoke_invite(body.invite_link, who)
    except Exception as exc:
        raise HTTPException(502, f"invite not revoked: {exc}") from None


@router.get("/telegram/join-requests")
def join_requests(x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    admin(x_tradeden_admin)
    try:
        reqs = telegram_channel.ChannelClient().join_requests()
    except Exception as exc:
        raise HTTPException(502, f"could not read join requests: {exc}") from None
    return {"requests": [{"user_id": r["from"]["id"], "name": " ".join(x for x in (r["from"].get("first_name"), r["from"].get("last_name")) if x),
                          "username": r["from"].get("username"), "date": r.get("date")} for r in reqs]}


class MemberBody(BaseModel):
    action: str


@router.post("/telegram/members/{user_id}")
def member(user_id: int, body: MemberBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    try:
        return telegram_channel.member_action(body.action, user_id, who)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception as exc:
        raise HTTPException(502, f"member action failed: {exc}") from None


class ResolveBody(BaseModel):
    key: str
    delivered: bool


@router.post("/telegram/resolve")
def resolve_unknown(body: ResolveBody, x_tradeden_admin: str | None = Header(None)) -> dict[str, Any]:
    who = admin(x_tradeden_admin)
    try:
        return telegram_channel.resolve_unknown(body.key, body.delivered, who)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
