"""Autonomous strategy governance (owner policy 2026-12-11): TradeDen promotes, demotes and suspends its own
strategies on evidence alone. No individual approval is needed; no requirement can be waived.

Each daily run (22:30 EAT, before the 23:00 reports) evaluates every strategy with a stage record:
  SUSPENDED                 held (restart only at RESEARCH/EXPERIMENTAL by an administrator)
  PRODUCTION                revoked to VALIDATION if forward expectancy <= 0, profit factor < 1.0, the last 20
                            forward signals are negative, drawdown exceeds policy, the independent test no
                            longer passes, or the owner holds it
  PAPER_TESTING/VALIDATION  suspended if >= 30 qualifying paper signals and the 95% CI is entirely below zero
  otherwise                 asked for the single next step with publication.stages.check(..., governance=True);
                            promoted only when every requirement passes
Owner-held strategies (config.OWNER_HOLDS) are never promoted past EXPERIMENTAL.

Every evaluation writes an audit record to governance.jsonl (strategy, previous and new stage, the evidence,
qualifying signals, historical and forward performance, statistical confidence, timestamp, every passed and
failed requirement). Stage changes are also in strategy_stages.jsonl (by "governance").
The daily report lists approved (promoted), rejected, demoted and suspended strategies.

Publication is a separate question (publication.safety.status): reaching PRODUCTION does not by itself send
anything; the Telegram destination must also be configured and verified, and the emergency stop off.
"""
from __future__ import annotations

import logging
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from publication import stages, store
from publication.config import EAT, OWNER_HOLDS, POLICY, autonomous_promotion, publication_dir, worker_setting

LOGGER = logging.getLogger("trading_hub.publication.governance")
RUN_HOUR_EAT, RUN_MINUTE_EAT = 22, 30
ALIAS = {"trendline_v5": "trendline_bounce"}


def governance_file() -> Path:
    return publication_dir() / "governance.jsonl"


def reports_dir() -> Path:
    p = publication_dir() / "reports"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _hist_summary(hist: dict[str, Any] | None) -> dict[str, Any]:
    h = stages._hist_checks(hist)
    a = ((hist or {}).get("performance") or {}).get("all_periods") or {}
    return {**h, "expectancy_r": a.get("expectancy_r"), "profit_factor": a.get("profit_factor"), "max_drawdown_r": a.get("max_drawdown_r")}


def _fwd_summary(f: dict[str, Any]) -> dict[str, Any]:
    keys = ("resolved", "expectancy_r", "profit_factor", "max_drawdown_r", "ci95", "p_one_sided", "t_stat",
            "recent_expectancy_r", "thirds_positive", "regimes_measured", "regimes_negative", "first_outcome", "last_outcome", "symbols")
    return {**{k: f.get(k) for k in keys}, "p_drawdown_10r": (f.get("monte_carlo") or {}).get("p_drawdown_10r")}


def revocation_reasons(strategy: str, f: dict[str, Any], ind: dict[str, Any] | None) -> list[str]:
    out = []
    if (f.get("expectancy_r") if f.get("expectancy_r") is not None else -1) <= 0:
        out.append(f"forward expectancy {f.get('expectancy_r')} <= 0")
    if (f.get("profit_factor") or 0) < 1.0:
        out.append(f"forward profit factor {f.get('profit_factor')} < 1.0")
    if f.get("recent_expectancy_r") is not None and f["recent_expectancy_r"] < 0:
        out.append(f"last 20 forward signals {f['recent_expectancy_r']}R < 0 (deterioration)")
    if f.get("regimes_negative"):
        out.append(f"regime robustness lost: forward expectancy <= 0 in {', '.join(f['regimes_negative'])}")
    if (f.get("max_drawdown_r") or 0) > POLICY.max_drawdown_r:
        out.append(f"forward drawdown {f.get('max_drawdown_r')}R > {POLICY.max_drawdown_r}R")
    if not stages.independent_passes(ind):
        out.append(f"independent test no longer passes ({(ind or {}).get('verdict')})")
    if strategy in OWNER_HOLDS:
        out.append(f"owner hold: {OWNER_HOLDS[strategy]}")
    return out


def run(now: datetime | None = None, dry_run: bool = False, stage_path: Path | None = None, out_path: Path | None = None,
        hist: dict[str, Any] | None = None, independent: dict[str, Any] | None = None,
        forward: Callable[[str], dict[str, Any]] | None = None) -> dict[str, Any]:
    from publication import leaderboard, paper
    now = now or datetime.now(timezone.utc)
    hist = hist if hist is not None else stages.load_hist()
    independent = independent if independent is not None else leaderboard.independent_results()
    forward = forward or paper.forward_record
    autonomy = autonomous_promotion()
    run_id = f"gov_{now:%Y%m%dT%H%M%S}_{secrets.token_hex(3)}"
    rows = []
    for name, cur_rec in sorted(stages.current(stage_path).items()):
        cur = cur_rec.get("to", "RESEARCH")
        h = hist.get(ALIAS.get(name, name))
        ind = independent.get(ALIAS.get(name, name))
        f = forward(name)
        action, target, passed, failed = "no_change", cur, [], []
        if cur == "SUSPENDED":
            action, failed = "held", ["suspended: restart only at RESEARCH/EXPERIMENTAL by an administrator, after new evidence"]
        elif cur == "PRODUCTION":
            reasons = revocation_reasons(name, f, ind)
            if reasons:
                action, target, failed = "demoted", "VALIDATION", reasons
            else:
                action, passed = "retained", ["production evidence still holds"]
        elif cur in ("PAPER_TESTING", "VALIDATION") and (f.get("resolved") or 0) >= 30 and (f.get("ci95") or [0, 0])[1] < 0:
            action, target, failed = "suspended", "SUSPENDED", [f"forward record significantly negative: {f.get('resolved')} signals, 95% CI {f.get('ci95')}"]
        else:
            nxt = stages.NEXT.get(cur)
            if nxt is None:
                action = "no_change"
            elif cur == "RESEARCH" and not stages._hist_checks(h)["trades"]:
                action, failed = "rejected", ["no historical evaluation recorded"]
            elif name in OWNER_HOLDS and nxt != "EXPERIMENTAL":
                action, failed = "held", [f"owner hold: {OWNER_HOLDS[name]}"]
            elif not autonomy:
                action, failed = "held", ["autonomous promotion disabled (TRADEDEN_AUTONOMOUS_PROMOTION=0)"]
            else:
                res = stages.check(name, nxt, h, f, path=stage_path, independent=ind, governance=True)
                passed, failed = res["passed"], res["failed"]
                action, target = ("promoted", nxt) if res["allowed"] else ("rejected", cur)
                if action == "rejected":
                    target = cur
        changed = None
        if action in ("promoted", "demoted", "suspended") and not dry_run:
            why = {"promoted": "autonomous promotion: every requirement passed", "demoted": "production eligibility revoked: " + "; ".join(failed),
                   "suspended": "; ".join(failed)}[action]
            if action == "suspended":
                changed = stages.suspend(name, why, by="governance", evidence={"forward": _fwd_summary(f)}, path=stage_path)
            else:
                res = stages.transition(name, target, "governance", why, h, f, path=stage_path, independent=ind, governance=True)
                changed = res.get("record")
                if not res.get("changed"):
                    action, failed = "rejected", res["failed"]
        rec = {"record_type": "governance", "run_id": run_id, "at": now.isoformat(), "dry_run": dry_run, "strategy": name,
               "action": action, "from": cur, "to": target if action in ("promoted", "demoted", "suspended") else cur,
               "requested": stages.NEXT.get(cur) if action in ("promoted", "rejected") else None,
               "qualifying_signals": f.get("resolved") or 0, "historical": _hist_summary(h), "independent": ind,
               "forward": _fwd_summary(f), "passed": passed, "failed": failed, "stage_record": bool(changed)}
        if not dry_run:
            store.append(out_path or governance_file(), rec)
        rows.append(rec)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["action"]] = counts.get(r["action"], 0) + 1
    return {"run_id": run_id, "at": now.isoformat(), "dry_run": dry_run, "autonomy": autonomy, "counts": counts, "rows": rows}


def report(day: str | None = None, path: Path | None = None, stage_path: Path | None = None, write: bool = True) -> dict[str, Any]:
    """Daily governance report for an EAT date: promoted (approved), rejected, demoted, suspended, held.
    Includes suspensions made by the monitor that day."""
    day = day or datetime.now(timezone.utc).astimezone(EAT).date().isoformat()
    recs = [r for r in store.read(path or governance_file())
            if datetime.fromisoformat(r["at"]).astimezone(EAT).date().isoformat() == day and not r.get("dry_run")]
    last_run = recs[-1]["run_id"] if recs else None
    latest = [r for r in recs if r["run_id"] == last_run]
    changes = [r for r in recs if r["action"] in ("promoted", "demoted", "suspended")]
    monitor = [r for r in store.read(stage_path or stages.stages_file())
               if r.get("by") == "monitor" and datetime.fromisoformat(r["at"]).astimezone(EAT).date().isoformat() == day]
    from publication import safety
    st = safety.status(stage_path=stage_path)

    def pick(action: str) -> list[dict[str, Any]]:
        return [r for r in (changes if action in ("promoted", "demoted", "suspended") else latest) if r["action"] == action]

    out = {"date": day, "run_id": last_run, "evaluated": len(latest),
           "promoted": pick("promoted"), "demoted": pick("demoted"), "suspended": pick("suspended") + [
               {"strategy": m["strategy"], "from": m.get("from"), "to": "SUSPENDED", "failed": [m.get("reason")], "by": "monitor"} for m in monitor],
           "rejected": pick("rejected"), "held": pick("held"), "retained": pick("retained"),
           "production": st["production_strategies"], "publication": {k: st[k] for k in ("armed", "reasons", "telegram_mode")}}
    if write:
        (reports_dir() / f"governance-{day}.md").write_text(markdown(out), encoding="utf-8")
    return out


def _line(r: dict[str, Any]) -> str:
    f = r.get("forward") or {}
    ev = (f"forward {f.get('resolved') or 0} signals, {f.get('expectancy_r')}R, PF {f.get('profit_factor')}, p {f.get('p_one_sided')}"
          if r.get("forward") else "")
    why = "; ".join((r.get("failed") or [])[:3])
    return f"- **{r['strategy']}** {r.get('from')} → {r.get('to')}" + (f" — {ev}" if ev else "") + (f" — {why}" if why else "")


def markdown(rep: dict[str, Any]) -> str:
    lines = [f"# TradeDen strategy governance — {rep['date']}", "",
             f"Evaluated {rep['evaluated']} strategies (run {rep['run_id'] or 'none'}). Production: {', '.join(rep['production']) or 'none'}.",
             f"Community publication: {'ARMED' if rep['publication']['armed'] else 'not armed'}"
             + ("" if rep["publication"]["armed"] else " — " + "; ".join(rep["publication"]["reasons"])), ""]
    for title, key in (("Approved and promoted", "promoted"), ("Demoted (production revoked)", "demoted"),
                       ("Suspended", "suspended"), ("Rejected (next stage not earned)", "rejected"), ("Held", "held")):
        rows = rep[key]
        lines.append(f"## {title} ({len(rows)})")
        lines += [_line(r) for r in rows] or ["- none"]
        lines.append("")
    lines.append("Minimum requirements are not guarantees of profitability. Results are hypothetical paper signals.")
    return "\n".join(lines) + "\n"


def _due(now: datetime, last_day: str | None) -> bool:
    eat = now.astimezone(EAT)
    return (eat.hour, eat.minute) >= (RUN_HOUR_EAT, RUN_MINUTE_EAT) and eat.date().isoformat() != last_day


def loop(stop: threading.Event, bars: Any, interval: float = 300.0) -> None:
    """Daily governance run; starts the publication worker when publication becomes armed (worker setting
    'auto'). The worker, once running, re-checks safety for every candidate and every send."""
    from publication import safety, service
    last_day = None
    rows = store.read(governance_file())
    if rows:
        last_day = datetime.fromisoformat(rows[-1]["at"]).astimezone(EAT).date().isoformat()
    worker = None
    while not stop.is_set():
        try:
            now = datetime.now(timezone.utc)
            if _due(now, last_day):
                run(now)
                report(now.astimezone(EAT).date().isoformat())
                last_day = now.astimezone(EAT).date().isoformat()
            if worker is None and worker_setting() == "auto" and safety.status()["armed"]:
                LOGGER.warning("publication armed: starting the publication worker")
                store.append(publication_dir() / "admin_audit.jsonl", {"action": "publication_armed", "by": "governance",
                                                                       "detail": safety.status(), "at": store.now_iso()})
                worker = service.start_worker(stop, bars)
        except Exception:      # governance must never stop the engine
            LOGGER.exception("governance pass failed")
        stop.wait(interval)


def start(stop: threading.Event, bars: Any) -> threading.Thread | None:
    if worker_setting() == "off" and not autonomous_promotion():
        return None
    t = threading.Thread(target=loop, args=(stop, bars), name="tradeden-governance", daemon=True)
    t.start()
    return t
