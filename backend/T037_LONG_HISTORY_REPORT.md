# T-037: long-history strategy research and the evidence-based alert gate

Date: 2026-12-12. Status: research complete; alert gate implemented, **off by default**.
Nothing was deployed, and no live setting or Telegram behaviour changed.

## Answer in one paragraph

The earlier reports (V6, T-033, the bank report) said the missing ingredient was data: two years
of MT5 history cannot detect a realistic edge. This round used much longer history: Yahoo daily
bars 2000–2026 for all 16 instruments, and Dukascopy hourly bid/ask candles 2012–2024 for EURUSD.
The protocol was pre-registered before any result was computed (`research/T037_PREREGISTRATION.md`,
commit `999bd47`). With longer data, **no strategy family shows a repeatable edge after costs.**
- The daily strategy families either failed the 2022–2026 test or were rejected earlier in the
  protocol.
- Every one of the 14 hourly bank strategies is negative on 12 years of EURUSD.
- The effects that worked in 2001–2011 (turn of month, IBS, RSI(2)) faded afterwards, as the
  literature on post-publication decay predicts.

The change that does raise the profitability of what subscribers receive is to **stop sending
signals from strategies without a verified forward edge**. That is the alert gate added here.

## 1. Data and costs

| Source | Coverage | Used for | Costs |
|---|---|---|---|
| Yahoo Finance daily (chart API) | 2000–2026, 16 instruments (FX spot, GC=F/SI=F futures for metals, cash indices, crypto) | Part B daily families | Fixed spread per instrument, about 2–3× raw-account spreads (FX in price units, others as % of price), plus the `research/simulate.py` commission table and financing |
| Dukascopy H1 bid **and** ask | EURUSD 2012-01 → 2024-08 | Part A (bank strategies) | Real ask–bid spread on every bar, commission, 0.5-spread stop slippage, financing |

- Financing is charged on both sides, flat per year: FX 1%, metals 2.5%, indices 4%, crypto 15%. This is pessimistic.
- Yahoo daily highs and lows were repaired where a bar's range exceeded 6× the 20-day median (a known
  FX artefact): 1–43 bars per instrument, but 136 for gold and 325 for silver (continuous-futures
  rolls). Results for metals carry that caveat.
- **Deviation from the pre-registration (disclosed):** Dukascopy throttled and then blocked bulk
  downloads after ~300 files. So the daily families ran on daily bars (a day touching both stop and
  target counts as a stop, which is pessimistic) instead of hourly execution. Part A covers EURUSD only.
- Costs on daily stops are 1–2% of a daily ATR (about 0.02–0.12R per trade including financing),
  against ~0.15R for the production M15 strategies.

## 2. Part B: pre-registered daily families (2012–2026 protocol)

Train 2012–2018, validation 2019–2021, test 2022–2026-11 (scored once). Expectancy is in R per
trade after costs.

| Family | Best train → chosen on validation | Test (once) | Verdict |
|---|---|---|---|
| B1 D1 Donchian trend (Turtle) | n=55/exit 20: train +0.17, validation +0.51 | **−0.09** (CI −0.33, +0.23), n=343 | Failed on test |
| B2 D1 EMA50/200 trend | trail 4 ATR: +0.04 / +0.09 | **−0.17**, n=123 | Failed on test |
| B3 D1 RSI(2) pullback | all four configs negative on train | – | Rejected on train |
| B4 Turn of month (indices, metals) | all four negative on train | – | Rejected on train |
| B6 D1 IBS reversion (indices, metals) | x=0.15: +0.014 / +0.027 | +0.018 (CI −0.045, +0.080); ×2 costs −0.001 | Failed (zero after costs) |

Holm-adjusted p-values for the test scorings: 0.9–1.0.

**Supplementary check on 2001–2011.** This data was never used for any choice. It can't change a
verdict; it shows whether an effect is stable across eras:

| Family | 2001–2011 | 2012–2018 | 2019–2021 | 2022–2026 |
|---|---|---|---|---|
| Turn of month (2 before, exit day 3) | **+0.11** (CI +0.01, +0.21) | −0.03 | +0.19 | – |
| IBS x=0.15 | **+0.055** (CI +0.02, +0.09) | +0.01 | +0.03 | +0.02 |
| RSI(2) T=5 | **+0.057** (CI +0.01, +0.10) | −0.03 | +0.06 | – |
| Donchian 55/20 | +0.04 | +0.17 | +0.51 | −0.09 |

The short-term reversal and calendar effects were real before 2012 and have largely gone since.
Trend following comes and goes by regime. None of these qualifies for subscriber alerts.

## 3. Part A: the bank's hourly strategies on 12 years of EURUSD

These are the same `strategy_bank.rules` decide() functions and `engine.confirm()` gates as live,
run unchanged on H1 bid/ask data from 2012-01 to 2024-08 (expectancy in R per trade):

| Strategy | n | E (95% CI) | Years + | With D1 SMA200 trend filter (A2) |
|---|---|---|---|---|
| Breakout | 886 | −0.045 (−0.13, +0.04) | 5/13 | +0.023 (n=469) |
| EMA Crossover | 894 | −0.058 | 5/13 | −0.092 |
| EMA Pullback | 1,980 | −0.088 (−0.14, −0.03) | 3/13 | −0.064 |
| RSI Divergence | 377 | −0.118 | 4/13 | −0.196 |
| MACD Momentum | 1,704 | −0.111 (−0.17, −0.05) | 1/13 | −0.042 |
| Bollinger Reversion | 345 | −0.040 | 6/13 | −0.078 |
| Donchian | 2,614 | −0.058 | 3/13 | −0.040 |
| Liquidity Sweep | 1,037 | −0.073 | 3/13 | −0.073 |
| Fair Value Gap | 278 | −0.130 | 3/13 | −0.112 |
| Order Block Retest | 269 | −0.037 | 5/13 | +0.057 (n=132) |
| Market Structure Break | 654 | −0.013 | 6/13 | +0.045 (n=313; ×2 costs +0.003) |
| Inside Bar Breakout | 2,156 | −0.143 (−0.20, −0.08) | 1/13 | −0.108 |
| ATR Breakout | 2,364 | −0.088 (−0.15, −0.03) | 2/13 | −0.008 |
| Ichimoku | 1,879 | −0.093 (−0.15, −0.03) | 2/13 | −0.063 |

- Every strategy is negative on its own.
- The D1-trend filter improved 10 of 14, by about 0.03–0.08R, but none becomes reliably positive.
- Bollinger reversion, the best candidate in V6, is −0.04R over 12 years of EURUSD.
- This is one instrument only. The other 15 hourly histories could not be downloaded.

## 4. What was implemented: evidence-based alert gate (`backend/alert_gate.py`)

- **Switch:** `TRADEDEN_ALERT_GATE=evidence`. The default is `off`, which keeps today's behaviour exactly.
- **What it does when on:** a signal reaches Telegram only if its strategy's **own recorded forward
  results** (never a backtest) meet the existing promotion criteria (`strategy_bank.qualification`):
  at least 60 resolved signals, expectancy at least +0.05R, profit factor at least 1.10.
  - Production strategies: read from `signal_outcomes.jsonl`, joined to live confirmations.
  - Bank strategies: read from the bank's signal store.
- **What doesn't change:** every strategy keeps scanning, confirming and resolving outcomes, so the
  record keeps growing. A strategy that earns the criteria starts alerting automatically, and one that
  loses them is muted again on the next refresh (10 minutes).
- **Auditability:** skipped alerts are recorded with the reason, e.g.
  `alert_gate: forward expectancy -0.235R below +0.05R`.
- **Fails closed:** if the store can't be read in evidence mode, nothing is alerted.
- **Wiring:** `telegram_notifier.TelegramNotifier._consider` (production) and
  `strategy_bank.rules.alerting` (bank).
- **Tests:** `tests/test_alert_gate.py` (9) and `tests/test_long_history.py` (14).
- **Full suite:** 626 tests run, with 1 failure (`test_reports…test_weekly_pdf_is_attached`). That
  test fails the same way without these changes.

**Expected effect on today's live record** (Signal Audit 2026-10-19, Strategy Lab):
- trendline_v5 (−21.8R over 93 signals), trend_momentum (0 targets) and smc would be muted.
- support_resistance (26 resolved, +0.65R) would be muted until it has 60 resolved signals with
  E ≥ +0.05R.
- Subscribers would stop receiving the signals that produced the −27R in that audit.
- With the current strategies the honest expectation is **few or no alerts** until something earns
  its record. That is the point: an alert should mean evidence.

**Prerequisite:** the authoritative outcome resolver must be enabled
(`TRADEDEN_SIGNAL_OUTCOMES_ENABLED`, T-032), or production strategies never build a record.

## 5. Recommendations (each needs CEO approval)

1. Enable the resolver, then set `TRADEDEN_ALERT_GATE=evidence` and restart the engine.
   Roll back by removing the flag.
2. Tell subscribers the service now alerts only on strategies with a verified forward record.
3. Raise the bank worker's D1 history from 60 bars (`strategy_bank/worker.py` `COUNTS`) before
   registering any daily strategy that needs a 200-day average.
4. Stop adding indicator-rule strategies on these 16 instruments in the hope of finding an edge.
   About 200 configurations across V6, T-033 and T-037 found none. A future edge more plausibly
   needs data TRADEden doesn't use today: positioning (COT), carry from historical swap tables,
   cross-asset or macro signals, or futures volume for VWAP.
5. If research continues, get licensed long tick or M1 data for all instruments. Dukascopy's free
   feed couldn't be bulk-downloaded from this environment.

## Reproduce

```
TRADEDEN_LONG_HISTORY_DIR=<dir> python -m research.t037 families-d1   # Part B (daily)
TRADEDEN_LONG_HISTORY_DIR=<dir> python -m research.t037 bank          # Part A (needs <SYMBOL>.npz H1)
```

- Daily npz files: `research.long_history.build_yahoo(json_path, symbol)`.
- Hourly npz files: `build(raw_dir, symbol)` from Dukascopy monthly BID/ASK H1 files.
- Raw downloads and results are kept outside the repository.
