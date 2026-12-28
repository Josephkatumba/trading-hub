# QUANT research section

Mathematical and statistical research inside TradeDen. It is read-only for the rest of the platform: no QUANT
result feeds signals, publication, position size or orders. Plan and audit: [QUANT_RESEARCH_PLAN.md](QUANT_RESEARCH_PLAN.md).

## Where things are

| Part | Location |
|---|---|
| Models, statistics, protocol, registry, API | `backend/quant_research/` |
| Locked experiment specifications | `backend/quant_research/specs/QX-*.json` |
| Registry, runs, diagnostics (git-ignored data) | `backend/data/research/quant/` |
| Interface | `src/app/pages/quant.mjs`, `src/app/quantModel.mjs`, `src/app/quantCharts.mjs`, `src/app/quant.css` |
| Tests | `backend/tests/test_quant_research.py`, `tests/quantModel.test.mjs`, `tests/browser/quant.spec.mjs` |

The engine loads the API at start, so restart it after updating. The API answers only GET requests from the local owner.

## Commands (run in `backend/`)

    python -m quant_research.cli status
    python -m quant_research.cli register QX-ID       lock a specification, before running it
    python -m quant_research.cli run QX-ID            run once and record
    python -m quant_research.cli verify all           recompute and compare with the record
    python -m quant_research.cli confirm QX-ID        forward test, after 60 new days
    python -m quant_research.cli diagnostics          refresh the laboratory views after new bars arrive

## Models

Each card in the interface is generated from the model's own module, next to the code it describes. It lists
equations, variables, assumptions, parameters, estimation, data, limitations and interpretation.

| Model | Core equation |
|---|---|
| EWMA | σ²ₜ = λσ²ₜ₋₁ + (1 − λ)r²ₜ, λ = 0.94; forecasts day t+1 |
| GARCH(1,1) | σ²ₜ = ω + αε²ₜ₋₁ + βσ²ₜ₋₁, quasi-maximum likelihood, robust errors |
| Realised variance | sum of squared 15-minute returns; Parkinson range as an alternative |
| Beta-Binomial | posterior Beta(κp₀ + k, κ(1 − p₀) + n − k) |
| Normal-Inverse-Gamma | posterior of a strategy's mean R, sceptical prior |
| Markov chain | p̂ᵢⱼ = (nᵢⱼ + δ) / Σₖ(nᵢₖ + δ) |
| Gaussian HMM | Baum-Welch estimation, forward-filtered probabilities |
| Volatility scaling | exposure = target ÷ forecast volatility, capped, after costs |

## How a status is decided

Daily loss difference against every baseline, purged walk-forward, one-sided Diebold-Mariano test, Holm correction.
The gates are in the docstring of `protocol.py`, which the interface shows unchanged.

- **Rejected**: not significantly better than the hardest baseline.
- **Inconclusive**: too little data, or significant but unstable.
- **Experimental**: passes every historical gate.
- **Validated**: also confirmed on at least 60 days dated after registration. Not a trading approval.

An experiment takes the best status that at least half of its adequate instruments support, so one passing
instrument never makes an experiment Experimental. Read the instrument results.

## Results of 2026-12-28

| Experiment | Status | Instruments passing |
|---|---|---|
| QX-VOL-1 EWMA vs constant and rolling | Inconclusive | 2 of 16: BTCUSD, EURUSD |
| QX-VOL-2 GARCH vs rolling and EWMA | Inconclusive | 1 of 16: US500 (see below) |
| QX-VOL-3 GARCH, two decades | Rejected | 0 of 5 |
| QX-VOL-4 Volatility-scaled exposure after costs | Rejected | 0 of 16 |
| QX-BAY-1 Up-day probability | Rejected | 0 of 16 |
| QX-BAY-2 Large-move probability | Inconclusive | 1 of 16: US500 |
| QX-REG-1 Two-regime HMM density | Rejected | 0 of 16 |
| QX-REG-2 Markov volatility states | Experimental | 9 of 16 |

Nothing is validated. The one consistent finding is that the size of a day's range persists. That is a forecast of
volatility, not of direction, and it is not a trading edge.

### Known weakness of QX-VOL-2

Its baselines omit a constant variance, which GARCH contains as a special case. On 100 simulated series of pure noise,
GARCH beat its registered baselines significantly in 24 and passed every gate in 19; requiring it to beat a constant too leaves 10
of the 24. The US500 pass does not beat a constant (p = 0.061), so it is not evidence of volatility dynamics. The specification and result are locked and stay as
recorded; the interface shows this caution beside them. A future GARCH experiment must include the constant.
QX-VOL-3 omits it too, but was rejected anyway. On the same noise the other models passed at most 1 time in 100
(the HMM was checked on 24 series only).

## Limits

- Cached bars end in mid-October 2026. Diagnostics show the last day of data and are not live.
- The later period (April to October 2026) was viewed by earlier studies, so it is a consistency check only.
- Holm correction is per experiment. The dashboard also shows what survives a correction over all tests.
- Two years of daily data estimate GARCH imprecisely; USDCAD has too little history to test.
- Volatility scaling includes spread and commission but not financing.
- The number of HMM regimes is fixed at two in the experiment.

## Not built

Statistical Research, Time-Series, Portfolio and Risk, and Monte Carlo laboratories have no view; some of their
mathematics exists as tested utilities. Derivatives and Options cannot run because the platform has no option data.
Trend states in the Market Regime laboratory are also not built.

## Adding an experiment

1. Add or reuse a generator in `experiments.py`; it may only use information known the day before.
2. Write a specification with every simpler model that the new model contains as a baseline.
3. Check the false-positive rate on simulated noise. `register`, then `run` once.
