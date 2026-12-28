"""Platform audit of the LIVE signal record (TradeDen V7 overhaul, Phase 1).

Read-only. Streams the live stores and reports what the platform actually published and how it
performed, so the audit report quotes measured numbers rather than claims:

  signal_outcomes.jsonl              production scanner signals resolved to stop / target
  strategy_bank/signals.jsonl        strategy-bank signals (with their own outcome fields)
  telegram_notifications.jsonl       what reached Telegram (production notifier)
  strategy_bank/telegram_notifications.jsonl  what reached Telegram (bank notifier)

R values are hypothetical (signal outcomes, never executed trades). Production outcomes are R
before commission (the resolver's convention); the audit therefore also reports them after a
flat 0.05R cost haircut, a conservative lower bound of the commission the live qualification
does not include.

Run: python -m research.platform_audit   (writes data/research/platform_audit.json)
"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from storage_config import data_directory

EAT = timezone(timedelta(hours=3))
COST_HAIRCUT_R = 0.05


def _rows(path: Path) -> Iterable[dict[str, Any]]:
    if not path.exists():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue


def _t(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def stats(rs: list[float]) -> dict[str, Any]:
    n = len(rs)
    if not n:
        return {"n": 0}
    mean = sum(rs) / n
    sd = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1)) if n > 1 else 0.0
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    peak = run = dd = 0.0
    for r in rs:
        run += r
        peak = max(peak, run)
        dd = max(dd, peak - run)
    return {
        "n": n, "win_rate": round(len(wins) / n, 3), "avg_r": round(mean, 3),
        "ci95": [round(mean - 1.96 * sd / math.sqrt(n), 3), round(mean + 1.96 * sd / math.sqrt(n), 3)] if n > 1 else None,
        "net_r": round(sum(rs), 1), "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "max_drawdown_r": round(dd, 1),
    }


def production(data: Path) -> dict[str, Any]:
    latest: dict[str, dict[str, Any]] = {}
    for row in _rows(data / "signal_outcomes.jsonl"):
        if row.get("shadow"):
            continue
        key = row.get("setup_id")
        if key and (key not in latest or int(row.get("revision") or 1) >= int(latest[key].get("revision") or 1)):
            latest[key] = row
    by_status = Counter(r.get("status") for r in latest.values())
    resolved = sorted((r for r in latest.values() if r.get("status") in ("TARGET_HIT", "STOP_HIT")
                       and r.get("r_multiple") is not None), key=lambda r: r.get("confirmed_at") or "")
    groups: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    per_day: Counter = Counter()
    for r in latest.values():
        t = _t(r.get("confirmed_at"))
        if t:
            per_day[t.astimezone(EAT).date().isoformat()] += 1
    for r in resolved:
        x = float(r["r_multiple"])
        t = _t(r.get("confirmed_at"))
        groups["all"]["all"].append(x)
        groups["strategy"][f'{r.get("strategy_id")}'].append(x)
        groups["version"][f'{r.get("strategy_version")}'].append(x)
        groups["symbol"][f'{r.get("symbol")}'].append(x)
        if t:
            groups["month"][t.strftime("%Y-%m")].append(x)
    out = {k: {g: stats(v) for g, v in sorted(d.items())} for k, d in groups.items()}
    allr = groups["all"]["all"]
    out["after_cost_haircut"] = stats([x - COST_HAIRCUT_R for x in allr])
    out["status_counts"] = dict(by_status)
    days = sorted(per_day.values())
    out["signals_per_day"] = {
        "days_with_signals": len(days), "median": days[len(days) // 2] if days else 0,
        "max": max(days) if days else 0, "days_over_3": sum(1 for d in days if d > 3),
    }
    # Same symbol and direction confirmed by more than one strategy within 2 h: correlated duplicates.
    by_key: dict[tuple[str, str], list[tuple[datetime, str]]] = defaultdict(list)
    for r in latest.values():
        t = _t(r.get("confirmed_at"))
        if t:
            by_key[(r.get("symbol"), r.get("direction"))].append((t, r.get("strategy_id")))
    overlap = 0
    for rows in by_key.values():
        rows.sort()
        for i in range(1, len(rows)):
            if rows[i][0] - rows[i - 1][0] <= timedelta(hours=2):
                overlap += 1
    out["same_move_repeats_within_2h"] = overlap
    out["total_signals"] = len(latest)
    return out


def bank(data: Path) -> dict[str, Any]:
    rows = list(_rows(data / "strategy_bank" / "signals.jsonl"))
    latest: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r.get("signal_id"):
            latest[r["signal_id"]] = {**latest.get(r["signal_id"], {}), **r}
    groups: dict[str, list[float]] = defaultdict(list)
    for r in latest.values():
        rr = r.get("r_multiple")
        if rr is None and isinstance(r.get("outcome"), dict):
            rr = r["outcome"].get("r_multiple")
        if rr is None:
            continue
        groups[str(r.get("strategy_key"))].append(float(rr))
        groups["all"].append(float(rr))
    return {"total_signals": len(latest), "by_strategy": {k: stats(v) for k, v in sorted(groups.items())}}


def telegram(data: Path) -> dict[str, Any]:
    out = {}
    for name, path in (("production", data / "telegram_notifications.jsonl"),
                       ("bank", data / "strategy_bank" / "telegram_notifications.jsonl")):
        latest: dict[str, dict[str, Any]] = {}
        for r in _rows(path):
            if r.get("key"):
                latest[r["key"]] = {**latest.get(r["key"], {}), **r}
        sent_days: Counter = Counter()
        for r in latest.values():
            t = _t(r.get("sent_at"))
            if r.get("status") == "sent" and t:
                sent_days[t.astimezone(EAT).date().isoformat()] += 1
        days = sorted(sent_days.values())
        out[name] = {
            "status_counts": dict(Counter(r.get("status") for r in latest.values())),
            "messages_sent": sum(days), "days_with_messages": len(days),
            "median_per_day": days[len(days) // 2] if days else 0, "max_per_day": max(days) if days else 0,
        }
    return out


def run() -> dict[str, Any]:
    data = data_directory()
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "label": "LIVE signal outcomes, hypothetical R, not executed trades",
        "production": production(data), "bank": bank(data), "telegram": telegram(data),
    }
    target = data / "research" / "platform_audit.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    print(json.dumps(run(), indent=1))
