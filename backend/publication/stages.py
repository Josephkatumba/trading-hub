"""Strategy lifecycle: RESEARCH -> EXPERIMENTAL -> PAPER_TESTING -> VALIDATION -> PRODUCTION, and SUSPENDED.

Only PRODUCTION strategies may publish to the community. PAPER_TESTING and VALIDATION strategies are
run through exactly the same scoring and gate, but their signals are tracked internally as paper
signals and never sent; that paper record is the forward evidence promotion needs.

Promotion is earned by evidence (owner policy 2026-12-11): publication.governance asks for the next step
of every strategy each day and the check below decides; an administrator's request runs the same check.
No requirement can be waived. Suspension and demotion are automatic too (publication.monitor, governance).

Minimum evidence (all R after spread, commission and slippage):
  PAPER_TESTING  historical >= 100 trades and >= 30 in the untouched test period; expectancy > 0 in
                 development AND test; evidence tier not SUSPENDED
  VALIDATION     the above, plus >= 30 resolved paper signals with expectancy > 0, drawdown within
                 the policy limit, and walk-forward >= 2/3 folds positive historically
  PRODUCTION     evidence tier VALIDATED (sample, out-of-sample, Holm-adjusted significance, 2x costs,
                 walk-forward); >= 60 resolved paper signals, expectancy >= 0.05R, profit factor >= 1.10;
                 Monte Carlo risk of a 10R drawdown within the next 100 signals below 20%; and (V8 policy)
                 a PASSING independent out-of-sample test, forward one-sided p < 0.05, the last 20 forward
                 signals positive, >= 2 of 3 chronological forward thirds positive, regime robustness (>= 2
                 market regimes with >= 15 forward signals each, none with expectancy <= 0; added 2026-12-21),
                 paper drawdown within policy, not held by the owner; approved by the owner or by autonomous
                 governance
History is append-only (strategy_stages.jsonl): every change keeps who, when, why and the evidence.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from publication import store
from publication.config import POLICY, publication_dir

STAGES = ("RESEARCH", "EXPERIMENTAL", "PAPER_TESTING", "VALIDATION", "PRODUCTION", "SUSPENDED")
NEXT = {"RESEARCH": "EXPERIMENTAL", "EXPERIMENTAL": "PAPER_TESTING", "PAPER_TESTING": "VALIDATION",
        "VALIDATION": "PRODUCTION"}
FORWARD_VALIDATION = {"resolved": 30, "expectancy_r": 0.0}
FORWARD_PRODUCTION = {"resolved": 60, "expectancy_r": 0.05, "profit_factor": 1.10, "mc_dd_r": 10.0, "mc_max_prob": 0.20,
                      "p_max": 0.05, "recent_min": 0.0, "thirds_min": 2, "regimes_min": 2}
PASSING_VERDICTS = ("PROMISING", "PASS", "PASSED", "SUPPORTED", "CONFIRMED", "VALIDATED")


def independent_passes(ind: dict[str, Any] | None) -> bool:
    return bool(ind) and ind.get("verdict") in PASSING_VERDICTS and (ind.get("expectancy_r") or 0) > 0


def stages_file() -> Path:
    return publication_dir() / "strategy_stages.jsonl"


def current(path: Path | None = None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in store.read(path or stages_file()):
        out[row["strategy"]] = row
    return out


def stage_of(strategy: str, path: Path | None = None) -> str:
    return current(path).get(strategy, {}).get("to", "RESEARCH")


def _record(strategy: str, to: str, by: str, reason: str, evidence: dict[str, Any] | None, path: Path | None) -> dict[str, Any]:
    prev = stage_of(strategy, path)
    return store.append(path or stages_file(), {
        "record_type": "strategy_stage", "strategy": strategy, "from": prev, "to": to, "by": by,
        "reason": reason, "evidence": evidence or {}, "at": store.now_iso()})


def _hist_checks(hist: dict[str, Any] | None) -> dict[str, Any]:
    perf = (hist or {}).get("performance") or {}
    ev = (hist or {}).get("evidence") or {}
    a, dev, test = perf.get("all_periods") or {}, perf.get("development") or {}, perf.get("test") or {}
    checks = ev.get("checks") or {}
    return {
        "tier": ev.get("tier"), "trades": a.get("trades") or 0, "test_trades": test.get("trades") or 0,
        "dev_exp": dev.get("expectancy_r"), "test_exp": test.get("expectancy_r"),
        "walk_forward": (checks.get("walk_forward") or {}).get("pass"),
    }


def check(strategy: str, target: str, hist: dict[str, Any] | None, forward: dict[str, Any] | None,
          owner_approved: bool = False, path: Path | None = None, independent: dict[str, Any] | None = None,
          governance: bool = False) -> dict[str, Any]:
    """Whether `strategy` may move to `target` now. Returns {allowed, passed, failed}."""
    cur = stage_of(strategy, path)
    passed, failed = [], []

    def req(ok: bool, text: str) -> None:
        (passed if ok else failed).append(text)

    if target == "SUSPENDED":
        return {"allowed": True, "passed": ["suspension is always allowed"], "failed": [], "from": cur}
    ladder = ("RESEARCH", "EXPERIMENTAL", "PAPER_TESTING", "VALIDATION", "PRODUCTION")
    if cur in ladder and target in ladder and ladder.index(target) < ladder.index(cur):
        return {"allowed": True, "passed": [f"demotion {cur} -> {target} (removing a stage needs no evidence)"], "failed": [], "from": cur}
    if cur == "SUSPENDED":
        req(target in ("RESEARCH", "EXPERIMENTAL"), "a suspended strategy restarts at RESEARCH or EXPERIMENTAL")
    elif target == "VALIDATION" and cur == "PRODUCTION":
        passed.append("demotion from PRODUCTION")
    else:
        req(NEXT.get(cur) == target, f"{cur} -> {target} is a single forward step")
    h = _hist_checks(hist)
    f = forward or {}
    if target in ("PAPER_TESTING", "VALIDATION", "PRODUCTION"):
        req(h["trades"] >= 100 and h["test_trades"] >= 30, f"historical sample {h['trades']} / test {h['test_trades']} (>= 100 / 30)")
        req((h["dev_exp"] or 0) > 0 and (h["test_exp"] or 0) > 0,
            f"expectancy development {h['dev_exp']} and test {h['test_exp']} both > 0 after costs")
        req(h["tier"] not in (None, "SUSPENDED"), f"evidence tier {h['tier']} is not SUSPENDED")
    if target in ("VALIDATION", "PRODUCTION"):
        req((f.get("resolved") or 0) >= FORWARD_VALIDATION["resolved"], f"paper record {f.get('resolved') or 0} resolved (>= 30)")
        req((f.get("expectancy_r") if f.get("expectancy_r") is not None else -1) > 0, f"paper expectancy {f.get('expectancy_r')} > 0")
        req((f.get("max_drawdown_r") or 0) <= POLICY.max_drawdown_r, f"paper drawdown {f.get('max_drawdown_r')}R within {POLICY.max_drawdown_r}R")
        req(bool(h["walk_forward"]), "historical walk-forward >= 2/3 folds positive")
        verdict = (independent or {}).get("verdict")
        req(verdict not in ("REJECTED", "INCONCLUSIVE") or (independent or {}).get("expectancy_r", -1) > 0,
            f"independent out-of-sample test {verdict or 'not run'}"
            + (f" ({independent.get('source')}: {independent.get('expectancy_r')}R, n {independent.get('trades')})" if independent else ""))
    if target == "PRODUCTION":
        req(h["tier"] in ("VALIDATED", "PRODUCTION"), f"evidence tier {h['tier']} is VALIDATED (incl. Holm-adjusted significance and 2x costs)")
        req((f.get("resolved") or 0) >= FORWARD_PRODUCTION["resolved"], f"paper record {f.get('resolved') or 0} resolved (>= 60)")
        req((f.get("expectancy_r") or -1) >= FORWARD_PRODUCTION["expectancy_r"], f"paper expectancy {f.get('expectancy_r')} >= 0.05R")
        req((f.get("profit_factor") or 0) >= FORWARD_PRODUCTION["profit_factor"], f"paper profit factor {f.get('profit_factor')} >= 1.10")
        mc = (f.get("monte_carlo") or {}).get("p_drawdown_10r")
        req(mc is not None and mc < FORWARD_PRODUCTION["mc_max_prob"], f"Monte Carlo P(10R drawdown in 100 signals) {mc} < 0.20")
        req(independent_passes(independent), f"independent out-of-sample test PASSED (now: {(independent or {}).get('verdict') or 'not run'})")
        pv = f.get("p_one_sided")
        req(pv is not None and pv < FORWARD_PRODUCTION["p_max"], f"forward statistical evidence: one-sided p {pv} < 0.05")
        rec = f.get("recent_expectancy_r")
        req(rec is not None and rec > FORWARD_PRODUCTION["recent_min"], f"no recent deterioration: last 20 forward signals {rec}R > 0")
        th = f.get("thirds_positive")
        req(th is not None and th >= FORWARD_PRODUCTION["thirds_min"], f"robust over time: {th} of 3 forward thirds positive (>= 2)")
        rm, rn = f.get("regimes_measured") or 0, f.get("regimes_negative") or []
        req(rm >= FORWARD_PRODUCTION["regimes_min"] and not rn,
            f"regime robustness: {rm} market regimes with >= 15 forward signals (>= {FORWARD_PRODUCTION['regimes_min']}), "
            f"none negative{' (negative: ' + ', '.join(rn) + ')' if rn else ''}")
        from publication.config import OWNER_HOLDS
        req(strategy not in OWNER_HOLDS, f"not held by the owner{': ' + OWNER_HOLDS[strategy] if strategy in OWNER_HOLDS else ''}")
        req(owner_approved or governance, "approval: owner, or autonomous governance with every requirement above passed")
    return {"allowed": not failed, "passed": passed, "failed": failed, "from": cur}


def transition(strategy: str, target: str, by: str, reason: str, hist: dict[str, Any] | None = None,
               forward: dict[str, Any] | None = None, owner_approved: bool = False, path: Path | None = None,
               independent: dict[str, Any] | None = None, governance: bool = False) -> dict[str, Any]:
    if target not in STAGES:
        raise ValueError(f"unknown stage {target}")
    if independent is None:
        from publication.leaderboard import independent_results
        independent = independent_results().get(strategy)
    result = check(strategy, target, hist, forward, owner_approved, path, independent, governance)
    if not result["allowed"]:
        return {**result, "changed": False}
    rec = _record(strategy, target, by, reason, {"check": result, "forward": forward, "independent": independent}, path)
    return {**result, "changed": True, "record": rec}


def suspend(strategy: str, reason: str, by: str = "monitor", evidence: dict[str, Any] | None = None,
            path: Path | None = None) -> dict[str, Any] | None:
    if stage_of(strategy, path) == "SUSPENDED":
        return None
    return _record(strategy, "SUSPENDED", by, reason, evidence, path)


def seed(hist_by_strategy: dict[str, dict[str, Any]], live_forward: dict[str, dict[str, Any]],
         by: str = "v7-seed", path: Path | None = None) -> list[dict[str, Any]]:
    """Initial stage for every strategy without a record, from recorded evidence only:
    significantly negative history or live record -> SUSPENDED; passes the paper gate -> PAPER_TESTING;
    evaluated otherwise -> EXPERIMENTAL; not evaluated -> RESEARCH. Never PRODUCTION or VALIDATION."""
    known = current(path)
    out = []
    names = sorted(set(hist_by_strategy) | set(live_forward))
    for name in names:
        if name in known:
            continue
        hist, live = hist_by_strategy.get(name), live_forward.get(name) or {}
        h = _hist_checks(hist)
        ci = live.get("ci95") or [None, None]
        if h["tier"] == "SUSPENDED":
            to, why = "SUSPENDED", "historical expectancy significantly negative after costs (95% CI below zero)"
        elif (live.get("n") or 0) >= 10 and ci[1] is not None and ci[1] < 0:
            to, why = "SUSPENDED", f"live record significantly negative ({live.get('n')} signals, CI {ci})"
        elif check(name, "PAPER_TESTING", hist, None, path=path)["failed"] == [f"RESEARCH -> PAPER_TESTING is a single forward step"]:
            to, why = "PAPER_TESTING", "passes the historical paper-testing gate; forward paper record needed"
        elif hist and h["trades"]:
            to, why = "EXPERIMENTAL", "evaluated; no credible edge after costs yet"
        else:
            to, why = "RESEARCH", "no historical evaluation recorded"
        out.append(_record(name, to, by, why, {"historical": h, "live": live}, path))
    return out


def load_hist(path: Path | None = None) -> dict[str, dict[str, Any]]:
    from storage_config import data_directory
    p = path or data_directory() / "strategy_bank" / "intel.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8")).get("strategies") or {}
