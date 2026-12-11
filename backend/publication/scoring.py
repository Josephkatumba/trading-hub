"""Transparent 0-100 signal-quality score with hard vetoes.

The score is an additive checklist of eleven components. Weights were set BEFORE looking at
outcomes, from trading logic and from earlier research findings (stops under 0.5 ATR and chasing
extended moves lose to costs; counter-trend entries underperform). They were not fitted to the live
record. `research/score_validation.py` measures how outcomes vary by score band; that measurement
is what decides whether the thresholds mean anything.

  component               max  basis (features from signal_quality.features, causal)
  higher_timeframe         15  H4 EMA50/EMA200 + close vs EMA50 with the trade; D1 close vs EMA50
  market_structure         10  last two confirmed H1 swing highs / lows agree with the trade
  entry_zone               10  distance from H1 EMA20 in ATR (pullback good, chasing bad)
  level_confluence         10  room to the nearest opposing H1 swing level in R; target beyond it
  momentum                 10  MACD histogram with the trade and rising, DI, RSI not exhausted
  volatility               10  ATR ratio to its median (not compressed, not blown out), stop in ATR
  costs                    10  (spread + commission) as a share of the risk
  reward_risk              10  net R:R to TP2 after costs
  regime                    5  strategy in its design regime; regime trend with the trade
  liquidity_session         5  session liquidity for the instrument, tick activity
  evidence                  5  strategy evidence tier + walk-forward quality model in similar conditions

Hard vetoes (score is reported, but the signal is rejected whatever its score):
  levels missing or mis-ordered, net R:R below the minimum, costs above the maximum share of risk,
  quote stale, news blackout window active, data-quality flag, features unavailable.

News: there is no authoritative calendar feed connected (macro.py needs a paid key). Administrators
can enter high-impact events in data/publication/news_blackouts.json; without that, news risk is
reported as NOT MEASURED, never assumed safe.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

from publication.config import CRYPTO_24_7, POLICY, Policy, publication_dir

SCORER_VERSION = "tdq-score-v1"
CLASSES = ((90, "EXCEPTIONAL"), (80, "HIGH_QUALITY"), (70, "WATCHLIST"), (0, "REJECT"))
TIER_POINTS = {"PRODUCTION": 3, "VALIDATED": 3, "RESEARCH": 2, "EXPERIMENTAL": 1, "SUSPENDED": 0}


def classify(score: float) -> str:
    for floor, name in CLASSES:
        if score >= floor:
            return name
    return "REJECT"


def _pts(table: dict[str, float], value: Any, default: float = 0.0) -> float:
    return float(table.get(str(value), default))


def geometry(c: dict[str, Any]) -> dict[str, Any]:
    """Risk, reward and cost figures of a candidate in price units and R. None when unusable."""
    try:
        entry, stop = float(c["entry"]), float(c["stop"])
        targets = [float(t) for t in (c.get("targets") or []) if t is not None]
    except (KeyError, TypeError, ValueError):
        return {"ok": False, "reason": "entry or stop missing"}
    if not targets or not all(math.isfinite(x) for x in (entry, stop, *targets)):
        return {"ok": False, "reason": "targets missing or not finite"}
    long = c.get("direction") == "LONG"
    risk = entry - stop if long else stop - entry
    if risk <= 0:
        return {"ok": False, "reason": "stop is not on the loss side of entry"}
    rewards = [(t - entry) if long else (entry - t) for t in targets]
    if any(r <= 0 for r in rewards) or rewards != sorted(rewards):
        return {"ok": False, "reason": "targets are not beyond entry in increasing order"}
    spread = float(c.get("spread") or 0.0)
    commission = float(c.get("commission_price") or 0.0)
    cost = spread + commission
    main = rewards[1] if len(rewards) > 1 else rewards[0]
    net_rr = (main - cost) / (risk + cost)
    return {"ok": True, "risk": risk, "rewards": rewards, "cost": cost, "cost_share": cost / risk,
            "gross_rr": main / risk, "net_rr": net_rr}


def news_blackout(symbol: str, at: datetime, path=None) -> dict[str, Any]:
    """{measured, active, event}. Events: [{"at": iso, "currencies": ["USD"], "title": ..., "minutes": 30}]."""
    path = path or (publication_dir() / "news_blackouts.json")
    if not path.exists():
        return {"measured": False, "active": False, "event": None}
    try:
        events = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"measured": False, "active": False, "event": None}
    sym = symbol.upper()
    for e in events if isinstance(events, list) else []:
        try:
            t = datetime.fromisoformat(str(e["at"]).replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        window = timedelta(minutes=float(e.get("minutes", 30)))
        affects = any(cur.upper() in sym for cur in e.get("currencies", [])) or sym in [s.upper() for s in e.get("symbols", [])]
        if affects and t - window <= at <= t + window:
            return {"measured": True, "active": True, "event": e.get("title")}
    return {"measured": True, "active": False, "event": None}


def score(c: dict[str, Any], tier: str | None = None, policy: Policy = POLICY,
          at: datetime | None = None, news_path=None) -> dict[str, Any]:
    f = c.get("features") or {}
    comps: list[dict[str, Any]] = []
    not_measured: list[str] = []
    vetoes: list[str] = []

    def add(name: str, pts: float, mx: float, detail: str) -> None:
        comps.append({"name": name, "points": round(max(0.0, min(mx, pts)), 1), "max": mx, "detail": detail})

    geo = geometry(c)
    if not geo["ok"]:
        vetoes.append(f"levels: {geo['reason']}")
    if not f or f.get("htf_h4") in (None, "unknown") and f.get("structure") in (None, "unknown"):
        vetoes.append("features unavailable: the setup cannot be assessed")

    h4, d1 = f.get("htf_h4"), f.get("htf_d1")
    add("higher_timeframe", _pts({"with": 10, "mixed": 5}, h4) + _pts({"with": 5, "unknown": 2}, d1), 15,
        f"H4 {h4 or 'unknown'}, D1 {d1 or 'unknown'}")
    st = f.get("structure")
    add("market_structure", _pts({"with": 10, "mixed": 5, "unknown": 3}, st), 10, f"H1 swing structure {st or 'unknown'}")
    ext = f.get("extension")
    add("entry_zone", _pts({"pullback": 10, "at_mean": 9, "0.5-1.5": 6, "1.5-2.5": 2}, ext), 10,
        f"extension from EMA20: {ext or 'unknown'}")
    room, tvl = f.get("room"), f.get("target_vs_level")
    lvl = _pts({"clear": 10, ">=2R": 10, "1-2R": 6, "0.5-1R": 2}, room)
    if tvl == "beyond_level":
        lvl = min(lvl, 4)
    add("level_confluence", lvl, 10, f"room to opposing level {room or 'unknown'}, target {tvl or 'unknown'}")
    macd, di, rsi = f.get("macd"), f.get("di"), f.get("rsi")
    add("momentum", _pts({"with_rising": 5, "with": 3}, macd) + _pts({"with": 3}, di)
        + _pts({"50-65": 2, "35-50": 1, "65-75": 1}, rsi), 10, f"MACD {macd}, DI {di}, RSI {rsi}")
    atr_r, stop_atr = f.get("atr_ratio"), f.get("stop_atr")
    add("volatility", _pts({"0.75-1": 6, "1-1.35": 6, ">=1.35": 3, "<0.75": 2}, atr_r)
        + _pts({"1-2": 4, ">=2": 3, "0.5-1": 2}, stop_atr), 10, f"ATR ratio {atr_r}, stop {stop_atr} ATR")

    if geo["ok"]:
        share = geo["cost_share"]
        add("costs", 10 if share <= 0.05 else 7 if share <= 0.10 else 4 if share <= 0.15 else 1 if share <= policy.max_cost_share else 0,
            10, f"costs {share:.1%} of risk")
        if share > policy.max_cost_share:
            vetoes.append(f"costs {share:.0%} of risk exceed {policy.max_cost_share:.0%}")
        rr = geo["net_rr"]
        add("reward_risk", 10 if rr >= 3 else 9 if rr >= 2.5 else 8 if rr >= 2 else 5 if rr >= policy.min_net_rr else 0,
            10, f"net R:R {rr:.2f} to the main target")
        if rr < policy.min_net_rr:
            vetoes.append(f"net R:R {rr:.2f} below {policy.min_net_rr}")
    else:
        add("costs", 0, 10, "not computable")
        add("reward_risk", 0, 10, "not computable")
    if c.get("commission_price") is None:
        not_measured.append("commission (spread only)")

    design = (c.get("regime") or {}).get("in_design_regime")
    rt = f.get("regime_trend")
    add("regime", (3 if design else 0 if design is False else 1) + _pts({"with": 2, "flat": 1}, rt), 5,
        f"design regime {design}, regime trend {rt}")
    sess, ticks = f.get("session"), f.get("tick_activity")
    crypto = str(c.get("symbol", "")).upper() in CRYPTO_24_7
    sp = 4 if crypto else _pts({"LONDON": 5, "LONDON_NY_OVERLAP": 5, "NEW_YORK": 4, "ASIA": 2, "LATE_US": 0}, sess)
    if ticks == "low":
        sp -= 2
    add("liquidity_session", sp, 5, f"session {sess}, tick activity {ticks} (broker ticks, not traded volume)")

    tier_pts = TIER_POINTS.get(tier or "", 1)
    exp_r = (c.get("quality") or {}).get("expected_r")
    model_pts = 2 if (exp_r is not None and exp_r > 0) else 1 if (exp_r is not None and exp_r > -0.05) else 0
    if exp_r is None:
        not_measured.append("quality model expectation")
    add("evidence", tier_pts + model_pts, 5, f"strategy tier {tier or 'unknown'}, model expectation {exp_r}")

    age = c.get("quote_age_s")
    if age is not None and float(age) > policy.max_quote_age_s:
        vetoes.append(f"quote is {float(age):.0f}s old")
    if c.get("data_quality_flag"):
        vetoes.append(f"data quality: {c['data_quality_flag']}")
    at = at or datetime.now(timezone.utc)
    news = news_blackout(str(c.get("symbol", "")), at, news_path)
    if not news["measured"]:
        not_measured.append("news risk (no calendar connected)")
    elif news["active"]:
        vetoes.append(f"news blackout: {news['event']}")

    total = round(sum(x["points"] for x in comps), 1)
    return {
        "version": SCORER_VERSION, "score": total, "classification": classify(total),
        "components": comps, "vetoes": vetoes, "not_measured": not_measured,
        "net_rr": round(geo["net_rr"], 3) if geo["ok"] else None,
        "cost_share": round(geo["cost_share"], 4) if geo["ok"] else None,
        "publishable_quality": total >= policy.publish_min_score and not vetoes,
        "calibration": _calibration(total),
    }


def _calibration(total: float) -> dict[str, Any]:
    try:
        from publication.calibration import score_band
        return score_band(total)
    except Exception:            # noqa: BLE001 - informational only
        return {"band": None, "validated": False}
