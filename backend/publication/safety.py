"""Publication safety: emergency stop, Telegram destination verification, data-quality guard, send guard
and the single "is community publishing armed?" answer.

Nothing here can place a trade. Every check fails closed: when unsure, nothing is sent.

Armed = all of
  * the emergency stop is off (env TRADEDEN_PUBLICATION_EMERGENCY_STOP or the stop file)
  * TRADEDEN_PUBLICATION_ENABLED is not "0"
  * the community Telegram mode resolves to production (publication.config.telegram_mode), which in the
    default "auto" mode needs TRADEDEN_COMMUNITY_CHAT_ID and a valid verification of that destination
  * at least one strategy is PRODUCTION
  * recent data quality is acceptable
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from publication import store
from publication.config import publication_dir

TEST_TEXT = ("<b>TradeDen channel verification</b>\nThis is a test message, not a signal. It confirms the bot can post "
             "here before automatic publication is allowed.")
DQ_WINDOW_H = 6
DQ_MIN_DECISIONS = 20
DQ_MAX_BAD_SHARE = 0.30


def _stop_file() -> Path:
    return publication_dir() / "emergency_stop.json"


def _verify_file() -> Path:
    return publication_dir() / "telegram_verification.jsonl"


# ----- emergency stop -------------------------------------------------------------------------------

def emergency_stop() -> dict[str, Any]:
    if os.getenv("TRADEDEN_PUBLICATION_EMERGENCY_STOP", "").strip() == "1":
        return {"active": True, "source": "environment", "reason": "TRADEDEN_PUBLICATION_EMERGENCY_STOP=1"}
    try:
        rec = json.loads(_stop_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"active": False}
    return {**rec, "source": "switch"} if rec.get("active") else {"active": False}


def set_emergency_stop(active: bool, by: str, reason: str = "") -> dict[str, Any]:
    rec = {"active": bool(active), "by": by, "reason": reason, "at": store.now_iso()}
    _stop_file().write_text(json.dumps(rec), encoding="utf-8")
    store.append(publication_dir() / "admin_audit.jsonl",
                 {"action": "emergency_stop_on" if active else "emergency_stop_off", "by": by, "detail": {"reason": reason}, "at": rec["at"]})
    return rec


# ----- Telegram destination verification --------------------------------------------------------------

def _fingerprint(bot_token: str, chat_id: str) -> str:
    return hashlib.sha256(f"{bot_token}|{chat_id}".encode()).hexdigest()


def verify_telegram(send_test: bool, by: str, client: Any = None, permissions_only: bool = False) -> dict[str, Any]:
    """Check the community destination: token works, chat exists, the bot is an administrator allowed to
    post, and (send_test) a test message is delivered. Records the result; never logs the token.

    permissions_only (owner decision 2026-12-21: no test message in the community channel): the checks run
    and nothing is posted; a pass counts as verified. The first real signal is then the first delivery."""
    send_test = send_test and not permissions_only
    from publication import telegram_channel as tc
    chat = os.getenv("TRADEDEN_COMMUNITY_CHAT_ID", "").strip()
    bot_token = tc.token()
    checks: dict[str, Any] = {}
    rec: dict[str, Any] = {"record_type": "telegram_verification", "by": by, "at": store.now_iso(), "chat": tc.mask(chat)}
    if not bot_token or not chat:
        checks["configured"] = {"ok": False, "detail": "TRADEDEN_COMMUNITY_CHAT_ID and a bot token are required"}
        return store.append(_verify_file(), {**rec, "ok": False, "checks": checks})
    c = client or tc.ChannelClient(bot_token)
    try:
        me = c.call("getMe", {})
        checks["bot"] = {"ok": bool(me and me.get("is_bot")), "detail": f"@{(me or {}).get('username')}"}
        info = c.get_chat(chat)
        kind = (info or {}).get("type")
        checks["destination"] = {"ok": kind in ("channel", "supergroup", "group"), "detail": f"{kind}: {(info or {}).get('title')}"}
        member = c.call("getChatMember", {"chat_id": chat, "user_id": (me or {}).get("id")})
        status = (member or {}).get("status")
        can_post = status == "creator" or (status == "administrator" and (kind != "channel" or member.get("can_post_messages")))
        checks["permissions"] = {"ok": bool(can_post), "detail": f"bot status {status}"
                                 + (f", can_post_messages {member.get('can_post_messages')}" if kind == "channel" else "")}
        if send_test and all(v["ok"] for v in checks.values()):
            res = c.send(chat, TEST_TEXT)
            checks["test_message"] = {"ok": bool((res or {}).get("message_id")), "detail": f"message_id {(res or {}).get('message_id')}"}
        elif permissions_only:
            rec["method"] = "permissions_only"
            checks["test_message"] = {"ok": True, "detail": "not sent: owner chose a permission check only (2026-12-21)"}
        else:
            checks["test_message"] = {"ok": False, "detail": "not sent" + ("" if send_test else " (use --send-test)")}
    except Exception as exc:          # noqa: BLE001 - any API failure means "not verified"
        checks["api"] = {"ok": False, "detail": type(exc).__name__ + ": " + str(exc)[:200]}
    finally:
        if client is None:
            c.close()
    ok = all(v["ok"] for v in checks.values())
    return store.append(_verify_file(), {**rec, "ok": ok, "checks": checks, "fingerprint": _fingerprint(bot_token, chat)})


def telegram_verified() -> bool:
    """The latest verification passed, sent a test message, and still matches the configured token+chat."""
    from publication import telegram_channel as tc
    rows = store.read(_verify_file())
    if not rows:
        return False
    last = rows[-1]
    chat = os.getenv("TRADEDEN_COMMUNITY_CHAT_ID", "").strip()
    return bool(last.get("ok") and chat and last.get("fingerprint") == _fingerprint(tc.token(), chat))


def verification() -> dict[str, Any] | None:
    rows = store.read(_verify_file())
    return {k: v for k, v in rows[-1].items() if k != "fingerprint"} if rows else None


# ----- data quality ------------------------------------------------------------------------------------

def data_quality(decisions: Iterable[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    """Share of recent candidates (all strategies, last DQ_WINDOW_H hours) vetoed for stale or bad data."""
    now = now or datetime.now(timezone.utc)
    recent = [d for d in decisions if d.get("at") and now - datetime.fromisoformat(d["at"].replace("Z", "+00:00")) < timedelta(hours=DQ_WINDOW_H)]
    bad = [d for d in recent if any("quote" in v or "data quality" in v or "stale" in v for v in d.get("vetoes", []))]
    share = len(bad) / len(recent) if recent else 0.0
    ok = not (len(recent) >= DQ_MIN_DECISIONS and share > DQ_MAX_BAD_SHARE)
    return {"ok": ok, "recent": len(recent), "bad": len(bad), "bad_share": round(share, 3),
            "detail": "" if ok else f"{share:.0%} of {len(recent)} recent candidates had stale or bad data (> {DQ_MAX_BAD_SHARE:.0%})"}


# ----- send guard and status --------------------------------------------------------------------------

def may_send(rec: dict[str, Any], signals_by_id: dict[str, dict[str, Any]], stages_now: dict[str, dict[str, Any]]) -> tuple[bool, str]:
    """Final check before a community message leaves. New signals: the signal exists, is community scope,
    was created while its strategy was PRODUCTION and the strategy is still PRODUCTION. Updates and outcomes
    of already published signals always go out (members must see how a signal ended). Summaries need a
    PRODUCTION strategy."""
    if emergency_stop()["active"]:
        return False, "emergency stop active"
    kind = rec.get("kind")
    if kind == "signal":
        s = signals_by_id.get(str(rec.get("signal_id")))
        if not s or s.get("scope") != "community" or s.get("stage_at_publication") != "PRODUCTION":
            return False, "not a community signal of a PRODUCTION strategy"
        if (stages_now.get(str(s.get("strategy"))) or {}).get("to") != "PRODUCTION":
            return False, f"strategy {s.get('strategy')} is no longer PRODUCTION"
        return True, ""
    if kind == "update":
        s = signals_by_id.get(str(rec.get("signal_id")))
        return (bool(s and s.get("scope") == "community"), "update of a community signal")
    if str(kind).startswith("summary"):
        return (any(r.get("to") == "PRODUCTION" for r in stages_now.values()), "summaries need a PRODUCTION strategy")
    return True, ""


def status(decisions: Iterable[dict[str, Any]] | None = None, stage_path: Path | None = None) -> dict[str, Any]:
    from publication import stages
    from publication.config import telegram_mode, worker_setting
    production = sorted(k for k, r in stages.current(stage_path).items() if r.get("to") == "PRODUCTION")
    if decisions is None:
        decisions = store.read(publication_dir() / "decisions.jsonl")
    dq = data_quality(decisions)
    stop = emergency_stop()
    mode = telegram_mode()
    reasons = []
    if stop["active"]:
        reasons.append(f"emergency stop active ({stop.get('reason') or stop.get('source')})")
    if worker_setting() == "off":
        reasons.append("TRADEDEN_PUBLICATION_ENABLED=0")
    if mode != "production":
        reasons.append(f"Telegram mode {mode}" + ("" if telegram_verified() else ": destination not configured or not verified"))
    if not production:
        reasons.append("no strategy has earned PRODUCTION")
    if not dq["ok"]:
        reasons.append(dq["detail"])
    return {"armed": not reasons, "reasons": reasons, "production_strategies": production, "telegram_mode": mode,
            "telegram_verified": telegram_verified(), "verification": verification(), "emergency_stop": stop,
            "data_quality": dq, "worker_setting": worker_setting()}
