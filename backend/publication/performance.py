"""Performance of published (community) and paper signals from their realized R.

A signal's result is its realized R after partial exits and costs (publication.tracking): TP1 followed
by a stop on the remainder is the blended result, never a full win. Wins are > 0, losses < 0,
breakeven = 0 (counted separately). Cancelled and expired-unfilled signals had no position and are
reported as counts only. Every figure is hypothetical (signals, not executed trades).
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from datetime import datetime
from typing import Any, Iterable

from publication.config import EAT


def _t(v: str) -> datetime:
    return datetime.fromisoformat(v.replace("Z", "+00:00"))


def _filled(s: dict[str, Any]) -> bool:
    return any(ev["state"] == "ACTIVE" for ev in s.get("events", []))


def metrics(rs: list[float], planned_rr: list[float] | None = None) -> dict[str, Any]:
    n = len(rs)
    if not n:
        return {"signals": 0}
    wins, losses = [r for r in rs if r > 0], [r for r in rs if r < 0]
    gw, gl = sum(wins), -sum(losses)
    mean = sum(rs) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1)) if n > 1 else 0.0
    peak = run = dd = 0.0
    streak = {"win": 0, "loss": 0}
    cur_w = cur_l = 0
    for r in rs:
        run += r
        peak, dd = max(peak, run), max(dd, peak - run)
        cur_w, cur_l = (cur_w + 1, 0) if r > 0 else (0, cur_l + 1) if r < 0 else (0, 0)
        streak["win"], streak["loss"] = max(streak["win"], cur_w), max(streak["loss"], cur_l)
    return {
        "signals": n, "wins": len(wins), "losses": len(losses), "breakeven": n - len(wins) - len(losses),
        "win_rate": round(len(wins) / n, 3), "avg_r": round(mean, 3), "expectancy_r": round(mean, 3),
        "net_r": round(sum(rs), 2), "profit_factor": round(gw / gl, 2) if gl else None,
        "max_drawdown_r": round(dd, 2), "ci95": [round(mean - 1.96 * sd / math.sqrt(n), 3), round(mean + 1.96 * sd / math.sqrt(n), 3)] if n > 1 else None,
        "avg_win_r": round(gw / len(wins), 3) if wins else None, "avg_loss_r": round(-gl / len(losses), 3) if losses else None,
        "avg_planned_rr": round(sum(planned_rr) / len(planned_rr), 2) if planned_rr else None,
        "max_consecutive_wins": streak["win"], "max_consecutive_losses": streak["loss"],
    }


def monte_carlo(rs: list[float], horizon: int = 100, runs: int = 2000, dd_r: float = 10.0, seed: int = 7) -> dict[str, Any]:
    """Bootstrap the realized R sequence: distribution of net R and drawdown over the next `horizon` signals."""
    if len(rs) < 10:
        return {"runs": 0, "note": "fewer than 10 resolved signals"}
    rng = random.Random(seed)
    nets, dds = [], []
    for _ in range(runs):
        run = peak = dd = 0.0
        for _ in range(horizon):
            run += rng.choice(rs)
            peak, dd = max(peak, run), max(dd, peak - run)
        nets.append(run)
        dds.append(dd)
    nets.sort()
    dds.sort()
    q = lambda xs, p: round(xs[int(p * (len(xs) - 1))], 2)
    return {"runs": runs, "horizon": horizon, "net_r_p5": q(nets, 0.05), "net_r_p50": q(nets, 0.5), "net_r_p95": q(nets, 0.95),
            "max_dd_p50": q(dds, 0.5), "max_dd_p95": q(dds, 0.95),
            "p_drawdown_10r": round(sum(1 for d in dds if d >= dd_r) / runs, 3), "p_loss": round(sum(1 for x in nets if x < 0) / runs, 3)}


def report(signals: Iterable[dict[str, Any]], scope: str | None = None) -> dict[str, Any]:
    rows = [s for s in signals if scope is None or s.get("scope") == scope]
    closed = sorted([s for s in rows if s.get("closed") and _filled(s) and s.get("realized_r") is not None],
                    key=lambda s: s["events"][-1]["at"])
    rs = [float(s["realized_r"]) for s in closed]
    planned = [float(s["rr"].get("main", s["rr"].get("tp2"))) for s in closed
               if s.get("rr", {}).get("main", s.get("rr", {}).get("tp2")) is not None]
    groups: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for s in closed:
        r = float(s["realized_r"])
        at = _t(s["events"][-1]["at"]).astimezone(EAT)
        for dim, val in (("instrument", s["symbol"]), ("strategy", s.get("strategy")), ("timeframe", s.get("timeframe")),
                         ("session", s.get("session")), ("regime", s.get("regime")), ("stage", s.get("stage_at_publication")),
                         ("month", at.strftime("%Y-%m")), ("week", f"{at.isocalendar()[0]}-W{at.isocalendar()[1]:02d}")):
            groups[dim][str(val)].append(r)
    states = defaultdict(int)
    for s in rows:
        states[s.get("state") or "NEW"] += 1
    return {
        "scope": scope or "all", "label": "hypothetical signal results after costs and partial exits; not executed trades",
        "published": len(rows), "open": sum(1 for s in rows if not s.get("closed")),
        "no_position": sum(1 for s in rows if s.get("closed") and not _filled(s)),
        "states": dict(states), "overall": metrics(rs, planned),
        "by": {dim: {k: metrics(v) for k, v in sorted(d.items())} for dim, d in groups.items()},
        "monte_carlo": monte_carlo(rs),
    }


def forward_record(signals: Iterable[dict[str, Any]], strategy: str) -> dict[str, Any]:
    """Paper + community record of one strategy, in the shape publication.stages expects."""
    rows = [s for s in signals if s.get("strategy") == strategy]
    rep = report(rows)
    o = rep["overall"]
    return {"resolved": o.get("signals", 0), "expectancy_r": o.get("expectancy_r"), "profit_factor": o.get("profit_factor"),
            "max_drawdown_r": o.get("max_drawdown_r"), "monte_carlo": rep["monte_carlo"], "ci95": o.get("ci95")}
