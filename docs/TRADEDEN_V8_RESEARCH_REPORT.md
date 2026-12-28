# TradeDen V8: finding a real trading edge — research report

Date: 2026-12-11. Live trading is disabled. Publication is disabled (`TRADEDEN_PUBLICATION_ENABLED` unset; Telegram dry_run). No strategy was promoted. Nothing was pushed.

## Executive summary
**TradeDen has no strategy with a demonstrated edge, and the current research approach cannot produce one.**

V8 asked whether we have been researching the wrong things. The answer is yes, measurably:

1. **The signals carry no directional information.**
   - After a signal from any of 18 bank rules, price does not move in the signal's direction more than chance at any horizon from 1 to 48 hours. No rule reaches t > 2.
   - Across 180 price-only market behaviours (liquidity, session and statistical), **zero** are significant after false-discovery control, **even before costs**.
2. **Costs decide every result.**
   - A round trip costs 0.02–0.29 H1 ATR depending on the market.
   - Strategies are close to zero gross, so they end up −0.02R to −0.13R net.
   - Tight stops (1 ATR) make this worst: the median rule is −0.127R net.
3. **Management cannot rescue a signal without information.**
   - Wider stops, time exits and trailing stops reduce cost drag. The median rule moves from −0.127R to about −0.02R.
   - But none turns positive with statistical support.
4. **Breakout-family entries are late.** Entries come after 2.0–2.5 ATR of the move has already happened: about half of it.
5. **`breakout_v2`, the best lead, is not distinguishable from random entries.**
   - Its exploratory result is +0.20R over 311 trades, but that sits at the 82nd percentile of random trades with the same geometry and direction mix.
   - Its confirmatory test is pre-registered. It needs the 2022–2024 presample, which can only be fetched in an engine-stopped maintenance window.
6. **The data is clean but too shallow.**
   - 16 symbols have only about 2.2 years of M15/H1 history, and M1 only about 3 months.
   - Spread is recorded on just 4–5% of bars for several FX pairs.
   - Gold "H1" history before 2016 is actually daily data.
   - Every local span is now spent for confirmatory work.

**What needs to change**
- **New, unseen data:** the presample and deeper history.
- **Real costs:** tick-level spreads from cTrader.
- **Information beyond OHLC price:** an event calendar, yields and DXY, swap history.
- **Lower-cost markets and longer holding periods**, where costs are a small fraction of the move.

More indicator combinations on the same price data will not find an edge. This report shows why.

## 1. Diagnosis: why our approach fails
Sources:
- `data/research/v8/diagnosis.json` (`research/v8_diagnosis.py`; exploratory, FX majors and gold H1 2016–2020);
- `data/research/v8/discovery.json` (`research/v8_discovery.py`).

### 1.1 Wrong type of strategy: price-only, indicator-defined, intraday
Information content: the signed move in ATR after each signal (random entries give −0.005 ± 0.03 at 24 h).

| Rule (18 tested) | 24 h drift | t | 48 h drift |
|---|---:|---:|---:|
| fair_value_gap | +0.21 | 1.38 | +0.35 |
| bollinger_reversion | +0.14 | 1.11 | +0.20 |
| ichimoku | +0.08 | 1.47 | +0.15 |
| … | | | |
| rsi_divergence | −0.16 | −1.23 | −0.23 |
| breakout_v2 | −0.30 | −0.72 | +0.29 |

None is significant; the full table is in the JSON.

**Discovery screen:**
- 12 behaviours × 16 symbols = 180 tests.
- Development period 2024-10 → 2026-04, replication period 2026-04 → 2026-10.
- Day-clustered errors; Benjamini–Hochberg q = 0.10.

| Result | Count |
|---|---:|
| Behaviours significant before costs | 0 |
| Behaviours significant after costs (all negative) | 21 |
| Positive, replicated leads | 0 |

The p-value distribution is roughly uniform: 12 below 0.05, where 9 are expected by chance. The best development results reversed sign in replication; for example, the failed Asian-range break on AUDUSD went from +0.24 to −0.31 ATR.

### 1.2 Entries too late
Price move over the 6 bars before entry, and its share of the total move:

| Rule | Pre-move (ATR) | Share of move |
|---|---:|---:|
| breakout | 2.16 | 0.51 |
| donchian | 2.02 | 0.49 |
| atr_breakout | 2.39 | 0.53 |
| ema_crossover | 2.15 | 0.46 |
| breakout_v2 | 2.53 | 0.52 |

### 1.3 Exits and stops
Gross and net expectancy, median across the 18 rules:

| Management | Gross | Net | Rules net > 0 |
|---|---:|---:|---:|
| 1 ATR stop, 1R target | −0.003 | −0.127 | 0 |
| 1.5 ATR stop, 2R | +0.025 | −0.061 | 1 |
| 2 ATR stop, 3R | +0.036 | −0.019 | 8 |
| 1.5 ATR stop, 24 h time exit | +0.059 | −0.024 | 6 |
| 1.5 ATR stop, 2-ATR trail | +0.048 | −0.035 | 5 |
| 1.5 ATR stop, 2R, break-even at 1R | +0.028 | −0.047 | 2 |

- Wider stops and longer holds help because a fixed cost becomes a smaller share of R.
- The break-even rule does not help.
- A higher win rate (1R targets) is the worst outcome.
- Volatility-adjusted sizing changes risk, not expectancy in R.

### 1.4 Costs and microstructure
Median round-trip cost (effective spread × 1.5 + commission) in H1 ATR:

| Group | Instruments | Cost (H1 ATR) |
|---|---|---|
| Cheapest | NAS100, GER40, BTCUSD | 0.02–0.03 |
| | USDJPY | 0.05 |
| | EURUSD, GBPUSD, US500 | 0.07 |
| | XAUUSD, NZDUSD, EURJPY | 0.12–0.14 |
| Costliest | ETHUSD, USDCHF | 0.19–0.29 |

Costs are 3–10× higher in the markets the bank trades most. Spread is approximated by floors, because the history rarely records it (section 3).

## 2. Breakout V2 (Phase 4)
Exploratory, on the spent H-M4 spans: `data/research/v8/breakout_v2.json`.

| Question | Finding |
|---|---|
| Positive periods | 2011–15 and 2018–20 strong; 2016, 2017 and 2023 negative; 2022 flat |
| Volatility | Edge in the low and mid vol-ratio terciles (+0.25 / +0.36R); high volatility +0.00R |
| Entry lateness | Median 2.3 ATR already moved; least-extended tercile +0.27R vs most-extended +0.11R |
| Stop placement | Tightest-stop tercile +0.01R; wider stops +0.28 / +0.32R |
| Exits | 2R rule +0.19R; 3R +0.25R; 24 h hold +0.34R; 72 h hold +0.63R; trail +0.24R; break-even +0.19R |
| Costs | Gross +0.26R; net +0.20R; 2× costs +0.08R |
| vs random | 82nd percentile of random entries (p95 +0.34R): **not distinguishable** |

**Interpretation:**
- The result is consistent with H4-trend drift plus luck.
- The 72 h finding suggests trend persistence rather than breakout timing. It was picked as the best of 8 exits, so it is biased.

**Confirmatory tests, pre-registered and hash-locked before the data exists on disk:**
- **H-B1:** the rule as-is.
- **H-B2:** a 72-hour hold.

Both run on the sealed presample (indices, crypto, FX crosses, XAGUSD; 2022-03 → 2024-08). Holm family `v8-confirm-2026-12`, 2 tests. Runner: `research/edge_v8_confirm.py`; smoke-tested, and the real run refuses until the presample is sealed.

**Power:** about 100 trades are expected, but about 350 are needed to detect +0.20R. A pass needs a large effect, and a fail is weak evidence.

## 3. Data (Phase 5)
Full detail: `data/research/v8/data_audit.json` (`research/v8_data_audit.py`); checks added to `signal_intel/data_quality.py`.

| Check | Result |
|---|---|
| Duplicates, out-of-order, impossible OHLC | 0 in every dataset |
| Misaligned timestamps (M1–H1) | 0 (H4/D1 follow the broker day by design) |
| M1→M15 and M15→H1 consistency | 0 datasets with > 1% mismatch |
| Abnormal jumps | Real events, e.g. gold 2008-09, 2013-04, 2026-03; flagged, not removed |
| Spread spikes | Almost all at the 20–23 UTC rollover (real widening) |
| Long gaps | Christmas / New Year and US index holidays (now classed "holiday") |
| Spread coverage | EURUSD / AUDUSD cache about 5%; FX H1 history 100% before 2017, about 4% after |
| Gold H1 pre-2016 | About 260 bars a year: really daily data. Gold H1 research must start in 2016 |
| Depth | M1 about 98–103 days; M15/H1 about 796 days (2024-08 →) for 13 of 16 symbols; FX majors and gold H1 deeper |

**Sources:**
- **MT5 (IC Markets) holds 2022–2026 history locally** behind `MaxBars=100000`. The acquisition and validation tool (`quant_labs/maintenance/m1_history_refresh.py`) and the sealing guard exist. They need one owner-approved weekend window with the engine stopped: see `docs/DATA_REFRESH_PLAN.md`.
- **cTrader Open API** (read-only link already authorised) can serve historical trendbars and tick bid/ask. It is the legitimate route to real spreads.
- Nothing was downloaded, and no missing spread or volume was filled.

## 4. Research engine and priorities (Phases 3 and 7)
**Pipeline, all components now committed** (`signal_intel/`, `research/edge_*`, `research/v8_*`):
1. **Observe:** the discovery screen, exploratory, with FDR.
2. **Hypothesis spec:** the mechanism, rules, data, comparator, power and pass criteria.
3. **Dedupe** against about 3,500 prior configurations.
4. **Pre-register:** a hash lock.
5. **Sealed data opened once per family.**
6. **Costs:** spread floors, commission, slippage and 2× stress.
7. **Holm within each confirmatory family.**
8. **Regime and subperiod robustness.**
9. **Verdicts recorded:** failures kept in the registry and the vault.
10. **Priority ranking.**

Exploratory and confirmatory work are separated by data: exploration uses spent spans; confirmation uses only sealed or forward data.

**Priorities** (`research/v8_priorities.py`):

| Rank | Direction | Total | Status |
|---|---|---:|---|
| D5 | Volatility forecasting for sizing, stops, sessions (robust: clustering +0.28..+0.84 on all 16 symbols, replicated). Risk control, **not** an edge | 30 | pursue |
| D1 | Data refresh window (presample, forward bars, deeper M1/M15) | 26 | pursue: enabler |
| D3 | Tick-level costs via cTrader | 21 | consider |
| D4 | Low-cost markets at longer horizons (NAS100, GER40, BTC) | 20 | consider |
| D2 | breakout_v2 confirmation (H-B1/H-B2) | 18 | consider; ready |
| D9 | Price-only intraday liquidity/session behaviours | 16 | deprioritise |
| D10 | Indicator-rule variants | 14 | stop |
| D6–D8 | Gold event volatility, gold vs yields/DXY, FX carry | 16–19 | blocked: no data |

## 5. Forward paper testing (Phase 8)
`publication/paper.py`:
- **Every eligible signal is recorded** from the bank log, idempotently.
- **Realistic fills and costs:** the bank's fills with spread, plus commission per trade.
- **Duplicates:** the same strategy, symbol and direction within 15 minutes is recorded but excluded from results.
- **Expired, unresolvable and missed entries** are counted, never given an R.
- **Tamper evidence:** a SHA-256 hash chain anchored on the legacy records (`publication.cli paper-verify`, shown on the Signal Desk).
- **Reports:** daily, weekly and monthly (`/api/publication/paper/report`, `publication.cli paper-report`), always separate from backtests.
- **Stages:** ORB V2 stays in PAPER_TESTING. Bollinger Reversion is EXPERIMENTAL and cannot re-enter as a candidate: its independent test is REJECTED and its target cannot meet the net R:R gate.

## 6. Signal engine (Phase 9)
- The score is now presented as a "setup checklist, not a probability". Each assessment carries the independent historical result of its score band (`publication/calibration.py`): for example, ≥ 80 scored −0.065R over 1,606 independent trades, and the thresholds are not supported (H-M3).
- Every signal message carries the strategy's actual evidence: its independent test and its paper record.
- Publication still requires a PRODUCTION strategy, so the score never qualifies a signal on its own. Zero signals is the current, correct output.

## 7. What it will take to find an edge
1. **Approve the data-refresh window**, a weekend with about 45–75 minutes of engine downtime. Then run H-B1/H-B2 once.
2. **Get real costs:** a cTrader tick/trendbar fetch for XAUUSD and NAS100, compared against MT5.
3. **Add non-price information** that has an economic rationale and reliable timestamps: a historical economic calendar, US yields / DXY, swap history. Until then, gold-macro, event and carry research is blocked.
4. **Research where costs are smallest relative to the move:** indices and BTC, and holds of hours to days.
5. **Keep the bank rules running only as live recorders.** Stop developing indicator variants.

**Honest expectation:** even with all of this, most hypotheses will fail. One validated strategy will need about 350+ independent trades and months of paper record before PRODUCTION.
