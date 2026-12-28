"""Strategy leaderboard: every Strategy Bank strategy side by side on all the evidence TradeDen has.

Columns per strategy (each labelled with where it comes from):
  historical   data/strategy_bank/intel.json (2024-10-15 -> 2026-10-12; development / test / 2x costs)
  independent  pre-registered out-of-sample runs on unused H1 history (data/research/signal_intel/phase4-*.json,
               phase5-*.json; FX 2011-2024-08, gold 2021-2024-08), when the strategy was tested there
  forward      live Strategy Bank signals after 2026-10-19 07:00 UTC, resolved, after commission
  paper        the publication paper record (publication/paper.py)
  stage        publication/stages.py

The ranking is conservative: a strategy's "evidence floor" is the LOWEST expectancy among the samples it
has (development, test, independent, forward with >= 30 signals). Instrument and session tables are
descriptive (historical, all periods) and must not be read as validated filters (H-M2 rejected them).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from publication import paper, performance, stages
from storage_config import data_directory

FORWARD_START = datetime(2026, 10, 19, 7, 0, tzinfo=timezone.utc)
MIN_FORWARD = 30
ALIAS = {"trendline_v5": "trendline_bounce"}


def _latest(folder: Path, prefix: str) -> dict[str, Any] | None:
    files = sorted(folder.glob(f"{prefix}-*.json"))
    if not files:
        return None
    try:
        return json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def independent_results(folder: Path | None = None) -> dict[str, dict[str, Any]]:
    folder = folder or data_directory() / "research" / "signal_intel"
    out: dict[str, dict[str, Any]] = {}
    p3 = _latest(folder, "phase3")
    if p3:
        g = p3.get("H-G1") or {}
        s = g.get("summary") or {}
        out["macd_momentum"] = {"source": "H-G1 gold 2021-2024", "trades": s.get("trades"), "expectancy_r": s.get("expectancy_r"),
                                "ci95": s.get("ci95_block"), "profit_factor": s.get("profit_factor"), "verdict": g.get("verdict")}
        for k, r in ((p3.get("H-R1") or {}).get("rules") or {}).items():
            s = r.get("ungated") or {}
            out[k] = {"source": "H-R1 FX 2011-2024", "trades": s.get("trades"), "expectancy_r": s.get("expectancy_r"),
                      "ci95": s.get("ci95_block"), "profit_factor": s.get("profit_factor"), "verdict": (p3["H-R1"].get("verdict"))}
    p4 = _latest(folder, "phase4")
    if p4 and p4.get("H-M1"):
        s = p4["H-M1"]["summary"]
        out["bollinger_reversion"] = {"source": "H-M1 FX 2011-2024 + gold 2021-2024", "trades": s.get("trades"),
                                      "expectancy_r": s.get("expectancy_r"), "ci95": s.get("ci95_block"),
                                      "profit_factor": s.get("profit_factor"), "verdict": p4["H-M1"].get("verdict")}
    p5 = _latest(folder, "phase5")
    if p5:
        for k, r in (p5.get("rules") or {}).items():
            s = r["summary"]
            out[k] = {"source": "H-M4 FX 2011-2024 + gold 2021-2024", "trades": s.get("trades"), "expectancy_r": s.get("expectancy_r"),
                      "ci95": s.get("ci95_block"), "profit_factor": s.get("profit_factor"),
                      "verdict": (p5.get("rule_verdicts") or {}).get(k, {}).get("verdict"),
                      "abandon_flag": (p5.get("rule_verdicts") or {}).get(k, {}).get("abandon_flag")}
    v8 = _latest(folder, "v8-confirm")                     # H-B1: breakout_v2 as live on the sealed 2022-2024 presample
    if v8 and v8.get("H-B1"):
        s = v8["H-B1"]["summary"]
        out["breakout_v2"] = {"source": "H-B1 sealed presample 2022-2024", "trades": s.get("trades"), "expectancy_r": s.get("expectancy_r"),
                              "ci95": s.get("ci95_block"), "profit_factor": s.get("profit_factor"), "verdict": v8["H-B1"].get("verdict")}
    orb = _latest(folder, "orb-confirm")                   # H-O1a: orb_v2 on sealed cTrader M15 2016-2021
    if orb and orb.get("summary"):
        s = orb["summary"]
        out["orb_v2"] = {"source": f"{orb.get('hypothesis', 'H-O1a')} cTrader M15 2016-2021", "trades": s.get("trades"),
                         "expectancy_r": s.get("expectancy_r"), "ci95": s.get("ci95_block"), "profit_factor": s.get("profit_factor"),
                         "verdict": orb.get("verdict")}
    return out


def forward_results(bank_path: Path | None = None) -> dict[str, list[float]]:
    from research.simulate import COMMISSION_PRICE
    bank_path = bank_path or data_directory() / "strategy_bank" / "signals.jsonl"
    out: dict[str, list[float]] = {}
    for s in paper.bank_latest(bank_path).values():
        if s.get("outcome_status") not in paper.RESOLVED or s.get("r_multiple") is None or not s.get("risk"):
            continue
        t = paper._iso(s.get("confirmed_at"))
        if t is None or t < FORWARD_START:
            continue
        fee = COMMISSION_PRICE.get(str(s.get("symbol")), 0.0) / float(s["risk"])
        out.setdefault(str(s.get("strategy_key")), []).append(float(s["r_multiple"]) - fee)
    return out


def _best(groups: dict[str, Any] | None, min_trades: int = 30, top: int = 3) -> list[dict[str, Any]]:
    rows = [{"name": k, "trades": v.get("trades"), "expectancy_r": v.get("expectancy_r")}
            for k, v in (groups or {}).items() if (v.get("trades") or 0) >= min_trades and v.get("expectancy_r") is not None]
    return sorted(rows, key=lambda r: -r["expectancy_r"])[:top]


def build(hist: dict[str, Any] | None = None, independent: dict[str, Any] | None = None,
          forward: dict[str, list[float]] | None = None, paper_summary: dict[str, Any] | None = None,
          stage_map: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    hist = hist if hist is not None else stages.load_hist()
    independent = independent if independent is not None else independent_results()
    forward = forward if forward is not None else forward_results()
    paper_summary = paper_summary if paper_summary is not None else paper.summary()
    stage_map = stage_map if stage_map is not None else stages.current()
    names = sorted((set(hist) - set(ALIAS.values())) | set(forward) | set(stage_map))   # replay names shown under the live name
    rows = []
    for name in names:
        h = hist.get(ALIAS.get(name, name)) or {}
        perf = h.get("performance") or {}
        dev, test, allp, x2 = (perf.get(k) or {} for k in ("development", "test", "all_periods", "all_periods_x2_costs"))
        ind = independent.get(name)
        fwd_rs = forward.get(name) or []
        fwd = performance.metrics(fwd_rs) if fwd_rs else {"signals": 0}
        pp = (paper_summary.get("by_strategy") or {}).get(name)
        samples = {"development": dev.get("expectancy_r"), "test": test.get("expectancy_r"),
                   "independent": (ind or {}).get("expectancy_r"),
                   "forward": fwd.get("expectancy_r") if fwd.get("signals", 0) >= MIN_FORWARD else None}
        known = [v for v in samples.values() if v is not None]
        floor = min(known) if known else None
        negatives = [k for k, v in samples.items() if v is not None and v <= 0]
        if (ind or {}).get("abandon_flag") or (ind and (ind.get("ci95") or [0, 0])[1] < 0) or len(negatives) >= 3:
            verdict = "ABANDON"
        elif floor is not None and floor > 0 and len(known) >= 3:
            verdict = "CANDIDATE"
        elif samples["development"] and samples["development"] > 0 and (samples["test"] or 0) > 0:
            verdict = "RESEARCH"
        else:
            verdict = "WEAK"
        rows.append({
            "strategy": name, "name": h.get("name") or name, "timeframe": h.get("timeframe"), "family": h.get("family"),
            "stage": (stage_map.get(name) or {}).get("to", "UNSEEDED"), "tier": (h.get("evidence") or {}).get("tier"),
            "historical": {"trades": allp.get("trades"), "expectancy_r": allp.get("expectancy_r"), "profit_factor": allp.get("profit_factor"),
                           "max_drawdown_r": allp.get("max_drawdown_r"), "win_rate": allp.get("win_rate"),
                           "development_r": dev.get("expectancy_r"), "development_trades": dev.get("trades"),
                           "test_r": test.get("expectancy_r"), "test_trades": test.get("trades"),
                           "x2_costs_r": x2.get("expectancy_r"), "holm_p": h.get("holm_p")},
            "independent": ind, "forward": {k: fwd.get(k) for k in ("signals", "win_rate", "expectancy_r", "profit_factor", "max_drawdown_r", "net_r")},
            "paper": pp, "evidence_floor_r": floor, "negative_samples": negatives, "verdict": verdict,
            "best_instruments": _best(perf.get("by_instrument")), "best_sessions": _best(perf.get("by_session")),
        })
    order = {"CANDIDATE": 0, "RESEARCH": 1, "WEAK": 2, "ABANDON": 3}
    rows.sort(key=lambda r: (order[r["verdict"]], -(r["evidence_floor_r"] if r["evidence_floor_r"] is not None else -9)))
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "forward_since": FORWARD_START.isoformat(),
            "min_forward": MIN_FORWARD, "strategies": rows,
            "counts": {k: sum(1 for r in rows if r["verdict"] == k) for k in order}}
