"""Research periods, purged walk-forward folds, multiple-testing corrections and causality checks.

PERIODS (identical to research/lab.py so every result is comparable with the earlier ledgers)
  development   2024-10-15 .. 2026-04-01  six quarterly folds
  holdout       2026-04-01 .. 2026-10-12  PREVIOUSLY VIEWED by V6, T-033, T-036, V7 and V8. It is
                                          reported, but never counted as independent evidence.
  forward       from FORWARD_START        live records created after the cached bar history ends
                                          (2026-10-19). No replay, filter or selection has used
                                          them; this is the only clean sample.

PURGE / EMBARGO
  A training window that ends where a test fold begins can contain trades still open inside the test
  fold. `purged_train_window` stops training EMBARGO_SECONDS (the 5-day maximum hold of
  research/simulate.py) before the test fold, and `purge` removes any training trade whose exit
  falls inside the test fold.
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from statistics import NormalDist
from typing import Any, Callable, Iterable

from research import lab

UTC = timezone.utc
DEV_START, DEV_END = lab._ts(lab.DEV_START), lab._ts(lab.DEV_END)
HOLD_START, HOLD_END = lab._ts(lab.HOLDOUT_START), lab._ts(lab.HOLDOUT_END)
FOLDS = [(lab._ts(a), lab._ts(b)) for a, b in lab.FOLDS]
FORWARD_START = datetime(2026, 10, 19, 7, 0, tzinfo=UTC).timestamp()   # end of the cached bar history
EMBARGO_SECONDS = 5 * 86400
TRAIN_SECONDS = 182 * 86400
MIN_FILTER_TRADES = 100       # out-of-sample trades needed before any filter decision
MIN_FORWARD_TRADES = 60       # same as product/evidence.py


def months(start: float, end: float) -> float:
    return (end - start) / 86400 / 30.44


def window(trades: Iterable[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    return [t for t in trades if start <= t["utc"] < end]


def purged_train_window(test_start: float, train_seconds: float = TRAIN_SECONDS,
                        floor: float = DEV_START) -> tuple[float, float]:
    """(start, end) of the training window for a test fold beginning at `test_start`."""
    end = test_start - EMBARGO_SECONDS
    return max(floor, end - train_seconds), end


def purge(train: Iterable[dict[str, Any]], test_start: float) -> list[dict[str, Any]]:
    """Drop training trades still open at the start of the test fold (exit_utc required when known)."""
    out = []
    for t in train:
        exit_utc = t.get("exit_utc")
        if exit_utc is not None and exit_utc >= test_start:
            continue
        out.append(t)
    return out


def walk_forward(members: dict[str, list[dict[str, Any]]], default: str,
                 score: Callable[[list[dict[str, Any]]], float | None] | None = None,
                 min_train: int = 30) -> dict[str, Any]:
    """Choose a member before each development fold from its purged trailing window only, and score
    only fold trades. The first fold uses `default`. The holdout uses the member chosen on the last
    window of development. Returns OOS trades and the choices."""
    score = score or (lambda rows: sum(t["r"] for t in rows) / len(rows) if rows else None)
    dev_oos: list[dict[str, Any]] = []
    choices = []
    starts = [a for a, _ in FOLDS] + [HOLD_START]
    ends = [b for _, b in FOLDS] + [HOLD_END]
    hold_oos: list[dict[str, Any]] = []
    for k, (start, end) in enumerate(zip(starts, ends)):
        pick = default
        if k > 0:
            lo, hi = purged_train_window(start)
            best = None
            for name, rows in members.items():
                train = purge(window(rows, lo, hi), start)
                if len(train) >= min_train:
                    s = score(train)
                    if s is not None and (best is None or s > best):
                        best, pick = s, name
        choices.append(pick)
        fold = window(members[pick], start, end)
        (hold_oos if start == HOLD_START else dev_oos).extend(fold)
    return {"dev_oos": dev_oos, "holdout": hold_oos, "choices": choices}


def holm(pvalues: dict[str, float]) -> dict[str, float]:
    """Holm step-down adjusted p-values (family-wise error control)."""
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(items)
    out, running = {}, 0.0
    for i, (key, p) in enumerate(items):
        running = max(running, min(1.0, (m - i) * p))
        out[key] = round(running, 4)
    return out


def benjamini_hochberg(pvalues: dict[str, float]) -> dict[str, float]:
    """BH adjusted p-values (false-discovery-rate control); used for exploratory screens only."""
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(items)
    out: dict[str, float] = {}
    running = 1.0
    for i in range(m - 1, -1, -1):
        key, p = items[i]
        running = min(running, p * m / (i + 1))
        out[key] = round(min(1.0, running), 4)
    return out


def trades_needed(effect_r: float, sd_r: float, alpha: float = 0.05, power: float = 0.8, tests: int = 1) -> int:
    """One-sided sample size to detect a mean of `effect_r` with SD `sd_r`, Bonferroni over `tests`."""
    z = NormalDist()
    za, zb = z.inv_cdf(1 - alpha / max(1, tests)), z.inv_cdf(power)
    return math.ceil(((za + zb) * sd_r / effect_r) ** 2)


def assert_causal(feature: Callable[[int], Any], index: int, truncate: Callable[[int], Callable[[int], Any]]) -> None:
    """Raise if `feature(index)` differs when history after `index` is removed.

    `truncate(index)` must return the same feature function built on data cut after bar `index`.
    Used by tests of every feature and filter: equality proves no future bar was read."""
    full, cut = feature(index), truncate(index)(index)
    if full != cut:
        raise AssertionError(f"look-ahead: feature at {index} is {full!r} with future bars, {cut!r} without")


def period_label(utc: float) -> str:
    if DEV_START <= utc < DEV_END:
        return "development"
    if HOLD_START <= utc < HOLD_END:
        return "holdout_viewed"
    if utc >= FORWARD_START:
        return "forward"
    return "other"
