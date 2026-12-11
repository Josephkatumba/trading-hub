# Data-refresh window: Saturday 2026-12-12 (fallback Sunday 2026-12-13)

Status: **planned, not executed.** It was approved in principle by the owner on 2026-12-11 ("Yes, plan it"). Each step marked 👤 is done by the owner, or by Claude only on the owner's word on the day. Background and rules: [DATA_REFRESH_PLAN.md](DATA_REFRESH_PLAN.md). Why it matters: [TRADEDEN_V8_RESEARCH_REPORT.md](TRADEDEN_V8_RESEARCH_REPORT.md).

## When

| | EAT | UTC |
|---|---|---|
| Preferred start | Sat 12 Dec, 10:00 | 07:00 |
| Expected engine downtime | 45–75 min | |
| Latest safe finish | Mon 14 Dec, 00:00 | Sun 21:00 (FX/metals/indices reopen) |
| Fallback | Sun 13 Dec, 10:00 | 07:00 |

FX, metals and indices are closed for the whole window. Crypto models miss about an hour of weekend scans; those are counted as missed and never replayed. No Telegram report is due: the weekly report runs Friday 23:00 EAT, and the next daily report is Saturday 23:00 EAT, after the window.

## Readiness, checked 2026-12-11

| Check | Result |
|---|---|
| Preflight (`python -m quant_labs.maintenance.m1_history_refresh`) | Runs; finds the IC Markets terminal and its data folder `…\MetaQuotes\Terminal\010E0471…`; correctly reports the engine RUNNING (all 4 guard signals) |
| Refresh tool tests (`quant_labs.maintenance.test_m1_refresh`) | OK |
| MT5 `MaxBars` | 100000 (must be raised in the window) |
| Disk | 112 GB free on C: (needs about 1–3 GB) |
| Seal commands | Added: `research_cli seal / seal-audit / sealed`, tested |
| Confirmatory runner | `research.edge_v8_confirm`: smoke test OK; refuses until the presample is sealed |
| Config backup | None exists yet: made in step 2 |

**Backup location caveat:** the Claude desktop app runs in a Windows package sandbox. A folder it creates under `%LOCALAPPDATA%` is only visible to the app. Step 2 must therefore run in the owner's own PowerShell window, or in the app's Terminal panel, never through Claude's background shell.

## Procedure (cwd = the repo root unless stated)

| # | Who | Action | Pass check |
|---|---|---|---|
| 1 | Claude | Preflight: `python -m quant_labs.maintenance.m1_history_refresh`. Record `/api/health` and `/api/publication/overview`. Run `python -m publication.cli paper-verify` | Engine RUNNING detected; publication disabled; paper chain ok |
| 2 | 👤 or Terminal panel | `python -m quant_labs.maintenance.m1_history_refresh --backup-config` | Backup path and SHA-256 manifest printed |
| 3 | 👤 | `cd backend; python -m ops.control stop`, then **wait** until port 8000 stops listening (about 5 s). Starting again too soon leaves the old process running | `netstat -ano \| findstr :8000` shows nothing |
| 4 | 👤 | In MT5 (IC Markets Global): Tools → Options → Charts → **Max. bars in chart: Unlimited** → OK; close MT5 completely; reopen; wait for `ICMarketsSC-Demo` | `common.ini` shows the new MaxBars |
| 5 | Claude | `python -m quant_labs.maintenance.m1_history_refresh --apply --start 2024-10-15 --presample-start 2022-01-01 --forward-start 2026-10-01` | `REFRESH_REPORT.json` written |
| 6 | 👤 | Decide MaxBars: **restore 100000** (recommended), close and reopen MT5 | `common.ini` shows 100000 |
| 7 | Claude | `cd backend; python -m ops.control start`; wait for `/api/health` | MT5 connected, 16 markets, execution disabled, publication disabled, recorder on |
| 8 | Claude | Verify the refresh report (below). Only if every check passes: `python -m signal_intel.research_cli seal presample-2022-01_2024-08 --folder <the new presample folder> --note "window 2026-12-12"`, then `research_cli seal-audit presample-2022-01_2024-08` (structure only) | Sealed; audit shows bars for the 8 H-B1 symbols, last bar < 2024-08-14 |
| 9 | Claude | `python -m research.edge_live_replay --bars <the new forward folder>` | Matched levels agree; mismatches reported |
| 10 | Claude, after owner go | `python -m research.edge_v8_confirm`: **one run**, H-B1 + H-B2. Verdicts go to the registry, the vault and the report | Verdicts recorded, whatever they are |

### Refresh report checks (step 8; nothing is sealed or adopted if any fails)
- Every symbol and timeframe has bars.
- `differing_minutes` = 0 and `differing_bars` = 0 in the overlaps.
- The presample's last bar is before 2024-08-14.
- The forward data's last bar is within a day of the window.
- Gaps are reported, not filled.
- Unverifiable timestamps are dropped and counted.
- The existing `backend/data/research/bars` folder is byte-for-byte unchanged (its manifest fingerprint is the same).

### Rollback
- Restore `common.ini` from the step 2 backup, or set Max bars back to 100000, and restart MT5.
- The new folders are inert until sealed or adopted.
- Engine: `python -m ops.control start`.

## Decision: presample groups go to H-B1/H-B2 (owner, 2026-12-11)
The owner chose "H-B1/H-B2 first". Family `v8-confirm-2026-12` (H-B1, H-B2; Holm across 2 tests, specs hash-locked unchanged) spends the crypto, indices, fx_crosses and metals groups of the sealed presample. Opening XAGUSD spends the whole metals group, which also closes the XAUUSD presample (2021–24 was already used by H-G1 and H-M4). The guard in `signal_intel/sealed.py` enforces this: once H-B1 opens a group, no other family can open it.

H-X1 (BTC leads ETH) and H-X2 (Nasdaq leads BTC) stay queued. Their specs now state they are forward-only: bars after 2026-10-19 and later monthly forward chunks. The fx_majors group of the presample (EURUSD, GBPUSD, USDJPY, USDCHF, AUDUSD, NZDUSD, USDCAD) is not used by H-B1/H-B2 and stays unallocated. Most of its 2022-08 span was already used at H1 by H-M4 and H-R1.
