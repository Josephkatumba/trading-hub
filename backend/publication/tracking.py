"""Signal outcome tracking from completed bars, with partial exits and costs.

Bars are broker BID bars with the bar's spread in price units (as MT5 provides). A LONG exits at the
bid (stop when low <= stop, target when high >= target) and fills at the ask; a SHORT the reverse.

Conservative conventions (stated in every outcome message where they apply):
  * a bar that touches the active stop and the next target: the stop is assumed first (ambiguous)
  * after a target is hit inside a bar, the moved (breakeven) stop applies from the next bar
  * a pending entry fills at the zone edge reached first (the worse edge), never better
  * a pending signal that reaches TP1 before filling is CANCELLED (no entry); one not filled in time EXPIRES
  * an active signal still open at hold_until is closed at that bar's close (EXPIRED)
Realized R = sum(fraction x R at exit) - commission in R (the spread is already paid through the ask/bid
fills). Losses are never removed.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from publication import signals as sig

ORDER = ("TP1_HIT", "TP2_HIT", "TP3_HIT")


def _t(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def position(s: dict[str, Any]) -> dict[str, Any]:
    """Runtime state folded from the signal's events."""
    fill = None
    hits = []
    for ev in s.get("events", []):
        if ev["state"] == "ACTIVE":
            fill = ev["price"]
        elif ev["state"] in ORDER:
            hits.append(ev)
    fracs = s["exit_plan"]["fractions"]
    risk = abs(fill - s["stop_loss"]) if fill is not None else s["risk_price"]
    sign = 1 if s["direction"] == "LONG" else -1
    closed = sum(fracs[i] for i in range(len(hits)))
    realized = sum(fracs[i] * sign * (h["price"] - fill) / risk for i, h in enumerate(hits)) if fill is not None else 0.0
    stop = s["stop_loss"]
    if hits and s["exit_plan"].get("breakeven_after_tp1"):
        stop = fill
    return {"fill": fill, "risk": risk, "sign": sign, "hits": len(hits), "remaining": round(1 - closed, 6),
            "realized_partial": realized, "stop": stop, "cost_r": _cost(s) / risk if risk else 0.0}


def _cost(s: dict[str, Any]) -> float:
    """Price cost deducted from the outcome. Fills and exits are already at the executable side (ask/bid),
    so only the commission remains (as in the paper record). Signals recorded before 2026-12-21 carry no
    commission_price and keep their original spread-plus-commission deduction."""
    if s.get("commission_price") is not None:
        return float(s["commission_price"])
    return float(s.get("cost_price") or 0.0)


def _targets(s: dict[str, Any]) -> list[float]:
    return [t for t in (s["tp1"], s["tp2"], s.get("tp3")) if t is not None]


def step(s: dict[str, Any], bar: dict[str, Any]) -> list[dict[str, Any]]:
    """Transitions caused by one completed bar: [{state, price, note, realized_r, ambiguous, at}]."""
    if s.get("closed"):
        return []
    out: list[dict[str, Any]] = []
    long = s["direction"] == "LONG"
    spread = float(bar.get("spread") or 0.0)
    at = datetime.fromtimestamp(bar["time"], timezone.utc).isoformat()
    # exit-side prices (bid for long, ask for short)
    hi = bar["high"] + (0 if long else spread)
    lo = bar["low"] + (0 if long else spread)
    close_px = bar["close"] + (0 if long else spread)
    bar_close_t = bar["time"] + float(bar.get("seconds", 0) or 0)
    state = s.get("state")

    if state == "WAITING_FOR_ENTRY":
        if bar_close_t > _t(s["entry_valid_until"]):
            return [{"state": "EXPIRED", "price": None, "note": "entry zone not reached in time", "realized_r": 0.0, "at": at}]
        zlo, zhi = s["entry_zone"]
        # entry side: ask for long, bid for short
        e_hi, e_lo = bar["high"] + (spread if long else 0), bar["low"] + (spread if long else 0)
        tp1 = s["tp1"]
        if (long and hi >= tp1 and e_lo > zhi) or (not long and lo <= tp1 and e_hi < zlo):
            return [{"state": "CANCELLED", "price": None, "note": "price reached TP1 without entering the zone", "realized_r": 0.0, "at": at}]
        filled = e_lo <= zhi if long else e_hi >= zlo
        if not filled:
            return []
        fill = zhi if long else zlo
        out.append({"state": "ACTIVE", "price": fill, "note": "entry zone reached", "realized_r": None, "at": at})
        s = {**s, "events": [*s.get("events", []), {"state": "ACTIVE", "price": fill}], "state": "ACTIVE"}

    if s.get("state") not in ("ACTIVE", *ORDER):
        return out
    pos = position(s)
    targets = _targets(s)
    fracs = s["exit_plan"]["fractions"]
    sign, fill, risk = pos["sign"], pos["fill"], pos["risk"]
    hits, realized = pos["hits"], pos["realized_partial"]
    stop = pos["stop"]
    stop_touched = lo <= stop if long else hi >= stop
    nxt = targets[hits] if hits < len(targets) else None
    tgt_touched = nxt is not None and (hi >= nxt if long else lo <= nxt)
    if stop_touched:
        r = realized + pos["remaining"] * sign * (stop - fill) / risk - pos["cost_r"]
        note = "stop loss reached" if hits == 0 else "remaining position stopped at entry (breakeven)" \
            if stop == fill else "remaining position stopped"
        out.append({"state": "STOP_LOSS_HIT", "price": stop, "note": note, "realized_r": round(r, 3),
                    "ambiguous": bool(tgt_touched), "at": at})
        return out
    # targets, in order, within this bar
    while nxt is not None and (hi >= nxt if long else lo <= nxt):
        realized += fracs[hits] * sign * (nxt - fill) / risk
        hits += 1
        final = hits == len(targets)
        out.append({"state": ORDER[hits - 1], "price": nxt, "note": "target reached",
                    "realized_r": round(realized - pos["cost_r"], 3) if final else None, "at": at})
        if final:
            return out
        nxt = targets[hits]
    if bar_close_t >= _t(s["hold_until"]):
        remaining = 1 - sum(fracs[:hits])
        r = realized + remaining * sign * (close_px - fill) / risk - pos["cost_r"]
        out.append({"state": "EXPIRED", "price": close_px, "note": "maximum holding time reached; closed at market",
                    "realized_r": round(r, 3), "at": at})
    return out


def advance(s: dict[str, Any], bars: list[dict[str, Any]], path=None) -> list[dict[str, Any]]:
    """Apply completed bars after the last processed one; record events. Returns recorded events."""
    # Resume after the bar of the latest recorded event (events carry their bar's open time), so a
    # restart never re-applies a bar that already produced a transition.
    done = max([_t(s.get("track_from") or s["published_at"])]
               + [ev["bar_time"] + 1 for ev in s.get("events", []) if ev.get("bar_time") is not None])
    done = max(done, s.get("last_bar_time") or 0)
    recorded = []
    for bar in sorted(bars, key=lambda b: b["time"]):
        if bar["time"] < done or s.get("closed"):
            continue
        for tr in step(s, bar):
            recorded.append(sig.transition(s, tr["state"], tr.get("price"), tr["note"], at=tr["at"],
                                           realized_r=tr.get("realized_r"), ambiguous=tr.get("ambiguous", False), path=path,
                                           bar_time=bar["time"]))
        s["last_bar_time"] = bar["time"] + 1
    return recorded
