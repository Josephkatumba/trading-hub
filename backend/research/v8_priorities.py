"""V8 research priority system: rank research directions on six criteria (1 = poor, 5 = strong), each score
tied to the evidence that justifies it. Re-run after new evidence and edit the scores here, in code review.

    python -m research.v8_priorities     writes data/research/v8/priorities.json and prints the ranking

Criteria (equal weight, as in the V8 brief): hypothesis strength, data availability, economic rationale,
independent testability, historical robustness, cost insensitivity. A direction whose data is unavailable
(availability 1) is capped at "blocked" whatever its total: it cannot be researched honestly yet.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from research.v8_data_audit import out_dir

CRITERIA = ("hypothesis", "data", "rationale", "testability", "robustness", "cost")

DIRECTIONS = [
    {"id": "D1", "name": "Data refresh: sealed 2022-24 presample, forward bars, deeper M1/M15 (enabler)",
     "scores": {"hypothesis": 3, "data": 5, "rationale": 5, "testability": 5, "robustness": 3, "cost": 5},
     "evidence": "Every local span is spent (EDGE_RESEARCH_PHASE3, H-M1..M4). MT5 holds 2022-26 history behind MaxBars=100000 (DATA_REFRESH_PLAN). Without it no confirmatory test is possible.",
     "next": "Owner-approved weekend window: stop engine, raise MaxBars, run quant_labs m1_history_refresh + presample fetch, seal presample."},
    {"id": "D2", "name": "breakout_v2 confirmation (H-B1 rule as-is, H-B2 72h hold)",
     "scores": {"hypothesis": 3, "data": 3, "rationale": 3, "testability": 4, "robustness": 2, "cost": 3},
     "evidence": "+0.20R on 311 spent trades, but 82nd percentile of random entries; t 2.4 fails Holm; 2016/17/23 negative; entries late (2.3 ATR pre-move). Underpowered: ~100 presample trades vs ~350 needed for 0.2R.",
     "next": "Run research.edge_v8_confirm once the presample is sealed."},
    {"id": "D3", "name": "Tick-level costs and microstructure via cTrader Open API (real bid/ask, spread dynamics)",
     "scores": {"hypothesis": 3, "data": 3, "rationale": 4, "testability": 4, "robustness": 3, "cost": 4},
     "evidence": "Spread is recorded on ~5% of EURUSD/AUDUSD cache bars, and on FX H1 history on ~100% of bars before 2017 but ~4% after (v8 data audit); floors approximate it. Costs decide every result (diagnosis: gross ~0, net -0.02..-0.13R). The read-only cTrader account link exists.",
     "next": "Add a read-only historical tick/trendbar fetch to the cTrader client (ProtoOAGetTickDataReq) for XAUUSD and NAS100, validate against MT5 M1, measure real spreads by hour."},
    {"id": "D4", "name": "Low-cost markets at longer horizons (NAS100, GER40, BTCUSD: cost ~0.02 H1 ATR)",
     "scores": {"hypothesis": 3, "data": 3, "rationale": 3, "testability": 4, "robustness": 2, "cost": 5},
     "evidence": "Cost per round trip is 3-10x lower than FX/gold here (discovery cost table). V6 time-series momentum failed on test (-0.043R), so robustness is weak; presample indices/crypto groups are unseen.",
     "next": "Exploratory on 2024-10..2026-04 only, then one pre-registered family on the indices/crypto presample groups (after D2 uses them, they are spent: decide the order)."},
    {"id": "D5", "name": "Volatility forecasting for sizing, stops and session filters (non-directional)",
     "scores": {"hypothesis": 5, "data": 5, "rationale": 5, "testability": 5, "robustness": 5, "cost": 5},
     "evidence": "Clustering rank correlation +0.28..+0.84 on all 16 symbols, replicated; volatility peaks 13-15 UTC everywhere (v8 volatility). It improves risk control, NOT expectancy: it is infrastructure, not an edge.",
     "next": "Use forecast volatility in paper-record risk reporting and stop sizing; never sell it as an edge."},
    {"id": "D6", "name": "Gold event volatility (FOMC, CPI, NFP)",
     "scores": {"hypothesis": 4, "data": 1, "rationale": 5, "testability": 2, "robustness": 2, "cost": 2},
     "evidence": "No timestamped historical calendar on disk (discovery report: 'data unavailable: event_calendar'); V3 A5 pre-FOMC drift NO_EDGE; A7 FOMC used the V3 holdout.",
     "next": "Blocked until a licensed historical calendar with release times is available."},
    {"id": "D7", "name": "Gold vs USD / real yields (macro cross-asset)",
     "scores": {"hypothesis": 4, "data": 1, "rationale": 5, "testability": 2, "robustness": 2, "cost": 3},
     "evidence": "No DXY or Treasury-yield series on disk; EURUSD as a USD proxy lead-lag was significantly NEGATIVE net (discovery cross_lead_lag|XAUUSD dev -0.12, t -5.5).",
     "next": "Blocked until synchronized yield/DXY data exists; do not proxy."},
    {"id": "D8", "name": "FX carry (swap differential)",
     "scores": {"hypothesis": 4, "data": 1, "rationale": 5, "testability": 2, "robustness": 3, "cost": 4},
     "evidence": "Only the broker's current swap table exists; no swap history (discovery report).",
     "next": "Blocked: needs historical swap/interest-rate data."},
    {"id": "D9", "name": "Price-only intraday liquidity/session behaviours (PDH/PDL, Asian range, sweeps, first hour)",
     "scores": {"hypothesis": 2, "data": 4, "rationale": 3, "testability": 4, "robustness": 1, "cost": 2},
     "evidence": "0 of 180 behaviour x symbol tests FDR-significant even BEFORE costs; p-values ~uniform; development leads reversed in replication (v8 discovery).",
     "next": "Deprioritise. Do not add confirmation indicators to these."},
    {"id": "D10", "name": "Indicator-rule variants (EMA, RSI, MACD, Ichimoku, Bollinger, classic breakouts)",
     "scores": {"hypothesis": 1, "data": 4, "rationale": 2, "testability": 4, "robustness": 1, "cost": 2},
     "evidence": "~3,500 configs tried before V7; H-M4 7/12 significantly negative; diagnosis: no signed drift with t > 2 for any rule at 1-48 h.",
     "next": "Stop. Keep the rules running only as live recorders."},
]


def rank() -> list[dict]:
    rows = []
    for d in DIRECTIONS:
        total = sum(d["scores"][c] for c in CRITERIA)
        status = "blocked (data)" if d["scores"]["data"] == 1 else "pursue" if total >= 22 else "consider" if total >= 18 else "deprioritise"
        rows.append({**d, "total": total, "status": status})
    return sorted(rows, key=lambda r: (r["status"].startswith("blocked"), -r["total"]))


def main() -> None:
    rows = rank()
    (out_dir() / "priorities.json").write_text(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(),
                                                           "criteria": CRITERIA, "ranking": rows}, indent=1), encoding="utf-8")
    for r in rows:
        print(f"{r['id']:4} {r['total']:3} {r['status']:15} {r['name']}")


if __name__ == "__main__":
    main()
