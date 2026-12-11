# TradeDen strategy audit, December 2026: does anything earn the right to publish?

Date: 2026-12-11. Live trading remains disabled. The publication worker is off (`TRADEDEN_PUBLICATION_ENABLED` unset). No production alerts were enabled. Reporting schedules are unchanged. No historical record was removed. No strategy was promoted.

## 1. What was run
Four pre-registered, hash-locked hypotheses were each run once. The specs are in `backend/signal_intel/hypotheses/`, the verdicts in the registry (`python -m signal_intel.research_cli status`), and the notes in the vault (EXP-006, EXP-007).

| Id | Question | Data | Verdict |
|---|---|---|---|
| H-M1 | Does paper-testing `bollinger_reversion` hold on unused H1 history? | FX majors 2011-01 → 2024-08, gold 2021-01 → 2024-08 | **REJECTED**: −0.079R, n 1,446, block CI [−0.132, −0.024]; negative on every symbol and in every FX subperiod |
| H-M2 | Do instrument and session filters chosen on development data improve the live forward record? | Live bank signals 2026-10-19 → 2026-12-11 | **REJECTED**: filtered −0.059R vs unfiltered −0.058R (n 163 / 1,720) |
| H-M4 | Do 12 other bank H1 rules hold out of sample? | Same independent spans | **REJECTED**: 0 of 12 pass; 7 have a CI entirely below zero |
| H-M3 | Do the quality-score thresholds (reject < 60, publish ≥ 80) separate outcomes? | 74,746 independent trades | **NOT SUPPORTED**: +0.021R (p 0.13) and +0.010R (p 0.41); every band is negative |

- **Runners:** `backend/research/edge_phase4.py` and `edge_phase5.py`.
- **Simulation:** `signal_intel/h1sim.py`, which agrees 99.7–100% with `research/simulate.py`. It uses the bank gates, live spread floors, commission, financing and a 2× cost stress.
- **Multiple testing:** Holm within each family.

## 2. The two paper-testing strategies
**`bollinger_reversion`**

| Source | Result |
|---|---|
| Baseline, all periods | +0.032R (n 774); 2× costs −0.024R |
| Independent | −0.079R; at 2× costs −0.125R; no better than random entries with the same geometry (39th percentile) |
| Live forward | −0.03R (n 18, wins 9) |

It cannot pass the publication gate in any case: its target is about 0.8R against a 1.5 net R:R floor. **Recommendation:** return it to EXPERIMENTAL (owner decision).

**`orb_v2`**

| Source | Result |
|---|---|
| Baseline, all periods | +0.052R (n 525) |
| Baseline, development / test | +0.053R / +0.048R |
| Baseline, 2× costs | +0.020R |
| Live | 3 of 3 losses |

There is no independent M15 index history, so it cannot be validated out of sample yet. Its positive baseline is not statistically significant: the CI includes zero and it fails Holm. **Recommendation:** keep it in PAPER_TESTING as the only candidate, and obtain independent M15 index data.

## 3. Strongest current leads
None is validated.

| Strategy | Evidence | Status |
|---|---|---|
| breakout_v2 | Independent +0.204R (n 311, CI [+0.01, +0.39]), positive at 2× costs; but baseline test −0.44R (n 138), latest subperiod −0.05R, fails Holm | Further research: one fresh pre-registered test on USDCAD/USDSEK H1 or the sealed 2022–24 presample |
| orb_v2 | Baseline dev and test both positive, small | Paper testing; needs independent data |
| london_breakout | Baseline dev −0.024R / test +0.083R; forward +0.054R (n 174) | Research; needs independent M15 data |
| ict_sweep_fvg | Dev +0.10R / test +0.007R (n 48) | Too few trades |

## 4. Abandon
Each of these has a significantly negative independent result, or is negative in three or more samples: `bollinger_reversion` (as a publishing strategy), `ema_pullback`, `rsi_divergence`, `liquidity_sweep`, `order_block_retest`, `ichimoku`, `trend_pullback_v2`, `momentum_v2`, `breakout`, `donchian`, `atr_breakout`, `inside_bar_breakout`, `macd_momentum`, `ema_crossover`. The live leaderboard (`/api/publication/leaderboard`) lists the current verdict for every strategy.

## 5. Why strategies fail
- **Costs.** Most H1 rules are between −0.02R and −0.10R before stress. Doubling costs subtracts another 0.06–0.08R. Many sit near break-even gross and are negative net.
- **No persistence.** Results flip sign between subperiods. Positive in-sample slices (instruments, sessions) do not carry forward (H-M2).
- **Regime gating does not rescue them** (H-R1, 2026-12-03). The regime tables in `phase5-*.json` are descriptive only.
- **The score is not an edge.** It ranks trades slightly (higher scores are less negative), but no band is profitable. Its hard vetoes isolate the worst trades: vetoed trades −0.18R against −0.07R for the rest. That result is descriptive, not pre-registered.

## 6. What was built
- **`publication/paper.py`:** the paper signal record.
  - Records every Strategy Bank signal of a PAPER_TESTING or VALIDATION strategy, with entry, SL, TP, risk, spread, commission, timestamps, score, vetoes and the gate verdict as it stood then (no look-ahead).
  - Appends the outcome after commission once resolved.
  - Idempotent, so a sync at any time is complete. It never touches the Telegram outbox and never trades.
  - Engine thread when `TRADEDEN_PAPER_RECORDER_ENABLED=1` (set in `.env`; active after the next engine restart). Also `python -m publication.cli paper-sync`.
  - First sync: 23 signals since 2026-10-19 (20 bollinger_reversion, 3 orb_v2), 21 resolved, **0 gate-passing**.
- **`publication/leaderboard.py`:** one row per strategy with:
  - historical development / test / 2× costs, profit factor, drawdown and sample size;
  - the independent out-of-sample result;
  - the live forward record after commission;
  - the paper record and stage;
  - a conservative "evidence floor" (the worst of its samples) and a verdict: CANDIDATE / RESEARCH / WEAK / ABANDON.

  Available at `/api/publication/leaderboard` and `python -m publication.cli leaderboard`, and on the Signal Desk page.
- **Stage rules (`publication/stages.py`):**
  - VALIDATION and PRODUCTION now also require that the strategy's independent out-of-sample test was not rejected.
  - The paper forward record used for promotion counts only gate-passing paper signals: the ones members would have received.

## 7. What stops production today
- Not one strategy has a positive, statistically supported, out-of-sample expectancy after costs.
- The paper record contains no gate-passing signal yet.
- The score's thresholds are not evidence-based. Publishing a signal because it scores ≥ 80 would not be justified.

## 8. Path to the private channel
1. Owner: return `bollinger_reversion` to EXPERIMENTAL; keep `orb_v2` in paper testing.
2. Restart the engine so the paper recorder runs continuously. This is optional, because the record backfills.
3. Obtain independent history for the untestable strategies: M15 indices for orb_v2 and opening_range_breakout, and M15 FX/gold for london_breakout.
4. Pre-register one fresh test of breakout_v2 on data not yet used.
5. A strategy reaches VALIDATION only with ≥ 30 gate-passing paper signals with positive expectancy, plus a non-rejected independent test. It reaches PRODUCTION only with ≥ 60, at least +0.05R, PF ≥ 1.10, a Monte Carlo 10R-drawdown probability below 0.2, and owner approval.
6. Only then: production Telegram destination, test message, and admin approval (already built, and kept in dry_run).

At the current rate, a strategy with a real edge would take months of paper record to qualify. Publishing nothing until then is the intended behaviour.
