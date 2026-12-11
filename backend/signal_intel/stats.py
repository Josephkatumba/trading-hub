"""Trade-list statistics in R: the single definition used by every edge-research report.

A trade is a dict with at least `utc` (entry time, UTC seconds) and `r` (net R). Trades are sorted by
`utc` before path-dependent metrics (drawdown, streaks). Definitions:

  win            r > 0 (a target, or a trailed / timed exit in profit); loss r <= 0
  expectancy     mean R per trade
  profit factor  sum of winning R / -sum of losing R
  max drawdown   largest peak-to-trough fall of cumulative R
  sharpe_trade   mean / sd per trade (no annualisation; comparable across strategies of similar frequency)
  sharpe_annual  R summed per UTC entry day (days with trades only), mean / sd of those daily sums
                 x sqrt(252). Optimistic, because flat days are left out; reported only with >= 20 days.
  ci95           percentile bootstrap of the mean (iid, seed fixed)
  ci95_block     moving-block bootstrap by ISO week: trades in one week move together, so regime
                 persistence and overlapping signals do not overstate precision
  p_le_0         bootstrap share of resampled means <= 0 (one-sided)

A sample below MIN_TRADES is reported but flagged `sufficient: false`.
"""
from __future__ import annotations

import math
import random
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Iterable

MIN_TRADES = 30
BOOTSTRAP = 2000
SEED = 7


def _sorted(trades: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted((t for t in trades if t.get("r") is not None and math.isfinite(t["r"])), key=lambda t: t["utc"])


def max_drawdown(rs: Iterable[float]) -> float:
    peak = equity = drawdown = 0.0
    for r in rs:
        equity += r
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    return drawdown


def max_consecutive_losses(rs: Iterable[float]) -> int:
    best = run = 0
    for r in rs:
        run = run + 1 if r <= 0 else 0
        best = max(best, run)
    return best


def _percentile_ci(means: list[float]) -> tuple[float, float]:
    means.sort()
    k = len(means)
    return means[int(0.025 * k)], means[int(0.975 * k) - 1]


def bootstrap_mean(rs: list[float], b: int = BOOTSTRAP, seed: int = SEED) -> dict[str, float] | None:
    n = len(rs)
    if n < 2:
        return None
    rng = random.Random(seed)
    means = [sum(rng.choices(rs, k=n)) / n for _ in range(b)]
    p = sum(m <= 0 for m in means) / b
    low, high = _percentile_ci(means)
    return {"low": low, "high": high, "p_le_0": p}


def block_bootstrap_mean(trades: list[dict[str, Any]], b: int = BOOTSTRAP, seed: int = SEED) -> dict[str, float] | None:
    """Resample whole ISO weeks with replacement; the statistic is total R / total trades."""
    weeks: dict[tuple[int, int], list[float]] = defaultdict(list)
    for t in trades:
        iso = datetime.fromtimestamp(t["utc"], timezone.utc).isocalendar()
        weeks[(iso[0], iso[1])].append(t["r"])
    blocks = [(sum(v), len(v)) for v in weeks.values()]
    if len(blocks) < 5:
        return None
    rng = random.Random(seed)
    means = []
    for _ in range(b):
        draw = rng.choices(blocks, k=len(blocks))
        total_n = sum(n for _, n in draw)
        means.append(sum(s for s, _ in draw) / total_n)
    p = sum(m <= 0 for m in means) / b
    low, high = _percentile_ci(means)
    return {"low": low, "high": high, "p_le_0": p, "weeks": len(blocks)}


def _daily_sharpe(trades: list[dict[str, Any]]) -> float | None:
    days: dict[str, float] = defaultdict(float)
    for t in trades:
        days[datetime.fromtimestamp(t["utc"], timezone.utc).date().isoformat()] += t["r"]
    values = list(days.values())
    if len(values) < 20:
        return None
    mean = sum(values) / len(values)
    sd = math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))
    return mean / sd * math.sqrt(252) if sd > 0 else None


def summarize(trades: Iterable[dict[str, Any]], months: float | None = None, bootstrap: bool = True) -> dict[str, Any]:
    rows = _sorted(trades)
    rs = [t["r"] for t in rows]
    n = len(rs)
    if n == 0:
        return {"trades": 0, "sufficient": False}
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    mean = sum(rs) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1)) if n > 1 else None
    gross_win, gross_loss = sum(wins), -sum(losses)
    out: dict[str, Any] = {
        "trades": n,
        "win_rate": round(len(wins) / n, 4),
        "avg_win_r": round(gross_win / len(wins), 4) if wins else None,
        "avg_loss_r": round(sum(losses) / len(losses), 4) if losses else None,
        "expectancy_r": round(mean, 4),
        "sd_r": round(sd, 4) if sd else None,
        "t_stat": round(mean / (sd / math.sqrt(n)), 2) if sd else None,
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss > 0 else None,
        "total_r": round(sum(rs), 2),
        "max_drawdown_r": round(max_drawdown(rs), 2),
        "max_consecutive_losses": max_consecutive_losses(rs),
        "sharpe_trade": round(mean / sd, 4) if sd else None,
        "sharpe_annual": None,
        "trades_per_month": round(n / months, 2) if months else None,
        "sufficient": n >= MIN_TRADES,
    }
    sharpe = _daily_sharpe(rows)
    out["sharpe_annual"] = round(sharpe, 2) if sharpe is not None else None
    if bootstrap:
        iid = bootstrap_mean(rs)
        block = block_bootstrap_mean(rows)
        out["ci95"] = [round(iid["low"], 4), round(iid["high"], 4)] if iid else None
        out["p_le_0"] = round(iid["p_le_0"], 4) if iid else None
        out["ci95_block"] = [round(block["low"], 4), round(block["high"], 4)] if block else None
        out["p_le_0_block"] = round(block["p_le_0"], 4) if block else None
    return out


def compact(summary: dict[str, Any]) -> dict[str, Any]:
    """The fields shown in tables."""
    keep = ("trades", "win_rate", "expectancy_r", "ci95_block", "profit_factor", "max_drawdown_r", "sufficient")
    return {k: summary.get(k) for k in keep}
