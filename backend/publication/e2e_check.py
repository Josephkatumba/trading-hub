"""End-to-end check of the community publication pipeline, in an isolated sandbox.

    python -m publication.e2e_check            # full pipeline, Telegram in dry_run (nothing is sent)
    python -m publication.e2e_check --send     # same, and the messages really go to the TEST destination

What it runs: the real engine worker (publication.service.run_worker) reading a sandbox Strategy Bank log,
the real scorer, gate, signal builder, outbox, Telegram delivery, outcome tracker and restart recovery.
Everything is written to a temporary data directory: the live strategy stages, signals, outbox, paper
record and cursor are never read or changed. The synthetic strategy is PRODUCTION in the sandbox only.

The levels are deliberately off-market (XAUUSD at 1000) and every message sent in test mode starts with
telegram_channel.TEST_LABEL, so nobody can mistake it for a trading signal. Destination: the
TRADEDEN_COMMUNITY_TEST_CHAT_ID, else the operator chat TRADEDEN_TELEGRAM_CHAT_ID. Never the community chat.

Nothing here can place a trade: no broker module is imported, and the run fails if one appears.
The result is written to data/ops/e2e/publication-e2e-<time>.json in the real data directory.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[1]
GOOD = {"htf_h4": "with", "htf_d1": "with", "structure": "with", "extension": "pullback", "room": "clear",
        "target_vs_level": "clear", "macd": "with_rising", "di": "with", "rsi": "50-65", "atr_ratio": "0.75-1",
        "stop_atr": "1-2", "regime_trend": "with", "session": "LONDON", "tick_activity": "normal", "regime": "TRENDING"}
WEAK = {**GOOD, "htf_h4": "against", "htf_d1": "against", "structure": "against", "extension": ">2.5", "macd": "against",
        "di": "against", "room": "<0.5R"}
REQUIRED_FIELDS = ("Instrument:", "Direction:", "Entry Zone:", "Stop Loss:", "Take Profit:", "Risk-to-Reward:",
                   "Exit plan:", "Strategy:", "Timeframe:", "Reason for Entry:", "Invalidation:", "Valid until:")


def _load_env() -> None:
    path = BACKEND / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def bank_signal(sid: str, strategy: str, symbol: str, entry: float, stop: float, tp: float, confirmed: datetime,
                features: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"record_type": "bank_signal", "signal_id": sid, "strategy_key": strategy,
            "strategy_name": "E2E pipeline test (synthetic)", "symbol": symbol, "direction": "LONG", "timeframe": "M15",
            "confirmed_at": confirmed.isoformat(), "detected_at": confirmed.isoformat(), "entry": entry,
            "stop_loss": stop, "take_profit": tp, "spread": 0.2, "atr": 8.0, "executable": True,
            "quality": {"features": features, "expected_r": 0.05},
            "time_exit_at": (confirmed + timedelta(hours=8)).isoformat(),
            "regime": {"regime": "STRONG_UPTREND", "in_design_regime": True},
            "explanation": "Synthetic end-to-end pipeline test. Off-market levels; not a market setup.", **extra}


def _wait(cond, timeout: float, step: float = 0.25) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


def run(send: bool) -> dict[str, Any]:
    _load_env()
    real_data = Path(os.getenv("TRADING_HUB_DATA_DIR") or (BACKEND / "data"))
    dest = (os.getenv("TRADEDEN_COMMUNITY_TEST_CHAT_ID") or os.getenv("TRADEDEN_TELEGRAM_CHAT_ID") or "").strip()
    sandbox = Path(tempfile.mkdtemp(prefix="tradeden-e2e-"))
    os.environ.update({"TRADING_HUB_DATA_DIR": str(sandbox), "TRADEDEN_COMMUNITY_MANUAL_APPROVAL": "0",
                       "TRADEDEN_COMMUNITY_TELEGRAM_MODE": "test" if send else "dry_run",
                       "TRADEDEN_COMMUNITY_TEST_CHAT_ID": dest})
    os.environ.pop("TRADEDEN_COMMUNITY_CHAT_ID", None)          # the community chat is never a target here
    os.environ.pop("TRADEDEN_PUBLICATION_EMERGENCY_STOP", None)

    from publication import signals as sig_mod, stages, store, telegram_channel as tc
    from publication.config import publication_dir, telegram_mode
    from publication.service import run_worker
    checks: dict[str, dict[str, Any]] = {}

    def check(name: str, ok: bool, detail: Any = "") -> None:
        checks[name] = {"ok": bool(ok), "detail": detail}

    assert publication_dir().resolve().is_relative_to(sandbox.resolve()), "sandbox not active"
    check("sandbox_isolated", True, "all publication files in a temporary directory")
    check("telegram_mode", telegram_mode() == ("test" if send else "dry_run"), telegram_mode())

    # 1. Telegram destination preflight (bot works, destination reachable)
    if send:
        if not dest or not tc.token():
            check("telegram_preflight", False, "bot token or test destination missing")
            return _finish(checks, sandbox, real_data, send)
        client = tc.ChannelClient()
        try:
            me = client.call("getMe", {})
            chat = client.get_chat(dest)
            check("telegram_preflight", bool(me.get("is_bot")) and bool(chat.get("id")),
                  f"bot @{me.get('username')}; destination type {chat.get('type')} {tc.mask(dest)}")
        except Exception as exc:          # noqa: BLE001
            check("telegram_preflight", False, f"{type(exc).__name__}: {str(exc)[:200]}")
            return _finish(checks, sandbox, real_data, send)
        finally:
            client.close()

    # 2. sandbox stages: one PRODUCTION strategy, one EXPERIMENTAL
    stages._record("e2e_prod", "PRODUCTION", "e2e_check", "sandbox fixture only", None, None)
    stages._record("e2e_exp", "EXPERIMENTAL", "e2e_check", "sandbox fixture only", None, None)
    bank = sandbox / "bank_signals.jsonl"
    bank.write_text("", encoding="utf-8")
    now = datetime.now(timezone.utc)
    confirmed = (now - timedelta(minutes=50)).replace(second=0, microsecond=0)
    confirmed -= timedelta(minutes=confirmed.minute % 15)
    t0 = confirmed.timestamp()
    phase = {"bars": False}

    def bars(symbol: str, tf: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        if not phase["bars"] or symbol != "XAUUSD":
            return []
        return [{"time": t0, "open": 1000.0, "high": 1012.0, "low": 1001.0, "close": 1008.0, "spread": 0.2},      # +1.2R: no partial
                {"time": t0 + 900, "open": 1008.0, "high": 1031.0, "low": 1005.0, "close": 1029.0, "spread": 0.2}]  # target 1030

    def start_worker():
        stop = threading.Event()
        t = threading.Thread(target=run_worker, args=(stop, bars, bank, 0.5), daemon=True, name="e2e-publication")
        t.start()
        return stop, t

    def append(*recs: dict[str, Any]) -> None:
        with bank.open("a", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r) + "\n")

    def decisions() -> list[dict[str, Any]]:
        return store.read(publication_dir() / "decisions.jsonl")

    def box() -> dict[str, dict[str, Any]]:
        return tc.outbox()

    done_status = ("sent",) if send else ("dry_run",)
    # 3. worker 1: intake, scoring, gate, publication, delivery
    stop, thread = start_worker()
    time.sleep(1.5)                                         # first pass sets the cursor at the end of the log
    a = bank_signal("e2e_A", "e2e_prod", "XAUUSD", 1000.0, 990.0, 1030.0, confirmed, GOOD)
    append(a, a,                                                                          # A twice (duplicate line)
           bank_signal("e2e_B", "e2e_prod", "NAS100", 1000.0, 990.0, 1030.0, confirmed, GOOD),     # same strategy again
           bank_signal("e2e_C", "e2e_prod", "EURUSD", 1.0, 0.99, 1.003, confirmed, WEAK),          # poor quality / R:R
           bank_signal("e2e_D", "e2e_exp", "BTCUSD", 1000.0, 990.0, 1030.0, confirmed, GOOD))      # not PRODUCTION
    ok = _wait(lambda: len(decisions()) >= 4 and any(r["kind"] == "signal" and r["status"] in done_status
                                                      for r in box().values()), 60)
    check("worker_intake", ok, f"{len(decisions())} decisions")
    by = {d["candidate_id"]: d for d in decisions()}
    check("qualified_signal_published", by.get("e2e_A", {}).get("outcome") == "published",
          by.get("e2e_A", {}).get("reasons"))
    check("duplicate_line_ignored", sum(1 for d in decisions() if d["candidate_id"] == "e2e_A") == 1)
    check("same_strategy_second_signal_blocked", by.get("e2e_B", {}).get("outcome") == "rejected", by.get("e2e_B", {}).get("reasons"))
    check("poor_quality_rejected", by.get("e2e_C", {}).get("outcome") == "rejected", by.get("e2e_C", {}).get("reasons"))
    check("non_production_rejected", by.get("e2e_D", {}).get("outcome") == "rejected", by.get("e2e_D", {}).get("reasons"))
    sigs = sig_mod.load()
    check("one_signal_recorded", len(sigs) == 1, list(sigs))
    s = next(iter(sigs.values()), {})
    text = next((r["text"] for r in box().values() if r["kind"] == "signal"), "")
    missing = [f for f in REQUIRED_FIELDS if f not in text]
    check("message_has_required_fields", not missing, {"missing": missing})
    check("risk_math", s and abs(s["rr"]["main"] - 3.0) < 1e-9 and 0 < s["rr"]["net_main"] < 3.0 and abs(s["risk_price"] - 10.0) < 1e-9,
          {"rr": s.get("rr"), "risk": s.get("risk_price"), "cost": s.get("cost_price")})
    check("validated_exit_plan", s and (s["tp1"], s["tp2"], s["exit_plan"]["fractions"], s["exit_plan"]["breakeven_after_tp1"])
          == (1030.0, None, [1.0], False), s.get("exit_plan"))
    check("strategy_time_exit_used", s and s.get("hold_until") == (confirmed + timedelta(hours=8)).isoformat(),
          {"entry_valid_until": s.get("entry_valid_until"), "hold_until": s.get("hold_until")})
    sent_signal = next((r for r in box().values() if r["kind"] == "signal"), {})
    check("signal_delivered", sent_signal.get("status") in done_status,
          {"status": sent_signal.get("status"), "message_id": sent_signal.get("message_id")})

    # 4. simulated crash and restart
    stop.set()
    thread.join(15)
    tc.enqueue("e2e:crash-probe", "update", "crash probe: must never be sent", None)
    tc._update("e2e:crash-probe", None, status="sending", attempts=1)           # process died mid-send
    cursor = json.loads((publication_dir() / "cursor.json").read_text())
    append({**a, "outcome_status": "TARGET_HIT", "outcome_at": now.isoformat()})  # bank resolves A after the restart
    phase["bars"] = True
    stop, thread = start_worker()
    ok = _wait(lambda: sum(1 for r in box().values() if r["kind"] == "update" and r["status"] in done_status) >= 1, 60)
    time.sleep(3.0)
    stop.set()
    thread.join(15)
    check("restart_cursor_persisted", cursor.get("bank_offset", 0) > 0, cursor)
    check("crash_mid_send_not_resent", box().get("e2e:crash-probe", {}).get("status") == "unknown",
          box().get("e2e:crash-probe", {}).get("status"))
    check("resolved_bank_record_not_republished",
          sum(1 for d in decisions() if d["candidate_id"] == "e2e_A") == 1 and len(sig_mod.load()) == 1)
    s = sig_mod.load()[s["signal_id"]] if s else {}
    states = [e["state"] for e in s.get("events", [])]
    check("tracking_take_profit", states == ["NEW", "ACTIVE", "TP1_HIT"] and s.get("closed"), states)
    paper_r = 3.0 - float(s.get("commission_price") or 0.0) / 10.0          # bank R (ask entry, bid exit) - commission
    check("realized_r_matches_paper_basis", s.get("realized_r") is not None and abs(s["realized_r"] - round(paper_r, 3)) < 1e-9,
          {"realized_r": s.get("realized_r"), "paper_basis": round(paper_r, 4)})
    updates = sorted((r for r in box().values() if r["kind"] == "update" and r["key"] != "e2e:crash-probe"), key=lambda r: r["created_at"])
    check("updates_delivered", len(updates) == 1 and all(u["status"] in done_status for u in updates),
          [{"status": u["status"], "message_id": u.get("message_id")} for u in updates])
    check("updates_reference_original", all(f"Original signal: {s.get('signal_id')}" in u["text"] for u in updates))

    # 5. a second restart changes nothing (no duplicate tracking events or messages)
    before = (len(store.read(sig_mod.signals_file())), len(store.read(tc.log_file())))
    stop, thread = start_worker()
    time.sleep(3.0)
    stop.set()
    thread.join(15)
    after = (len(store.read(sig_mod.signals_file())), len(store.read(tc.log_file())))
    check("second_restart_idempotent", before == after, {"before": before, "after": after})

    # 6. no execution path
    loaded = sorted(m for m in sys.modules if m.lower().startswith(("metatrader5", "ctrader_openapi", "quant_live")))
    check("no_execution_modules_loaded", not loaded, loaded)
    sent_log = [r for r in store.read(tc.log_file()) if r.get("result") == "sent"]
    check("telegram_messages_sent", (len(sent_log) == 2) if send else (len(sent_log) == 0),
          [{"key": r["key"], "message_id": r.get("message_id")} for r in sent_log])
    return _finish(checks, sandbox, real_data, send, signal_text=text)


def _finish(checks: dict[str, Any], sandbox: Path, real_data: Path, send: bool, signal_text: str = "") -> dict[str, Any]:
    result = {"record_type": "publication_e2e", "at": datetime.now(timezone.utc).isoformat(), "send": send,
              "ok": all(c["ok"] for c in checks.values()), "passed": sum(c["ok"] for c in checks.values()),
              "total": len(checks), "checks": checks, "sandbox": str(sandbox), "signal_message": signal_text}
    out = real_data / "ops" / "e2e"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"publication-e2e-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--send", action="store_true", help="deliver to the TEST destination (labelled test messages)")
    args = ap.parse_args()
    res = run(args.send)
    print(json.dumps({k: v for k, v in res.items() if k != "signal_message"}, indent=1, default=str))
    raise SystemExit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
