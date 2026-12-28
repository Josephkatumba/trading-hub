"""cTrader Open API protocol constants and the read-only guard.

Numbers are ProtoOAPayloadType / ProtoPayloadType values from help.ctrader.com/open-api.
Only message types in ``READ_ONLY_REQUESTS`` can ever be sent by this package; every
order/position-changing request is listed in ``TRADING_REQUESTS`` and is refused before it
reaches the socket. The OAuth grant also uses the view-only ``accounts`` scope, so the broker
would reject a trading request even if this guard were bypassed.
"""
from __future__ import annotations

from typing import Any

HEARTBEAT_EVENT = 51
APPLICATION_AUTH_REQ, APPLICATION_AUTH_RES = 2100, 2101
ACCOUNT_AUTH_REQ, ACCOUNT_AUTH_RES = 2102, 2103
VERSION_REQ, VERSION_RES = 2104, 2105
ASSET_LIST_REQ, ASSET_LIST_RES = 2112, 2113
SYMBOLS_LIST_REQ, SYMBOLS_LIST_RES = 2114, 2115
SYMBOL_BY_ID_REQ, SYMBOL_BY_ID_RES = 2116, 2117
SYMBOL_CHANGED_EVENT = 2120
TRADER_REQ, TRADER_RES, TRADER_UPDATE_EVENT = 2121, 2122, 2123
RECONCILE_REQ, RECONCILE_RES = 2124, 2125
EXECUTION_EVENT = 2126
SUBSCRIBE_SPOTS_REQ, SUBSCRIBE_SPOTS_RES = 2127, 2128
UNSUBSCRIBE_SPOTS_REQ, UNSUBSCRIBE_SPOTS_RES = 2129, 2130
SPOT_EVENT = 2131
ORDER_ERROR_EVENT = 2132
DEAL_LIST_REQ, DEAL_LIST_RES = 2133, 2134
GET_TRENDBARS_REQ, GET_TRENDBARS_RES = 2137, 2138
MARGIN_CHANGED_EVENT = 2141
ERROR_RES = 2142
ACCOUNTS_TOKEN_INVALIDATED_EVENT = 2147
CLIENT_DISCONNECT_EVENT = 2148
GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ, GET_ACCOUNTS_BY_ACCESS_TOKEN_RES = 2149, 2150
ACCOUNT_LOGOUT_REQ, ACCOUNT_LOGOUT_RES = 2162, 2163
ACCOUNT_DISCONNECT_EVENT = 2164
ORDER_LIST_REQ, ORDER_LIST_RES = 2175, 2176
GET_POSITION_UNREALIZED_PNL_REQ, GET_POSITION_UNREALIZED_PNL_RES = 2187, 2188

# The only requests this client may send.
READ_ONLY_REQUESTS = frozenset({
    HEARTBEAT_EVENT, APPLICATION_AUTH_REQ, ACCOUNT_AUTH_REQ, VERSION_REQ, ASSET_LIST_REQ, SYMBOLS_LIST_REQ,
    SYMBOL_BY_ID_REQ, TRADER_REQ, RECONCILE_REQ, SUBSCRIBE_SPOTS_REQ, UNSUBSCRIBE_SPOTS_REQ, DEAL_LIST_REQ,
    GET_ACCOUNTS_BY_ACCESS_TOKEN_REQ, ACCOUNT_LOGOUT_REQ, ORDER_LIST_REQ, GET_POSITION_UNREALIZED_PNL_REQ,
    GET_TRENDBARS_REQ,
})
# Requests that place, amend, cancel or close orders/positions, or change margin-call settings. Never sent.
TRADING_REQUESTS = frozenset({2106, 2108, 2109, 2110, 2111, 2169})
assert not READ_ONLY_REQUESTS & TRADING_REQUESTS

DEMO_HOST = "demo.ctraderapi.com"
LIVE_HOST = "live.ctraderapi.com"
JSON_PORT = 5036

TRADE_SIDE = {1: "BUY", 2: "SELL"}
ORDER_TYPE = {1: "MARKET", 2: "LIMIT", 3: "STOP", 4: "STOP_LOSS_TAKE_PROFIT", 5: "MARKET_RANGE", 6: "STOP_LIMIT"}
ORDER_STATUS = {1: "ACCEPTED", 2: "FILLED", 3: "REJECTED", 4: "EXPIRED", 5: "CANCELLED"}
DEAL_STATUS = {2: "FILLED", 3: "PARTIALLY_FILLED", 4: "REJECTED", 5: "INTERNALLY_REJECTED", 6: "ERROR", 7: "MISSED"}
ACCOUNT_TYPE = {0: "HEDGED", 1: "NETTED", 2: "SPREAD_BETTING"}
PERMISSION_SCOPE = {0: "SCOPE_VIEW", 1: "SCOPE_TRADE"}
ACCESS_RIGHTS = {0: "FULL_ACCESS", 1: "CLOSE_ONLY", 2: "NO_TRADING", 3: "NO_LOGIN"}

# Error codes meaning the access token must be refreshed or re-granted.
TOKEN_ERRORS = frozenset({"OA_AUTH_TOKEN_EXPIRED", "CH_ACCESS_TOKEN_INVALID", "ACCOUNT_NOT_AUTHORIZED"})
# Error codes meaning the application itself is not usable (wrong client id/secret, not activated).
CLIENT_ERRORS = frozenset({"CH_CLIENT_AUTH_FAILURE", "CH_OA_CLIENT_NOT_FOUND"})


class ReadOnlyViolation(RuntimeError):
    """Raised when code attempts to send a message outside the read-only allow-list."""


def assert_read_only(payload_type: int) -> None:
    if payload_type in TRADING_REQUESTS or payload_type not in READ_ONLY_REQUESTS:
        raise ReadOnlyViolation(f"payloadType {payload_type} is not permitted: this client is read-only")


def enum_name(value: Any, mapping: dict[int, str]) -> str | None:
    """Normalise an enum that JSON may encode as its number or its name."""
    if value is None:
        return None
    if isinstance(value, str):
        if value.isdigit():
            return mapping.get(int(value), value)
        return value.upper()
    if isinstance(value, (int, float)):
        return mapping.get(int(value), str(int(value)))
    return None


def as_int(value: Any) -> int | None:
    """int64 values may arrive as JSON numbers or strings."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def money(value: Any, digits: Any) -> float | None:
    """Monetary int64 scaled by 10^moneyDigits (e.g. 10053099944 with 8 digits = 100.53099944)."""
    v, d = as_int(value), as_int(digits)
    if v is None:
        return None
    return round(v / 10 ** (d if d is not None else 2), d if d is not None else 2)


def spot_price(value: Any, digits: Any = None) -> float | None:
    """SpotEvent bid/ask are integers in 1/100000 of a price unit."""
    v = as_int(value)
    if v is None:
        return None
    p = v / 100000
    d = as_int(digits)
    return round(p, d) if d is not None else p
