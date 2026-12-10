"""Pure transforms from raw cTrader Open API payloads to TRADEDEN's broker-account view.

Every figure is either a value the broker returned or an explicit sum of such values
(documented per field in ``FIELD_PROVENANCE``). Nothing is estimated: a value the broker did
not send stays ``None``.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .protocol import (ACCOUNT_TYPE, DEAL_STATUS, ORDER_STATUS, ORDER_TYPE, TRADE_SIDE, as_float, as_int, enum_name,
                       money)

FIELD_PROVENANCE = {
    "balance": "broker: ProtoOATrader.balance",
    "unrealized_net_pnl": "broker: sum of ProtoOAPositionUnrealizedPnL.netUnrealizedPnL over open positions",
    "unrealized_gross_pnl": "broker: sum of ProtoOAPositionUnrealizedPnL.grossUnrealizedPnL over open positions",
    "equity": "derived: broker balance + broker unrealized net P&L",
    "used_margin": "broker: sum of ProtoOAPosition.usedMargin over open positions",
    "free_margin": "derived: equity - used margin",
    "margin_level_pct": "derived: equity / used margin x 100 (none without used margin)",
    "realized": "broker: closing deals' ProtoOAClosePositionDetail grossProfit + swap + commission + pnlConversionFee",
}


def iso_ms(ms: Any) -> str | None:
    v = as_int(ms)
    if v is None or v <= 0:
        return None
    return datetime.fromtimestamp(v / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def symbol_info(light: dict[str, Any] | None, full: dict[str, Any] | None) -> dict[str, Any]:
    light, full = light or {}, full or {}
    sid = as_int(full.get("symbolId", light.get("symbolId")))
    lot = as_int(full.get("lotSize"))
    cents = lambda k: (as_int(full.get(k)) / 100) if as_int(full.get(k)) is not None else None  # noqa: E731
    return {
        "symbol_id": sid, "name": light.get("symbolName") or (f"#{sid}" if sid is not None else None),
        "description": light.get("description"), "digits": as_int(full.get("digits")),
        "pip_position": as_int(full.get("pipPosition")),
        "lot_size_units": cents("lotSize"), "min_volume_units": cents("minVolume"),
        "step_volume_units": cents("stepVolume"), "max_volume_units": cents("maxVolume"),
        "min_volume_lots": round(as_int(full["minVolume"]) / lot, 6) if lot and as_int(full.get("minVolume")) else None,
        "step_volume_lots": round(as_int(full["stepVolume"]) / lot, 6) if lot and as_int(full.get("stepVolume")) else None,
        "measurement_units": full.get("measurementUnits"),
        "details_loaded": bool(full),
    }


def _volume(cents: Any, sym: dict[str, Any] | None) -> tuple[float | None, float | None]:
    """(units, lots). Protocol volumes are in 1/100 of a unit; lots need the symbol's lotSize."""
    v = as_int(cents)
    if v is None:
        return None, None
    units = v / 100
    lot_units = (sym or {}).get("lot_size_units")
    return units, (round(units / lot_units, 6) if lot_units else None)


def _round_price(value: Any, sym: dict[str, Any] | None) -> float | None:
    p = as_float(value)
    if p is None or p == 0:
        return None
    d = (sym or {}).get("digits")
    return round(p, d) if d is not None else p


def position(raw: dict[str, Any], symbols: dict[int, dict[str, Any]], quotes: dict[int, dict[str, Any]],
             upnl: dict[int, dict[str, Any]], money_digits: Any) -> dict[str, Any]:
    td = raw.get("tradeData") or {}
    sid = as_int(td.get("symbolId"))
    sym = symbols.get(sid)
    pid = as_int(raw.get("positionId"))
    md = raw.get("moneyDigits", money_digits)
    units, lots = _volume(td.get("volume"), sym)
    side = enum_name(td.get("tradeSide"), TRADE_SIDE)
    quote = quotes.get(sid) or {}
    pnl = upnl.get(pid) or {}
    return {
        "position_id": pid, "symbol_id": sid, "symbol": (sym or {}).get("name") or f"#{sid}", "side": side,
        "volume_units": units, "volume_lots": lots, "entry_price": _round_price(raw.get("price"), sym),
        "stop_loss": _round_price(raw.get("stopLoss"), sym), "take_profit": _round_price(raw.get("takeProfit"), sym),
        "swap": money(raw.get("swap"), md), "commission": money(raw.get("commission"), md),
        "used_margin": money(raw.get("usedMargin"), md),
        "unrealized_gross_pnl": pnl.get("gross"), "unrealized_net_pnl": pnl.get("net"),
        "unrealized_as_of": pnl.get("as_of"),
        "current_price": quote.get("bid") if side == "BUY" else quote.get("ask") if side == "SELL" else None,
        "bid": quote.get("bid"), "ask": quote.get("ask"), "quote_time": quote.get("time"),
        "open_time": iso_ms(td.get("openTimestamp")), "updated_time": iso_ms(raw.get("utcLastUpdateTimestamp")),
        "label": td.get("label"), "comment": td.get("comment"),
        "guaranteed_stop_loss": bool(raw.get("guaranteedStopLoss")), "trailing_stop_loss": bool(raw.get("trailingStopLoss")),
    }


def order(raw: dict[str, Any], symbols: dict[int, dict[str, Any]]) -> dict[str, Any]:
    td = raw.get("tradeData") or {}
    sid = as_int(td.get("symbolId"))
    sym = symbols.get(sid)
    units, lots = _volume(td.get("volume"), sym)
    return {
        "order_id": as_int(raw.get("orderId")), "symbol_id": sid, "symbol": (sym or {}).get("name") or f"#{sid}",
        "side": enum_name(td.get("tradeSide"), TRADE_SIDE), "type": enum_name(raw.get("orderType"), ORDER_TYPE),
        "status": enum_name(raw.get("orderStatus"), ORDER_STATUS), "volume_units": units, "volume_lots": lots,
        "limit_price": _round_price(raw.get("limitPrice"), sym), "stop_price": _round_price(raw.get("stopPrice"), sym),
        "stop_loss": _round_price(raw.get("stopLoss"), sym), "take_profit": _round_price(raw.get("takeProfit"), sym),
        "expiration_time": iso_ms(raw.get("expirationTimestamp")), "position_id": as_int(raw.get("positionId")),
        "created_time": iso_ms(td.get("openTimestamp")), "updated_time": iso_ms(raw.get("utcLastUpdateTimestamp")),
        "label": td.get("label"), "comment": td.get("comment"),
    }


def is_pending_order(raw: dict[str, Any]) -> bool:
    """Pending = working entry orders. Protective SL/TP orders and closing orders are not pending entries."""
    otype = enum_name(raw.get("orderType"), ORDER_TYPE)
    return (otype in ("LIMIT", "STOP", "STOP_LIMIT") and not raw.get("closingOrder")
            and enum_name(raw.get("orderStatus"), ORDER_STATUS) in (None, "ACCEPTED"))


def closed_deal(raw: dict[str, Any], symbols: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    """One closed (part of a) position, from a deal that carries closePositionDetail."""
    detail = raw.get("closePositionDetail")
    if not isinstance(detail, dict):
        return None
    if enum_name(raw.get("dealStatus"), DEAL_STATUS) not in ("FILLED", "PARTIALLY_FILLED"):
        return None
    md = detail.get("moneyDigits", raw.get("moneyDigits"))
    sid = as_int(raw.get("symbolId"))
    sym = symbols.get(sid)
    gross, swap, comm = money(detail.get("grossProfit"), md), money(detail.get("swap"), md), money(detail.get("commission"), md)
    fee = money(detail.get("pnlConversionFee"), md) or 0.0
    closing_side = enum_name(raw.get("tradeSide"), TRADE_SIDE)
    units, lots = _volume(detail.get("closedVolume", raw.get("filledVolume")), sym)
    parts = [x for x in (gross, swap, comm) if x is not None]
    net = round(sum(parts) + fee, 8) if gross is not None else None
    return {
        "deal_id": as_int(raw.get("dealId")), "position_id": as_int(raw.get("positionId")),
        "order_id": as_int(raw.get("orderId")), "symbol_id": sid, "symbol": (sym or {}).get("name") or f"#{sid}",
        # The closing deal trades against the position, so the position's side is the opposite one.
        "position_side": {"BUY": "SELL", "SELL": "BUY"}.get(closing_side or ""), "closing_deal_side": closing_side,
        "volume_units": units, "volume_lots": lots, "entry_price": _round_price(detail.get("entryPrice"), sym),
        "exit_price": _round_price(raw.get("executionPrice"), sym),
        "gross_profit": gross, "swap": swap, "commission": comm, "pnl_conversion_fee": fee, "net_profit": net,
        "balance_after": money(detail.get("balance"), md), "close_time": iso_ms(raw.get("executionTimestamp")),
        "close_time_ms": as_int(raw.get("executionTimestamp")), "label": raw.get("label"), "comment": raw.get("comment"),
    }


def unrealized_map(res: dict[str, Any] | None, as_of: str | None) -> dict[int, dict[str, Any]]:
    if not res:
        return {}
    md = res.get("moneyDigits")
    out = {}
    for row in res.get("positionUnrealizedPnL") or []:
        pid = as_int(row.get("positionId"))
        if pid is not None:
            out[pid] = {"gross": money(row.get("grossUnrealizedPnL"), md), "net": money(row.get("netUnrealizedPnL"), md),
                        "as_of": as_of}
    return out


def account_metrics(trader: dict[str, Any] | None, positions_raw: Iterable[dict[str, Any]],
                    upnl: dict[int, dict[str, Any]]) -> dict[str, Any] | None:
    """Account figures, or None when the broker has not supplied what they need."""
    if not trader or trader.get("balance") is None:
        return None
    md = trader.get("moneyDigits")
    balance = money(trader.get("balance"), md)
    positions_raw = list(positions_raw)
    ids = [as_int(p.get("positionId")) for p in positions_raw]
    # Unrealised P&L must be known for every open position, or equity is not reported.
    complete = all(pid in upnl and upnl[pid].get("net") is not None for pid in ids)
    u_net = round(sum(upnl[pid]["net"] for pid in ids), 8) if complete else None
    u_gross = round(sum(upnl[pid]["gross"] or 0 for pid in ids), 8) if complete else None
    used = round(sum(money(p.get("usedMargin"), p.get("moneyDigits", md)) or 0 for p in positions_raw), 8)
    equity = round(balance + u_net, 8) if u_net is not None else None
    return {
        "balance": balance, "equity": equity, "unrealized_net_pnl": u_net, "unrealized_gross_pnl": u_gross,
        "used_margin": used, "free_margin": round(equity - used, 8) if equity is not None else None,
        "margin_level_pct": round(equity / used * 100, 2) if equity is not None and used > 0 else None,
        "open_positions": len(ids), "unrealized_complete": complete,
    }


def account_info(trader: dict[str, Any], ctid_account: dict[str, Any] | None, currency: str | None) -> dict[str, Any]:
    lev = as_int(trader.get("leverageInCents"))
    return {
        "ctid_trader_account_id": as_int(trader.get("ctidTraderAccountId")),
        "trader_login": as_int(trader.get("traderLogin") or (ctid_account or {}).get("traderLogin")),
        "broker": trader.get("brokerName") or (ctid_account or {}).get("brokerTitleShort"),
        "is_live": bool((ctid_account or {}).get("isLive")) if ctid_account is not None else None,
        "currency": currency, "leverage": f"1:{lev // 100}" if lev else None,
        "account_type": enum_name(trader.get("accountType"), ACCOUNT_TYPE),
        "money_digits": as_int(trader.get("moneyDigits")),
        "registered_at": iso_ms(trader.get("registrationTimestamp")),
    }


def pnl_summary(closed: list[dict[str, Any]], tz_name: str, now: datetime | None = None,
                history_from_ms: int | None = None, days: int = 31) -> dict[str, Any]:
    """Realised P&L per local calendar day / ISO week / month, from broker closing deals only."""
    tz = ZoneInfo(tz_name)
    now = (now or datetime.now(timezone.utc)).astimezone(tz)
    today = now.date()
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    daily: dict[str, dict[str, Any]] = defaultdict(lambda: {"net": 0.0, "trades": 0, "wins": 0, "losses": 0})
    buckets = {k: {"net": 0.0, "gross": 0.0, "swap": 0.0, "commission": 0.0, "trades": 0, "wins": 0, "losses": 0}
               for k in ("today", "week", "month", "loaded")}
    for d in closed:
        ms, net = d.get("close_time_ms"), d.get("net_profit")
        if ms is None or net is None:
            continue
        local = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).astimezone(tz).date()
        keys = ["loaded"] + (["month"] if local >= month_start else []) + (["week"] if local >= week_start else []) + \
               (["today"] if local == today else [])
        for k in keys:
            b = buckets[k]
            b["net"] += net
            b["gross"] += d.get("gross_profit") or 0
            b["swap"] += d.get("swap") or 0
            b["commission"] += d.get("commission") or 0
            b["trades"] += 1
            b["wins"] += net > 0
            b["losses"] += net < 0
        if (today - local).days < days:
            row = daily[local.isoformat()]
            row["net"] += net
            row["trades"] += 1
            row["wins"] += net > 0
            row["losses"] += net < 0
    for b in buckets.values():
        for k in ("net", "gross", "swap", "commission"):
            b[k] = round(b[k], 2)
    series = []
    for i in range(days - 1, -1, -1):
        day = (today - timedelta(days=i)).isoformat()
        row = daily.get(day, {"net": 0.0, "trades": 0, "wins": 0, "losses": 0})
        series.append({"date": day, **row, "net": round(row["net"], 2)})
    hist_from = iso_ms(history_from_ms) if history_from_ms else None
    return {
        "timezone": tz_name, "as_of": now.isoformat(), "today_start": today.isoformat(),
        "week_start": week_start.isoformat(), "month_start": month_start.isoformat(),
        "history_loaded_from": hist_from,
        # Month/week totals are complete only when the loaded deal history reaches back to their start.
        "complete": {k: bool(history_from_ms) and datetime.fromtimestamp(history_from_ms / 1000, tz=timezone.utc)
                     .astimezone(tz).date() <= start for k, start in
                     (("today", today), ("week", week_start), ("month", month_start))},
        **buckets, "daily": series, "source": FIELD_PROVENANCE["realized"],
    }
