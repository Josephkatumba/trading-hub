"""Support & Resistance sr-levels-v3: a SHADOW research version (never live, never alerted, never traded).

Evidence: docs/STRATEGY_REVIEW_V8_2026-12-01.md, research/v8_live_review.py.

sr-levels-v3 = sr-levels-v2 (the LIVE rules, called unchanged) plus two confirmation filters:
  1. family     SR_BREAK_RETEST setups never confirm; only SR_BOUNCE does.
  2. session    no confirmation while the forming M15 bar (the entry bar) opens 00:00-07:00 UTC.
                The bar time goes through the verified MT5 basis (TRADING_HUB_MT5_SOURCE_TIMEZONE,
                as trendline v5 does). When the time cannot be verified the setup does not confirm
                (fail closed).

A filtered setup keeps v2's levels, plan and evidence; its state is lowered to DEVELOPING and
`strategy_evidence["v3_filter"]` says which filter blocked it. Detection, levels, stops and targets
are identical to v2, so v3 confirms a subset of v2's confirmations and nothing else.

Status: NOT a validated edge. Both filters were chosen after reading the v2 replay breakdowns, where
break-retest and Asia-session trades were negative in development and holdout. On replay the subset is
+0.085R (development, n=287) and +0.153R (holdout, n=98) after costs, with t < 1 in both and negative
at x2 costs in development. It is registered in SHADOW so the live engine records a genuinely
out-of-sample forward sample; that record is the test.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Callable, Mapping

from session_time import corrected_bar_time

from .base import MarketInput
from .support_resistance import STRATEGY_VERSION as V2_VERSION, SupportResistanceStrategy, analyze_support_resistance

V3_VERSION = "sr-levels-v3"
V3_STRATEGY_ID = "support_resistance_v3"
BLOCKED_FAMILIES = ("SR_BREAK_RETEST",)
BLOCKED_UTC_HOURS = range(0, 7)          # entry-bar open hour, UTC

BarTime = Callable[[Mapping[str, Any]], "datetime | None"]


def v3_filter(payload: dict[str, Any], entry_bar_utc: datetime | None) -> dict[str, Any]:
    """Apply the v3 filters to a v2 payload (returns a new payload; the input is not modified)."""
    out = {**payload, "strategy_version": V3_VERSION}
    evidence = dict(out.get("strategy_evidence") or {})
    reasons = []
    if out.get("setup_family") in BLOCKED_FAMILIES:
        reasons.append("break_retest_excluded")
    if entry_bar_utc is None:
        reasons.append("entry_time_unverified")
    elif entry_bar_utc.hour in BLOCKED_UTC_HOURS:
        reasons.append("asia_session_excluded")
    evidence["v3_filter"] = {"base_version": V2_VERSION, "blocked": reasons,
                             "entry_bar_utc": entry_bar_utc.isoformat() if entry_bar_utc else None,
                             "rules": "SR_BOUNCE only; no entry bar opening 00:00-07:00 UTC"}
    out["strategy_evidence"] = evidence
    if reasons and out.get("strategy_valid"):
        out["strategy_valid"] = False
        if out.get("state") == "CONFIRMING":
            out["state"] = "DEVELOPING"
        out["reason"] = f"{out.get('reason')}; v3 filter: {', '.join(reasons)}"
    return out


class SupportResistanceV3ShadowStrategy(SupportResistanceStrategy):
    """sr-levels-v3 under its own strategy_id, for SHADOW registration only (see module docstring)."""
    strategy_id = V3_STRATEGY_ID
    version = V3_VERSION

    def __init__(self, bar_time: BarTime | None = None) -> None:
        self._bar_time = bar_time

    def _entry_bar_utc(self, market: MarketInput) -> datetime | None:
        rows = (market.bars.get("M15") if market.bars else None) or market.rows
        if not rows:
            return None
        bar_time = self._bar_time
        if bar_time is None:
            basis = os.getenv("TRADING_HUB_MT5_SOURCE_TIMEZONE")
            if not basis:
                return None
            bar_time = corrected_bar_time(basis)
        try:
            return bar_time(rows[-1])
        except Exception:
            return None

    def evaluate(self, market: MarketInput) -> dict[str, Any]:
        return v3_filter(analyze_support_resistance(market, V2_VERSION), self._entry_bar_utc(market))
