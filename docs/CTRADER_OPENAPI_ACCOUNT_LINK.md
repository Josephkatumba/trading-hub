# cTrader Open API account link (read-only, DEMO)

TRADEDEN reads one IC Markets cTrader **demo** account through the official cTrader Open API
and shows broker-reported figures on Overview, Portfolio and Settings. It cannot trade.

## What already existed (audit, 2026-12-10)

| Component | Role | Changed? |
|---|---|---|
| `backend/ctrader_feed.py` + `/api/ctrader/*` | Files written by the TradeDenCollector cBot (bars, deals, equity) | No |
| `backend/scalper_journal.py` + `/api/scalper/*` | TradeDen Scalper cBot journal | No |
| MT5 (`MetaTrader5` package in `main.py`) | Market data, scanner, health | No |
| Imported trade journal (`src/data.js`) | Historical executed trades | No (still shown, labelled "journal") |
| Credential storage | None existed | **New**: `backend/credential_vault.py` |

The Open API link is a separate, additional source (`backend/ctrader_openapi/`). No database
table was needed: tokens live in the encrypted vault, broker data is held in memory and
refetched from the broker on every (re)connect.

## Safety

* OAuth scope is `accounts` (view-only). A token that reports `SCOPE_TRADE` is refused.
* `protocol.assert_read_only` allows only an explicit list of read requests; order, amend,
  cancel, close and margin-call messages (2106, 2108–2111, 2169) are refused before sending.
* Live accounts are refused at selection and at connection.
* Client secret and tokens are stored only in `~/.tradeden/credentials/ctrader_openapi.bin`,
  encrypted with Windows DPAPI for the current Windows user. No endpoint returns them; payloads
  are never logged.
* All endpoints are local-owner only; state-changing ones need a JSON body (CORS-preflighted).
* When the link is not live and fresh (unrealised P&L older than 15 s), the API returns
  `metrics: null` and no positions. The last broker values are kept apart under `last_known`
  with their timestamp.

## Figures and provenance

| Figure | Source |
|---|---|
| Balance | `ProtoOATrader.balance` |
| Unrealised P&L | sum of broker `netUnrealizedPnL` per open position (polled every 2 s) |
| Equity | balance + broker unrealised net P&L |
| Used margin | sum of `ProtoOAPosition.usedMargin` |
| Free margin / margin level | equity − used margin / equity ÷ used margin |
| Realised P&L (day/week/month) | broker closing deals: grossProfit + swap + commission + pnlConversionFee, in `TRADING_HUB_REPORTING_TIMEZONE` calendar days, ISO weeks (Monday) |
| Positions, pending orders | `ProtoOAReconcileRes`, refreshed on every execution event and every 60 s |
| Closed trades | `ProtoOADealListReq`, last `CTRADER_HISTORY_DAYS` (default 400) days |
| Quotes | spot subscriptions for open-position and order symbols |

## One-time setup (owner)

1. Sign in at <https://openapi.ctrader.com/apps> with your cTrader ID and create an application.
   Add the redirect URI `http://127.0.0.1:8000/api/broker/ctrader/oauth/callback`.
   Spotware may need to activate the application before it can be used.
2. In `backend`, run `python -m ctrader_openapi setup` and paste the client ID and secret
   (hidden prompt; stored encrypted).
3. Restart the engine (STOP / START TRADING HUB).
4. TRADEDEN → Settings → **Connect cTrader**. Sign in at id.ctrader.com and grant access.
   If you have exactly one demo account it is selected automatically; otherwise use
   **Load accounts** and **Use this account**.

`python -m ctrader_openapi status` shows what is configured (no secrets);
`python -m ctrader_openapi forget` deletes everything stored. Settings → Disconnect removes the
tokens; revoke the grant in your cTrader ID settings to invalidate it at the broker too.

## Verification checklist

With cTrader desktop open on the same account, compare to Portfolio → Broker account:
balance, equity, each open position's volume, entry and net P&L, pending orders, and the last
closed trades' net. Equity moves with price, so compare within a few seconds. Check that
closed-trade net matches cTrader History's net column. If it differs by the opening
commission, `closePositionDetail.commission` covers only the closing side and the realised
formula must add the opening deal's commission.

## Environment

* `CTRADER_REDIRECT_URI`: override the callback URL (must match the app's redirect URI).
* `CTRADER_CLIENT_ID` / `CTRADER_CLIENT_SECRET`: fallback when the vault has none (prefer the vault).
* `CTRADER_HISTORY_DAYS`: deal history to load (default 400).
* `TRADEDEN_CTRADER_OPENAPI_ENABLED=0`: do not start the service.
* `TRADEDEN_CREDENTIALS_DIR`: vault location (default `~/.tradeden/credentials`).
