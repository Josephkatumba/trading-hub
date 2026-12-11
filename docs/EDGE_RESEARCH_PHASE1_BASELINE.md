# TradeDen edge research, Phase 1: frozen baseline and data quality (2026-12-03)

**Bottom line.** The baseline reproduces every earlier verdict: **no strategy has an edge.** No live or
bank strategy is positive in development, in the (already viewed) holdout and at 2× costs at the same
time. The live forward record after 2026-10-19 is −0.17R (trendline, n 293), +0.18R (S&R, n 77, not
significant) and −0.05R (all bank strategies, n 1,437), commission-adjusted. Three data findings change
how the research should proceed:

1. **The search is far larger than "about 230 variants."** The Edge Discovery V1/V2/V3 ledgers add about
   3,000 more trials, and they already covered most of the requested families (volatility compression,
   failed breakouts, PDH/PDL sweeps, session opens, momentum, VWAP-proxy reversion, gold vs USD/real
   yields). The untested ground is mainly **cross-market relationships** and **conditional,
   per-instrument rules tested once on independent data.**
2. **Zero recorded spreads.** About 95% of M15 bars for EURUSD/AUDUSD and 61–74% of BTCUSD bars in
   several quarters record spread 0, so simulated spread costs are understated there. On the live
   strategies this does not flatter results (zero-spread trades are no better), but BTC work needs a
   spread floor first.
3. **More history exists than the plan assumed.** Earlier programmes left XAUUSD M15 from 2022-08-31
   and **XAUUSD M5 for 17 months** (2025-06-26 → 2026-11-23), XAUUSD H1 from 1998 and USD pairs H1 from 2010.
   The main 16-symbol cache still ends on 2026-10-19 and has M1 only from July/August 2026.

Plan: `docs/SIGNAL_INTELLIGENCE_PLAN.md`. Research notes: Obsidian `03 Trading & Markets/TradeDen Research/`.

## Reproduce

```
cd backend
python -m research.edge_baseline            # ~25 s; writes data/research/signal_intel/baseline-<date>.json
                                            # and data_quality-<date>.json, refuses to overwrite
python -m unittest tests.test_signal_intel_validation
```

## Files

| File | What |
|---|---|
| `backend/signal_intel/__init__.py` | package docstring: research only, never imported by the live engine |
| `backend/signal_intel/stats.py` | one metric definition: expectancy, win rate, average winner/loser, PF, max DD, longest losing streak, Sharpe (trade and annual), iid and weekly-block bootstrap CIs |
| `backend/signal_intel/validation.py` | periods (identical to `research/lab.py`), clean forward cut-off 2026-10-19 07:00 UTC, purged walk-forward with a 5-day embargo, Holm, Benjamini-Hochberg, sample-size calculator, causality assertion |
| `backend/signal_intel/data_quality.py` | read-only audit of the bar cache, the earlier CSV histories and the live stores (tail reads only for the 7 GB / 3 GB files) |
| `backend/research/edge_baseline.py` | the baseline driver (reuses `research/simulate.py` through `research.v8_live_review.simulate_symbol`, and the quality dataset) |
| `backend/tests/test_signal_intel_validation.py` | 19 tests |
| `backend/data/research/signal_intel/baseline-2026-12-03.json` | frozen baseline with provenance (git HEAD, dirty files, input fingerprints) |
| `backend/data/research/signal_intel/data_quality-2026-12-03.json`, `data_quality_extra-2026-12-03.json` | audits |

No existing file was modified. The driver imports the uncommitted `research/v8_live_review.py` (read-only).

## Parity with the existing pipeline

The engine figures equal the V8 review to the fourth decimal: trendline −0.2046 / −0.2799R, S&R −0.160 /
−0.0421R, TM −0.267 / −0.1506R, SMC +0.0393 / −0.2322R (development / holdout). A test also checks
the new metrics against `research/metrics.summarize`.

## Baseline (net of costs; CI = 95% weekly-block bootstrap)

### Live engine strategies, production replay

| Strategy | Dev n | Dev exp R | Dev CI | Holdout (viewed) | Folds + | 2× costs | Cost R/trade |
|---|---:|---:|---|---:|---|---:|---:|
| trendline_v5 | 6,665 | −0.205 | [−0.251, −0.153] | −0.280 (2,501) | 0/6 | −0.385 | 0.195 |
| support_resistance | 522 | −0.160 | [−0.314, −0.000] | −0.042 (175) | 2/6 | −0.287 | 0.086 |
| trend_momentum | 76 | −0.267 | [−0.562, +0.081] | −0.151 (28) | 1/6 | −0.356 | 0.118 |
| smc | 133 | +0.039 | [−0.221, +0.308] | −0.232 (51) | 2/6 | −0.034 | 0.072 |

### Live forward (after 2026-10-19, commission-adjusted)

| | n | Exp R | CI |
|---|---:|---:|---|
| trendline_v5 | 293 | −0.166 | [−0.457, +0.190] |
| support_resistance | 77 | +0.176 | [−0.346, +0.506] |
| smc | 11 | −0.767 | — |
| all bank strategies | 1,437 | −0.050 | [−0.177, +0.123] |

### Strategy Bank, historical

16 strategies; development expectancy ranges from +0.056R (ORB, also +0.042R at 2× costs, but −0.132R
in the holdout) down to −0.104R (EMA crossover). Full table: `baseline-2026-12-03.json` →
`bank_historical`, and the Obsidian note *Strategy Performance Records*.

### Priority instruments (development / viewed holdout)

- **XAUUSD:** trend and breakout rules are less negative than pooled; MACD momentum is +0.244R (n 201) / +0.291R (n 58).
  This repeats the Edge Discovery V1 "gold momentum lead". It is one cell among about 320, so it is a
  hypothesis to test on independent gold data, not a finding.
- **BTCUSD:** similar development pattern, but costs are understated; the bank's live forward on BTC is −0.51R (n 43).

## Data quality

| Item | Finding |
|---|---|
| Main cache M15/H1/H4 | 2024-08-14 → 2026-10-19 for 16 symbols (USDCAD from 2025-01-01); 0 duplicates, 0 impossible OHLC |
| M1 | about 100k bars: from 2026-07-08 (metals, indices), 07-13 (FX), **08-10 (BTC, ETH)** |
| Staleness | 45 days at the time of the audit |
| Zero spread | FX majors 93–95%; BTCUSD 61–74% in 4 quarters; XAUUSD 6–21% |
| Extra CSV histories | XAUUSD M15 2022-08 → 2026-11-23; XAUUSD M5 2025-06 → 2026-11-23; XAUUSD H1/D1 from 1998; EURUSD/GBPUSD/USDJPY/USDCHF H1 from 2010; ALFRED first prints; CFTC gold COT from 2017 |
| Live stores | all writing as of 2026-12-03 07:07 UTC |

**To refresh before drawing conclusions (owner decision):** all 16 symbols from 2026-10-19 to now,
deeper M1 (especially BTC/ETH), and a per-symbol spread floor (a research-side model, no download needed).

## Tests

- `tests/test_signal_intel_validation.py`: 19/19 pass. They cover hand-computed metrics, parity with
  `research.metrics`, deterministic bootstrap, block CI wider than iid for clustered outcomes, periods
  equal to `research.lab`, purge/embargo, walk-forward never scoring training data, Holm/BH, power, the
  causality assertion, gap classification and OHLC/duplicate detection, both CSV layouts, tail-only
  reads, never-overwrite, and the commission adjustment.
- Full backend suite (discovery minus the 15-minute `RealStoreEquivalence` class): 861 run, 13 failures,
  0 errors. All 13 failures are the `test_market_data` subtests (fake-broker `info.point`) that V8
  documented as failing on a clean checkout of HEAD d6c8bf5. No new failures. `npm test` was not run
  because no frontend file changed.

## Limitations

- The holdout has been viewed many times; the forward sample is about 6 weeks, so block CIs rest on 6–7 weeks.
- Bank historical outcomes come from the 2026-11-22 quality dataset (fingerprinted), not a fresh simulation.
- The annual Sharpe uses entry days with trades only, so it is optimistic.
- Nothing about the live engine, alerts, Telegram or execution was touched.
