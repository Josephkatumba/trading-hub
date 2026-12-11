"""Evidence attached to every assessment and signal, so a score is never presented as proof of quality.

The tdq-score-v1 checklist score was tested on 74,746 independent trades (H-M3, data/research/signal_intel/
phase5-*.json): every band lost money and neither the 60 nor the 80 threshold separated outcomes. A score is
therefore shown with its band's independent historical result, and a signal carries its strategy's actual
evidence (independent out-of-sample test, live forward record). Reads files only; never raises.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from storage_config import data_directory

BANDS = ((0, 60, "<60"), (60, 70, "60-69"), (70, 80, "70-79"), (80, 101, ">=80"))


@lru_cache(maxsize=4)
def _bands(folder: str) -> dict[str, Any]:
    files = sorted(Path(folder).glob("phase5-*.json"))
    if not files:
        return {}
    try:
        r = json.loads(files[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {"bands": r.get("score_bands") or {}, "verdicts": r.get("score_verdicts") or {}, "source": files[-1].name}


def score_band(score: float | None, folder: Path | None = None) -> dict[str, Any]:
    folder = folder or data_directory() / "research" / "signal_intel"
    data = _bands(str(folder))
    label = next((name for lo, hi, name in BANDS if score is not None and lo <= score < hi), None)
    b = (data.get("bands") or {}).get(label) or {}
    validated = any((v or {}).get("verdict") == "SUPPORTED" for v in (data.get("verdicts") or {}).values())
    return {"band": label, "independent_expectancy_r": b.get("expectancy_r"), "independent_trades": b.get("trades"),
            "validated": validated, "source": data.get("source"),
            "note": "checklist score, not a probability" + ("" if validated else "; thresholds not supported by independent evidence (H-M3)")}


def strategy_evidence(strategy: str) -> dict[str, Any]:
    try:
        from publication import leaderboard, paper
        ind = leaderboard.independent_results().get(strategy)
        fwd = paper.forward_record(strategy)
    except Exception:            # noqa: BLE001 - evidence is informational; a failure must not block anything
        return {"text": "evidence unavailable"}
    parts = []
    if ind:
        parts.append(f"independent test {ind.get('verdict')}: {ind.get('expectancy_r'):+.2f}R over {ind.get('trades')} trades ({ind.get('source')})"
                     if ind.get("expectancy_r") is not None else f"independent test {ind.get('verdict')}")
    else:
        parts.append("no independent out-of-sample test yet")
    parts.append(f"paper record {fwd.get('resolved') or 0} resolved" + (f", {fwd['expectancy_r']:+.2f}R avg" if fwd.get("expectancy_r") is not None else ""))
    return {"independent": ind, "paper": {k: fwd.get(k) for k in ("resolved", "expectancy_r", "profit_factor")}, "text": "; ".join(parts)}
