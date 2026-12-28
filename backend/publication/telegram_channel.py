"""Community Telegram distribution: outbox, delivery log, retries, invite links and members.

Separate from the operator alerts in telegram_notifier.py and from any execution code: this module
only sends text messages and manages chat membership. It never places a trade.

Modes (publication.config.telegram_mode): dry_run (default: render, log, send nothing), test (send to
the test chat only) and production (the community chat; needs TRADEDEN_COMMUNITY_PRODUCTION_APPROVED=1).

Delivery guarantees:
  * idempotency key per message (signal:<id>, update:<event id>, summary:daily:<date>, ...): a key is
    delivered at most once; enqueueing it again returns the existing record
  * a message is marked `sending` before the API call. If the process dies mid-call, the record is left
    `unknown` at restart and is NOT re-sent automatically (an administrator checks the channel and
    resolves it), so a crash can never produce a duplicate
  * only a certain non-delivery (no connection was made, or HTTP 429) is retried, with exponential
    backoff up to MAX_ATTEMPTS. An uncertain outcome (read timeout, HTTP 5xx) is recorded `unknown` and
    never re-sent automatically. Other failures are final. Every attempt is written to
    delivery_log.jsonl (no token, chat ids masked)
  * in test mode every message is prefixed with TEST_LABEL, so a test chat can never mistake it for a
    real signal
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from publication import store
from publication.config import publication_dir, telegram_mode

TEST_LABEL = "<b>[TEST DELIVERY - not a trading signal, do not trade]</b>\n"

LOGGER = logging.getLogger("trading_hub.publication.telegram")
MAX_ATTEMPTS = 6
MAX_BACKOFF_S = 300.0
MIN_INTERVAL_S = 3.1          # Telegram: about 20 messages per minute per group/channel


def outbox_file() -> Path:
    return publication_dir() / "outbox.jsonl"


def log_file() -> Path:
    return publication_dir() / "delivery_log.jsonl"


def invites_file() -> Path:
    return publication_dir() / "invite_links.jsonl"


def members_file() -> Path:
    return publication_dir() / "members.jsonl"


def audit_file() -> Path:
    return publication_dir() / "admin_audit.jsonl"


def mask(chat_id: Any) -> str:
    s = str(chat_id or "")
    return s[:4] + "…" + s[-3:] if len(s) > 8 else "…"


def destination(mode: str | None = None) -> str | None:
    mode = mode or telegram_mode()
    if mode == "test":
        return os.getenv("TRADEDEN_COMMUNITY_TEST_CHAT_ID", "").strip() or None
    if mode == "production":
        return os.getenv("TRADEDEN_COMMUNITY_CHAT_ID", "").strip() or None
    return None


def token() -> str:
    return (os.getenv("TRADEDEN_COMMUNITY_BOT_TOKEN") or os.getenv("TRADEDEN_TELEGRAM_BOT_TOKEN") or "").strip()


class ChannelClient:
    """Bot API calls the community needs. Wraps telegram_notifier.TelegramClient (token redaction)."""

    def __init__(self, bot_token: str | None = None, transport: httpx.BaseTransport | None = None) -> None:
        from telegram_notifier import TelegramClient
        self._c = TelegramClient(bot_token or token(), transport=transport)

    def close(self) -> None:
        self._c.close()

    def call(self, method: str, payload: dict[str, Any]) -> Any:
        return self._c._call(method, payload)

    def send(self, chat_id: str, text: str) -> dict[str, Any]:
        return self.call("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                         "disable_web_page_preview": True})

    def get_chat(self, chat_id: str) -> dict[str, Any]:
        return self.call("getChat", {"chat_id": chat_id})

    def member_count(self, chat_id: str) -> int:
        return int(self.call("getChatMemberCount", {"chat_id": chat_id}))

    def create_invite(self, chat_id: str, name: str, expire_date: int | None, member_limit: int | None,
                      join_request: bool) -> dict[str, Any]:
        p: dict[str, Any] = {"chat_id": chat_id, "name": name[:32], "creates_join_request": join_request}
        if expire_date:
            p["expire_date"] = expire_date
        if member_limit and not join_request:
            p["member_limit"] = member_limit       # Telegram refuses member_limit with join requests
        return self.call("createChatInviteLink", p)

    def revoke_invite(self, chat_id: str, link: str) -> dict[str, Any]:
        return self.call("revokeChatInviteLink", {"chat_id": chat_id, "invite_link": link})

    def join_requests(self) -> list[dict[str, Any]]:
        updates = self.call("getUpdates", {"timeout": 0, "allowed_updates": ["chat_join_request"]}) or []
        return [u["chat_join_request"] for u in updates if "chat_join_request" in u]

    def approve(self, chat_id: str, user_id: int) -> Any:
        return self.call("approveChatJoinRequest", {"chat_id": chat_id, "user_id": user_id})

    def decline(self, chat_id: str, user_id: int) -> Any:
        return self.call("declineChatJoinRequest", {"chat_id": chat_id, "user_id": user_id})

    def remove(self, chat_id: str, user_id: int, ban: bool) -> Any:
        self.call("banChatMember", {"chat_id": chat_id, "user_id": user_id, "revoke_messages": False})
        if not ban:      # remove only: lift the ban so a new invite can admit them again
            self.call("unbanChatMember", {"chat_id": chat_id, "user_id": user_id, "only_if_banned": True})
        return True


# ----- outbox -------------------------------------------------------------------------------------

def outbox(path: Path | None = None) -> dict[str, dict[str, Any]]:
    return store.latest_by(store.read(path or outbox_file()), "key")


def enqueue(key: str, kind: str, text: str, signal_id: str | None = None, path: Path | None = None) -> dict[str, Any]:
    existing = outbox(path).get(key)
    if existing:
        return {**existing, "duplicate": True}
    rec = {"record_type": "outbox", "key": key, "kind": kind, "text": text, "signal_id": signal_id,
           "status": "queued", "attempts": 0, "next_attempt_at": store.now_iso(), "created_at": store.now_iso()}
    store.append(path or outbox_file(), rec)
    return rec


def _update(key: str, path: Path | None, **fields: Any) -> dict[str, Any]:
    return store.append(path or outbox_file(), {"record_type": "outbox", "key": key, "updated_at": store.now_iso(), **fields})


def recover_after_restart(path: Path | None = None) -> list[str]:
    """Messages left `sending` by a crash become `unknown` (never re-sent automatically)."""
    keys = [k for k, r in outbox(path).items() if r.get("status") == "sending"]
    for k in keys:
        _update(k, path, status="unknown", error="process stopped during the send; check the channel, then resolve")
    return keys


def deliver(client_factory: Callable[[], ChannelClient] | None = None, mode: str | None = None,
            path: Path | None = None, log_path: Path | None = None, now: float | None = None,
            sleep: Callable[[float], None] = time.sleep, limit: int = 20) -> dict[str, int]:
    """One delivery pass over queued messages. Returns counts by result."""
    from publication import safety
    mode = mode or telegram_mode()
    counts = {"sent": 0, "dry_run": 0, "retry": 0, "failed": 0, "blocked": 0, "halted": 0, "unknown": 0}
    due = [r for r in outbox(path).values() if r.get("status") == "queued"
           and datetime.fromisoformat(r["next_attempt_at"]).timestamp() <= (now or time.time())]
    due.sort(key=lambda r: r["created_at"])
    if not due:
        return counts
    if safety.emergency_stop()["active"]:          # nothing leaves; messages stay queued for review
        counts["halted"] = len(due)
        return counts
    if mode == "production":                         # only PRODUCTION-approved content reaches the community
        from publication import signals as sig_mod, stages
        sigs, now_stages = sig_mod.load(), stages.current()
        keep = []
        for r in due:
            ok, why = safety.may_send(r, sigs, now_stages)
            if ok:
                keep.append(r)
            else:
                _update(r["key"], path, status="blocked", error=why)
                store.append(log_path or log_file(), {"key": r["key"], "mode": mode, "result": "blocked", "error": why, "at": store.now_iso()})
                counts["blocked"] += 1
        due = keep
    if mode == "dry_run":
        for r in due[:limit]:
            _update(r["key"], path, status="dry_run", mode=mode)
            store.append(log_path or log_file(), {"key": r["key"], "mode": mode, "result": "dry_run", "at": store.now_iso()})
            counts["dry_run"] += 1
        return counts
    chat = destination(mode)
    if not chat:
        for r in due[:limit]:
            store.append(log_path or log_file(), {"key": r["key"], "mode": mode, "result": "no_destination", "at": store.now_iso()})
        LOGGER.warning("community Telegram mode %s has no destination configured", mode)
        return counts
    from telegram_notifier import TelegramError
    client = (client_factory or ChannelClient)()
    try:
        for i, r in enumerate(due[:limit]):
            if i:
                sleep(MIN_INTERVAL_S)
            if safety.emergency_stop()["active"]:
                counts["halted"] += 1
                break
            attempts = int(r.get("attempts") or 0) + 1
            _update(r["key"], path, status="sending", attempts=attempts)
            try:
                res = client.send(chat, (TEST_LABEL + r["text"]) if mode == "test" else r["text"])
            except TelegramError as exc:
                if exc.retryable and not getattr(exc, "not_sent", False):
                    # Uncertain outcome (read timeout, HTTP 5xx): Telegram may have posted it. Never resend
                    # automatically; an administrator checks the channel and resolves (resolve_unknown).
                    _update(r["key"], path, status="unknown", error=f"{exc} (delivery uncertain; not resent)")
                    store.append(log_path or log_file(), {"key": r["key"], "mode": mode, "chat": mask(chat), "attempt": attempts,
                                                          "result": "unknown", "error": str(exc), "at": store.now_iso()})
                    counts["unknown"] += 1
                    continue
                final = not exc.retryable or attempts >= MAX_ATTEMPTS
                wait = exc.retry_after or min(MAX_BACKOFF_S, 5.0 * 2 ** (attempts - 1))
                nxt = datetime.now(timezone.utc) + timedelta(seconds=wait)
                _update(r["key"], path, status="failed" if final else "queued", error=str(exc),
                        next_attempt_at=nxt.isoformat())
                store.append(log_path or log_file(), {"key": r["key"], "mode": mode, "chat": mask(chat), "attempt": attempts,
                                                      "result": "failed" if final else "retry", "error": str(exc), "at": store.now_iso()})
                counts["failed" if final else "retry"] += 1
                continue
            _update(r["key"], path, status="sent", mode=mode, message_id=(res or {}).get("message_id"), sent_at=store.now_iso())
            store.append(log_path or log_file(), {"key": r["key"], "mode": mode, "chat": mask(chat), "attempt": attempts,
                                                  "result": "sent", "message_id": (res or {}).get("message_id"), "at": store.now_iso()})
            counts["sent"] += 1
    finally:
        client.close()
    return counts


def resolve_unknown(key: str, delivered: bool, by: str, path: Path | None = None) -> dict[str, Any]:
    rec = outbox(path).get(key)
    if not rec or rec.get("status") != "unknown":
        raise ValueError("no unknown delivery with that key")
    audit("resolve_unknown", by, {"key": key, "delivered": delivered})
    return _update(key, path, status="sent" if delivered else "queued", error=None,
                   next_attempt_at=store.now_iso(), resolved_by=by)


def audit(action: str, by: str, detail: dict[str, Any]) -> None:
    store.append(audit_file(), {"action": action, "by": by, "detail": detail, "at": store.now_iso()})


# ----- community administration ---------------------------------------------------------------------

def community_chat() -> str:
    chat = os.getenv("TRADEDEN_COMMUNITY_CHAT_ID", "").strip()
    if not chat:
        raise ValueError("TRADEDEN_COMMUNITY_CHAT_ID is not configured")
    return chat


def create_invite(name: str, by: str, expire_hours: float | None = 72, member_limit: int | None = 1,
                  join_request: bool = False, client: ChannelClient | None = None) -> dict[str, Any]:
    chat = community_chat()
    c = client or ChannelClient()
    expire = int(time.time() + expire_hours * 3600) if expire_hours else None
    res = c.create_invite(chat, name, expire, member_limit, join_request)
    rec = store.append(invites_file(), {"record_type": "invite", "invite_link": res["invite_link"], "name": name,
                                        "expire_date": expire, "member_limit": member_limit if not join_request else None,
                                        "creates_join_request": join_request, "revoked": False,
                                        "created_by": by, "created_at": store.now_iso()})
    audit("create_invite", by, {"name": name, "expire_hours": expire_hours, "member_limit": member_limit, "join_request": join_request})
    return rec


def invites() -> list[dict[str, Any]]:
    return list(store.latest_by(store.read(invites_file()), "invite_link").values())


def revoke_invite(link: str, by: str, client: ChannelClient | None = None) -> dict[str, Any]:
    known = store.latest_by(store.read(invites_file()), "invite_link")
    if link not in known:
        raise ValueError("unknown invite link")
    (client or ChannelClient()).revoke_invite(community_chat(), link)
    audit("revoke_invite", by, {"name": known[link].get("name")})
    return store.append(invites_file(), {"record_type": "invite", "invite_link": link, "revoked": True,
                                         "revoked_by": by, "revoked_at": store.now_iso()})


def member_action(action: str, user_id: int, by: str, client: ChannelClient | None = None) -> dict[str, Any]:
    c = client or ChannelClient()
    chat = community_chat()
    if action == "approve":
        c.approve(chat, user_id)
    elif action == "decline":
        c.decline(chat, user_id)
    elif action in ("remove", "ban"):
        c.remove(chat, user_id, ban=action == "ban")
    else:
        raise ValueError("action must be approve, decline, remove or ban")
    audit(f"member_{action}", by, {"user_id": user_id})
    return store.append(members_file(), {"record_type": "member", "user_id": user_id, "status": action,
                                         "by": by, "at": store.now_iso()})
