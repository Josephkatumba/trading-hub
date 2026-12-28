# TRADEDEN V8 — review of the four live engine strategies, 1 December 2026

**Bottom line: none of the four live strategies has a demonstrated edge, and none of the improvements
tested here produced one out-of-sample.** The live trendline (trendline-first-v5.1) is significantly
negative after costs in every period, session, setup family and live record. Support & Resistance
(sr-levels-v2) is negative in the replay but positive in its small live record (+0.20R, t = 1.1, not
significant). Trend / Momentum and SMC have too few trades to judge, and their live records are poor.

One change is kept, as a **SHADOW research version only**: `sr-levels-v3` (S&R v2 limited to bounce
setups, with no entries 00:00–07:00 UTC). It improved results in development, holdout and the live
record, but it was chosen after looking at the data and does not pass the pre-registered rule. It is
implemented and tested, and its replay matches the filtered v2 signals exactly, but it is **not yet
registered** in the engine. Registering it is a one-line owner decision (section 6); once registered,
the engine records a clean forward sample. It is not an edge, it never alerts and it never trades.
Nothing live was changed.

Reproduce: `cd backend && python -m research.v8_live_review` (≈30 s, writes
`data/research/v8_live_review.json`). The v3 replay check is `python -m research.v8_sr_v3_replay`.

---

## 1. Data and method

| | |
|---|---|
| Replay signals | `data/research/signals/<strategy>.jsonl`: production code replayed bar by bar on closed M15 bars (`research/replay.py`), with the production `apply_plan` and executable-R:R qualification. The V7 audit confirmed the current code reproduces them exactly. 16 instruments. |
| Simulation | `research/simulate.py`: spread on the correct side, IC-Raw commission, 0.5-spread stop slippage, gap fills, financing, M1 tie-break. One position per strategy and symbol. R is net of costs unless labelled *gross*. |
| Periods | Development 2024-10-15 → 2026-04-01 (6 quarterly folds). Holdout 2026-04-01 → 2026-10-12. **Caveat:** earlier programmes (V6, T-033, T-036, V7) already looked at the holdout for these strategies' baselines and for other overlays. The variants here were never evaluated on it, but it is not a virgin hold-out. |
| Live forward record | `data/signal_outcomes.jsonl`: every live confirmed signal resolved to stop or target (R before commission). Records after 2026-10-19 come after the end of the cached bar history, so **no replay or selection has ever used them**. |
| Live observation stream | `setup_observations.jsonl` (7.1 GB) and `market_outcomes.jsonl` (3.1 GB), streamed in 64 byte-range chunks and never loaded whole. 1,240,610 setup snapshots were joined to their 15m / 1h / 4h / 24h outcomes (66 unmatched). Used as a secondary, gross lens. |
| Sessions (UTC, entry bar) | Asia 00–07, London 07–12, London/NY 12–16, New York 16–21, Rollover/late 21–24. |

**Pre-registered (in `research/v8_live_review.py` before the run).** There were three variant families per
strategy, each chosen walk-forward. Before each fold, the member with the best trailing 6-month expectancy
(≥ 30 trades) was picked, and only fold results were scored:

- **E, exit geometry:** production plan, 1.0R target, 1.5R target, plan with an 8 h or 24 h time stop, or a 1R trailing stop with no target.
- **F, setup family:** all families, or one family alone.
- **I, instrument selection:** only instruments with a positive trailing-6-month expectancy on at least 10 trades.

These were new. Earlier ledgers had already tested H4 alignment, London/NY hours, rollover, score ≥ 80,
the stop floor and the target cap on these strategies, all rejected (`data/research/ledger.jsonl`).

**A variant becomes a shadow candidate only if all of these hold:**
1. Development out-of-sample expectancy is above 0 and above the baseline.
2. Holdout expectancy is above 0, on at least 30 trades.
3. Development out-of-sample expectancy is still above 0 at 2× costs.
4. There are at least 100 out-of-sample development trades.

**Multiple testing.** There were 12 candidate tests (4 strategies × 3 families; the trend strategy has
one setup family, so 11 were evaluable). Holm-adjusted one-sided bootstrap p-values on pooled
out-of-sample trades: **every one is 1.000**. Add the 6 fixed exit variants per strategy shown for
transparency, plus about 200 earlier ledger entries on overlapping data, and any single positive cell
below should be read as noise unless forward data confirms it.

**Result of the rule: no variant passed.**

---

## 2. Trendline — `trendline_v5` / trendline-first-v5.1 (LIVE)

### Baseline (replay, net of costs)

| Period | Trades | Win % | Avg R | 95% CI | PF | Max DD (R) |
|---|---:|---:|---:|---|---:|---:|
| All | 9,166 | 24.1 | **−0.225** | [−0.263, −0.188] | 0.74 | 2,065 |
| Development | 6,665 | 24.4 | −0.205 | [−0.250, −0.162] | 0.76 | 1,371 |
| Holdout | 2,501 | 23.4 | −0.280 | [−0.347, −0.207] | 0.69 | 703 |

- **Folds:** 0 of 7 positive (−0.13 to −0.28R in every quarter).
- **Costs:** gross −0.030R, net −0.225R, 2× costs −0.423R. Costs average **0.195R per trade**. The median spread is only 0.016R, but the tail of tight-stop trades carries large cost.
- **Geometry:** the average planned R:R is 3.37, but the average maximum favourable excursion is only 1.40R. Targets are rarely reached.
- **Fade (diagnostic):** reversing every signal gives dev −0.045R and holdout −0.054R. The rule has essentially no directional information, so there is nothing to invert. It loses its costs.
- **Spread/risk quintiles:** no quintile is gross-positive in both periods (gross ranges from −0.17 to +0.05R). Filtering by cost cannot rescue it.
- **Sessions (dev / holdout):**

  | Session | Development | Holdout |
  |---|---:|---:|
  | Asia | −0.16 | −0.15 |
  | London | −0.09 | −0.26 |
  | London/NY | −0.16 | −0.21 |
  | New York | −0.33 | −0.48 |
  | Late | −0.34 | −0.31 |

  Every session is negative in both periods.
- **Setup families:** BREAK −0.21 / −0.20 and REVERSAL −0.20 / −0.30. **Direction:** LONG −0.23 / −0.37 and SHORT −0.18 / −0.21. Every split is negative.
- **Instruments:** see `by_symbol` in the JSON. No instrument is reliably positive across both periods.

### Changes tried (out-of-sample)

| Variant | Development OOS | Holdout | Verdict |
|---|---|---|---|
| Fixed 1.0R target | −0.168 (n 7,765) | −0.173 (n 2,954) | worse than zero |
| Fixed 1.5R target | −0.182 | −0.197 | worse than zero |
| Time stop 8 h / 24 h | −0.217 / −0.206 | −0.269 / −0.286 | no help |
| 1R trailing stop | −0.183 | −0.210 | no help |
| **E walk-forward** | −0.180 (n 7,485) | −0.173 | rejected |
| **F family walk-forward** | −0.232 | −0.298 | rejected |
| **I instrument walk-forward** | −0.208 (n 1,782) | −0.035 (n 157) | rejected |

### Live record

- **Confirmed signals:** 319, avg **−0.110R**, PF 0.86, 22% wins.
- **After 2026-10-19 (never seen by any replay):** 291 trades, −0.098R.
- **Observation stream:** confirmed v5.1 setups moved −0.09R after 1 h, −0.45R after 4 h and −0.09R after 24 h (gross, n ≈ 600–690).

### Verdict: **NO EDGE (significantly negative)**

The rule is close to random before costs and clearly negative after them. No exit, family or instrument
selection changed that out-of-sample. This repeats the 2026-11-26 evaluation's finding with a different
method. **Recommendation, for your decision:** stop presenting trendline confirmations as trade alerts,
or redesign the detection itself, since exits and filters are not enough. Nothing was switched off here.

---

## 3. Support & Resistance — `support_resistance` / sr-levels-v2 (LIVE)

### Baseline (replay, net)

| Period | Trades | Win % | Avg R | 95% CI | PF | Max DD (R) |
|---|---:|---:|---:|---|---:|---:|
| All | 697 | 29.7 | **−0.130** | [−0.250, −0.016] | 0.83 | 92 |
| Development | 522 | 28.2 | −0.160 | [−0.297, −0.015] | 0.79 | 87 |
| Holdout | 175 | 34.3 | −0.042 | [−0.252, +0.183] | 0.94 | 31 |

- **Folds:** 2 of 7 positive.
- **Costs:** gross −0.045R, 2× costs −0.253R, average cost 0.086R per trade.
- **Geometry:** average planned R:R 2.55; average MFE 1.25R.
- **Fade (diagnostic):** dev +0.004R, holdout −0.081R. No information.
- **Setup family:** SR_BOUNCE is −0.080 (dev, n 404) and **+0.051** (holdout, n 129). SR_BREAK_RETEST is **−0.433** (dev, n 118) and **−0.302** (holdout, n 46). Break-retest is negative in both periods.
- **Sessions (dev / holdout):**

  | Session | Development | Holdout |
  |---|---:|---:|
  | Asia | **−0.471** (n 141) | **−0.382** (n 36) |
  | London | +0.015 | +0.029 |
  | London/NY | −0.079 | +0.120 |
  | New York | −0.085 | +0.071 |
  | Late | −0.015 | −0.384 (n 8) |

  Asia is negative in both periods.

### Changes tried (out-of-sample)

| Variant | Development OOS | Holdout | Verdict |
|---|---|---|---|
| Fixed 1.0R target | −0.139 | −0.005 | no edge |
| Time stop 8 h | −0.136 | −0.021 | no edge |
| **E walk-forward** | −0.173 | −0.042 | rejected |
| **F family walk-forward** (picked SR_BOUNCE from fold 2 on) | −0.101 (n 428) | +0.051 (n 129) | rejected (dev < 0; 2× costs −0.23) |
| **I instrument walk-forward** | −0.196 (n 143) | −0.264 (n 25) | rejected |

**Post-hoc subset, labelled as such:** SR_BOUNCE only and no entries 00:00–07:00 UTC. Both filters
come from the breakdowns above, so the replay figures for it are **not out-of-sample**:

| | Trades | Avg R | t | 2× costs |
|---|---:|---:|---:|---:|
| Development | 287 | +0.085 | 0.87 | −0.088 |
| Holdout | 98 | +0.153 | 0.94 | +0.006 |

Folds: +0.41, +0.03, +0.25, −0.37, +0.21, −0.10, +0.15 (5 of 7 positive).

### Live record (independent of every replay)

- **sr-levels-v2 confirmed:** 82 signals, **+0.204R**, PF 1.33, 39% wins, t = 1.14 (76 of them after 2026-10-19: +0.265R).
- **Subset vs. the rest:** subset (bounce, not Asia) **+0.232R (n 47)**; the rest +0.167R (n 35). Same direction as the replay, but the difference is far inside the noise.
- **Observation stream:** confirmed v2 setups moved +0.28R after 1 h, +0.04R after 4 h and +0.14R after 24 h (gross).
- Live R excludes commission, and the replay holdout is −0.04R. The live/replay gap is unexplained and may be a 2026-Q4 regime or chance.

### Verdict: **NO DEMONSTRATED EDGE (not enough data to say more)**

The replay is significantly negative over the whole window. The live record is positive but not
significant. **Kept:** `sr-levels-v3` as a SHADOW version (section 6). It improves on v2 in all three
samples, but that improvement is not significant and the filters are post hoc, so the shadow forward
record is the real test. At about +0.1R and an SD of 1.6R, roughly 700 forward trades are needed to
detect it. At v3's rate (about 15 a month on 16 instruments) that is years, so expect an answer of
"inconclusive" for a long time.

---

## 4. Trend / Momentum — `trend_momentum` / tm-pullback-v2 (LIVE)

| Period | Trades | Avg R | 95% CI | PF |
|---|---:|---:|---|---:|
| All | 104 | −0.236 | [−0.478, +0.026] | 0.69 |
| Development | 76 | −0.267 | [−0.552, +0.028] | 0.65 |
| Holdout | 28 | −0.151 | [−0.659, +0.418] | 0.80 |

- **Folds:** 1 of 7 positive.
- **Costs:** gross −0.118R; 2× costs −0.324R.
- **Exits:** a 1.0R target gives dev −0.177 but holdout +0.174 (n 28). That is the kind of single-cell flip that multiple testing produces. The E walk-forward kept the plan in every development fold (−0.267) and picked the trailing stop for the holdout (−0.007). Rejected.
- **Instrument selection:** no instrument qualified (too few trades). The family split is not applicable (one family).
- **Live:** 12 resolved signals and **12 stops** (−1.00R). Eleven of them came between 2026-09-24 and 2026-10-05; there has been one since.
- **Known design conflict (V7):** `apply_plan` caps the measured-move target at the prior H1 swing, and qualification then rejects about 97% of the rule's own confirmations. The measured-move fix was tested in V7 (−0.069R) and rejected.

### Verdict: **NOT ENOUGH DATA, leaning negative**

There is no evidence of an edge. About 100 trades in two years cannot support any exit or filter choice. Nothing was kept.

---

## 5. SMC — `smc` / smc-confluence-v1 (LIVE)

| Period | Trades | Avg R | 95% CI | PF |
|---|---:|---:|---|---:|
| All | 184 | −0.036 | [−0.270, +0.202] | 0.95 |
| Development | 133 | +0.039 | [−0.218, +0.311] | 1.06 |
| Holdout | 51 | −0.232 | [−0.661, +0.261] | 0.72 |

- **Folds:** 3 of 7 positive (−0.72 to +0.85).
- **Costs:** gross +0.036R; 2× costs −0.117R.
- **Setup family:** BOS continuation is **+0.173** (dev, n 106) but **−0.354** (holdout, n 44). CHoCH sweep reversal is −0.487 (dev, n 27) and +0.531 (holdout, n 7). Both flip sign between periods.
- **F walk-forward (picked BOS continuation):** dev +0.086, holdout −0.354. **Rejected** (fails the holdout test).
- **E walk-forward:** −0.064 / −0.232. **I walk-forward:** no instrument qualified. Both rejected.
- **Live:** 12 resolved signals, **1 target**, −0.774R.

### Verdict: **NOT ENOUGH DATA, no evidence of edge**

The development-period positive did not survive the holdout or the live record. Nothing was kept.

---

## 6. What was added to the code

| File | What |
|---|---|
| `backend/research/v8_live_review.py` | The pre-registered review: baselines with breakdowns (instrument, session, family, direction), cost decomposition, fade diagnostic, spread/risk quintiles, the three walk-forward families, Holm adjustment, verdicts. |
| `backend/research/v8_sr_v3_replay.py` | Replays `sr-levels-v3` through the production replay and compares it with the filtered v2 signals. **Result: exact.** All 455 expected signals are emitted, with none missing and none extra, over 2024-10-15 → 2026-10-12. The first run found 5 extras. The cause was that `trade_planning.apply_plan` only builds executable plans (tick rounding, executable entry) for an allowlist of strategy ids, so v3 skipped it and passed the 1.5R gate on borderline cases. |
| `backend/trade_planning.py` | Adds `support_resistance_v3` to that allowlist, with v2's plan basis. No other strategy's planning changes. |
| `backend/strategies/support_resistance_v3.py` | `SupportResistanceV3ShadowStrategy` (`support_resistance_v3`, `sr-levels-v3`). It calls the live v2 rules unchanged, then blocks confirmation for SR_BREAK_RETEST and for entry bars opening 00:00–07:00 UTC (through the verified MT5 basis). It fails closed when the bar time cannot be verified. Filtered setups stay DEVELOPING with `strategy_evidence.v3_filter`. |
| `backend/tests/test_support_resistance_v3.py` | 16 tests. They cover: v3's executable plan is identical to v2's; v3 equals v2 for an allowed bounce; Asia and break-retest blocking; the 07:00 boundary; fail-closed time; no mutation; v3 running in SHADOW beside LIVE v2 without changing it; live registration unchanged. They also cover the review's statistics: PF, drawdown, Holm, walk-forward never scoring on its own training window, the fade's spread, and fixed targets. |

**Registration is not done; it is your decision.** I tried registering v3 enabled in SHADOW in
`strategies.build_default_registry()`. About 15 registry and golden tests encode "exactly these
strategies are registered" (registry counts, `describe()` lists, methodology-family coverage,
byte-identical scan records). Updating them is a deliberate change to the engine line-up, so I reverted
the registration. To start the forward record:

1. In `backend/strategies/__init__.py`, after the SMC line, add
   `registry.register(SupportResistanceV3ShadowStrategy(), enabled=True, mode=SHADOW)` and import it from `.support_resistance_v3`.
2. Set `SHADOW_EXPERIMENT = ["support_resistance_v3"]` in `backend/tests/golden_support.py`, add
   `("support_resistance_v3", "sr-levels-v3")` to the `describe()` list in `tests/test_live_strategies.py`,
   and update the other registry and golden expectations the suite then flags.
3. Restart the engine at a time you choose. SHADOW records are persisted for review only: never a Garden setup, never an alert, never a trade.

**Test suite.** `npm test`: 216/216 pass. `python -m unittest discover -s tests` with this change has
4 failing tests (13 subtests), all in `test_market_data` (fake-broker `info.point` / bar-field
assertions). **The same 4 tests also fail on a clean checkout of HEAD d6c8bf5**, so they predate this
work and none is new. Separately, `test_observation_index.RealStoreEquivalence` indexes the real 7 GB
store and did not finish in 15 minutes on this machine, so the comparison runs used discovery minus that one class.

**How to judge v3 later.** Compare forward `support_resistance_v3` outcomes with live `support_resistance`
over the same weeks. Promote only if, after at least 300 forward trades, v3 is positive with a 95% CI above
zero after commission and better than v2. Until then the verdict stays "inconclusive".

## 7. Caveats

1. The holdout had already been seen for these strategies (section 1). The live record after 2026-10-19 is the only sample nobody has selected on, and it is small.
2. Early cached bars record a spread of 0 (about 20% of development trades sit in the zero-spread quintile). Development costs are therefore understated, which makes the negative results conservative and any positive development figure optimistic.
3. The replay omits live gates that cannot be reproduced (quote freshness, tick age). Live R in `signal_outcomes` excludes commission.
4. Observations in the stream are autocorrelated (one setup is observed every scan), so their counts overstate the information. They are a direction check only.
5. With about 230 configurations tested on overlapping data across V6–V8, small positive cells are expected by chance.

## 8. Safety

No execution was enabled, no order placed, nothing on MT5 or broker accounts was touched, and the Telegram
configuration was not changed. The engine, watchdog and dashboard were not restarted or stopped. No live
strategy's rules or signals changed. The uncommitted forward reports under
`ctrader_scalper/forward/reports/` were not touched, and nothing was committed.
