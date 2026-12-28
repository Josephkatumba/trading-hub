# TradeDen edge research, Phase 3: first pre-registered tests on unused data (2026-12-03)

**Bottom line: both hypotheses are REJECTED. There is still no edge.**

- **H-G1, gold H1 momentum:** the one lead earlier programmes kept finding does not survive outside
  2024–2026.
  - On 44 months of gold that no momentum rule had touched (2021-01 → 2024-08), the existing
    `macd_momentum` rule loses **−0.216R per trade** (weekly-block 95% CI −0.341 to −0.093, n 458).
  - It is negative in every year, and **worse than 98.6% of random portfolios** with the same monthly
    timing and long/short mix.
  - Longs and shorts both lose although gold rose over the period, so the rule's timing hurts. This is
    not bad luck with drift.
- **H-R1, regime-gated breakouts:** taking four breakout rules only in their "design" regimes does not
  improve them on 13.7 years of FX H1. Gated minus ungated is between −0.021 and +0.027R, with Holm-adjusted p ≥ 0.35.
  Every rule loses after costs, gated or not (−0.04 to −0.14R).
- **Simulator:** a new H1-bar simulator was built for these tests and checked against
  `research/simulate.py`. It agrees on 99.7–100% of outcomes, with mean R within 0.009.

Holm across the pre-registered family `phase3-2026-12` (5 tests): smallest adjusted p 0.35. The
registry recorded exactly the 5 configurations that were declared.

## Measured change against the frozen baseline

Nothing changes in the baseline: these tests used independent periods, not the baseline periods.
What changes is the knowledge base:

| Claim before Phase 3 | After |
|---|---|
| "Gold momentum is a lead" (EDv1; baseline XAUUSD macd +0.24R dev / +0.29R viewed holdout) | **Closed.** −0.216R on 2021–2024; the earlier positive was period-specific |
| Regime gating could improve breakout strategies (Signal Intelligence plan, component 1) | **Not supported** on FX 2011–2024; the BREAKOUT label largely restates the breakout trigger (about 85% of `breakout` signals already carry it) |

## Results

### H-G1 (XAUUSD H1 2021-01-01 → 2024-08-31, 1 configuration)

| | |
|---|---|
| Trades | 458 (10.4/month) |
| Win rate · average win · average loss | 27.5% · +1.99R · −1.05R |
| Expectancy | **−0.216R** [−0.341, −0.093] |
| Profit factor · max drawdown · longest losing streak · annual Sharpe | 0.72 · 114.7R · 15 · −2.66 |
| 2× costs | −0.306R |
| By year | 2021 −0.208, 2022 −0.214, 2023 −0.188, 2024 −0.276 |
| LONG / SHORT | −0.282R (234) / −0.146R (224) |
| Random comparator (1,000 portfolios) | mean −0.064R, 5th–95th percentile [−0.181, +0.044]; the rule sits at the 1.4th percentile |
| Peer check (reported only) | EURUSD −0.107, GBPUSD −0.095, USDJPY +0.035, USDCHF −0.098 |

### H-R1 (EURUSD, GBPUSD, USDJPY, USDCHF H1 2011-01-01 → 2024-08-31, 4 configurations)

| Rule | Ungated (n) | Gated (n) | Gated − ungated [CI] | Holm p | Gated 2× |
|---|---|---|---|---:|---:|
| breakout | −0.050 (3,580) | −0.071 (3,140) | −0.021 [−0.043, +0.001] | 1.0 | −0.123 |
| donchian | −0.045 (11,263) | −0.052 (7,119) | −0.007 [−0.033, +0.020] | 1.0 | −0.106 |
| atr_breakout | −0.064 (10,037) | −0.044 (5,499) | +0.020 [−0.009, +0.048] | 0.35 | −0.107 |
| inside_bar_breakout | −0.142 (9,462) | −0.115 (4,478) | +0.027 [−0.011, +0.064] | 0.35 | −0.190 |

### Simulator check (`research/edge_h1check.py`, already-viewed 2024–2026 data, mechanics only)

| Symbol | Trades | Outcome agreement | Mean R, H1 sim | Mean R, `simulate.py` |
|---|---:|---:|---:|---:|
| XAUUSD | 310 | 99.7% | 0.219 | 0.229 |
| EURUSD | 309 | 100% | −0.058 | −0.058 |
| GBPUSD | 337 | 99.7% | −0.177 | −0.169 |

## Procedure (as pre-registered)

1. Unit tests for the simulator, including causality: signals and regime labels are identical with and
   without future bars.
2. Cross-check against `research/simulate.py`.
3. A smoke run of every code path on 2024-09 → 2024-11 (already-used data) with a throw-away registry,
   printing trade counts only.
4. **One** real run: `python -m research.edge_phase3` (102 s). The registry checked both spec hashes at
   start; verdicts were recorded with the result file and the configuration count.

## Files

| File | What |
|---|---|
| `backend/signal_intel/h1sim.py` | H1 simulator (fills, costs, gates, one position), signal generation through `strategy_bank.rules`, H1→H4 resampling, drift-matched random comparator, paired weekly-block bootstrap |
| `backend/research/edge_h1check.py` | simulator cross-check |
| `backend/research/edge_phase3.py` | the pre-registered runner (+ `--smoke`) |
| `backend/tests/test_signal_intel_h1sim.py` | 15 tests |
| Data (new) | `data/research/signal_intel/phase3-2026-12-03.json`, `h1sim_check-2026-12-03.json`; registry events appended |
| Obsidian | EXP-003, EXP-004, generated hypothesis notes, registry, failed experiments, observations, regime discoveries, XAUUSD, prior research, decisions, index |

No existing source file was modified.

## Tests

New: 15 simulator tests. Phase 1 and 2 tests (39) still pass. Full backend suite (minus the slow
`RealStoreEquivalence` class): 897 run, 13 failures, 0 errors. All 13 are the `test_market_data` subtests
that already failed on a clean HEAD; nothing new.

## Limitations

- H1 bars only: a bar touching both levels counts as a stop. The cross-check puts this bias at about 0.01R.
- Financing uses today's swap specification for 2011–2024 trades (an approximation; it applies equally to comparators).
- H4 context for the regime labels is resampled on UTC 4-hour buckets, not broker-time H4.
- These periods are now spent for these rule families. Re-testing variants on them would be data mining.

## What this means for the project

Across Phase 1–3 and every earlier programme, nothing tested on independent data has shown positive
expectancy after costs. The remaining untested ground is narrow:
- cross-market ideas (H-X1, H-X2), which need the bar-cache refresh;
- genuinely prospective forward tests on live data.

**Recommendation:** do not integrate regime gating or gold momentum into production alerts. Phase 4
(conditional edges on XAUUSD/BTCUSD) should start only after the data refresh, because without it
every BTC test would reuse data that has already been viewed.
