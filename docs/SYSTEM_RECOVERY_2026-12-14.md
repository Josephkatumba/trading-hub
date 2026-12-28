# TradeDen system recovery, 14 December 2026

No strategy rule, parameter, gate or approval was changed. Broker execution stays disabled.
Settings, data and original sources were backed up locally first.

## Root causes and repairs

| # | Problem | Cause | Repair |
|---|---|---|---|
| 1 | MT5 collection stopped for good after a short terminal outage | `ensure_mt5()` wrote PAUSED into the owner's control file when the terminal restarted | The engine stays RUNNING and reattaches every 20 s to a running terminal. It never relaunches one that was closed (`main.py`, `mt5_terminal.py`) |
| 2 | Wrong prices and times on some days since 24 November | Several MT5 terminals are installed and `initialize()` was not pinned, so it attached to another broker's terminal, whose server clock differs | Terminal path and server prefix are pinned in `.env` and checked on every use; another broker is refused |
| 3 | Half-built candles stored as closed | After a reconnect the terminal's history trails its live ticks, and bars were closed by the wall clock | A symbol is skipped while its history trails its ticks; a bar closes only once a later tick has arrived |
| 4 | Evaluations lost | A bar was marked as evaluated before the 30 s quote-age check, so one late quote lost it | The bar stays open for the next snapshot; approved models run first. The limits are unchanged |
| 5 | A Telegram message was lost if the connection failed | Every failure was final | Only certain non-delivery (no connection, HTTP 429) is retried, inside the 120 s age limit. Uncertain sends are never repeated |
| 6 | No cTrader market data | OAuth was never completed, and the service only subscribed to symbols with open positions | Live quotes and M1/M15/H1/H4/D1 candles are collected for the watchlist into `data/ctrader/market.sqlite3` once access is granted |
| 7 | Failures were invisible | Health only showed that the API answered | `ops/monitor.py`: `/api/system/status`, `python -m ops.monitor`, `data/ops/system_status.json`, `system_events.jsonl`, `mt5_events.jsonl` |

## Evidence

- Backend suite: 1,047 tests pass (1,031 before). `ctrader_scalper` suite passes.
- Live broker disconnects at 16:19 and 16:49 EAT on 14 December recovered in 10 s and 30 s without a pause.
- Restart at 17:41 EAT: clean stop in 36 s, watchdog relaunch, 16 of 16 markets live. The 17:45 bar was evaluated after the restart. No duplicate runs, signals or messages.
- The last 10 closed M15 candles of all 16 symbols equal MT5's: no gaps, duplicates, mismatches or clock offset.
- 540 evaluations from 15:42 to 17:50 EAT, none rejected as stale.
- Labelled Telegram test delivered.

Not tested live: closing and reopening the MT5 terminal (unit tests only), and cTrader collection (tested against a fake server; needs the owner's sign-in).

## Known limits

- The first scan after a restart takes about four minutes while the 8 GB observation log is loaded. Bars are evaluated after it.
- Candles stored before this repair still contain the wrong-terminal and half-built revisions. Conflicting candles are excluded, so some old outcomes stay unresolved.
- Signals can only be found while the engine is running. Decision times in winter: GER40 13:00 EAT, NAS100 and US500 19:30 EAT.
- Index Trend-Day and Crypto Trend Breakout are recorded as experimental paper candidates, not PRODUCTION. No strategy has reached PRODUCTION.
