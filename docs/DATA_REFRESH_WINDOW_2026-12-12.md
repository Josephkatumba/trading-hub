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

## Decision needed before step 10: who spends the presample groups
Each instrument group of the sealed presample can be opened by **one** pre-registered family (`signal_intel/sealed.py`). H-B1/H-B2 (family `v8-confirm-2026-12`) would spend four groups: crypto, indices, fx_crosses and metals (XAGUSD). Two queued hypotheses were earmarked for the same data:
- **H-X1:** BTC leads ETH (crypto).
- **H-X2:** Nasdaq leads BTC (indices and crypto).

**Recommendation:** let H-B1/H-B2 spend the groups and move H-X1/H-X2 to forward data. breakout_v2 is the only lead the research produced. Lead-lag was already significantly negative on the cache in the V8 screen (ETH ← BTC −0.18 ATR net). The alternative is to add H-X1/H-X2 to one larger Holm family. That needs re-registering H-B1/H-B2 with a family size of 4 before any data exists. It is legitimate, but it costs statistical power.
