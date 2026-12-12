"""Evidence-based alert gate (T-037): only strategies with a recorded, verified forward edge alert.

Why: every strategy TRADEden runs (production #1-3, T/M, SMC and the bank) is negative or
indistinguishable from zero after costs in every historical test so far (V6, T-033, the bank report,
and T-037 on 2001-2026 data). Sending their signals to subscribers transfers that negative
expectancy to them. The gate keeps every strategy scanning, recording and resolving outcomes, but a
signal reaches Telegram only when that strategy's OWN forward record (never a backtest) meets the
project's pre-registered promotion criteria (strategy_bank.qualification):

    >= MIN_FORWARD_SIGNALS resolved signals, expectancy >= MIN_EXPECTANCY_R, profit factor >= MIN_PROFIT_FACTOR

A strategy that loses its edge later is muted again automatically on the next refresh (the record is
re-read every CACHE_SECONDS), and one that earns it starts alerting without a code change.

Modes, env TRADEDEN_ALERT_GATE:
    off       (default) current behaviour, unchanged
    evidence  production and bank alerts require the forward criteria above
Skipped alerts are recorded with reason "alert_gate: ..." so the decision is auditable.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable, Iterable

from strategy_bank.qualification import MIN_EXPECTANCY_R, MIN_FORWARD_SIGNALS, MIN_PROFIT_FACTOR

MODE_ENV = "TRADEDEN_ALERT_GATE"
OFF, EVIDENCE = "off", "evidence"
CACHE_SECONDS = 600.0
RESOLVED = ("TARGET_HIT", "STOP_HIT", "TIME_EXIT")


def mode() -> str:
    value = os.getenv(MODE_ENV, OFF).strip().lower()
    return EVIDENCE if value == EVIDENCE else OFF


def evaluate(r_multiples: Iterable[float]) -> dict[str, Any]:
    """Pure decision from a strategy's resolved forward R multiples."""
    rs = [float(r) for r in r_multiples]
    gains, losses = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    e = sum(rs) / len(rs) if rs else None
    pf = (gains / losses) if losses > 0 else (float("inf") if gains > 0 else None)
    evidence = {"resolved": len(rs), "expectancy_r": round(e, 4) if e is not None else None,
                "profit_factor": (round(pf, 3) if pf not in (None, float("inf")) else pf)}
    if len(rs) < MIN_FORWARD_SIGNALS:
        reason = f"forward record {len(rs)}/{MIN_FORWARD_SIGNALS} resolved signals"
    elif e < MIN_EXPECTANCY_R:
        reason = f"forward expectancy {e:+.3f}R below {MIN_EXPECTANCY_R:+.2f}R"
    elif pf is None or pf < MIN_PROFIT_FACTOR:
        reason = f"forward profit factor {pf if pf is None else round(pf, 2)} below {MIN_PROFIT_FACTOR}"
    else:
        return {"allowed": True, "reason": "forward criteria met", "evidence": evidence}
    return {"allowed": False, "reason": reason, "evidence": evidence}


# ----- forward records -------------------------------------------------------------------------------

def production_records() -> dict[str, list[float]]:
    """strategy_id -> resolved R of its LIVE (non-shadow) confirmations, from the authoritative
    signal-outcome store (signal_outcomes.py). One value per setup."""
    import signal_outcomes
    from observations import CONFIRMATIONS_FILE
    outcomes = {r.get("setup_id"): r for r in signal_outcomes.OutcomeStore().all_latest()}
    out: dict[str, list[float]] = {}
    seen: set[str] = set()
    if not CONFIRMATIONS_FILE.exists():
        return out
    with CONFIRMATIONS_FILE.open("rb") as handle:
        for line in handle:
            try:
                c = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(c, dict) or c.get("shadow") is True or not c.get("setup_id"):
                continue
            sid = str(c["setup_id"])
            if sid in seen:
                continue
            seen.add(sid)
            o = outcomes.get(sid) or {}
            if o.get("status") in RESOLVED and o.get("r_multiple") is not None:
                out.setdefault(str(c.get("strategy_id") or "trendline"), []).append(float(o["r_multiple"]))
    return out


def bank_records() -> dict[str, list[float]]:
    """strategy_key -> resolved R of the bank's recorded signals."""
    from strategy_bank import engine
    out: dict[str, list[float]] = {}
    for s in engine.BankStore().signals.values():
        if s.get("outcome_status") in RESOLVED and s.get("r_multiple") is not None:
            out.setdefault(str(s.get("strategy_key")), []).append(float(s["r_multiple"]))
    return out


class Gate:
    """Cached per-strategy decisions over one record source."""

    def __init__(self, source: Callable[[], dict[str, list[float]]], ttl: float = CACHE_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.source, self.ttl, self.clock = source, ttl, clock
        self._lock = threading.Lock()
        self._records: dict[str, list[float]] | None = None
        self._at = 0.0

    def records(self) -> dict[str, list[float]]:
        with self._lock:
            if self._records is None or self.clock() - self._at >= self.ttl:
                try:
                    self._records = self.source()
                except Exception:                 # unreadable store: fail CLOSED in evidence mode
                    self._records = {}
                self._at = self.clock()
            return self._records

    def decide(self, key: str) -> dict[str, Any]:
        if mode() == OFF:
            return {"allowed": True, "reason": "alert gate off", "evidence": None}
        return evaluate(self.records().get(key, []))

    def report(self, keys: Iterable[str]) -> dict[str, dict[str, Any]]:
        return {k: self.decide(k) for k in keys}


PRODUCTION = Gate(production_records)
BANK = Gate(bank_records)


def production_allows(strategy_id: str) -> tuple[bool, str]:
    d = PRODUCTION.decide(strategy_id)
    return d["allowed"], d["reason"]


def bank_allows(key: str) -> tuple[bool, str]:
    d = BANK.decide(key)
    return d["allowed"], d["reason"]
