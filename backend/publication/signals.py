"""Published-signal records, lifecycle states and the professional message format.

States: NEW -> WAITING_FOR_ENTRY -> ACTIVE -> TP1_HIT -> TP2_HIT -> TP3_HIT, with STOP_LOSS_HIT,
CANCELLED and EXPIRED as the other endings. Each change is a new event in signals.jsonl that
references the signal; nothing is edited or deleted, so every loss stays on record.

Exit plan (stated in every message, applied by the tracker):
  three targets: close 50% at TP1, 30% at TP2, 20% at TP3; two targets: 50% / 50%
  after TP1 the stop on the remainder moves to the entry (breakeven)
"""
from __future__ import annotations

import html
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from publication import store
from publication.config import EAT, POLICY, Policy, publication_dir
from publication.scoring import geometry

STATES = ("NEW", "WAITING_FOR_ENTRY", "ACTIVE", "TP1_HIT", "TP2_HIT", "TP3_HIT",
          "STOP_LOSS_HIT", "CANCELLED", "EXPIRED")
TERMINAL = ("TP3_HIT", "STOP_LOSS_HIT", "CANCELLED", "EXPIRED")
TRANSITIONS = {
    "NEW": ("WAITING_FOR_ENTRY", "ACTIVE", "CANCELLED"),
    "WAITING_FOR_ENTRY": ("ACTIVE", "CANCELLED", "EXPIRED"),
    "ACTIVE": ("TP1_HIT", "STOP_LOSS_HIT", "CANCELLED", "EXPIRED"),
    "TP1_HIT": ("TP2_HIT", "STOP_LOSS_HIT", "CANCELLED", "EXPIRED"),
    "TP2_HIT": ("TP3_HIT", "STOP_LOSS_HIT", "CANCELLED", "EXPIRED"),
}
DISCLAIMER = ("Risk warning: trading leveraged products carries a high risk of loss. This is a "
              "hypothetical signal for information only, not financial advice and not an executed trade. "
              "Past results do not guarantee future results. Risk only what you can afford to lose.")


class TransitionError(ValueError):
    pass


def signals_file() -> Path:
    return publication_dir() / "signals.jsonl"


def is_terminal(state: str, has_tp3: bool) -> bool:
    return state in TERMINAL or (state == "TP2_HIT" and not has_tp3)


def eat_text(value: datetime | str | None) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value is None:
        return "-"
    return value.astimezone(EAT).strftime("%d %b %Y, %H:%M EAT")


def _p(x: float | None, digits: int) -> str:
    return "-" if x is None else f"{x:.{digits}f}"


def digits_for(price: float) -> int:
    return 2 if price >= 100 else 3 if price >= 10 else 5


def build(candidate: dict[str, Any], assessment: dict[str, Any], scope: str, stage: str,
          policy: Policy = POLICY, now: datetime | None = None) -> dict[str, Any]:
    """Signal record from an approved candidate. Raises ValueError when levels cannot be computed reliably."""
    geo = geometry(candidate)
    if not geo["ok"]:
        raise ValueError(f"levels not reliable: {geo['reason']}")
    now = now or datetime.now(timezone.utc)
    long = candidate["direction"] == "LONG"
    sign = 1 if long else -1
    entry, stop = float(candidate["entry"]), float(candidate["stop"])
    risk = geo["risk"]
    targets = [float(t) for t in candidate["targets"]]
    main = targets[1] if len(targets) > 1 else targets[0]
    tp1 = targets[0] if len(targets) > 1 else entry + sign * risk
    tp3 = targets[2] if len(targets) > 2 else None
    if sign * (main - tp1) <= 0:
        raise ValueError("TP1 is not before TP2")
    pending = candidate.get("entry_type") == "PENDING"
    zone = candidate.get("entry_zone")
    if pending and zone:
        lo, hi = sorted(float(z) for z in zone)
    else:
        lo, hi = entry - 0.1 * risk, entry + 0.1 * risk
    tfm = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}.get(str(candidate.get("timeframe")), 15)
    r = lambda t: round(sign * (t - entry) / risk, 2)
    f = candidate.get("features") or {}
    bias = {"with": "Bullish" if long else "Bearish", "against": "Bearish" if long else "Bullish"}.get(f.get("htf_h4"), "Neutral")
    sid = f"TD-{now.astimezone(EAT).strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"
    return {
        "record_type": "signal", "signal_id": sid, "scope": scope, "stage_at_publication": stage,
        "candidate_id": candidate.get("candidate_id"), "source": candidate.get("source"),
        "strategy": candidate.get("strategy"), "strategy_name": candidate.get("strategy_name") or candidate.get("strategy"),
        "strategy_version": candidate.get("strategy_version"),
        "symbol": candidate["symbol"], "direction": candidate["direction"], "timeframe": candidate.get("timeframe"),
        "entry_type": "PENDING" if pending else "MARKET",
        "entry_zone": [lo, hi], "entry_ref": entry, "stop_loss": stop, "tp1": tp1, "tp2": main, "tp3": tp3,
        "rr": {"tp1": r(tp1), "tp2": r(main), "tp3": r(tp3) if tp3 is not None else None, "net_tp2": assessment.get("net_rr")},
        "risk_price": risk, "cost_price": geo["cost"], "htf_bias": bias,
        "score": assessment["score"], "classification": assessment["classification"],
        "components": assessment["components"], "not_measured": assessment.get("not_measured", []),
        "reason": candidate.get("reason") or "", "invalidation": candidate.get("invalidation") or
        f"Setup is cancelled if price trades through {stop:.{digits_for(entry)}f} before entry, or the entry is not filled in time.",
        "session": f.get("session"), "regime": f.get("regime"),
        "exit_plan": {"fractions": list(policy.exit_fractions_3 if tp3 is not None else policy.exit_fractions_2),
                      "breakeven_after_tp1": policy.breakeven_after_tp1},
        "published_at": now.isoformat(),
        # outcome tracking starts with the bar that opens when the confirming bar closed
        "track_from": candidate.get("confirmed_at") or now.isoformat(),
        "entry_valid_until": (now + timedelta(minutes=tfm * policy.entry_valid_bars)).isoformat(),
        "hold_until": (now + timedelta(hours=policy.max_hold_hours)).isoformat(),
    }


def record(signal: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    path = path or signals_file()
    store.append(path, signal)
    first = "WAITING_FOR_ENTRY" if signal["entry_type"] == "PENDING" else "ACTIVE"
    store.append(path, _event(signal["signal_id"], "NEW", None, "published"))
    store.append(path, _event(signal["signal_id"], first, signal["entry_ref"] if first == "ACTIVE" else None,
                              "market entry at the executable price" if first == "ACTIVE" else "waiting for the entry zone",
                              at=signal["published_at"]))
    return signal


def _event(sid: str, state: str, price: float | None, note: str, at: str | None = None,
           realized_r: float | None = None, ref: str | None = None, ambiguous: bool = False,
           bar_time: float | None = None) -> dict[str, Any]:
    return {"bar_time": bar_time, "record_type": "signal_event", "signal_id": sid, "event_id": f"ev_{secrets.token_hex(6)}",
            "state": state, "at": at or store.now_iso(), "price": price, "note": note,
            "realized_r": realized_r, "ref": ref, "ambiguous": ambiguous, "recorded_at": store.now_iso()}


def load(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """{signal_id: signal + 'state', 'events', 'realized_r', 'closed'} folded from the store."""
    out: dict[str, dict[str, Any]] = {}
    for row in store.read(path or signals_file()):
        if row.get("record_type") == "signal":
            out[row["signal_id"]] = {**row, "state": None, "events": [], "realized_r": None, "closed": False}
        elif row.get("record_type") == "signal_event" and row.get("signal_id") in out:
            s = out[row["signal_id"]]
            s["events"].append(row)
            s["state"] = row["state"]
            if row.get("realized_r") is not None:
                s["realized_r"] = row["realized_r"]
            s["closed"] = is_terminal(row["state"], s.get("tp3") is not None)
    return out


def transition(signal: dict[str, Any], state: str, price: float | None, note: str, at: str | None = None,
               realized_r: float | None = None, ambiguous: bool = False, path: Path | None = None,
               bar_time: float | None = None) -> dict[str, Any]:
    cur = signal.get("state") or "NEW"
    if is_terminal(cur, signal.get("tp3") is not None):
        raise TransitionError(f"{signal['signal_id']} is closed ({cur})")
    if state not in TRANSITIONS.get(cur, ()):
        raise TransitionError(f"{cur} -> {state} is not a valid transition")
    if state == "TP3_HIT" and signal.get("tp3") is None:
        raise TransitionError("signal has no TP3")
    ev = _event(signal["signal_id"], state, price, note, at=at, realized_r=realized_r,
                ref=signal["signal_id"], ambiguous=ambiguous, bar_time=bar_time)
    store.append(path or signals_file(), ev)
    signal["events"].append(ev)
    signal["state"] = state
    if realized_r is not None:
        signal["realized_r"] = realized_r
    signal["closed"] = is_terminal(state, signal.get("tp3") is not None)
    return ev


# ----- messages -------------------------------------------------------------------------------

def signal_message(s: dict[str, Any]) -> str:
    d = digits_for(s["entry_ref"])
    e = html.escape
    lo, hi = s["entry_zone"]
    rr = s["rr"]
    tp3 = f"\nTake Profit 3: <b>{_p(s['tp3'], d)}</b> ({rr['tp3']}R)" if s.get("tp3") is not None else ""
    plan = "/".join(f"{int(x * 100)}%" for x in s["exit_plan"]["fractions"])
    entry_kind = "Pending entry (limit in zone)" if s["entry_type"] == "PENDING" else "Market entry"
    return (
        f"<b>TradeDen signal {e(s['signal_id'])}</b>\n"
        f"Instrument: <b>{e(s['symbol'])}</b>\n"
        f"Direction: <b>{'BUY' if s['direction'] == 'LONG' else 'SELL'}</b> ({entry_kind})\n"
        f"Entry Zone: <b>{_p(lo, d)} – {_p(hi, d)}</b>\n"
        f"Stop Loss: <b>{_p(s['stop_loss'], d)}</b>\n"
        f"Take Profit 1: <b>{_p(s['tp1'], d)}</b> ({rr['tp1']}R)\n"
        f"Take Profit 2: <b>{_p(s['tp2'], d)}</b> ({rr['tp2']}R){tp3}\n"
        f"Risk-to-Reward: 1:{rr['tp2']} to TP2 (1:{rr['net_tp2']} after costs)\n"
        f"Exit plan: close {plan} at the targets; move stop to entry after TP1\n"
        f"Timeframe: {e(str(s.get('timeframe')))}\n"
        f"Higher Timeframe Bias: {e(s['htf_bias'])}\n"
        f"Strategy: {e(str(s.get('strategy_name')))}\n"
        f"Setup checklist: <b>{s['score']:.0f}/100</b> ({e(s['classification'].replace('_', ' ').title())}; a checklist, not a probability)\n"
        f"Strategy evidence: {e(s.get('evidence_text') or 'not recorded')}\n"
        f"Reason for Entry: {e(s.get('reason') or '-')}\n"
        f"Invalidation: {e(s.get('invalidation') or '-')}\n"
        f"Valid until: {eat_text(s['entry_valid_until'])}\n"
        f"Timestamp: {eat_text(s['published_at'])}\n\n"
        f"<i>{e(DISCLAIMER)}</i>"
    )


LABELS = {"WAITING_FOR_ENTRY": "Waiting for entry", "ACTIVE": "Entry filled — signal active", "TP1_HIT": "TP1 hit",
          "TP2_HIT": "TP2 hit", "TP3_HIT": "TP3 hit — signal closed", "STOP_LOSS_HIT": "Stop loss hit",
          "CANCELLED": "Signal cancelled", "EXPIRED": "Signal expired"}


def update_message(s: dict[str, Any], ev: dict[str, Any]) -> str:
    d = digits_for(s["entry_ref"])
    e = html.escape
    side = "BUY" if s["direction"] == "LONG" else "SELL"
    lines = [f"<b>Update to {e(s['signal_id'])}</b> — {e(s['symbol'])} {side}",
             f"Status: <b>{LABELS.get(ev['state'], ev['state'])}</b>"]
    if ev.get("price") is not None:
        lines.append(f"Price: {_p(ev['price'], d)}")
    if ev["state"] == "TP1_HIT" and s["exit_plan"].get("breakeven_after_tp1"):
        lines.append("Stop on the remaining position moves to entry.")
    if ev.get("note"):
        lines.append(f"Note: {e(ev['note'])}")
    if ev.get("realized_r") is not None:
        lines.append(f"Signal result: <b>{ev['realized_r']:+.2f}R</b> (after costs, with partial exits)")
    if ev.get("ambiguous"):
        lines.append("A single candle touched both levels; the stop is assumed first (conservative).")
    lines.append(f"Original signal: {e(s['signal_id'])} published {eat_text(s['published_at'])}")
    lines.append(f"Time: {eat_text(ev['at'])}")
    return "\n".join(lines)
