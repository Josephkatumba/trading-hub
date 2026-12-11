"""Does the V7 quality score separate good from bad signals? Measured on the LIVE strategy-bank record.

Every resolved live bank signal that carries causal features (signal_quality.features) is scored with
publication.scoring (weights fixed before this run; not fitted). Outcomes are the bank's recorded
single-target R (hypothetical; spread included, commission not). Reported:

  * expectancy by score band (<60, 60-69, 70-79, 80-89, 90+) and for vetoed vs not
  * "old" policy (every signal alerted) vs "new" policy (score >= 80, no veto, then the frequency gate
    replayed in time order with all strategies treated as eligible: 3/day, cooldowns, duplicates,
    correlated exposure, loss limits)
  * the same with the 5-point evidence component removed, because the strategy tiers come from a
    2026-11-26 evaluation and would leak information into signals before that date

The live sample is small and overlaps the period earlier research looked at. A positive band here is
not an edge; it is a check that the score points in the right direction.

Run: python -m research.score_validation   (writes data/research/score_validation.json)
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from publication import gate, scoring, stages
from publication.config import POLICY
from publication.service import candidate_from_bank
from storage_config import data_directory


def _stats(rs: list[float]) -> dict[str, Any]:
    n = len(rs)
    if not n:
        return {"n": 0}
    m = sum(rs) / n
    sd = math.sqrt(sum((r - m) ** 2 for r in rs) / (n - 1)) if n > 1 else 0.0
    gw, gl = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    return {"n": n, "avg_r": round(m, 3), "ci95": [round(m - 1.96 * sd / math.sqrt(n), 3), round(m + 1.96 * sd / math.sqrt(n), 3)] if n > 1 else None,
            "win_rate": round(sum(1 for r in rs if r > 0) / n, 3), "net_r": round(sum(rs), 1),
            "profit_factor": round(gw / gl, 2) if gl else None}


def band(score: float) -> str:
    return "90+" if score >= 90 else "80-89" if score >= 80 else "70-79" if score >= 70 else "60-69" if score >= 60 else "<60"


def replay_gate(rows: list[tuple[dict, dict, float, datetime]]) -> list[float]:
    """Apply the frequency gate in time order. Each kept signal is closed with its recorded R at its
    outcome time, so loss limits and open-position checks use only information known then."""
    existing: dict[str, dict[str, Any]] = {}
    kept = []
    for i, (c, a, r, t) in enumerate(sorted(rows, key=lambda x: x[3])):
        for s in existing.values():           # close positions whose outcome time has passed
            if not s["closed"] and s["_closes"] <= t:
                s["closed"], s["realized_r"] = True, s["_r"]
                s["events"] = [{"state": "STOP_LOSS_HIT", "at": s["_closes"].isoformat()}]
        d = gate.decide(c, a, "PRODUCTION", existing, t, POLICY)
        if d["approved"]:
            existing[f"x{i}"] = {"signal_id": f"x{i}", "scope": "community", "symbol": c["symbol"], "direction": c["direction"],
                                 "strategy": c["strategy"], "published_at": t.isoformat(), "closed": False, "realized_r": None,
                                 "events": [], "_r": r, "_closes": c["_outcome_at"]}
            kept.append(r)
    return kept


def run() -> dict[str, Any]:
    data = data_directory()
    hist = stages.load_hist()
    latest: dict[str, dict[str, Any]] = {}
    for line in (data / "strategy_bank" / "signals.jsonl").open(encoding="utf-8"):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("signal_id"):
            latest[r["signal_id"]] = {**latest.get(r["signal_id"], {}), **r}
    rows, rows_noev = [], []
    bands: dict[str, list[float]] = defaultdict(list)
    bands_noev: dict[str, list[float]] = defaultdict(list)
    vetoed, clean, all_r = [], [], []
    for s in latest.values():
        if s.get("r_multiple") is None or not (s.get("quality") or {}).get("features") or not s.get("outcome_at"):
            continue
        c = candidate_from_bank(s)
        c["quote_age_s"] = 1               # the live quote check happened at the time; replay must not veto on age
        c["_outcome_at"] = datetime.fromisoformat(s["outcome_at"].replace("Z", "+00:00"))
        t = datetime.fromisoformat(s["confirmed_at"].replace("Z", "+00:00"))
        tier = ((hist.get(c["strategy"]) or {}).get("evidence") or {}).get("tier")
        a = scoring.score(c, tier, at=t, news_path=data / "_none_")
        r = float(s["r_multiple"])
        all_r.append(r)
        bands[band(a["score"])].append(r)
        (vetoed if a["vetoes"] else clean).append(r)
        ev = next(x["points"] for x in a["components"] if x["name"] == "evidence")
        noev = a["score"] - ev
        bands_noev[band(noev / 95 * 100)].append(r)
        if a["publishable_quality"]:
            rows.append((c, a, r, t))
        if noev / 95 * 100 >= POLICY.publish_min_score and not a["vetoes"]:
            rows_noev.append((c, {**a, "score": noev / 95 * 100}, r, t))
    days = len({datetime.fromisoformat(s["confirmed_at"].replace("Z", "+00:00")).date() for s in latest.values() if s.get("confirmed_at")})
    gated = replay_gate(rows)
    gated_noev = replay_gate(rows_noev)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(), "scorer": scoring.SCORER_VERSION,
        "label": "LIVE strategy-bank signals, hypothetical single-target R (spread included, commission not); not executed trades",
        "days": days, "all_signals_old_policy": _stats(all_r),
        "by_band": {k: _stats(v) for k, v in sorted(bands.items())},
        "by_band_without_evidence_component": {k: _stats(v) for k, v in sorted(bands_noev.items())},
        "vetoed": _stats(vetoed), "not_vetoed": _stats(clean),
        "score80_no_veto": _stats([r for _, _, r, _ in rows]),
        "new_policy_after_gate": {**_stats(gated), "per_day": round(len(gated) / max(days, 1), 2)},
        "new_policy_after_gate_without_evidence": {**_stats(gated_noev), "per_day": round(len(gated_noev) / max(days, 1), 2)},
    }
    out = data / "research" / "score_validation.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
