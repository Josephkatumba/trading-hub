"""Publication orchestrator and engine worker.

Reads candidates from the strategy bank's signal store (read-only tail, new records only), scores
them, applies the gate, records approved signals, tracks their outcomes from completed bars and
queues Telegram messages. Every candidate's decision is logged with its score and reasons in
decisions.jsonl, so the dashboard can show why a setup qualified or was rejected.

Started at engine start when TRADEDEN_PUBLICATION_ENABLED=1, or by publication.governance once publication
is armed (a PRODUCTION strategy and a verified Telegram destination). Community candidates are refused while
the emergency stop is on or data quality is unreliable; publication.telegram_channel re-checks before sending.
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from publication import gate, monitor, performance, scoring, signals, stages, store, telegram_channel
from publication.config import EAT, POLICY, Policy, manual_approval, publication_dir
from research.simulate import COMMISSION_PRICE      # IC Markets Raw-style round-trip commission, price units

LOGGER = logging.getLogger("trading_hub.publication")
APPROVAL_TTL_MIN = 15
TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
Bars = Callable[[str, str, datetime, datetime], "list[dict[str, Any]] | None"]


def decisions_file() -> Path:
    return publication_dir() / "decisions.jsonl"


def approvals_file() -> Path:
    return publication_dir() / "approvals.jsonl"


def candidate_from_bank(s: dict[str, Any]) -> dict[str, Any]:
    q = s.get("quality") or {}
    return {
        "candidate_id": s.get("signal_id"), "source": "strategy_bank", "strategy": s.get("strategy_key"),
        "strategy_name": s.get("strategy_name"), "strategy_version": (s.get("evidence") or {}).get("version"),
        "symbol": s.get("symbol"), "direction": s.get("direction"), "timeframe": s.get("timeframe"),
        "confirmed_at": s.get("confirmed_at"), "entry": s.get("entry"), "stop": s.get("stop_loss"),
        "targets": [s.get("take_profit")] if s.get("take_profit") is not None else [], "entry_type": "MARKET",
        "spread": s.get("spread"), "commission_price": COMMISSION_PRICE.get(str(s.get("symbol"))), "atr": s.get("atr"),
        "quote_age_s": None if s.get("executable") else 10 ** 6,
        "features": q.get("features") or {}, "quality": {"expected_r": q.get("expected_r"), "grade": q.get("grade")},
        "regime": s.get("regime") or {}, "reason": s.get("explanation"),
        "invalidation": None, "time_exit_at": s.get("time_exit_at"),
    }


class Pipeline:
    def __init__(self, policy: Policy = POLICY, hist: dict[str, Any] | None = None, root: Path | None = None) -> None:
        self.policy = policy
        self.hist = hist if hist is not None else stages.load_hist()
        self.root = root
        self._lock = threading.Lock()

    # paths (root override for tests)
    def _p(self, name: str, default: Callable[[], Path]) -> Path:
        return (self.root / name) if self.root else default()

    @property
    def sig_path(self) -> Path:
        return self._p("signals.jsonl", signals.signals_file)

    @property
    def stage_path(self) -> Path:
        return self._p("strategy_stages.jsonl", stages.stages_file)

    @property
    def outbox_path(self) -> Path:
        return self._p("outbox.jsonl", telegram_channel.outbox_file)

    # live-scanner strategies are evaluated under their replay names in intel.json
    TIER_ALIAS = {"trendline_v5": "trendline_bounce"}

    def tier(self, strategy: str) -> str | None:
        name = self.TIER_ALIAS.get(strategy, strategy)
        return ((self.hist.get(name) or {}).get("evidence") or {}).get("tier")

    def signals(self) -> dict[str, dict[str, Any]]:
        return signals.load(self.sig_path)

    # ---- decisions ------------------------------------------------------------------------------
    def consider(self, candidates: list[dict[str, Any]], now: datetime | None = None) -> list[dict[str, Any]]:
        now = now or datetime.now(timezone.utc)
        with self._lock:
            # Idempotent per candidate: a restart that replays part of the bank log (the cursor is saved after
            # the decisions) must not decide, publish or count the same setup twice.
            decided = {str(d.get("candidate_id")) for d in store.read(self._p("decisions.jsonl", decisions_file))
                       if d.get("candidate_id") is not None}
            decided |= {str(s.get("candidate_id")) for s in self.signals().values() if s.get("candidate_id") is not None}
            fresh, batch_ids = [], set()
            for c in candidates:
                cid = c.get("candidate_id")
                if cid is not None and (str(cid) in decided or str(cid) in batch_ids):
                    continue
                if cid is not None:
                    batch_ids.add(str(cid))
                fresh.append(c)
            candidates = fresh
            assessed = []
            for c in candidates:
                stage = stages.stage_of(str(c.get("strategy")), self.stage_path)
                a = scoring.score(c, self.tier(str(c.get("strategy"))), self.policy, at=now)
                assessed.append((c, a, stage))
            results = []
            from publication import safety
            stop = safety.emergency_stop()
            dq = safety.data_quality(store.read(self._p("decisions.jsonl", decisions_file)), now)
            halt = (["publication halted: emergency stop active"] if stop["active"] else []) + \
                   ([f"publication halted: data quality unreliable ({dq['detail']})"] if not dq["ok"] else [])
            eligible = [(c, a) for c, a, st in assessed if gate.scope_for(st) and a["publishable_quality"]]
            keep, merged = gate.pick_best(eligible)
            merged_ids = {id(c): into for c, _, into in merged}
            existing = self.signals()
            for c, a, stage in assessed:
                if id(c) in merged_ids:
                    d = {"approved": False, "scope": gate.scope_for(stage),
                         "reasons": [f"correlated duplicate: merged into higher-scored candidate {merged_ids[id(c)]}"]}
                else:
                    d = gate.decide(c, a, stage, existing, now, self.policy)
                if d["approved"] and d["scope"] == "community" and halt:
                    d = {**d, "approved": False, "reasons": halt}
                outcome = "rejected"
                sig = None
                if d["approved"]:
                    if d["scope"] == "community" and manual_approval():
                        outcome = "awaiting_approval"
                        store.append(self._p("approvals.jsonl", approvals_file), {
                            "record_type": "approval", "approval_id": f"apr_{secrets.token_hex(5)}", "status": "pending",
                            "candidate": c, "assessment": a, "stage": stage, "created_at": now.isoformat(),
                            "expires_at": (now + timedelta(minutes=APPROVAL_TTL_MIN)).isoformat()})
                    else:
                        sig = self._publish(c, a, d["scope"], stage, now)
                        existing[sig["signal_id"]] = {**sig, "state": "ACTIVE", "events": [], "closed": False}
                        outcome = "published" if d["scope"] == "community" else "paper"
                elif a["classification"] == "WATCHLIST" and not a["vetoes"]:
                    outcome = "watchlist"
                rec = {"record_type": "decision", "at": now.isoformat(), "candidate_id": c.get("candidate_id"),
                       "strategy": c.get("strategy"), "symbol": c.get("symbol"), "direction": c.get("direction"),
                       "timeframe": c.get("timeframe"), "stage": stage, "score": a["score"], "classification": a["classification"],
                       "components": a["components"], "vetoes": a["vetoes"], "not_measured": a["not_measured"],
                       "net_rr": a["net_rr"], "outcome": outcome, "reasons": d["reasons"],
                       "in_design_regime": (c.get("regime") or {}).get("in_design_regime"),
                       "signal_id": sig["signal_id"] if sig else None}
                store.append(self._p("decisions.jsonl", decisions_file), rec)
                results.append(rec)
            return results

    def _publish(self, c: dict[str, Any], a: dict[str, Any], scope: str, stage: str, now: datetime) -> dict[str, Any]:
        from publication.calibration import strategy_evidence
        sig = signals.build(c, a, scope, stage, self.policy, now)
        sig["evidence_text"] = strategy_evidence(str(c.get("strategy")))["text"]
        sig["score_calibration"] = a.get("calibration")
        signals.record(sig, self.sig_path)
        if scope == "community":
            telegram_channel.enqueue(f"signal:{sig['signal_id']}", "signal", signals.signal_message(sig),
                                     sig["signal_id"], self.outbox_path)
        return sig

    # ---- administrator approval -------------------------------------------------------------------
    def approvals(self) -> dict[str, dict[str, Any]]:
        return store.latest_by(store.read(self._p("approvals.jsonl", approvals_file)), "approval_id")

    def resolve_approval(self, approval_id: str, approve: bool, by: str, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        with self._lock:
            rec = self.approvals().get(approval_id)
            if not rec or rec["status"] != "pending":
                raise ValueError("no pending approval with that id")
            path = self._p("approvals.jsonl", approvals_file)
            if now > datetime.fromisoformat(rec["expires_at"]):
                store.append(path, {"approval_id": approval_id, "status": "expired", "at": now.isoformat()})
                raise ValueError("approval window expired; the setup is no longer current")
            if not approve:
                telegram_channel.audit("reject_signal", by, {"approval_id": approval_id})
                return store.append(path, {"approval_id": approval_id, "status": "rejected", "by": by, "at": now.isoformat()})
            # re-check the gate now: limits may have changed since the candidate was queued
            d = gate.decide(rec["candidate"], rec["assessment"], rec["stage"], self.signals(), now, self.policy)
            if not d["approved"]:
                store.append(path, {"approval_id": approval_id, "status": "blocked", "reasons": d["reasons"], "at": now.isoformat()})
                raise ValueError("gate now blocks it: " + "; ".join(d["reasons"]))
            sig = self._publish(rec["candidate"], rec["assessment"], "community", rec["stage"], now)
            telegram_channel.audit("approve_signal", by, {"approval_id": approval_id, "signal_id": sig["signal_id"]})
            return store.append(path, {"approval_id": approval_id, "status": "approved", "by": by,
                                       "signal_id": sig["signal_id"], "at": now.isoformat()})

    def cancel(self, signal_id: str, reason: str, by: str, price: float | None = None) -> dict[str, Any]:
        """Administrator cancellation. An active position is closed at `price` and its R recorded."""
        with self._lock:
            s = self.signals().get(signal_id)
            if not s:
                raise ValueError("unknown signal")
            r = None
            if s.get("state") in ("ACTIVE", "TP1_HIT", "TP2_HIT"):
                if price is None:
                    raise ValueError("an active signal needs the exit price to be cancelled")
                from publication.tracking import position
                pos = position(s)
                fr = s["exit_plan"]["fractions"]
                remaining = 1 - sum(fr[:pos["hits"]])
                r = round(pos["realized_partial"] + remaining * pos["sign"] * (price - pos["fill"]) / pos["risk"] - pos["cost_r"], 3)
            elif s.get("state") == "WAITING_FOR_ENTRY":
                r = 0.0
            ev = signals.transition(s, "CANCELLED", price, f"{reason} (by {by})", realized_r=r, path=self.sig_path)
            telegram_channel.audit("cancel_signal", by, {"signal_id": signal_id, "reason": reason})
            self._enqueue_update(s, ev)
            return ev

    def _enqueue_update(self, s: dict[str, Any], ev: dict[str, Any]) -> None:
        if s.get("scope") != "community":
            return
        if f"signal:{s['signal_id']}" not in telegram_channel.outbox(self.outbox_path):
            return
        telegram_channel.enqueue(f"update:{ev['event_id']}", "update", signals.update_message(s, ev), s["signal_id"], self.outbox_path)

    # ---- tracking ---------------------------------------------------------------------------------
    def track(self, bars: Bars, now: datetime | None = None) -> int:
        from publication import tracking
        now = now or datetime.now(timezone.utc)
        n = 0
        with self._lock:
            for s in self.signals().values():
                if s.get("closed"):
                    continue
                tf = str(s.get("timeframe") or "M15")
                start = datetime.fromisoformat(s.get("track_from") or s["published_at"])
                raw = bars(s["symbol"], tf, start, now) or []
                secs = TF_SECONDS.get(tf, 900)
                completed = [{"time": b.get("time", b.get("utc")), "seconds": secs, **{k: b[k] for k in ("open", "high", "low", "close")},
                              "spread": b.get("spread", 0.0)} for b in raw]
                completed = [b for b in completed if b["time"] + secs <= now.timestamp()]
                for ev in tracking.advance(s, completed, self.sig_path):
                    self._enqueue_update(s, ev)
                    n += 1
        return n

    # ---- summaries --------------------------------------------------------------------------------
    def summary_message(self, period: str, now: datetime | None = None) -> tuple[str, str]:
        now = (now or datetime.now(timezone.utc)).astimezone(EAT)
        start = now.date() if period == "daily" else now.date() - timedelta(days=now.weekday())
        rows = [s for s in self.signals().values() if s.get("scope") == "community"]
        published = [s for s in rows if datetime.fromisoformat(s["published_at"]).astimezone(EAT).date() >= start]
        closed = [s for s in rows if s.get("closed") and s["events"]
                  and datetime.fromisoformat(s["events"][-1]["at"]).astimezone(EAT).date() >= start]
        rep = performance.report(closed, "community")["overall"]
        label = now.strftime("%d %b %Y") if period == "daily" else f"week of {start:%d %b %Y}"
        lines = [f"<b>TradeDen {period} summary — {label}</b>"]
        if not published:
            lines.append("No setup met the publication standard. No signal was published.")
        else:
            lines.append(f"Signals published: {len(published)}")
        if rep.get("signals"):
            lines.append(f"Closed: {rep['signals']} — {rep['wins']} won, {rep['losses']} lost, {rep['breakeven']} breakeven")
            lines.append(f"Net result: <b>{rep['net_r']:+.2f}R</b> (after costs and partial exits)")
        open_n = sum(1 for s in rows if not s.get("closed"))
        lines.append(f"Open signals: {open_n}")
        lines.append("<i>Hypothetical signal results, not executed trades. Not financial advice.</i>")
        key = f"summary:{period}:{start.isoformat()}"
        return key, "\n".join(lines)

    def queue_summary(self, period: str, now: datetime | None = None) -> dict[str, Any] | None:
        """No PRODUCTION strategy -> nothing is published, not even a summary."""
        if not any(r.get("to") == "PRODUCTION" for r in stages.current(self.stage_path).values()):
            return None
        key, text = self.summary_message(period, now)
        return telegram_channel.enqueue(key, f"summary_{period}", text, None, self.outbox_path)


def run_worker(stop: threading.Event, bars: Bars, bank_signals: Path | None = None, interval: float = 10.0) -> None:
    """Engine thread: new bank signals -> pipeline; tracking every 5 min; delivery every pass;
    monitor hourly; daily summary 22:00 EAT, weekly summary Friday 22:00 EAT."""
    from strategy_bank import engine as bank_engine
    path = bank_signals or bank_engine.bank_dir() / "signals.jsonl"
    pipe = Pipeline()
    telegram_channel.recover_after_restart()
    cursor_file = publication_dir() / "cursor.json"
    try:
        offset = json.loads(cursor_file.read_text())["bank_offset"]
    except (OSError, ValueError, KeyError):
        offset = path.stat().st_size if path.exists() else 0      # never replay history on first start
    seen: set[str] = set()
    last_track = last_monitor = 0.0
    while not stop.is_set():
        try:
            if path.exists() and path.stat().st_size > offset:
                with path.open("rb") as fh:
                    fh.seek(offset)
                    chunk = fh.read()
                cut = chunk.rfind(b"\n") + 1
                offset += cut
                cands = []
                for line in chunk[:cut].decode("utf-8", "replace").splitlines():
                    try:
                        rec = json.loads(line)
                    except ValueError:
                        continue
                    if rec.get("record_type") == "bank_signal" and rec.get("entry") is not None and rec["signal_id"] not in seen:
                        seen.add(rec["signal_id"])
                        cands.append(candidate_from_bank(rec))
                if cands:
                    pipe.consider(cands)
                cursor_file.write_text(json.dumps({"bank_offset": offset}))
            now = datetime.now(timezone.utc)
            if now.timestamp() - last_track >= 300:
                pipe.track(bars, now)
                last_track = now.timestamp()
            if now.timestamp() - last_monitor >= 3600:
                monitor.run(pipe.signals(), store.read(decisions_file()))
                last_monitor = now.timestamp()
            eat = now.astimezone(EAT)
            if eat.hour >= 22:
                pipe.queue_summary("daily", now)
                if eat.weekday() == 4:
                    pipe.queue_summary("weekly", now)
            telegram_channel.deliver()
        except Exception:     # a publication failure must never stop the engine
            LOGGER.exception("publication worker pass failed")
        stop.wait(interval)


def start(stop: threading.Event, bars: Bars) -> threading.Thread | None:
    """At engine start only when TRADEDEN_PUBLICATION_ENABLED=1. Unset (auto): publication.governance starts
    the worker once publication is armed. "0": never."""
    from publication.config import worker_setting
    if worker_setting() != "on":
        return None
    return start_worker(stop, bars)


def start_worker(stop: threading.Event, bars: Bars) -> threading.Thread:
    t = threading.Thread(target=run_worker, args=(stop, bars), name="tradeden-publication", daemon=True)
    t.start()
    return t
