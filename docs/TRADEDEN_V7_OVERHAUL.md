# TradeDen V7 overhaul: audit, signal publication pipeline and Telegram community (2026-12-11)

**Bottom line**

- **No TradeDen strategy has a demonstrated edge after costs.** None of the ~35 strategies qualifies
  for production, and this work does not change that. It does not claim otherwise.
- **The platform now knows when not to trade.** One gate decides what may be published:
  - a 0–100 quality score plus hard vetoes;
  - an evidence-gated strategy lifecycle;
  - at most 2 signals a day, with cooldowns, duplicate checks, correlated-exposure checks and loss limits;
  - partial-exit outcome tracking;
  - a community Telegram outbox.

  With today's evidence it publishes **nothing**, which is the correct result.
- **Two strategies move to internal paper testing** (no Telegram): `bollinger_reversion` and `orb_v2`.
  They are the only ones that pass the historical out-of-sample gate. Their paper record decides
  whether they may ever progress.
- **Telegram community distribution is built, tested and left in `dry_run`.** It covers:
  - invite links and revocation;
  - member approval and removal;
  - optional administrator approval of each signal;
  - retries, a delivery log and duplicate protection.

  Nothing is sent to any community until you approve a destination and the test results.
- **Live trading execution stays disabled.** The publication package cannot place orders, and a test
  enforces this.

Labels: **LIVE** = recorded live signal outcomes. **HISTORICAL** = simulated on MT5 history with
spread, commission, stop slippage and financing. All R figures are hypothetical signal results, not
executed trades.

---

## 1. Audit findings (Phase 1)

Reproduce the live numbers with `cd backend && python -m research.platform_audit`, which writes
`data/research/platform_audit.json`. The historical numbers come from `data/strategy_bank/intel.json`
(2026-11-26), `docs/STRATEGY_REVIEW_V8_2026-12-01.md` and `docs/EDGE_RESEARCH_PHASE3_RESULTS.md`.

### Architecture (as found)

| Layer | Where | Notes |
|---|---|---|
| Market data | MT5 (IC Markets demo) via `main.py`, `market_data.py` | bid bars and live quotes; timestamps normalised (`market_time.py`) |
| Live scanner | `strategies/` (trendline_v5, support_resistance, trend_momentum, smc) → `trade_planning` → `qualification` | confirmations → `setup_confirmations.jsonl` |
| Strategy bank | `strategy_bank/` (17 core + 8 ICT + 6 upgrades) | own store `strategy_bank/signals.jsonl`, quality model in shadow |
| Outcomes | `signal_outcomes.py` (scanner), bank worker (bank) | single stop/target, append-only |
| Telegram | `telegram_notifier.py`, `strategy_bank/telegram.py`, reports | private operator chat, **live** |
| Research | `research/`, `signal_intel/`, `backend/research/edge_v2`, `v3` | about 4,300 configurations tested so far, all NO_EDGE |

### Findings, by priority

| # | Priority | Finding | Evidence |
|---|---|---|---|
| 1 | **Critical** | **Signals are published far too often.** The private chat receives about 50 messages a day with no daily cap. | Production notifier: 796 messages over 34 days, median 24 a day, max 52. Bank notifier: 911 messages, median 29 a day, max 57. Scanner confirmations: median 13 a day, max 216, and 38 of 47 days were over 3. |
| 2 | **Critical** | **The live engine alerts on strategies with negative evidence.** | `trendline_v5`: 9,166 replayed trades at **−0.225R**, 95% CI [−0.263, −0.188], 0 of 7 folds positive (V8). Live: 423 resolved at −0.104R. It still produces most live confirmations. |
| 3 | High | The whole live record has no edge. | LIVE production: 791 resolved, 28.8% win rate, **−0.017R before commission**, CI [−0.14, +0.11]; about −0.067R after a 0.05R commission allowance. LIVE bank: 1,716 resolved, −0.037R, CI [−0.10, +0.03]. |
| 4 | High | **The same move is counted many times.** | 166 scanner confirmations repeated the same symbol and direction within 2 h. Strategy-bank alerts are "merged", but there was no cross-system correlation control (for example BTC with ETH, or EURUSD long with USDJPY short). |
| 5 | High | **Commission is missing from live qualification.** | Confirmation snapshots say `"cost_assumption": "No additional commission/slippage assumed"`. Executable R:R is therefore overstated, by the most on tight-stop trades, where earlier research found costs average 0.195R a trade for the trendline. |
| 6 | Medium | **TP1-style results risk double counting.** | Existing outcomes are single-target, so they are correct for what was alerted. But there was no model for partial exits, and no way to stop a "TP1 then stop" from reading as a win. |
| 7 | Medium | **No strategy lifecycle drives publication.** | Deployment status (LINKED, EXPERIMENTAL, RESEARCH) and evidence tiers existed but were advisory. Nothing stopped a SUSPENDED-tier strategy from alerting. |
| 8 | Medium | **No news-risk data.** | `macro.py` needs a paid Trading Economics key, which is not configured. `market_intel` says so explicitly. |
| 9 | Low | Monday D1 staleness, the crypto Friday gap and the live cache depth of about 200 bars (see the Quant Lab notes). | Known from earlier work. They affect the strategy logic, not the new gate. |

**Timestamps, spreads and execution assumptions.** Earlier audits already verified these
(`TIMESTAMP_AUDIT_REPORT.md`, the V7 participation audit and `research/simulate.py`):

- bid/ask sides are correct;
- spread is paid through fills;
- stop slippage is 0.5 spread;
- an ambiguous M1 bar counts as a stop.

The new tracker uses the same conventions. **Backtests are realistic about costs.** The live alert
path is not (finding 5).

### Strategy classification

The production status here is the seeded lifecycle stage (§2); tier = historical evidence tier.

| Class | Strategies |
|---|---|
| **Production** | **none** |
| **Paper testing** (internal, no Telegram) | `bollinger_reversion` (all periods +0.032R, n 774, test +0.077R), `orb_v2` (+0.052R, n 525, test +0.048R). Both CIs include zero. |
| **Experimental** (evaluated, no credible edge) | breakout, breakout_v2, crypto_trend_v2, divergence_v2, fair_value_gap, macd_momentum, london_breakout, opening_range_breakout, market_structure_break, order_block_retest, momentum_v2, ict_fvg_continuation, ict_judas, ict_mss, ict_ote, ict_silver_bullet, ict_sweep_fvg, ict_sweep_reversal |
| **Suspended / underperforming** (significantly negative) | **trendline_v5**, **support_resistance**, **trend_momentum** (live 13/13 losses), **smc** (live CI [−1.20, −0.38]), atr_breakout, donchian, ema_crossover, ema_pullback, ichimoku, ict_ob_reversal, inside_bar_breakout, liquidity_sweep, rsi_divergence, trend_pullback_v2 |
| **Duplicate / overlapping** | trendline bounce + break-retest (one engine); breakout / donchian / atr_breakout / inside_bar (same breakout trigger: about 85% carry the BREAKOUT regime label, Phase 3); ict_sweep_reversal / liquidity_sweep; the *_v2 upgrades vs. their v1 |
| **Deprecated** | trendline-first v3 / v4 (replaced by v5); vwap_reversion (unsupported, no evaluation) |

## 2. Strategies retained, improved, rejected and new (Phase 2)

**Research approach.** The families you listed (trend continuation, breakout-retest, liquidity
sweeps, structure shifts, S/R, supply/demand, volatility expansion, momentum, mean reversion,
sessions, multi-timeframe, regimes) were already tested in earlier pre-registered programmes. That
work covers about 4,300 configurations with walk-forward, holdout, doubled costs, Monte Carlo and
random-entry comparators:

- Edge Discovery V1/V2;
- V3 macro/COT;
- V6, V7 and V8;
- Phase 1–3 (2026-12-03).

Every family was NO_EDGE. The 2024-10 → 2026-10 holdout has been viewed for most of them. Running
more variants on the same data would be data-mining, which you asked me to avoid. So I did **not**
invent or re-optimise strategies in this pass. Instead:

- **Retained (unchanged code):** every strategy. Removing code would lose the forward record.
- **Improved:** none promoted. The prior candidate `sr-levels-v3` (V8, shadow, unregistered) stays a
  research version.
- **Rejected for publication (SUSPENDED):** the 14 listed above, including all four live-scanner
  strategies.
- **New:** no new trading rule. The new work is the selection, risk and distribution layer, which
  any future validated strategy will run through.
- **Moved to paper testing:** `bollinger_reversion` and `orb_v2`. Their forward paper record, under
  the exact publication policy, is the next independent evidence.

**Per-strategy entry, exit, no-trade conditions and failure modes** are documented in
`backend/research/STRATEGY_LIBRARY.md`, `docs/STRATEGY_INTELLIGENCE.md` and the V7/V8 reports. The
score's `regime` component and the regime-shift monitor flag now apply each strategy's design-regime
tags (`market_regime.STRATEGY_FAMILY`) at publication time.

## 3. Backtesting and out-of-sample results

No new backtests. The authoritative results are unchanged:

| Source | Method | Result |
|---|---|---|
| `intel.json` (2026-11-26) | 34 strategies × 16 instruments; development 2024-10 → 2026-04, untouched test 2026-04 → 2026-10; quarterly walk-forward; 2× costs; Holm-adjusted | 0 VALIDATED; 8 promising-but-unproven; 13 significantly negative |
| V8 review | live-scanner strategies, pre-registered walk-forward variant selection | no variant passed; all Holm p = 1.0 |
| Phase 3 | gold H1 momentum on unused 2021–24; regime-gated FX breakouts 2011–24 | both rejected |

## 4. Old vs new signal quality (LIVE strategy-bank record)

Run `python -m research.score_validation`, which writes `data/research/score_validation.json`. The
sample is 675 resolved live bank signals with causal features, 35 days. Outcomes are single-target R
with spread included. The score weights were set **before** this run and were **not** tuned to it.

| Policy / band | Signals | Avg R | 95% CI | Per day |
|---|---:|---:|---|---:|
| **Old: every signal alerted** | 675 | **−0.045** | [−0.148, +0.058] | ~19 |
| Score < 60 | 327 | **−0.128** | [−0.272, +0.016] | |
| Score 60–69 | 236 | +0.105 | [−0.077, +0.287] | |
| Score 70–79 | 101 | −0.029 | [−0.296, +0.238] | |
| Score 80+ (no veto) | 11 | −0.930 | [−1.07, −0.79] | |
| *Without the evidence component (no look-ahead from 2026-11-26 tiers):* | | | | |
| Score < 60 | 278 | **−0.204** | [−0.355, −0.053] | |
| Score 60–79 | 372 | about +0.11 | each band's CI includes 0 | |
| Score 80+ | 25 | −0.609 | [−1.00, −0.22] | |
| **New policy (80+, no veto, frequency gate replayed)** | 12 | −0.436 | [−1.09, +0.22] | 0.34 |

**What this shows, honestly:**

- **The score is a working reject filter.** Signals under 60 are clearly worse: −0.20R, CI below
  zero, without the evidence component. Removing them would have removed most of the live losses.
- **The 80+ band does not pick winners in this sample.** Its 25 signals fall on about 8 market days.
  On 25 Nov ten correlated USD-strength shorts lost together. The effective sample is a handful of
  independent observations, so it cannot validate or invalidate the threshold. It is reported as
  evidence against assuming high scores are profitable.
- **The 80 threshold is kept as pre-specified and is NOT validated.** Re-tuning it to this sample
  would overfit the only live test available. The paper-testing record is the test.
- **Volume falls from about 19 alerts a day to about 0.3.** In production, the stage gate would
  publish **zero**, because no strategy is PRODUCTION.

## 5. Signal scoring methodology

The code is in `backend/publication/scoring.py`. The scorer is `tdq-score-v1`. It is an additive,
transparent checklist over causal features (`signal_quality.features`), so every point can be traced.

| Component | Max | Basis |
|---|---:|---|
| Higher timeframe | 15 | H4 EMA50/200 and close vs EMA50 with the trade (10); D1 close vs EMA50 (5) |
| Market structure | 10 | last two confirmed H1 swing highs and lows agree with the trade |
| Entry zone | 10 | distance from H1 EMA20 in ATR: pullback 10 … chasing ≥ 2.5 ATR scores 0 |
| Level confluence | 10 | room to the nearest opposing H1 swing level in R; capped at 4 if the target is beyond it |
| Momentum | 10 | MACD with the trade and rising (5), DI (3), RSI not exhausted (2) |
| Volatility | 10 | ATR ratio vs its median (6); stop ≥ 1 ATR (4); stops < 0.5 ATR score 0 |
| Costs | 10 | (spread + commission) / risk: ≤ 5% scores 10 … > 25% is vetoed |
| Reward/risk | 10 | net R:R to TP2 after costs: ≥ 3 scores 10 … < 1.5 is vetoed |
| Regime | 5 | strategy in its design regime (3); regime trend with the trade (2) |
| Liquidity / session | 5 | London / overlap / NY for FX and indices, crypto 4; low tick activity −2 (ticks are broker activity, not volume) |
| Evidence | 5 | strategy evidence tier (0–3) + walk-forward quality model's expectation in similar conditions (0–2) |

- **Bands:** 90–100 Exceptional · 80–89 High quality · 70–79 Watchlist (recorded, never published) ·
  < 70 Reject.
- **Hard vetoes** reject the signal whatever its score:
  - levels missing or mis-ordered;
  - net R:R < 1.5;
  - costs > 25% of risk;
  - quote older than 300 s;
  - features unavailable;
  - a data-quality flag;
  - a news blackout.
- **Not measured, shown with every decision:**
  - news risk (no calendar feed; administrators can add events to
    `data/publication/news_blackouts.json`);
  - commission for instruments outside the broker cost table.
- **Correlated strategies count once.** Candidates for the same move in one batch (same symbol, or
  same correlation group, and direction) are merged: the highest score is kept and the rest are
  logged as merged.

## 6. Risk management improvements

The code is in `backend/publication/gate.py` and `config.py`. Counters are per scope (community and
paper).

| Control | Setting |
|---|---|
| Daily cap | at most 2 published per day (EAT); **no minimum**, and an empty day is reported as such |
| Per strategy | 1 per day |
| Platform cooldown | 60 min between signals |
| Symbol cooldown | 4 h |
| Duplicates / conflicts | no second signal while one is open on the symbol; same symbol and direction within 12 h is refused |
| Correlated exposure | one open signal per group and direction (metals, crypto, US/EU/Asia indices, oil); FX checked per currency leg (long EURUSD blocks short USDJPY) |
| Loss limits | stop for the day at −2R realised; for the week at −5R |
| Strategy limits | only PRODUCTION publishes; PAPER_TESTING / VALIDATION are paper-tracked; others never |
| Automatic suspension | `publication/monitor.py` suspends on rolling-30 expectancy < 0 (≥ 10 resolved) or drawdown > 8R; flags abnormal frequency, data-quality vetoes and regime shift |

**Lifecycle and outcome accounting** (`signals.py`, `tracking.py`):

- **States:** NEW → WAITING FOR ENTRY → ACTIVE → TP1 → TP2 → TP3, plus STOP LOSS, CANCELLED and
  EXPIRED. Invalid transitions raise an error. The store is append-only; updates reference the
  original signal id.
- **Exit plan:** 50/30/20% (or 50/50 with two targets). After TP1 the stop moves to entry.
- **Realised R** sums each fraction's R minus costs. TP1 followed by a stop on the remainder is
  recorded as +0.5R minus costs, not a win of 1R.
- **Conservative fills:**
  - a bar touching the stop and the target counts as a stop, flagged as ambiguous;
  - a pending entry fills at the worse edge of its zone;
  - an unfilled entry expires (8 bars);
  - a pending entry that reaches TP1 without filling is cancelled;
  - an open signal closes at market after 48 h.
- **Restart-safe:** the tracker never re-applies a bar after a restart.

**Strategy lifecycle and promotion** (`stages.py`):

- **Order:** RESEARCH → EXPERIMENTAL → PAPER_TESTING → VALIDATION → PRODUCTION, plus SUSPENDED.
- **Promotion is automatic only on evidence.** A daily governance run moves a strategy one step when every
  requirement passes; no requirement can be waived. `TRADEDEN_AUTONOMOUS_PROMOTION=0` turns this off.
  - **PAPER_TESTING:** ≥ 100 historical trades and ≥ 30 in the test period; development and test
    expectancy both > 0 after costs.
  - **VALIDATION:** also ≥ 30 resolved paper signals with expectancy > 0, drawdown ≤ 8R, and
    walk-forward ≥ 2/3 of folds positive.
  - **PRODUCTION:** evidence tier VALIDATED (includes Holm-adjusted significance and 2× costs);
    ≥ 60 paper signals with expectancy ≥ 0.05R and PF ≥ 1.10; Monte Carlo
    P(10R drawdown in 100 signals) < 20%; a passing independent out-of-sample test; no owner hold.
- **Demotion and suspension** are also automatic.
- **Audit trail:** history is append-only, with who, why and the evidence for each change.

## 7. Telegram setup

These steps are for you to do. Nothing has been sent or created.

1. **Create a dedicated community bot.** In Telegram, open @BotFather, send `/newbot` and copy the
   token. A separate bot keeps community `getUpdates` (join requests) away from the operator bot.
2. **Create a private channel**, for example "TradeDen Signals". Channels suit one-way signals; a
   private group also works if you want discussion.
3. **Add the bot to the channel as an administrator** with these rights: *Post messages*,
   *Invite users via link* and *Ban users* (for groups, *Ban users* is needed to remove members).
4. **Create a test destination** for test mode: a private test channel with the bot as admin, or
   your own chat with the bot.
5. **Add the settings to `backend/.env`** (never committed; template in `.env.example`):
   ```
   TRADEDEN_COMMUNITY_BOT_TOKEN=<token from BotFather>
   TRADEDEN_ADMIN_TOKEN=<a long random string>
   TRADEDEN_PUBLICATION_ENABLED=1
   TRADEDEN_COMMUNITY_TELEGRAM_MODE=dry_run
   TRADEDEN_COMMUNITY_MANUAL_APPROVAL=1
   ```
6. **Find the chat ids.** Post any message in each channel, then run:
   ```powershell
   cd backend; python -m publication.cli discover
   ```
   Set `TRADEDEN_COMMUNITY_TEST_CHAT_ID` and `TRADEDEN_COMMUNITY_CHAT_ID` (they look like `-100…`).
7. **Test.** Set `TRADEDEN_COMMUNITY_TELEGRAM_MODE=test`, then run
   `python -m publication.cli test`. The test chat should receive one message, and
   `data/publication/delivery_log.jsonl` should record it.
8. **Production.** Only after you have approved the destination and the test results, set both:
   ```
   TRADEDEN_COMMUNITY_TELEGRAM_MODE=production
   TRADEDEN_COMMUNITY_PRODUCTION_APPROVED=1
   ```
   Then restart the engine. Production mode is refused without the second flag.

**Delivery behaviour:**

- Every message has an idempotency key, so the same signal or update is never sent twice.
- A message is recorded as `sending` before the API call. If the process dies mid-send, the message
  becomes `unknown` and is **not** re-sent. You check the channel and resolve it with
  `POST /api/publication/telegram/resolve`.
- Network errors, 429 and 5xx responses retry with exponential backoff (6 attempts). Other errors
  fail immediately and are logged.
- Daily (22:00 EAT) and weekly (Friday) summaries include "no setup met the standard" days.

## 8. Managing the private community

Use the CLI from `backend/` or the matching admin API (header `X-TradeDen-Admin`).

| Task | CLI |
|---|---|
| One-person invite, valid 72 h | `python -m publication.cli invite "Alice" --hours 72 --limit 1` |
| Invite that needs your approval | `python -m publication.cli invite "Waitlist" --request` → `join-requests` → `member approve <user_id>` |
| Revoke a link | `python -m publication.cli revoke <invite_link>` |
| Remove a member (can rejoin with a new link) | `python -m publication.cli member remove <user_id>` |
| Ban a member | `python -m publication.cli member ban <user_id>` |
| Approve or reject a pending signal | `python -m publication.cli approvals` → `approve <id>` / `reject <id>` (15 min window; the gate is re-checked at approval) |
| Cancel a published signal (an update is sent) | `python -m publication.cli cancel <signal_id> "reason" --price <exit>` |

- **Admin actions are audited** in `data/publication/admin_audit.jsonl`.
- **Prefer single-use, expiring links.** Revoking a link does not remove people who already joined;
  use `member remove` for that.

## 9. Dashboard improvements

The new page is **Signal Desk** (`#/publication`, sidebar → Markets → Signal Desk; `src/app/pages/publication.mjs`):

- pipeline, Telegram mode, approval mode and execution-disabled banner;
- today's candidates, published (n/3), paper, watchlist and rejected counts;
- the strategy lifecycle table: stage, evidence tier, forward record, monitor flags and **what is
  still missing for the next stage**;
- **every decision**, with a drawer showing the 11 score components, hard vetoes, gate reasons and
  what was not measured;
- performance by stage (community vs paper, partial exits);
- open signals and pending approvals;
- the Telegram outbox, delivery log and invite links.

The API is `/api/publication/{overview, signals, decisions, performance, strategies, telegram}`, plus
admin POSTs. I checked the page in the browser against a scratch API holding a replay of the last 3
days of real bank signals: 168 candidates, 37 watchlist, 131 rejected, **0 published**.

## 10. Test results

- **New tests:** `backend/tests/test_publication.py` has 43 tests, all passing. They cover:
  - scoring components, bands and every veto, including news;
  - gate limits, cooldowns, duplicates, conflicts, correlated FX and groups, loss limits, and scope
    isolation;
  - lifecycle transitions and append-only storage;
  - partial-exit R: TP1 then breakeven is not a full win;
  - ambiguity, short exits at the ask, pending fill, expiry and cancel, time exit, and restart
    idempotency;
  - metrics and Monte Carlo;
  - promotion gates, seeding that never reaches production, and monitor
    auto-suspension;
  - Telegram: dry-run sends nothing, production needs the approval flag, test destination, duplicate
    keys, retry then success, final failure, crash-safe `unknown`, invites, revoke, members and audit;
  - end-to-end pipeline: paper vs community, manual approval and expiry, updates that reference the
    original, the "no signals" summary, the bank adapter;
  - admin endpoints refused without a token, all read endpoints, and **no order capability** in the
    package.
- **Full backend suite** (`python tests/run_suite.py`, isolated data dir): **984 tests, OK** (1 skipped), 227 s.
- **Frontend unit tests** (`npm test`): **222 passed**, 0 failed.

## 11. Remaining limitations

- **No validated edge.** The platform will publish nothing to the community until a strategy earns
  PRODUCTION. At the current paper-signal rate (well under 1 a day), the 60-signal production bar
  needs months.
- **The score thresholds are unvalidated.** The 80+ band was negative on a tiny, clustered live
  sample (§4).
- **No news calendar.** News risk is "not measured" unless you maintain `news_blackouts.json`.
- **The publication worker consumes strategy-bank candidates only.** The live-scanner strategies
  are all SUSPENDED, so I did not build a scanner adapter. Add one if a scanner strategy ever
  returns to paper testing.
- **The old private-chat notifiers are untouched and still live**, sending about 50 messages a day
  of unvalidated signals (finding 1). Turning them off is your decision: set
  `TRADEDEN_TELEGRAM_ALERTS_ENABLED=0` and `TRADEDEN_STRATEGY_BANK_TELEGRAM_ENABLED=0`, then
  restart.
- **Commission is still absent from the live scanner's qualification** (finding 5). The new gate
  includes it for bank candidates (IC Raw table).
- **The new endpoints and worker run only after an engine restart.** I did not restart the engine,
  because it runs the live scanner and Telegram.
- **Telegram joins:** `getUpdates` join requests need the dedicated bot. If the community bot is
  shared with the operator bot, the two compete for updates.

## 12. Steps to launch TradeDen V7

1. Review this report and the commits.
2. Decide on the old private-chat alerts (§11). I recommend turning them off.
3. Create the bot, channel and test destination, and fill `.env` (§7, steps 1–6). Keep `dry_run`.
4. Restart the engine with `TRADEDEN_PUBLICATION_ENABLED=1`. Open **Signal Desk** and confirm that
   decisions appear and nothing is published.
5. Switch to `test` and send a test message. Check the test chat and `delivery_log.jsonl`.
6. Let paper testing run. Review weekly with `python -m publication.cli stages`.
7. Only when a strategy passes every check for PRODUCTION, promote it with `--owner-approved`, approve
   the production destination, and set `TRADEDEN_COMMUNITY_TELEGRAM_MODE=production` and
   `TRADEDEN_COMMUNITY_PRODUCTION_APPROVED=1`.
8. Keep manual approval on for the first weeks.

## 13. Files

| File | Purpose |
|---|---|
| `backend/publication/` | config, store, scoring, gate, signals, tracking, performance, stages, monitor, telegram_channel, service, api, cli |
| `backend/research/platform_audit.py` | live-record audit (Phase 1) |
| `backend/research/score_validation.py` | score vs outcome on the live bank record (§4) |
| `backend/tests/test_publication.py` | 43 tests |
| `backend/main.py` | router and worker wiring (off by default) |
| `src/app/pages/publication.mjs`, `main.mjs`, `store.mjs` | Signal Desk page |
| `backend/.env.example` | new settings (no secrets) |

Runtime state lives in `backend/data/publication/` (git-ignored). It includes the seeded stages:
`strategy_stages.jsonl`, by `v7-seed`.
