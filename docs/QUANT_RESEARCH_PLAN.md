# QUANT research section: audit, architecture and plan

Written 2026-12-28, before implementation. Usage and mathematics: `docs/QUANT_RESEARCH.md`.

## 1. Audit: what exists and is reused

| Need | Existing component | Decision |
|---|---|---|
| Bars, 16 instruments, M15/H1/H4/D1 | `research/history.py`, cache `data/research/bars` (D1 2023-08 to 2026-10, M15 2024-08 to 2026-10) | Reuse, read-only |
| Long daily history (gold 1998+, FX majors) | `data/research/v3/bars/*_D1.csv.gz` | Reuse, read-only |
| Periods, purge/embargo, walk-forward folds | `signal_intel/validation.py` | Reuse `FOLDS`, `EMBARGO_SECONDS`, `purged_train_window`, `holm` |
| Pre-registration, spec hash, append-only events | `signal_intel/registry.py` | Subclass; separate store |
| Has this been tested before? | `signal_intel/dedupe.py` | Reuse at registration |
| Sealed datasets | `signal_intel/sealed.py` | Never opened by QUANT |
| Trading costs | `research/simulate.COMMISSION_PRICE`, bar spreads | Reuse |
| Rule-based regimes | `market_regime.py`, `signal_quality/regime.py` | Unchanged; QUANT adds statistical regimes beside them |
| Descriptive volatility study | `research/v8_volatility.py` | Cited as prior work, not repeated |
| Interface | `src/app/` terminal, `ui.mjs` kit, theme tokens | Extend with one page |

Missing before this work: any GARCH, EWMA-forecast, HMM, Markov-chain or Bayesian model; forecast
losses and forecast-comparison tests; HAC inference; a registry for models that are not trades.

`quant_labs/` (model competition) and `quant_live/` (live paper runtime) already exist with similar
names. The new package is `backend/quant_research/` and touches neither.

## 2. Architecture

```
backend/quant_research/
  special.py     incomplete gamma/beta, t, chi-square, beta quantiles
  stats.py       OLS + HAC, Diebold-Mariano, stationary bootstrap, Ljung-Box, ARCH-LM, Jarque-Bera
  optimize.py    Nelder-Mead
  data.py        read-only loaders, returns, realised variance, fingerprints
  models/        ewma, garch, realised, bayes, markov, hmm; each exports a model CARD
  labs.py        the eight laboratories and the honest status of every capability
  protocol.py    folds, gates, per-instrument status
  experiments.py forecast generators (one per experiment)
  specs/*.json   hash-locked experiment specifications
  registry.py    QuantRegistry(signal_intel Registry)
  runner.py      run, verify, confirm
  diagnostics.py current-state fits for the laboratory views
  cli.py, api.py command line; read-only HTTP
```

Results: `<data>/research/quant/` (`experiments.jsonl`, `runs/`, `diagnostics.json`), outside git.

## 3. Research rules

* A spec is hash-locked before its first run. A changed idea needs a new id.
* Parameters are estimated only on data ending 5 days before each test fold. Forecasts for day t use
  data up to t-1.
* A candidate must beat **every** listed baseline (the p-value used is the largest of them).
* Instruments are judged separately, with Holm correction across instruments.
* Status per instrument:
  * `INCONCLUSIVE`: too few out-of-sample observations, or significant but failing stability,
    robustness, cost or replication gates;
  * `REJECTED`: enough data, and no significant improvement over the baselines;
  * `EXPERIMENTAL`: every historical gate passed; independent confirmation is still missing;
  * `VALIDATED`: additionally confirmed on at least 60 observations dated after registration.
* The cached history was already viewed by earlier programmes, so no historical run can reach
  `VALIDATED`. This keeps the existing platform rule that validation needs forward evidence.
* `VALIDATED` describes a statistical claim. It is never a trading approval, and nothing here is
  connected to signals, publication or execution.

## 4. Stages

1. Audit (this document). 2. Architecture. 3. Core mathematics with unit tests. 4. Volatility,
Probability and Regime laboratories. 5. Interface. 6. Full regression and browser checks.

The Statistical, Time-Series, Portfolio, Derivatives and Monte Carlo laboratories are listed with
their status and data requirements, and are not presented as working.
