"""One status for the whole system, judged by data flow rather than by whether the API answers.

  GET /api/system/status            the current status (local owner only)
  python -m ops.monitor             the last status the running engine wrote, as a short table
  data/ops/system_status.json       rewritten every CHECK_SECONDS by the engine
  data/ops/system_events.jsonl      one line whenever a component changes state (what failed, when, why)

Read-only: it never restarts, sends, trades or changes a setting.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOGGER = logging.getLogger("trading_hub.monitor")
CHECK_SECONDS = 60.0
TICK_FRESH_SECONDS = 120.0
SCAN_STALE_SECONDS = 180.0
DAY = 86400.0
OK, WAITING, DOWN, OFF = "OK", "WAITING", "DOWN", "OFF"


def ops_dir() -> Path:
    from storage_config import data_directory
    path = data_directory() / "ops"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _component(state: str, reason: str | None = None, **detail: Any) -> dict[str, Any]:
    return {"state": state, "reason": reason, **detail}


def mt5_component(health: dict[str, Any]) -> dict[str, Any]:
    control = health.get("process_control") or {}
    if health.get("mt5_connected"):
        return _component(OK, terminal_symbols=health.get("symbols"), time_basis=health.get("source_time_basis"))
    if control.get("state") != "RUNNING":
        return _component(DOWN, f"TradeDen is {control.get('state')}: {control.get('reason')}")
    return _component(DOWN, health.get("error") or "not connected")


def market_data_component(markets: list[dict[str, Any]], freshness: dict[str, Any], lagging: dict[str, Any]) -> dict[str, Any]:
    from quant_live.health import market_closed
    now = time.time()
    age = freshness.get("age_seconds")
    live, stale, closed = [], [], []
    for m in markets:
        tick = m.get("tick_age_seconds")
        current = None if tick is None else tick + (age or 0)
        name = m["symbol"]
        if current is not None and -5 <= current <= TICK_FRESH_SECONDS + SCAN_STALE_SECONDS and tick <= TICK_FRESH_SECONDS:
            live.append(name)
        elif market_closed(name, now):
            closed.append(name)
        else:
            stale.append(name)
    detail = {"instruments_live": len(live), "live": live, "stale": stale, "market_closed": closed, "history_syncing": sorted(lagging),
              "last_scan_at": freshness.get("completed_at"), "last_scan_age_seconds": age}
    if age is None or age > SCAN_STALE_SECONDS:
        return _component(DOWN, "no completed market scan in the last 3 minutes", **detail)
    if not live and not closed:
        return _component(DOWN, "no instrument has a fresh verified quote", **detail)
    if stale or lagging:
        return _component(WAITING, "not live: " + ", ".join(sorted({*stale, *lagging})), **detail)
    return _component(OK, **detail)


def quant_counts(path: Path, now: float) -> dict[str, Any]:
    """Signals of the approved strategies and of the experimental bank of Quant Labs models, last 24 h."""
    if not path.exists():
        return {}
    c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        approval = json.loads((c.execute("SELECT value FROM settings WHERE key='delivery_approval'").fetchone() or ["null"])[0]) or {}
        scope = {(i["key"], i["version"]): i for i in approval.get("scope", [])} if approval.get("approved") else {}
        models = c.execute("SELECT key,version,alert_enabled,scan_enabled,status FROM models").fetchall()
        active = sorted(k for k, v, alert, scan, status in models if alert and scan and status == "EXPERIMENTAL" and (k, v) in scope)
        approved, experimental = Counter(), Counter()
        for model, version, body in c.execute("SELECT model,version,body FROM signals WHERE created>=?", (now - DAY,)):
            tally = approved if (model, version) in scope else experimental
            tally["detected"] += 1
            tally["confirmed"] += bool(json.loads(body).get("confirmed"))
        delivery = dict(c.execute("SELECT state,count(*) FROM outbox WHERE updated>=? GROUP BY state", (now - DAY,)).fetchall())
        runs = dict(c.execute("SELECT state,count(*) FROM runs WHERE at>=? GROUP BY state", (now - 3600,)).fetchall())
        last = {}
        for key in active:
            row = c.execute("SELECT max(at) FROM runs WHERE state='COMPLETE' AND at>=? AND json_extract(body,'$.key')=?",
                            (now - 2 * DAY, key)).fetchone()
            last[key] = row[0]
        sent = c.execute("SELECT max(updated) FROM outbox WHERE state='SENT'").fetchone()[0]
    finally:
        c.close()
    return {"approved_strategies": active, "registered_models": len(models), "approved_24h": dict(approved),
            "experimental_24h": dict(experimental), "delivery_24h": delivery, "evaluations_last_hour": runs,
            "last_evaluation": last, "last_telegram_signal_at": sent}


def build(now: float | None = None) -> dict[str, Any]:
    """Collect every component. A collector that fails is reported as DOWN, never hidden."""
    now = time.time() if now is None else now
    import main
    from quant_live import service as quant
    from quant_live.telegram import delivery_enabled, transport_from_env
    from strategy_bank import worker as bank
    from ctrader_openapi import service as ctrader
    import reports
    import signal_outcomes
    from storage_config import data_directory

    out: dict[str, Any] = {}

    def add(name: str, call) -> None:
        try:
            try:
                out[name] = call()
            except sqlite3.OperationalError:      # another worker held the database for a moment
                time.sleep(1)
                out[name] = call()
        except Exception as exc:  # noqa: BLE001 - one broken probe must not blind the others
            LOGGER.exception("status probe %s failed", name)
            out[name] = _component(DOWN, f"status probe failed ({type(exc).__name__})")

    health = main.health()
    markets, _, freshness = main.latest_scan()
    counts: dict[str, Any] = {}
    try:
        counts = quant_counts(data_directory() / "quant_live" / "signals.sqlite3", now)
    except sqlite3.Error as exc:
        counts = {"error": type(exc).__name__}

    add("mt5", lambda: mt5_component(health))
    add("market_data", lambda: market_data_component(markets, freshness, dict(main.LAGGING_HISTORY)))

    def ctrader_component():
        status = ctrader.SERVICE.status()
        market = ctrader.SERVICE.market_status()
        detail = {"connection": status["state"], "market": {k: v for k, v in market.items() if k != "quotes"}}
        if not status["connected"]:
            state = OFF if status["state"] in ("needs_configuration", "not_configured") else DOWN
            return _component(state, status["health"].get("reason") or status["state"], **detail)
        if not market.get("instruments_live"):
            return _component(WAITING, "connected, no live quote yet", **detail)
        return _component(OK, **detail)
    add("ctrader", ctrader_component)

    def strategy_component():
        q, b = quant.status(), bank.status()
        detail = {"approved": counts.get("approved_strategies"), "last_evaluation": counts.get("last_evaluation"),
                  "evaluations_last_hour": counts.get("evaluations_last_hour"), "registered_models": counts.get("registered_models"),
                  "bank": {k: b.get(k) for k in ("enabled", "running", "last_scan_at", "last_error")},
                  "bank_strategies": len(_bank_strategies())}
        if not q["running"]:
            return _component(DOWN, "the approved strategies' worker is not running", **detail)
        if not q["last_processed"] or now - q["last_processed"] > SCAN_STALE_SECONDS:
            return _component(DOWN, "no market snapshot evaluated in the last 3 minutes", **detail)
        if b["enabled"] and (not b["running"] or b["last_error"]):
            return _component(WAITING, f"experimental bank: {b['last_error'] or 'not running'}", **detail)
        return _component(OK, **detail)
    add("strategies", strategy_component)
    out["signals"] = _component(OK if "error" not in counts else DOWN, counts.get("error"), approved_24h=counts.get("approved_24h"),
                                experimental_24h=counts.get("experimental_24h"))

    def telegram_component():
        delivery = counts.get("delivery_24h") or {}
        detail = {"delivery_24h": delivery, "last_signal_sent_at": _iso(counts.get("last_telegram_signal_at")),
                  "mode": quant.status()["telegram_mode"]}
        if transport_from_env()[0] is None:
            return _component(DOWN, "bot token or chat id missing", **detail)
        if not delivery_enabled() or not counts.get("approved_strategies"):
            return _component(DOWN, "signal delivery is not enabled or no strategy is approved", **detail)
        bad = {k: v for k, v in delivery.items() if k in ("FAILED", "DELIVERY_UNKNOWN")}
        if bad:
            return _component(WAITING, f"undelivered in the last 24 h: {bad}", **detail)
        return _component(OK, **detail)
    add("telegram", telegram_component)

    def workers_component():
        alive = sorted(t.name for t in threading.enumerate() if t.name.startswith("tradeden-") or "ctrader" in t.name.lower())
        need = {"tradeden-market-scanner", "tradeden-heartbeat", "tradeden-quant-model-consumer"}
        need |= {"tradeden-strategy-bank"} if bank.enabled() else set()
        need |= {"tradeden-reports"} if reports.enabled() else set()
        need |= {"tradeden-signal-outcomes"} if signal_outcomes.enabled() else set()
        missing = sorted(need - set(alive))
        return _component(DOWN if missing else OK, "not running: " + ", ".join(missing) if missing else None, running=alive)
    add("workers", workers_component)
    out["api"] = _component(OK, execution_enabled=health.get("execution_enabled"))
    critical = ("mt5", "market_data", "strategies", "telegram", "workers")
    overall = DOWN if any(out[k]["state"] == DOWN for k in critical) else OK if all(v["state"] == OK for v in out.values()) else "DEGRADED"
    return {"status": overall, "checked_at": _iso(now), "engine_started_at": health.get("uptime_started"), "components": out}


_BANK: list[str] = []


def _bank_strategies() -> list[str]:
    if not _BANK:
        from strategy_bank import rules
        _BANK.extend(s["key"] for s in rules.SPECS if s["status"] in rules.SCANNED_STATUSES)
    return _BANK


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def record(status: dict[str, Any], previous: dict[str, str], folder: Path | None = None) -> dict[str, str]:
    """Write the snapshot and append each component transition. Returns the new states."""
    folder = folder or ops_dir()
    temporary = folder / "system_status.json.tmp"
    temporary.write_text(json.dumps(status, indent=1, default=str), encoding="utf-8")
    os.replace(temporary, folder / "system_status.json")
    states = {name: item["state"] for name, item in status["components"].items()}
    with (folder / "system_events.jsonl").open("a", encoding="utf-8") as stream:
        for name, state in states.items():
            if previous.get(name) != state:
                item = status["components"][name]
                stream.write(json.dumps({"at": status["checked_at"], "component": name, "from": previous.get(name), "to": state,
                                         "reason": item.get("reason")}) + "\n")
                (LOGGER.warning if state == DOWN else LOGGER.info)("%s: %s -> %s (%s)", name, previous.get(name), state, item.get("reason"))
    return states


def loop(stop: threading.Event) -> None:
    previous: dict[str, str] = {}
    stop.wait(CHECK_SECONDS)           # let the first scan finish
    while not stop.is_set():
        try:
            previous = record(build(), previous)
        except Exception:  # noqa: BLE001 - monitoring must never stop the engine
            LOGGER.exception("system status check failed")
        stop.wait(CHECK_SECONDS)


def main_cli() -> int:
    path = ops_dir() / "system_status.json"
    if not path.exists():
        print("No status yet: the engine has not been running with monitoring.")
        return 1
    status = json.loads(path.read_text(encoding="utf-8"))
    age = time.time() - datetime.fromisoformat(status["checked_at"]).timestamp()
    stopped = age > 3 * CHECK_SECONDS
    print(f"TradeDen: {'ENGINE NOT RUNNING' if stopped else status['status']}  (checked {age:.0f} s ago)")
    for name, item in status["components"].items():
        print(f"  {name:12} {item['state']:8} {item.get('reason') or ''}")
    return int(stopped or status["status"] == DOWN)


if __name__ == "__main__":
    raise SystemExit(main_cli())
