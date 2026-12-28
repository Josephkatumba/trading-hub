"""HTTP API for the read-only cTrader Open API account link (local owner only).

No endpoint returns a token or client secret. State-changing endpoints (select account,
disconnect) require a JSON body so a cross-site form cannot trigger them without a CORS
preflight, and every endpoint is restricted to the local owner machine.
"""
from __future__ import annotations

import asyncio
import html
import os
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

import credential_vault
from . import oauth
from . import protocol as P
from . import service as S
from .client import Disconnected, OpenApiError
from .market import TIMEFRAMES

router = APIRouter(prefix="/api/broker/ctrader", tags=["broker"])
LOCAL_HOSTS = ("127.0.0.1", "::1", "testclient")


def _local_only(request: Request) -> None:
    if os.getenv("TRADING_HUB_AUTH_MODE", "private") != "private" or not request.client or \
            request.client.host not in LOCAL_HOSTS:
        raise HTTPException(403, "Local owner view only")


def _require_json(request: Request) -> None:
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        raise HTTPException(415, "application/json required")


def _safe_return(url: str | None) -> str | None:
    """Only redirect back to a local dashboard or a configured CORS origin."""
    if not url:
        return None
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    origin = f"{parts.scheme}://{parts.netloc}"
    allowed = {o.strip() for o in os.getenv("TRADING_HUB_CORS_ORIGINS", "").split(",") if o.strip()}
    if parts.hostname in ("127.0.0.1", "localhost") or origin in allowed:
        return url
    return None


def _page(title: str, body: str, back: str | None) -> HTMLResponse:
    link = f'<p><a href="{html.escape(back, quote=True)}">Return to TRADEDEN</a></p>' if back else "<p>You can close this tab.</p>"
    doc = (f"<!doctype html><meta charset=utf-8><title>{title}</title><body style='font:15px system-ui;"
            f"max-width:560px;margin:60px auto;padding:0 20px'><h2>{title}</h2><p>{body}</p>{link}</body>")
    return HTMLResponse(doc, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/status")
def status(request: Request):
    _local_only(request)
    out = S.SERVICE.status()
    stored = credential_vault.load(oauth.VAULT_ENTRY)
    out["accounts"] = stored.get("accounts") or []
    return out


@router.get("/account")
def account(request: Request, closed_limit: int = Query(50, ge=0, le=500)):
    _local_only(request)
    return S.SERVICE.snapshot(closed_limit=closed_limit)


@router.get("/closed-trades")
def closed_trades(request: Request, limit: int = Query(500, ge=1, le=5000), offset: int = Query(0, ge=0)):
    _local_only(request)
    return S.SERVICE.closed_trades(limit=limit, offset=offset)


@router.get("/market")
def market(request: Request):
    """Live cTrader quotes, collection counters and stored candle coverage."""
    _local_only(request)
    out = S.SERVICE.market_status()
    out["coverage"] = S.SERVICE.market.store.coverage() if S.SERVICE.market else []
    return out


@router.get("/market/candles")
def market_candles(request: Request, symbol: str = Query(min_length=2, max_length=20), timeframe: str = Query("M15", max_length=4),
                   limit: int = Query(500, ge=1, le=5000)):
    _local_only(request)
    if S.SERVICE.market is None:
        raise HTTPException(503, "cTrader market data collection is not running")
    if timeframe.upper() not in TIMEFRAMES:
        raise HTTPException(422, f"timeframe must be one of {', '.join(TIMEFRAMES)}")
    return {"source": "ctrader_open_api", "symbol": symbol.upper(), "timeframe": timeframe.upper(),
            "candles": S.SERVICE.market.store.candles(symbol.upper(), timeframe.upper(), limit)}


@router.get("/oauth/start")
def oauth_start(request: Request, return_to: str | None = None):
    _local_only(request)
    cid, _secret, _ = oauth.client_credentials()
    if not cid:
        return _page("cTrader application not configured",
                     "Run <code>python -m ctrader_openapi setup</code> in the backend folder to store the Open API "
                     "client ID and secret (encrypted), then restart the engine.", _safe_return(return_to))
    state = oauth.new_state(_safe_return(return_to))
    return RedirectResponse(oauth.authorize_url(cid, state), status_code=302,
                            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/oauth/callback")
def oauth_callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
                   error_description: str | None = None):
    _local_only(request)
    entry = oauth.consume_state(state)
    back = entry.get("return_to") if entry else None
    if entry is None:
        return _page("Authorisation expired", "This authorisation link is invalid or older than 10 minutes. "
                     "Start again from TRADEDEN Settings.", None)
    if error or not code:
        return _page("Authorisation not granted", "cTrader did not grant access"
                     f"{' (' + html.escape(str(error)[:80]) + ')' if error else ''}. Nothing was stored.", back)
    try:
        oauth.exchange_code(code)
    except oauth.OAuthError as exc:
        return _page("Token exchange failed", f"{html.escape(str(exc)[:200])}. Nothing was stored.", back)
    accounts_note = ""
    try:
        listing = asyncio.run(S.list_accounts())
        demos = [a for a in listing["accounts"] if a["selectable"]]
        if listing.get("permission_scope") == "SCOPE_TRADE":
            accounts_note = " Warning: this token has trading permission; TRADEDEN will refuse to use it."
        elif len(demos) == 1:
            credential_vault.update(oauth.VAULT_ENTRY, account_id=demos[0]["ctid_trader_account_id"])
            accounts_note = f" Demo account {demos[0]['trader_login']} was selected automatically."
        else:
            accounts_note = f" {len(demos)} demo account(s) available: choose one in TRADEDEN Settings."
    except Exception as exc:  # noqa: BLE001 - tokens are stored; listing can be retried from Settings
        accounts_note = f" Accounts could not be listed yet ({type(exc).__name__}); retry from Settings."
    S.SERVICE.wake()
    return _page("cTrader connected (read-only)", "TRADEDEN can now read your account with the view-only "
                 f"<b>accounts</b> scope. It cannot place, modify or close trades.{accounts_note}", back)


@router.get("/accounts")
def accounts(request: Request):
    _local_only(request)
    try:
        return asyncio.run(S.list_accounts())
    except oauth.OAuthError as exc:
        raise HTTPException(409, str(exc)) from None
    except OpenApiError as exc:
        raise HTTPException(502, f"cTrader refused: {exc.code}") from None
    except (Disconnected, OSError, asyncio.TimeoutError) as exc:
        raise HTTPException(503, f"cTrader Open API unreachable ({type(exc).__name__})") from None


class SelectAccount(BaseModel):
    ctid_trader_account_id: int


@router.post("/select")
def select(request: Request, body: SelectAccount):
    _local_only(request)
    _require_json(request)
    known = credential_vault.load(oauth.VAULT_ENTRY).get("accounts") or []
    match = next((a for a in known if a.get("ctid_trader_account_id") == body.ctid_trader_account_id), None)
    if match is None:
        raise HTTPException(404, "Unknown account: list accounts first")
    if match.get("is_live"):
        raise HTTPException(422, "Live accounts are refused: TRADEDEN only reads DEMO accounts")
    credential_vault.update(oauth.VAULT_ENTRY, account_id=body.ctid_trader_account_id)
    S.SERVICE.wake()
    return {"selected": body.ctid_trader_account_id, "trader_login": match.get("trader_login")}


@router.post("/disconnect")
def disconnect(request: Request):
    _local_only(request)
    _require_json(request)
    oauth.forget_tokens()
    S.SERVICE.wake()
    return {"disconnected": True, "note": "Tokens removed from the vault. Revoke the grant in your cTrader ID "
                                          "settings to invalidate it at the broker too."}


@router.get("/safety")
def safety(request: Request):
    _local_only(request)
    return {"oauth_scope": oauth.SCOPE, "allowed_request_types": sorted(P.READ_ONLY_REQUESTS),
            "blocked_trading_request_types": sorted(P.TRADING_REQUESTS), "live_accounts": "refused",
            "execution": "not implemented"}
