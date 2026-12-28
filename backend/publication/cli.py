"""Administrator CLI for the publication pipeline and the Telegram community. Run from backend/:

  python -m publication.cli status                       mode, destinations, stages, outbox
  python -m publication.cli discover                     chats the bot can see (find the channel id)
  python -m publication.cli test                         queue + deliver a test message in the current mode
  python -m publication.cli invite "Name" [--hours 72] [--limit 1] [--request]
  python -m publication.cli invites                      list invite links
  python -m publication.cli revoke <invite_link>
  python -m publication.cli join-requests                pending join requests (for --request links)
  python -m publication.cli member <approve|decline|remove|ban> <user_id>
  python -m publication.cli approvals                    signals waiting for approval
  python -m publication.cli approve <approval_id> | reject <approval_id>
  python -m publication.cli cancel <signal_id> "reason" [--price P]
  python -m publication.cli stages                       strategy lifecycle and next-step requirements
  python -m publication.cli promote <strategy> <STAGE> "reason" [--owner-approved]
  python -m publication.cli suspend <strategy> "reason"
  python -m publication.cli summary daily|weekly         queue a performance summary
  python -m publication.cli deliver                      one delivery pass now
  python -m publication.cli governance-run [--dry-run]   autonomous promotion/demotion pass now
  python -m publication.cli governance-report [--date YYYY-MM-DD]
  python -m publication.cli publication-status           is community publishing armed, and why not
  python -m publication.cli emergency-stop on|off ["reason"]
  python -m publication.cli telegram-verify [--send-test | --permissions-only]
                                                  check destination + bot rights (+ test message; or none)

Reads backend/.env like the engine. Never prints the bot token.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def _load_env() -> None:
    path = Path(__file__).resolve().parents[1] / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def main() -> None:
    _load_env()
    from publication import performance, stages, telegram_channel as tc
    from publication.config import manual_approval, telegram_mode
    from publication.service import Pipeline

    ap = argparse.ArgumentParser(prog="publication.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("status", "discover", "test", "invites", "join-requests", "approvals", "stages", "deliver", "paper", "leaderboard"):
        sub.add_parser(name)
    p = sub.add_parser("invite"); p.add_argument("name"); p.add_argument("--hours", type=float, default=72)
    p.add_argument("--limit", type=int, default=1); p.add_argument("--request", action="store_true")
    p = sub.add_parser("revoke"); p.add_argument("link")
    p = sub.add_parser("member"); p.add_argument("action"); p.add_argument("user_id", type=int)
    for name in ("approve", "reject"):
        p = sub.add_parser(name); p.add_argument("approval_id")
    p = sub.add_parser("cancel"); p.add_argument("signal_id"); p.add_argument("reason"); p.add_argument("--price", type=float)
    p = sub.add_parser("promote"); p.add_argument("strategy"); p.add_argument("stage"); p.add_argument("reason")
    p.add_argument("--owner-approved", action="store_true")
    p = sub.add_parser("suspend"); p.add_argument("strategy"); p.add_argument("reason")
    p = sub.add_parser("governance-run"); p.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("governance-report"); p.add_argument("--date")
    sub.add_parser("publication-status")
    p = sub.add_parser("emergency-stop"); p.add_argument("state", choices=("on", "off")); p.add_argument("reason", nargs="?", default="")
    p = sub.add_parser("telegram-verify"); p.add_argument("--send-test", action="store_true")
    p.add_argument("--permissions-only", action="store_true", help="verify without posting anything (owner decision)")
    p = sub.add_parser("summary"); p.add_argument("period", choices=("daily", "weekly"))
    p = sub.add_parser("paper-sync"); p.add_argument("--since", default=None)
    p = sub.add_parser("paper-report"); p.add_argument("period", choices=("daily", "weekly", "monthly")); p.add_argument("--strategy")
    sub.add_parser("paper-verify")
    a = ap.parse_args()
    who = f"cli:{os.getenv('USERNAME') or os.getenv('USER') or 'admin'}"
    out = lambda x: print(json.dumps(x, indent=2, default=str))

    if a.cmd == "status":
        out({"mode": telegram_mode(), "manual_approval": manual_approval(), "destination_configured": bool(tc.destination()),
             "bot_token": bool(tc.token()), "stages": {k: v["to"] for k, v in stages.current().items()},
             "outbox": {k: v["status"] for k, v in tc.outbox().items()}})
    elif a.cmd == "discover":
        c = tc.ChannelClient()
        ups = c.call("getUpdates", {"timeout": 0, "allowed_updates": ["channel_post", "message", "my_chat_member"]}) or []
        chats = {}
        for u in ups:
            for key in ("channel_post", "message", "my_chat_member"):
                chat = (u.get(key) or {}).get("chat")
                if chat:
                    chats[chat["id"]] = {"type": chat.get("type"), "title": chat.get("title") or chat.get("username")}
        out(chats or "no chats seen: add the bot to the channel as admin, post one message there, then run discover again")
    elif a.cmd == "test":
        from datetime import datetime, timezone
        key = f"test:{datetime.now(timezone.utc).isoformat()}"
        tc.enqueue(key, "test", f"TradeDen community test message ({telegram_mode()} mode). No signal.")
        tc.audit("test_message", who, {"mode": telegram_mode()})
        out({"delivery": tc.deliver(), "status": tc.outbox()[key]["status"]})
    elif a.cmd == "invite":
        out(tc.create_invite(a.name, who, a.hours or None, a.limit or None, a.request))
    elif a.cmd == "invites":
        out(tc.invites())
    elif a.cmd == "revoke":
        out(tc.revoke_invite(a.link, who))
    elif a.cmd == "join-requests":
        out([{"user_id": r["from"]["id"], "name": r["from"].get("first_name"), "username": r["from"].get("username")}
             for r in tc.ChannelClient().join_requests()])
    elif a.cmd == "member":
        out(tc.member_action(a.action, a.user_id, who))
    elif a.cmd == "approvals":
        out([{"approval_id": k, "symbol": v["candidate"]["symbol"], "direction": v["candidate"]["direction"],
              "strategy": v["candidate"]["strategy"], "score": v["assessment"]["score"], "expires_at": v["expires_at"]}
             for k, v in Pipeline().approvals().items() if v["status"] == "pending"])
    elif a.cmd in ("approve", "reject"):
        out(Pipeline().resolve_approval(a.approval_id, a.cmd == "approve", who))
    elif a.cmd == "cancel":
        out(Pipeline().cancel(a.signal_id, a.reason, who, a.price))
    elif a.cmd == "stages":
        from publication import paper
        from publication.leaderboard import independent_results
        pipe = Pipeline()
        ind = independent_results()
        rows = []
        for name, rec in sorted(stages.current().items()):
            nxt = stages.NEXT.get(rec["to"])
            fwd = paper.forward_record(name)
            rows.append({"strategy": name, "stage": rec["to"], "reason": rec["reason"], "next": nxt,
                         "missing": stages.check(name, nxt, pipe.hist.get(name), fwd, independent=ind.get(name))["failed"] if nxt else None})
        out(rows)
    elif a.cmd == "promote":
        from publication import paper
        pipe = Pipeline()
        fwd = paper.forward_record(a.strategy)
        out(stages.transition(a.strategy, a.stage.upper(), who, a.reason, pipe.hist.get(a.strategy), fwd, a.owner_approved))
    elif a.cmd == "suspend":
        out(stages.suspend(a.strategy, a.reason, by=who) or "already suspended")
    elif a.cmd == "summary":
        out(Pipeline().queue_summary(a.period))
    elif a.cmd == "deliver":
        out(tc.deliver())
    elif a.cmd == "paper-sync":
        from publication import paper
        out(paper.sync(**({"since": a.since} if a.since else {})))
    elif a.cmd == "governance-run":
        from publication import governance
        r = governance.run(dry_run=a.dry_run)
        if not a.dry_run:
            governance.report()
        out({**{k: r[k] for k in ("run_id", "dry_run", "autonomy", "counts")},
             "changes": [{k: x[k] for k in ("strategy", "action", "from", "to", "failed")} for x in r["rows"] if x["action"] in ("promoted", "demoted", "suspended")]})
    elif a.cmd == "governance-report":
        from publication import governance
        print(governance.markdown(governance.report(a.date)))
    elif a.cmd == "publication-status":
        from publication import safety
        out(safety.status())
    elif a.cmd == "emergency-stop":
        from publication import safety
        out(safety.set_emergency_stop(a.state == "on", "cli", a.reason))
    elif a.cmd == "telegram-verify":
        from publication import safety
        out({k: v for k, v in safety.verify_telegram(a.send_test, "cli", permissions_only=a.permissions_only).items() if k != "fingerprint"})
    elif a.cmd == "paper-report":
        from publication import paper
        out(paper.report(a.period, strategy=a.strategy))
    elif a.cmd == "paper-verify":
        from publication import paper
        out(paper.verify())
    elif a.cmd == "paper":
        from publication import paper
        out(paper.summary())
    elif a.cmd == "leaderboard":
        from publication import leaderboard
        board = leaderboard.build()
        out([{"strategy": r["strategy"], "verdict": r["verdict"], "stage": r["stage"], "floor_r": r["evidence_floor_r"],
              "dev": r["historical"]["development_r"], "test": r["historical"]["test_r"],
              "independent": (r["independent"] or {}).get("expectancy_r"), "forward": r["forward"].get("expectancy_r"),
              "forward_n": r["forward"].get("signals")} for r in board["strategies"]])


if __name__ == "__main__":
    main()
