# TradeDen production readiness, 21 December 2026

**Verdict: not ready for full production activation.**
- The publishing pipeline is complete and was tested end to end, including real Telegram delivery.
- No strategy has earned PRODUCTION, so TradeDen will correctly publish nothing to the community.
- No community destination is configured yet.
- Real-money execution stays disabled. I placed no orders and changed no execution setting.

No strategy was promoted. No promotion requirement was relaxed. No research result was rerun, edited or reinterpreted. All figures below come from the stored records: the governance run of 20 December, the paper record, the Quant Labs store, the research registry, and `docs/TRADEDEN_STRATEGY_AUDIT_2026-12.md`.

## 1. What was completed

| Area | Result |
|---|---|
| System audit | Engine, workers, MT5 feed, paper recorder, governance, reports, both Telegram paths and the research record were inspected. |
| Strategy review | All 35 registered bank strategies, 17 Quant Labs models and the gold scalper were classified (section 3). |
| Pipeline repairs | Three defects were fixed and one promotion requirement was added (section 2). |
| End-to-end test | The new `python -m publication.e2e_check` drives the real worker in a sandbox. Dry run: 23/23 checks. Real delivery: 24/24 checks (section 4). |
| Test suite | Before the changes: 1,047 pass. After all repairs, including the exit-plan fix: 1,055 pass (2 skipped). |
| Engine | Restarted at 09:52 EAT so the repairs are live: 11 workers running, `execution_enabled: false`. |

## 2. What was repaired

1. **A resolved bank signal could be republished after an engine restart.**
   - *Cause:* the Strategy Bank appends a new line for a signal when its outcome resolves. The publisher's "already seen" set lived only in memory, so after a restart (the engine restarts daily) that line looked like a new candidate. Once the 12-hour duplicate window had passed, the gate would approve it, and a closed signal would be published again.
   - *Fix:* `Pipeline.consider` is now idempotent per candidate. It checks the decision log and the signal store, so a candidate is decided at most once.
   - *Proof:* a new unit test, and the e2e checks `resolved_bank_record_not_republished` and `duplicate_line_ignored`.
2. **A community message could be posted twice.**
   - *Cause:* the channel outbox retried every error marked retryable. That included read timeouts and HTTP 5xx, where Telegram may already have posted the message. (The operator notifier was fixed for this on 14 December; the community outbox was not.)
   - *Fix:* only a certain non-delivery is retried: no connection made, or HTTP 429. An uncertain outcome is recorded `unknown` and never resent automatically. An administrator resolves it with the existing `resolve_unknown`.
   - *Proof:* new tests for HTTP 500, read timeout and connection refused.
3. **Test messages were not distinguishable from signals.**
   - *Fix:* in test mode, every message now starts with `[TEST DELIVERY - not a trading signal, do not trade]`. The stored text is unchanged.
4. **Regime robustness was listed as a requirement but never checked.**
   - *Gap:* the code tested robustness over time (forward thirds) only.
   - *Paper record:* each paper signal now records its market regime at confirmation (`market_regime.tag`).
   - *PRODUCTION requirement:* at least 2 regimes, each with at least 15 forward signals, and no measured regime with expectancy ≤ 0.
   - *Governance:* PRODUCTION is revoked if a measured regime turns negative.
   - This only tightens the gate. A governance dry run after the change still gives 0 promotions, 20 rejected and 15 held.

5. **Published exits did not match the validated exits** (fixed later the same day).
   - *Cause:* every bank strategy is validated on one take profit, one stop and its own time exit, and the paper record that promotion uses measures exactly that. The publisher instead invented a TP1 at 1R, closed half there, moved the stop to entry and used a 48-hour cap. On top of that, it deducted the spread a second time, although the fills already sit on the executable side (ask/bid).
   - *Effect:* a promoted strategy's community record would not have been the record that qualified it.
   - *Fix:*
     - A published signal now carries exactly the strategy's targets (100% at the take profit; the stop never moves).
     - The strategy's `time_exit_at` is used for the time exit; 48 h applies only when a strategy has none.
     - Only the commission is deducted, as in the paper record.
     - Partial exits remain only for a strategy that itself defines 2–3 targets; none does today.
   - *Proof:* new tests for the single target, the time exit and parity with the paper record. The e2e check confirms a published result of +2.993R, equal to the paper basis (bank R minus commission).
   - *Remaining difference:* when one bar touches both the stop and the target, the tracker assumes the stop first. The bank resolves this from M1 data when available. The tracker can therefore only be more conservative, never better.

**Files changed:**
- `publication/service.py`, `telegram_channel.py`, `paper.py`, `stages.py`, `governance.py`, `signals.py`, `tracking.py`, `performance.py`
- `publication/e2e_check.py` (new)
- `tests/test_publication.py`, `tests/test_publication_governance.py`

### Promotion requirements now enforced for PRODUCTION
`publication/stages.py`; all must pass, none can be waived:
- **Sample:** ≥ 60 resolved gate-passing paper signals.
- **Profitability:** expectancy ≥ +0.05R after spread and commission; profit factor ≥ 1.10.
- **Drawdown:** paper drawdown ≤ 8R; Monte Carlo P(10R drawdown in 100 signals) < 20%.
- **Statistics:** one-sided p < 0.05.
- **Stability:** ≥ 2 of 3 chronological thirds positive; the last 20 signals positive (no deterioration).
- **Regime robustness:** as in repair 4 above (new).
- **Prior validation:** evidence tier VALIDATED, including Holm-adjusted significance, 2× costs and walk-forward; a PASSING independent out-of-sample test.
- **Owner holds:** not held by the owner.

## 3. Strategy review

**Approved for production: none.** No strategy has a positive, statistically supported, out-of-sample expectancy after costs. The V8 programme found no edge: 0 of 180 price-only behaviours were significant, and bank signals show no directional drift.

| Status | Strategies | Evidence |
|---|---|---|
| **Paper testing (retain)** | `orb_v2` | Baseline dev +0.053R / test +0.048R (n 525), not significant. 9 paper signals since 27 Nov, **0 gate-passing**. No independent M15 index data exists to validate it. |
| **Research lead (retain, needs fresh data)** | `breakout_v2` | Independent +0.204R (n 311) but baseline test −0.44R; fails Holm. H-B1/H-B2 are pre-registered and wait for the sealed presample (owner approval of the data window). |
| | `london_breakout` | Dev −0.024R / test +0.083R; needs independent M15 data. |
| | `ict_sweep_fvg` | Too few trades (48 / 12). |
| | `support_resistance_v3` | Shadow research version only; never alerted. |
| **Experimental (retain, no case for promotion)** | `divergence_v2`, `fair_value_gap`, `ict_fvg_continuation`, `ict_judas`, `ict_mss`, `ict_ote`, `ict_silver_bullet`, `ict_sweep_reversal`, `market_structure_break`, `opening_range_breakout`, `crypto_trend_v2`, `vwap_reversion` (no evaluation yet) | Development and/or test expectancy ≤ 0 after costs (governance 20 Dec). |
| **Experimental, owner hold** | `bollinger_reversion` | H-M1 REJECTED, −0.079R n 1,446. Its ~0.8R target can never pass the 1.5 net R:R gate. |
| **Recommend retiring (suspend)** | `breakout`, `macd_momentum`, `momentum_v2`, `order_block_retest` | Listed "abandon" in the 11 Dec audit: significantly negative independently, or negative in ≥ 3 samples. Still EXPERIMENTAL, so they cannot publish or paper-track. Suspending them is an owner decision: `python -m publication.cli suspend <name> "<reason>"`. |
| **Retired (SUSPENDED)** | `atr_breakout`, `donchian`, `ema_crossover`, `ema_pullback`, `ichimoku`, `ict_ob_reversal`, `inside_bar_breakout`, `liquidity_sweep`, `rsi_divergence`, `smc`, `support_resistance`, `trend_momentum`, `trend_pullback_v2`, `trendline_v5` | Negative independent or historical evidence, e.g. `trend_pullback_v2` −0.074R n 3,039 independent; `trendline_v5` −0.23R n 8,076. |
| **Quant Labs (EXPERIMENTAL)** | `index_trend_day`, `crypto_trend_breakout` (operator-chat alerts on) | Forward record far too small: `index_trend_day` 2 resolved (+0.60R avg); `crypto_trend_breakout` 0 resolved with a result. |
| | 15 other models (scan only) | E.g. `compression_escape` −0.52R n 8, `hourly_shock_drift` −0.53R n 11, `index_turn_of_month` −0.47R n 6. |
| **Gold scalper** | `ctrader_scalper` | All research NO_EDGE. Demo forward experiment `fwd-xau-001` prepared; the owner activates it. |

## 4. Telegram delivery verification

| Item | Finding |
|---|---|
| Bot | Configured; token valid (`getMe` OK). Never logged or printed. |
| Operator chat (`TRADEDEN_TELEGRAM_CHAT_ID`) | Private chat, reachable. Receives daily/weekly reports (last daily sent 20 Dec, 23:00 EAT) and labelled Quant Labs EXPERIMENTAL paper alerts. |
| Community destination (`TRADEDEN_COMMUNITY_CHAT_ID`) | **Not configured.** Mode `auto` therefore resolves to `dry_run`. |
| Old unvalidated alert streams | `TRADEDEN_TELEGRAM_ALERTS_ENABLED=0` and `TRADEDEN_STRATEGY_BANK_TELEGRAM_ENABLED=0`. Both were turned off on 11 Dec at the owner's request (about 50 unvalidated messages a day). **Deliberately not re-enabled:** that would flood the channel with signals that failed validation. |
| Admin API | Admin endpoints refuse every call unless `TRADEDEN_ADMIN_TOKEN` is configured (fail closed). The CLI works. |
| Emergency stop | Off. `python -m publication.cli emergency-stop on` halts every community send. |

**End-to-end delivery test:** `python -m publication.e2e_check --send`, 21 Dec 2026 ~09:51 EAT, 24/24 checks passed. Result: `backend/data/ops/e2e/`.
- **Scope:** the real worker, scorer, gate, outbox, Telegram API, tracker and restart recovery, run in a sandbox data directory. The live stages and records were not touched.
- **Messages:** the operator chat received three test-labelled, off-market messages. This run predates repair 5. After repair 5, a second live run (10:41 EAT, 25/25 checks) delivered the single-target format: the signal (one take profit, stop not moved, time exit) and the outcome (take profit hit — signal closed, +2.99R, equal to the paper-record basis).
  - The signal.
  - The TP1 update.
  - The TP2 update with the result, +1.97R after costs.
- **Gate decisions:**
  - High-quality candidate (score 97): published.
  - Duplicate line: ignored.
  - Second signal from the same strategy on the same day: rejected.
  - Poor-quality candidate: rejected.
  - Candidate from a non-PRODUCTION strategy: rejected.
- **Message content:** every required field was present: instrument, direction, entry zone, stop loss, TP1/TP2, risk/reward (gross and after costs), strategy, timeframe, reason, invalidation, validity, risk warning.
- **Restart and crash recovery:**
  - The cursor persisted across a restart.
  - A message interrupted mid-send became `unknown` and was not resent.
  - A bank outcome line arriving after the restart was not republished.
  - A second restart produced no new events or messages.
- **Execution:** no broker or execution module was loaded.

## 5. Other verification

**Tracking.** TP hits, stop loss, breakeven after TP1, pending-entry expiry, cancellation when TP1 is reached without entry, and time expiry at 48 h are each unit-tested. TP1 → TP2 was also exercised live in the e2e run.

**Storage and recovery.** Every store is append-only JSONL.
- **Paper record:** hash-chained. `paper-verify` reports ok: 58 records (14 chained, 44 legacy anchored).
- **Outbox:** each message has an idempotency key.
- **Stage history:** append-only.
- **Engine:** the MT5 reattach and watchdog recovery from 14 Dec are unchanged.

**Limits.** At most 2 community signals a day and 1 per strategy, with:
- a 60-minute platform cooldown and a 4-hour symbol cooldown;
- duplicates and correlated exposure blocked;
- daily (−2R) and weekly (−5R) loss limits.

There is no minimum: a day with nothing qualifying publishes nothing, and no summary is sent either.

**Monitoring.** `/api/system/status`, `python -m ops.monitor`, `data/ops/system_status.json`; publication state via `python -m publication.cli publication-status`.

## 6. Outstanding issues

1. **No PRODUCTION strategy.** This is the binding constraint and correct behaviour. The paper record needs ≥ 60 gate-passing signals; orb_v2 has 0.
2. **No community channel.** The owner needs to:
   - create it;
   - add the bot as an administrator with post rights;
   - set `TRADEDEN_COMMUNITY_CHAT_ID`;
   - run `python -m publication.cli telegram-verify --send-test`.

   Publication arms itself only after this, and only once a strategy is PRODUCTION.
3. ~~The exit plan differs from the evidence.~~ Fixed: repair 5 in section 2.
4. **News risk is not measured.** No economic-calendar feed is connected, and every score lists it as NOT MEASURED. High-impact events can be entered by hand in `data/publication/news_blackouts.json`.
5. **The engine does not run continuously.** Some daily governance reports are missing. A hosted deployment is needed for continuous scanning.
6. **cTrader market data still needs the owner's OAuth sign-in.** Until then, system status shows DEGRADED.
7. **Quant Labs alerts bypass the publication gate.** Two EXPERIMENTAL models send labelled paper alerts to the operator chat under the 23 Oct approval. They never reach the community, and keeping them is an owner decision.
8. **The legacy operator-alert notifier still retries uncertain sends.** `telegram_notifier.TelegramNotifier.deliver` retries HTTP 5xx, so the duplicate risk repaired in the community outbox remains there. The path is off today (`TRADEDEN_TELEGRAM_ALERTS_ENABLED=0`). Apply the same rule before ever re-enabling it.
9. ~~Nothing is committed.~~ Committed on 28 December 2026.

## 7. Remaining requirements before full production activation
1. At least one strategy passes every PRODUCTION requirement in section 2 through autonomous governance (nightly at 22:30 EAT). This cannot be forced.
2. ~~Resolve the exit-plan mismatch.~~ Done (section 2, repair 5).
3. The community channel is configured and verified (outstanding issue 2).
4. Configure the admin API so administrators can use the API to cancel signals, resolve `unknown` deliveries and toggle the emergency stop.
5. Continuous hosting, for the scanning hours.
6. Connect a news calendar, or maintain the blackout file.
