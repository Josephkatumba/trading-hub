# TradeDen data refresh plan (2026-12-03)

Status: **window scheduled for Sat 2026-12-12 (fallback Sun 12-13): see [DATA_REFRESH_WINDOW_2026-12-12.md](DATA_REFRESH_WINDOW_2026-12-12.md). Preparatory code built and tested (section 5). Nothing downloaded or changed in MT5 yet.**

> **Safety fix found while building (2026-12-03):** the refresh tool's "is the engine running?" guard probed
> `/api/quant-labs/live`, which takes longer than its 3-second timeout, so it reported a RUNNING engine as
> stopped. `--apply` would have connected a second MT5 client next to the live engine. The guard is now
> fail-closed: port 8000, `/api/ready` and `/api/health`, **and** the owner control state must all say
> stopped (STOPPED intent required), and it is re-checked immediately before connecting. Verified against
> the running engine: all four signals are detected and `--apply` exits before MT5 is imported.

## 1. Why, in one paragraph

Every historical period on disk has now been used by some research programme. Phase 3 spent the last
clean gold and FX spans, and the 2024-08 → 2026-10 window has been viewed by every lab. The research
can only produce *independent* evidence from three sources, and all three need this refresh:

1. **A sealed presample, 2022-01-01 → 2024-08-13**, for the 16 symbols. The broker's history is already
   on this PC, but the terminal's 100,000-bar cap hides it. For BTC, ETH, NAS100, US500, GER40, GBPJPY
   and most FX crosses it has never been seen by any programme.
2. **The forward period, 2026-10-19 → now** (about 7 weeks), on every timeframe. No replay or selection
   has used it.
3. **Deeper M1 (2024-10 → now)**, so that M5 rules and same-candle stop/target ties can be researched,
   especially for BTC, where M1 currently starts on 2026-08-10.

## 2. What was checked (read-only, 2026-12-03)

| Item | Finding |
|---|---|
| Engine terminal | `C:\Program Files\MetaTrader 5 IC Markets Global\terminal64.exe`, server `ICMarketsSC-Demo` |
| Bar cap | `config\common.ini` → `MaxBars=100000`. This is why M1 holds exactly about 100k bars and the CSV histories hold 99,999 rows |
| Broker history stored locally (`bases\ICMarketsSC-Demo\history\<symbol>\*.hcc`) | XAUUSD 1998–2026; EURUSD 1971–2026; BTCUSD, ETHUSD, USTEC (NAS100), US500, DE40 (GER40), GBPJPY 2022–2026 |
| Other terminals | **9 MT5/MT4 terminals are installed** (Exness, FBS, XM, Blueberry, Goat/Atlas Funded, generic). Any download must name the IC Markets terminal explicitly. The existing tool does; the engine relies on the default terminal (`TRADING_HUB_MT5_TERMINAL_PATH` is not set) |
| Existing tool | `quant_labs/maintenance/m1_history_refresh.py` + `quant_labs/docs/M1_MAINTENANCE_RUNBOOK.md`: prepared and tested, **never executed**. It refuses while the engine answers or while `maxbars` < 1,000,000; writes only NEW folders; reports gaps without filling them; checks that overlapping minutes are identical |
| Gap in the tool | It extends **M1 only**. M15/H1/H4/D1 are copied byte-for-byte from the old cache, so **nothing is extended past 2026-10-19 on those timeframes**. A forward mode is needed (section 5) |
| Config backup | The runbook says a backup exists at `%LOCALAPPDATA%\TradeDen\mt5_config_backup\…`; **that folder no longer exists**, so a fresh backup is part of the window |
| Disk | 108 GB free on C:. The new caches are roughly 1–3 GB (inside OneDrive; see KNOWN_ISSUES #1) |

## 3. Why the engine has to stop (and why this is short)

Raising `MaxBars` only takes effect after an MT5 restart, and the engine holds that terminal. The
existing tool also refuses to run while the engine answers, on purpose (no competing session). So the
refresh needs **one maintenance window of about 45–75 minutes** with the engine STOPPED. A forward-only
refresh would fit under the current cap, but it would still need a second MT5 client next to the live
engine; the tool's design rejects that, and so do I.

**When:** a weekend, after Friday 21:00 UTC and before Sunday 21:00 UTC, when FX, metals and indices
are closed. The first possible window is **Saturday 2026-12-05**. Crypto strategies miss about an hour
of weekend scans; missed scans are counted as missed and never replayed. No Telegram alerts fire while
the engine is stopped.

## 4. What the window produces (all new folders; nothing existing is modified)

| Folder | Content | Status after the window |
|---|---|---|
| `backend/data/research/bars_m1_extended_<UTC>` | M1 2024-10-15 → now; other timeframes copied unchanged | usable for M5 / tie-break research on already-viewed periods |
| `backend/data/research/bars_forward_<UTC>` (new mode) | M15/H1/H4/D1/M1, 2026-10-01 → now. The 2026-10-01 → 10-19 overlap must be identical to the old cache | **forward sample #1**, usable for forward checks |
| `backend/data/research/bars_presample_<UTC>` | M15/H1/H4/D1/M1, 2022-01-01 → 2024-08-13 (nothing at or after 2024-08-14) | **SEALED**: opened only by pre-registered hypotheses (section 6) |
| Two quant_labs datasets (content-addressed) | as the existing tool already does | inert until adopted |

The existing `backend/data/research/bars`, its manifest, the frozen baseline and every ledger stay
byte-for-byte unchanged. The baseline's input fingerprints prove it afterwards.

## 5. Code needed before the window (research side only; no engine change) — **DONE 2026-12-03**

| Item | Where | Tests |
|---|---|---|
| Forward mode `--forward-start` | `quant_labs/maintenance/m1_history_refresh.py` `forward()` | fake broker: all 5 TFs, overlap identity, revised bars reported, old cache untouched, no overwrite |
| Config backup `--backup-config` (read-only on MT5, may run while the engine runs) | same file, `terminal_data_dir()`, `backup_config()` | finds the IC Markets data folder among several terminals; SHA-256 manifest; source untouched; no reuse |
| Fail-closed engine guard | same file, `engine_state()` | RUNNING/PAUSED/corrupt intent, open port, answering URL each block |
| Sealed-data guard | `backend/signal_intel/sealed.py` | 7 tests incl. group budget, tamper check, and a scan proving no research code names presample folders |
| Structure-only folder audit | `signal_intel/data_quality.audit_cache(folder=…)` | output keys limited to `STRUCTURE_FIELDS` |
| Live-vs-replay check | `backend/research/edge_live_replay.py` | 6 tests (matching, uptime proxy, levels) |

**First live-vs-replay result (2026-10-05 → 10-19, current cache, current versions):**
- Matched confirmations agree on levels: median stop difference 0.002R (trendline, n 26) and 0.003R (S&R, n 2).
- Trendline: 26 of 28 live confirmations are reproduced by the replay. Of the replay signals while the engine was running, 72% were confirmed live.
- The engine ran in only about 14% of weekday hours in that window (lifecycle activity; heartbeats start 2026-10-19), and 163 of 173 replay-only trendline signals fell in that downtime.
- S&R, TM and SMC samples are too small (5, 2, 1 live).

**Implication for research:** replay-based backtests count every signal the rules produce. The live record contains only what the engine saw while it ran. The two agree where they overlap, so live forward results are a subset of the same process, not a different one.

### Original specification

1. **Forward mode in the existing tool**, `--forward-start 2026-10-01`. It fetches all five timeframes to
   now into `bars_forward_<UTC>`, checks that bars in the overlap with the old cache are identical
   (OHLC and spread), reports differing bars, gaps and dropped unverifiable timestamps, and snapshots the
   broker's current swap specification into the manifest. Tests use the tool's existing fake MT5.
2. **A sealed-data guard** (`backend/signal_intel/sealed.py`). Research code can open the presample
   folder only through a function that checks the registry: the hypothesis must be `running` and must
   have declared that dataset in its spec (`data.sealed: ["presample-2022"]`). Each use is appended to a
   data-use ledger. A test proves a direct open without a running hypothesis is refused.
3. **The data-quality audit takes a folder** (`audit_cache(folder=…)`). For the sealed presample it
   reports **structure only**: bar counts, first/last, gaps, duplicates, OHLC validity, zero-spread
   share. No returns, no indicators, no strategy output, so the seal is not broken by checking it.
4. **A live-vs-replay check on the forward bars.** Replay the four live strategies on the forward bars
   and compare with the confirmations the engine actually recorded since 2026-10-19 (same symbols, times,
   directions, levels). Any mismatch is a data or engine integrity finding, reported before any research
   uses the forward sample.

I estimate about half a day, with tests, and it can be done before the window without touching the engine.

## 6. How the new data may be used (the research rules)

- **Presample (sealed).** Untouched for BTCUSD, ETHUSD, NAS100, US500, GER40, GBPJPY, EURJPY, AUDUSD,
  NZDUSD and XAGUSD.
  - **Partly used for XAUUSD** (2021-01 → 2024-08 at H1 by H-G1; 2022-09 → 2024-08 by EDv2) and for
    EURUSD/GBPUSD/USDJPY/USDCHF (2011 → 2024-08 at H1 by H-R1).
  - USDCAD has broker data only from 2025, so it has no presample.
  - **Budget:** each instrument group's presample is spent on at most **one pre-registered family per
    group**, and the Holm family is declared before opening:
    - crypto (BTC, ETH): H-X1 plus the Phase 4 BTC conditional family;
    - indices (NAS100, US500, GER40): H-X2 plus index ideas;
    - FX crosses: open.
- **Forward sample #1 (2026-10-19 → window).** Forward checks of anything that is PROMISING, plus the
  live-vs-replay check. It is small (about 7 weeks), so it is reported but never used alone for a verdict.
- **Ongoing forward data.** A monthly forward extension (same tool, forward mode, weekend window) adds a
  new sealed forward chunk each month. That is the prospective test the brief asks for.
- **Deeper M1.** M5 rules may be developed on 2024-10 → 2026-10. That period is already viewed for M15+
  rules, so M5 results need the presample or forward data for any verdict.

## 7. Window procedure (owner actions marked 👤; everything else is scripted)

| Step | Action | Check |
|---|---|---|
| 0 | Code from section 5 built and tested (done 2026-12-03; commit is your call) | test suite green |
| 1 | Preflight with the engine running: `python -m quant_labs.maintenance.m1_history_refresh` (read-only; prints `engine.reasons` and the terminal data folder); record `/api/health` | no research job running |
| 2 | `python -m quant_labs.maintenance.m1_history_refresh --backup-config` (copies the IC Markets `config` folder to `%LOCALAPPDATA%\TradeDen\mt5_config_backup\<UTC>\` with a SHA-256 manifest; read-only on MT5) | backup path printed |
| 3 👤 | `STOP TRADING HUB.bat` (sets STOPPED, so the watchdog will not relaunch) | port 8000 closed |
| 4 👤 | MT5 → Tools → Options → Charts → **Max. bars in chart: Unlimited**; OK; close MT5 completely; reopen; wait for `ICMarketsSC-Demo` | `common.ini` shows the new MaxBars |
| 5 | `python -m quant_labs.maintenance.m1_history_refresh --apply --start 2024-10-15 --presample-start 2022-01-01 --forward-start 2026-10-01` | `REFRESH_REPORT.json` written |
| 6 👤 | `START TRADING HUB.bat` | `/api/health`: MT5 connected, 16 markets, execution disabled |
| 7 | Verification (section 8), including `python -m research.edge_live_replay --bars backend/data/research/bars_forward_<UTC>` | all pass |

Rollback: restore `common.ini` from step 2 (or set Max bars back to 100000) and restart MT5. The new
folders are inert, so leave them or delete them. The engine scripts are unchanged.

Should MaxBars stay at Unlimited after the window? A larger cap makes the engine's own history requests
heavier; it requests only recent bars, so the effect should be small. **Recommendation:** restore
100000 at step 6 unless you want monthly refreshes without changing it each time.

## 8. Verification before any research uses the data

1. `REFRESH_REPORT.json`:
   - every symbol and timeframe has bars;
   - `differing_minutes` = 0 and `differing_bars` = 0 in the overlaps;
   - the presample's last bar is before 2024-08-14;
   - the forward data's last bar is within a day of the window;
   - unverifiable timestamps were dropped and counted, never guessed.
2. Structure-only audit of all three folders (section 5.3). Zero-spread shares on BTC are compared with
   the live floor, and the spread floor still applies.
3. The frozen baseline's input fingerprints are unchanged: rerun `research.edge_baseline` into a new
   dated file and compare.
4. The live-vs-replay check on the forward data (section 5.4).
5. Engine health after restart: the next scan covers 16 markets with zero errors, the next Telegram
   report arrives, and execution is still disabled.

Nothing is adopted if any check fails.

## 9. Decisions for you

1. **Approve the window** and pick a date (first possible: Sat 2026-12-05 after 21:00 UTC Friday).
2. **Approve the code in section 5** (forward mode, sealed-data guard, folder audit, live-vs-replay
   check). I can build it now; it touches research tooling only.
3. **MaxBars after the window:** restore 100000 (recommended) or keep Unlimited.
4. Optional, but recommended before adding 1–3 GB: move the data directory out of OneDrive (KNOWN_ISSUES #1).
