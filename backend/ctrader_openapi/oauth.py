"""OAuth 2 helpers for the cTrader Open API (view-only ``accounts`` scope).

Application credentials come from the encrypted vault (``python -m ctrader_openapi setup``)
or, failing that, from CTRADER_CLIENT_ID / CTRADER_CLIENT_SECRET in the engine environment.
Tokens are only ever written to the encrypted vault. Nothing here logs a secret.
"""
from __future__ import annotations

import os
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode

import httpx

import credential_vault

VAULT_ENTRY = "ctrader_openapi"
SCOPE = "accounts"          # view-only. Never "trading".
AUTHORIZE_URL = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
TOKEN_URL = "https://openapi.ctrader.com/apps/token"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8000/api/broker/ctrader/oauth/callback"
STATE_TTL_SECONDS = 600
# Refresh well before the ~30-day access token expires.
REFRESH_MARGIN_SECONDS = 3 * 86400

_STATES: dict[str, dict[str, Any]] = {}
_STATE_LOCK = threading.Lock()


class OAuthError(RuntimeError):
    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


def redirect_uri() -> str:
    return os.getenv("CTRADER_REDIRECT_URI", DEFAULT_REDIRECT_URI)


def client_credentials() -> tuple[str | None, str | None, str]:
    """(client_id, client_secret, source). The vault wins over the environment."""
    stored = credential_vault.load(VAULT_ENTRY)
    if stored.get("client_id") and stored.get("client_secret"):
        return stored["client_id"], stored["client_secret"], "vault"
    cid, secret = os.getenv("CTRADER_CLIENT_ID"), os.getenv("CTRADER_CLIENT_SECRET")
    if cid and secret:
        return cid, secret, "environment"
    return None, None, "missing"


def new_state(return_to: str | None) -> str:
    state = secrets.token_urlsafe(32)
    now = time.time()
    with _STATE_LOCK:
        for key in [k for k, v in _STATES.items() if now - v["at"] > STATE_TTL_SECONDS]:
            _STATES.pop(key, None)
        _STATES[state] = {"at": now, "return_to": return_to}
    return state


def consume_state(state: str | None) -> dict[str, Any] | None:
    """Single-use, time-limited CSRF state for the OAuth round trip."""
    if not state:
        return None
    with _STATE_LOCK:
        entry = _STATES.pop(state, None)
    if entry is None or time.time() - entry["at"] > STATE_TTL_SECONDS:
        return None
    return entry


def authorize_url(client_id: str, state: str) -> str:
    query = {"client_id": client_id, "redirect_uri": redirect_uri(), "scope": SCOPE, "product": "web",
             "state": state}
    return AUTHORIZE_URL + "?" + urlencode(query)


def _token_request(params: dict[str, str]) -> dict[str, Any]:
    try:
        with httpx.Client(timeout=20) as http:
            resp = http.get(TOKEN_URL, params=params, headers={"Accept": "application/json"})
            if resp.status_code == 405:  # the docs show both GET and POST for this endpoint
                resp = http.post(TOKEN_URL, params=params, headers={"Accept": "application/json"})
    except httpx.HTTPError as exc:
        raise OAuthError(f"token endpoint unreachable ({type(exc).__name__})") from None
    try:
        body = resp.json()
    except ValueError:
        raise OAuthError(f"token endpoint returned HTTP {resp.status_code} without JSON") from None
    if resp.status_code >= 400 or body.get("errorCode") or not body.get("accessToken"):
        code = body.get("errorCode") or f"HTTP_{resp.status_code}"
        raise OAuthError(f"token request refused: {code} {body.get('description') or ''}".strip(), code)
    return body


def _store_tokens(body: dict[str, Any]) -> dict[str, Any]:
    expires_in = int(body.get("expiresIn") or 2628000)
    return credential_vault.update(VAULT_ENTRY, access_token=body["accessToken"],
                                   refresh_token=body.get("refreshToken"),
                                   expires_at=int(time.time()) + expires_in, scope=SCOPE,
                                   token_updated_at=int(time.time()))


def exchange_code(code: str) -> dict[str, Any]:
    cid, secret, _ = client_credentials()
    if not cid or not secret:
        raise OAuthError("cTrader application credentials are not configured", "NOT_CONFIGURED")
    body = _token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(),
                           "client_id": cid, "client_secret": secret})
    return _store_tokens(body)


def refresh(force: bool = False) -> dict[str, Any]:
    """Refresh the access token when it is close to expiry (or always, with force)."""
    stored = credential_vault.load(VAULT_ENTRY)
    if not stored.get("refresh_token"):
        raise OAuthError("no refresh token stored; authorise again", "NO_TOKEN")
    if not force and stored.get("expires_at", 0) - time.time() > REFRESH_MARGIN_SECONDS:
        return stored
    cid, secret, _ = client_credentials()
    if not cid or not secret:
        raise OAuthError("cTrader application credentials are not configured", "NOT_CONFIGURED")
    body = _token_request({"grant_type": "refresh_token", "refresh_token": stored["refresh_token"],
                           "client_id": cid, "client_secret": secret})
    return _store_tokens(body)


def forget_tokens() -> None:
    """Remove tokens and account selection; keep the application credentials."""
    if credential_vault.load(VAULT_ENTRY):
        credential_vault.update(VAULT_ENTRY, access_token=None, refresh_token=None, expires_at=None, scope=None,
                                token_updated_at=None, account_id=None, accounts=None)


def token_summary() -> dict[str, Any]:
    """Non-secret token state for the status endpoint."""
    stored = credential_vault.load(VAULT_ENTRY)
    cid, _secret, source = client_credentials()
    exp = stored.get("expires_at")
    return {
        "application_configured": bool(cid), "application_source": source,
        "authorized": bool(stored.get("access_token")), "scope": stored.get("scope"),
        "access_token_expires_at": exp, "access_token_expires_in_seconds": int(exp - time.time()) if exp else None,
        "token_updated_at": stored.get("token_updated_at"), "redirect_uri": redirect_uri(),
        "vault": credential_vault.describe(VAULT_ENTRY)["backend"],
    }
