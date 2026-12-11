# TradeDen Signal Intelligence Layer: Phase 0 audit and implementation plan

Date: 2026-12-03 · Branch: `tradeden-demo-forward` at `d6c8bf5` (plus the user's uncommitted V8 work) ·
Status: **plan for review. No code has been written.**

This document is the Phase 0 deliverable. It records what already exists, so nothing is rebuilt; what is
missing; and a phased plan with acceptance criteria. Every phase ends with a report covering files
changed, tests, measured change against the frozen baseline, and limitations.

---

## 0. Executive summary

1. **About half of the requested layer already exists in some form, and the plan reuses it.** That
   covers a causal H1 regime classifier (two versions), a fitted quality scorecard with grades and caps,
   family-based confluence, ICT sweep and displacement primitives, a cost-aware first-barrier simulator,
   a bar-by-bar production replay, walk-forward and Holm tooling, and two evidence-tier systems.
   The real gaps are **multi-timeframe** regime and alignment, a **false-breakout** module,
   **one validation pipeline and one grade system** instead of three, an **alert policy** that
   enforces evidence, and a **radar view** of it all.
2. **No strategy has a demonstrated edge** (V8, 2026-12-01; the 2026-11-22 quality report; edge
   discovery V1/V2/V3). A filter layer cannot create an edge that the underlying signals lack. In
   past research, filters mostly brought expectancy from negative towards zero. **The realistic
   expected outcome of this project is fewer, better-labelled alerts and honest grades. It is not a
   profitable signal set.** The plan is designed so that a positive result has to be earned on data no
   one has selected on.
3. **There is an alert-policy conflict today that needs an owner decision.** Sixteen Strategy Bank
   strategies with status `EXPERIMENTAL` are approved to alert (T-034). The bank Telegram channel has
   sent **771 alerts** since 2026-10-19, with an "experimental" disclaimer. The 4 LIVE engine
   strategies have sent **378 signal alerts**, and none of them has a validated edge either. Requirement 9
   ("experimental signals can never become production alerts automatically") is met *going forward* by
   the registry rule (`rules.alerting`: RESEARCH alerts only after a QUALIFIED transition). But nothing
   that alerts today is validated. Section 6 sets out the options. Nothing changes without your decision.
4. **The data has two hard limits.** (a) The M1 cache covers only about 100,000 bars per symbol
   (about 3 months, 2026-07 → 2026-10), so the **M5 entry layer can only be tested on about 3 months** and
   will be under-powered. (b) The bar cache ends on **2026-10-19**. The only sample that no research has
   selected on is the live record after that date, and it is small. Refreshing the cache means
   connecting to MT5 while the engine runs, which is an operator decision.

---

## 1. Audit: what exists

### 1.1 Strategy inventory (verified 2026-12-03, read-only imports)

| Layer | Count | Detail |
|---|---:|---|
| Qualification registry (`data/strategy_bank/qualification.jsonl`, latest status per key) | **75** | ARCHIVED 37, APPROVED_EXPERIMENTAL 16, RESEARCHING 14, PRODUCTION 3 (the linked engine strategies), DISCOVERED 3, BACKTESTED 1, UNSUPPORTED 1 |
| Product evidence catalogue (`product/evidence.live_catalogue()`) | 75 | **EXPERIMENTAL 37, VALIDATED 0, PRODUCTION 0, ARCHIVED 38** |
| Strategy Bank specs at runtime (`rules.SPECS` after `ict.register()` and `upgrades.register()`) | 34 | 16 EXPERIMENTAL (alerting), 14 RESEARCH (8 ICT plus 6 upgrades, shadow), 3 LINKED, 1 UNSUPPORTED (VWAP). **30 scanned** |
| Expansion candidates (`strategy_bank/expansion.CANDIDATES`) | 12 | registered only when the registry admits them (none today) |
| Live engine registry (`strategies.build_default_registry`) | 4 | `trendline_v5` (v5.1), `support_resistance` (v2), `trend_momentum` (v2), `smc` (v1), all LIVE on 16 symbols |
| Uncommitted | 1 | `strategies/support_resistance_v3.py`, a SHADOW candidate that is **not registered** (V8 §6) |

The "61 strategies" figure is the Phase 1 snapshot (23 EXPERIMENTAL + 38 ARCHIVED on 2026-11-24). The
registry has grown to 75 since then.

### 1.2 Components that already cover parts of the brief

| Brief item | Existing code | What it does | Gap |
|---|---|---|---|
| 1 Regime | `signal_quality/regime.py` (6 classes); `market_regime.py` (8 classes, design-intent `SUITABILITY` per family); `quant_live` (efficiency-ratio regime R1) | Causal, uses fixed round thresholds and closed bars only. **H1 only**, with H4 EMA context. Bank signals get a `regime` tag, but only as information, never as a block. | No H4 or M15 regime; the two classifiers overlap; no measured strategy×regime matrix used for gating; no alert blocking |
| 2 MTF | `signal_quality/features.py` (`htf_h4`, `htf_d1`, H1 `structure`); `research/experiments.htf_aligned` overlay; ICT `HTF bias` | Feature buckets; one "H4 aligned" overlay was **tested and rejected** for the engine strategies (ledger) | No single H4→H1→M15→M5 alignment vector; no M5 layer; no pre-registered test of alignment on every strategy |
| 3 Quality score | `signal_quality/model.py` (`quality-scorecard-v1`): an additive shrinkage model of expected R, grades A+/A/B/C/REJECTED, regime and minimum-evidence caps, supporting/against reasons; `live.py` runs in **shadow** (env `TRADEDEN_QUALITY_GATE`, default shadow, not set in `.env`) | Learned weights, explainable contributions | Applied only to **bank** signals, not to the 4 engine strategies. No structure/sweep/breakout/spread components. "score" = 50+100·E is shown on a 0–100 scale that reads like a probability. No calibration report in the live path. |
| 4 False breakout | `strategy_bank/ict.py` primitives (pools, sweep with 1–2 candle reclaim, displacement, MSS); `rules.liquidity_sweep`; SR v2's break-retest family | Building blocks exist | No reusable "breakout quality" assessment; SR_BREAK_RETEST is significantly negative (V8), so this is a real target |
| 5 Strategy intelligence | `research/participation.py`, `research/strategy_intel.py`, `research/v8_live_review.py` (breakdowns by instrument, session, family, direction), `intelligence_api.py`, `quant_live/leaderboard.py`, terminal pages `intel`, `participation`, `lab` | Rich, but every report is a one-off run with its own stats helpers | No single "performance cube" with the same metric definitions across replay, bank-historical and live-forward |
| 6 Validation | `research/simulate.py` (spread, commission, 0.5-spread stop slippage, gaps, financing, M1 tie-break); `research/replay.py` (production code bar by bar); `research/lab.walk_forward`; `research/metrics.py` (bootstrap CI, drawdown, MIN_TRADES=30); V8 Holm; `ctrader_scalper/engine/walkforward.py`; `data/research/ledger.jsonl` (~200 prior tests) | Sound and honest | Four copies of stats code; no purge/embargo between folds; no automated leakage test across all features; costs only in research, not in live R |
| 7 Grades | `strategy_bank/evidence_tiers.py` (SUSPENDED/EXPERIMENTAL/RESEARCH/VALIDATED/PRODUCTION from historical OOS); `product/evidence.py` (EXPERIMENTAL/VALIDATED/PRODUCTION/ARCHIVED from **forward** evidence with Bonferroni); `quant_labs` TIERS | Both are conservative | Three vocabularies; neither is wired into alerting |
| 8 Radar UI | `src/app/pages/radar.mjs` (new terminal), `src/marketRadar.js` plus `garden/signalQuality.mjs` (classic) | Shows setups, bank, quality panel | No regime / MTF / grade / comparable-setups panel per setup |
| 9 Telegram | `telegram_notifier.py` (engine, LIVE and qualified only); `strategy_bank/telegram.py` (bank, `rules.alerting`); `quant_live/telegram.py` (CEO-approved, EXPERIMENTAL only); reports; intel briefings | Strong dedupe, never-replay, fail-closed delivery | No quality/regime/grade thresholds; no shared policy function |

### 1.3 Data available for research

| Source | Size / range | Use | Rules |
|---|---|---|---|
| Bar cache `data/research/bars/` | 16 symbols; M15/H1/H4/D1 from 2024-08 (warm-up) to **2026-10-19**; **M1 only ~100k bars (~2026-07-08 → 10-19)** | Replay, simulation, regime and MTF features | Read-only. M5 = M1 resampled, for the last ~3 months only |
| Replay signals `data/research/signals/*.jsonl` | trendline_v5 13,356 · S/R 836 · TM 131 · SMC 197 | Engine-strategy history (exact production replay) | Development 2024-10-15 → 2026-04-01; holdout 2026-04-01 → 2026-10-12 (**already viewed**, V8 §1) |
| Quality dataset `data/research/quality/dataset.jsonl.gz` | 95,659 raw signals × 10 exit variants | Bank strategy history | Same split |
| `signal_outcomes.jsonl` (1.1 MB) | live engine confirmations resolved to SL/TP (R excludes commission) | **Clean forward sample** after 2026-10-19 | Append-only; never rewritten |
| `strategy_bank/signals.jsonl` | live bank signals with outcomes | Bank forward sample | Same |
| `setup_observations.jsonl` (7.2 GB), `market_outcomes.jsonl` (3.2 GB) | every scan snapshot and its 15m/1h/4h/24h outcome | Secondary, gross, autocorrelated lens; "comparable setups" lookups | **Never loaded whole**: streamed byte-range chunks (as in V8) or the existing `jsonl_index` sidecars (`data/.index/`). No writes. |

### 1.4 Production alert pipeline (as it runs now)

```
MT5 ─▶ main scan loop (30 s) ─▶ 4 LIVE strategies ─▶ apply_plan ─▶ qualification (exec R:R ≥ 1.5, fresh quote)
     ─▶ observations / lifecycle / confirmations ─▶ telegram_notifier (LIVE + qualified + fresh) ─▶ Telegram
MT5 ─▶ strategy_bank.worker ─▶ 30 bank strategies ─▶ engine.confirm gates ─▶ quality grade (SHADOW) + regime tag
     ─▶ bank store ─▶ strategy_bank.telegram (rules.alerting: EXPERIMENTAL = yes, RESEARCH = only if QUALIFIED) ─▶ Telegram
quant_live ─▶ CEO-approved EXPERIMENTAL paper models ─▶ quant_live.telegram ─▶ Telegram
```

Enabled in `.env` today: engine alerts, bank, bank Telegram, reports, signal outcomes, quant_live,
quant_live Telegram, intel briefings. The quality gate is in shadow (default).

---

## 2. Principles for this project

1. **Wrap, don't fork.** New code goes in one package, `backend/signal_intel/`, which imports the
   existing regime, features, ICT, simulator, replay and evidence modules. Existing modules change
   only where a phase says so, and are covered by their existing tests.
2. **Shadow first, enforce by decision.** Every new gate records its decision on the signal record
   and changes nothing else. Turning on enforcement changes live alerts, so it is a configuration
   flag the owner sets, followed by a restart the owner schedules.
3. **No new tuned thresholds.** Regime, MTF and breakout definitions reuse the fixed constants already
   in the code (ADX 25, ATR ratio 1.5/0.75, squeeze 20%, displacement 0.8 ATR, and so on), or round
   values written into a pre-registration file **before** any outcome is looked at. A threshold that
   is chosen after looking at results is labelled post hoc and cannot gate production.
4. **One evidence chain.** Historical OOS can make a strategy a *candidate*. Only recorded forward
   evidence after a freeze date can make it production-eligible (as `product/evidence.py` already requires).
5. **Scores are not probabilities.** A score is "expected R relative to baseline" or a component
   checklist. The word "probability" (or a % next to "win") appears only if a calibration test passes
   (§4.4).
6. **Append-only.** Research outputs go to new files under `data/research/signal_intel/` and `docs/`.
   No historical store is rewritten. The large JSONL files are streamed and opened read-only.
7. **The engine is not restarted and no Telegram message is sent during research.** Live wiring
   happens only in a phase the owner approves.

---

## 3. Baseline to beat (frozen in Phase 1)

Phase 1 recomputes these with the single validation pipeline and freezes them in
`data/research/signal_intel/baseline.json` (with code hash and data fingerprints). Every later
claim is measured against this file. The current published figures, all net of costs unless noted:

| Strategy | Replay dev | Replay holdout | Live forward |
|---|---|---|---|
| trendline_v5 | −0.205R (n 6,665) | −0.280R (n 2,501) | −0.110R (n 319, R excl. commission) |
| support_resistance v2 | −0.160R (n 522) | −0.042R (n 175) | +0.204R (n 82, t 1.14) |
| trend_momentum | −0.267R (n 76) | −0.151R (n 28) | −1.00R (n 12) |
| smc | +0.039R (n 133) | −0.232R (n 51) | −0.774R (n 12) |
| Bank, all strategies (quality report) | ≈ −0.096R per trade OOS; ≈ 0.00R after the REJECTED filter | | 983 resolved by 2026-11-18 |

Metrics recorded for every cell: n, win %, expectancy R with 95% bootstrap CI, PF, max drawdown R,
average cost R, expectancy at 2× costs, fold sign count, and trades per month (so that "better" cannot
just mean "fewer trades on a lucky subset").

---

## 4. Component designs

### 4.1 Multi-timeframe regime (`signal_intel/regime_mtf.py`)

- **Reuse** `signal_quality.regime.arrays()` and the `market_regime._label` rules, computed on **H4, H1
  and M15** independently (the arrays work for any timeframe in `ctx`). They become two orthogonal,
  readable axes per timeframe:
  - **direction**: TREND_UP / TREND_DOWN / RANGE (ADX ≥ 25 and EMA50 slope ≥ 0.5 ATR, or not);
  - **volatility**: HIGH / NORMAL / LOW (ATR ratio > 1.5 / < 0.75 of its 200-bar median), plus a
    COMPRESSION flag (Bollinger width in its lowest 20%).
  The 8-class label is kept for continuity. No new thresholds are introduced.
- Causality: each timeframe's state at time t is the last bar **closed** by t (`ctx.last_closed`). Tests
  assert identical output with and without future bars, the same way `test_ict_strategies` does.
- **Strategy × regime matrix** (research): for every strategy (4 engine + 30 bank), expectancy by H1
  regime (primary, pre-registered) and by H4/M15 (secondary, labelled exploratory), on dev folds,
  holdout and live forward.
- **Gate rule (pre-registered, §5):** a strategy is *blocked* in a regime only if, in that regime, the
  development OOS expectancy is significantly negative (CI upper bound < 0) **and** the holdout
  expectancy is ≤ 0. A strategy is *allowed* only in regimes where it is not blocked. Design-intent
  `SUITABILITY` is reported next to the measured result, but it never gates on its own.

### 4.2 Multi-timeframe confirmation (`signal_intel/mtf.py`)

An alignment vector for a signal direction d at entry time t, using closed bars only:

| Layer | Definition (fixed, from existing code) | Value |
|---|---|---|
| H4 bias | EMA50 vs EMA200 **and** close vs EMA50 (the `htf_h4` rule) | with / against / mixed |
| H1 structure | last two confirmed 3-bar swing highs and lows: HH+HL / LH+LL (the `structure` rule) | with / against / mixed |
| M15 setup | the strategy's own confirmation (by definition aligned with d) | aligned |
| M5 entry | on M5 resampled from M1: a closed M5 bar after confirmation whose close is beyond the M15 confirmation bar's close in direction d, within 3 M5 bars; otherwise "no M5 trigger" | triggered / not / no data |

The alignment score is a count (0–3 of H4/H1/M5), and the vector is reported as-is (for example
"H4 with · H1 mixed · M5 triggered"). The test asks whether expectancy rises monotonically with the
alignment count. **M5 limit:** M1 exists only for about 3 months, so the M5 result is labelled
"insufficient data" unless n ≥ 100 per bucket. An M5 entry also changes the fill price, so it is
simulated as a separate entry variant through `simulate.py`, not as a filter.

### 4.3 False-breakout assessment (`signal_intel/breakout.py`)

For any signal whose setup is a break (trendline break, SR_BREAK_RETEST, breakout/Donchian/ORB/ATR
breakout, BOS continuation), measured on the setup timeframe and built from ICT primitives:

- **sweep_not_break**: the level was traded through and the close came back inside within 1–2 bars
  (the ICT two-candle reclaim rule) → failed breakout;
- **rejection candle**: the wick beyond the level is ≥ 50% of the bar range and the body closes on the
  pre-break side;
- **weak breakout bar**: the breakout close is beyond the level by < 0.1 ATR, or the body is < 0.8 ATR
  (no displacement);
- **unconfirmed**: no retest close beyond the level before entry (for break-and-retest families).

The output is `breakout_quality ∈ {CONFIRMED, WEAK, FAILED, NOT_APPLICABLE}` with the triggering reasons.
Hypothesis H3 (§5): FAILED and WEAK breakouts have lower expectancy than CONFIRMED ones.

### 4.4 Transparent quality score (`signal_intel/quality.py`, extending `signal_quality`)

Two separate outputs. Neither is ever called a probability.

1. **Component checklist** (fully transparent): structure, trend alignment (MTF vector), momentum
   (ADX/DI/MACD buckets), ATR and volatility (regime axis, stop in ATR), liquidity sweep present,
   distance to the opposing S/R level (`room`), breakout quality, session, spread as % of risk, and
   execution (quote age, entry drift). Each component is **pass / neutral / fail**, with the measured
   value and the rule text.
2. **Evidence score**: the existing `quality-scorecard-v1` additive model, refitted on the frozen
   development folds with these new feature buckets added (same shrinkage, same backfitting, same
   grade cut-offs), and **extended to the 4 engine strategies** using their replay trades. It is shown
   as "expected R vs. baseline", with its uncertainty. The 0–100 display is renamed "evidence score"
   and does not use a % sign.
- **Calibration report** (Phase 4): on OOS folds and live forward, expectancy by score decile and by
  grade, with a calibration slope and CI. The UI may show a "historical hit rate" for a bucket only if
  the bucket has n ≥ 100 OOS trades. The words "win probability" are allowed only if a reliability test
  on live forward data passes (calibration slope CI contains 1 and the intercept CI contains 0). This is
  not expected soon.

### 4.5 Strategy intelligence cube (`signal_intel/cube.py`)

One function builds a table of trades with these dimensions: strategy, version, instrument, timeframe,
H4/H1/M15 regime, session, quality grade, alignment count, breakout quality, direction, setup family,
and source (replay-dev, replay-holdout, bank-historical, live-forward). Every cell uses the same
metrics (§3), carries n and CI, and is marked `insufficient` below the minimum sample. Cells are
never ranked by win rate. The default sort is the CI lower bound of expectancy. This replaces the
per-report breakdown helpers for new work; the old reports stay reproducible.

### 4.6 Validation pipeline (`signal_intel/validation.py`)

A single entry point: `validate(trades, spec) -> report`. It reuses `research.simulate`,
`research.metrics` and `research.lab`, and adds:

- **Walk-forward:** the 6 quarterly development folds that V8 uses, with a **purge/embargo** equal to
  the maximum holding time (5 days) between train and test windows, so a trade open across a boundary
  cannot leak.
- **Separate verdicts** for development OOS, holdout (marked "previously viewed") and **live forward
  after the freeze date** (the only clean sample).
- **Costs:** spread, commission, stop slippage, financing at 1× and 2×; live R gets a commission
  adjustment so live and replay are comparable.
- **Statistics:** expectancy R with bootstrap CI, PF, max DD, fold sign count, Holm (FWER) across
  every hypothesis in the pre-registration, and a power note ("n needed to detect +0.1R at the observed SD").
- **Minimum samples:** 30 per reported cell (as `metrics.MIN_TRADES`), 100 OOS trades for any
  filter decision, and 60 forward trades for a forward verdict (the same as `product/evidence`).
- **Leakage guards (automated tests):** every feature function is run with and without future bars and
  must give identical output; every feature timestamp must be ≤ the entry time; the model is fitted only on
  folds before each test fold; and a shuffled-label control must give ≈ 0 lift.
- **Ledger:** every evaluated hypothesis is appended to `data/research/ledger.jsonl` (the existing
  format), so the multiple-testing count stays honest across programmes.

### 4.7 A/B/C grades (`signal_intel/grades.py`, one mapping over the existing tiers)

Grades apply to a **strategy** (and optionally to a strategy × regime cell). They are computed, never set by hand:

| Grade | Requires | Production alerts |
|---|---|---|
| **A** | `product/evidence` VALIDATED (≥ 60 forward resolved after freeze, ≥ +0.05R, PF ≥ 1.10, Bonferroni lower bound > 0) **and** historical OOS from `evidence_tiers` not SUSPENDED **and** an approval reference | Eligible (A = PRODUCTION) |
| **B** | Historical OOS positive after costs and at 2× costs, ≥ 100 OOS trades, but forward evidence not yet sufficient or not significant | No. Watchlist only, labelled experimental |
| **C** | Anything else: insufficient data, expectancy ≤ 0, or failing a test | No. Research only |
| **SUSPENDED** | 95% CI of expectancy entirely below 0 after costs | No. Suspension recommended (owner) |

This is a mapping, not a fourth tier system: A ⇔ product PRODUCTION; B ⇔ evidence_tiers RESEARCH /
VALIDATED (historical) without forward validation; C ⇔ EXPERIMENTAL; SUSPENDED as in evidence_tiers.
On today's data, every strategy is expected to be **C or SUSPENDED**, and the UI must say so plainly.

### 4.8 Alert policy and Telegram (`signal_intel/alert_policy.py`)

A pure function, `decide(signal, intel, grade, config) -> {channel, allowed, reasons[]}`, with these
channels:

- **production**: the grade must be A, the regime must not be blocked for the strategy, and the
  quality/alignment thresholds in config must be met.
- **experimental** (labelled, opt-in): grade B or C; never shown as a trade recommendation.
- **none**: recorded only.

Config: `backend/signal_intel/policy.json` plus env overrides, with `TRADEDEN_SIGNAL_INTEL_MODE` =
`off | shadow | enforce` (default **shadow**). Thresholds are validated at load against
pre-registered values and cannot be set below the code's hard floor (for example, the production
channel always requires grade A). Invariant tests: no path from grade B/C or a RESEARCH status to the
production channel; promotion needs a recorded qualification transition with an approval reference.

Integration points (Phase 5): `telegram_notifier._consider` and `strategy_bank.telegram` call
`decide()`. In shadow mode they only **record** the decision (`intel_decision` field) and change nothing.
The dedupe stores, formats and delivery code are unchanged. In enforce mode, a production-channel
denial records `skipped: intel_<reason>`. Alerts gain one line: grade, regime and alignment.

### 4.9 Market Radar UI (Phase 6)

In `src/app/pages/radar.mjs` (the new terminal, `index.html`), with an optional summary in classic:

- per setup: evidence score (not a %), grade badge, H4/H1/M15 regime chips, MTF vector, breakout quality,
  checklist with pass/fail reasons, alert-policy decision and why;
- per strategy: the cube slice for this instrument/regime (n, expectancy with CI, PF, insufficient flags);
- **comparable setups**: same strategy, instrument and regime, plus a similar quality bucket, from the
  live record (and replay where it applies), showing n, outcome distribution and median R. This uses
  the existing `/setups/{id}/similar` route where it fits.
- API: `GET /api/signal-intel/setup/{id}`, `/radar`, `/strategies`, `/policy` (read-only, private by default in commercial mode).
- Tests: `node --test` view-model tests (labels never contain "probability" or "%" next to a score;
  "insufficient" is rendered) plus a Playwright smoke test.

---

## 5. Pre-registered hypotheses (frozen before Phase 2 runs)

Written to `data/research/signal_intel/preregistration.json` (with a hash) before any outcome is computed:

| ID | Hypothesis | Test | Pass rule |
|---|---|---|---|
| H1 | Regime gating improves expectancy | per strategy: allowed-regime trades vs. all | dev OOS > baseline and > 0; holdout ≥ 0 with n ≥ 30; > 0 at 2× costs; ≥ 100 OOS trades; Holm-adjusted p < 0.05 |
| H2 | MTF alignment improves expectancy | trades with alignment count ≥ 2 vs. all; monotonic trend across counts | same rule |
| H3 | Removing FAILED/WEAK breakouts improves break-family expectancy | break families only | same rule |
| H4 | The quality score ranks OOS expectancy | Spearman rank of decile vs. expectancy; top-grade vs. rest | ρ > 0 with CI > 0 on OOS; top grade > rest |
| H5 | The combined policy (H1–H3 together, as they would go live) beats baseline | per strategy | same rule as H1, plus trades/month reported |

The family for the Holm correction is every strategy × hypothesis evaluated. It is also reported against
the ~230 prior configurations in the ledger. **Passing makes a filter a shadow candidate only.** The
filter then runs live in shadow from a freeze date, and it is judged on forward data with the same
rule as the strategy grades.

---

## 6. Owner decisions needed (nothing changes until you decide)

1. **Alerts that are not validated today.** (a) Keep them as they are; (b) move the 16 bank
   EXPERIMENTAL strategies and the 4 engine strategies into an explicitly labelled "experimental"
   channel; or (c) stop bank alerts until a strategy reaches grade A. This plan builds the mechanism
   (Phase 5) under any choice. *Recommendation: (b) once Phase 5 has run in shadow for 2 weeks.*
2. **Enforce mode and restart timing.** Live wiring needs an engine restart, at a time you choose.
3. **Refreshing the bar cache** after 2026-10-19 (an MT5 history download while the engine runs; the
   download is read-only, but it is a second MT5 client). Without it, the regime/MTF research cannot
   use Q4 2026 bars, and the live forward sample can only be tagged by the live engine from the freeze date on.
4. **Registering `sr-levels-v3`** (V8 §6): independent of this plan, but it would give the layer a clean shadow candidate.
5. **Data directory out of OneDrive** (KNOWN_ISSUES #1): recommended before more large research reads.

---

## 7. Phases, deliverables and acceptance criteria

| Phase | Scope | Files (new unless noted) | Tests | Done when |
|---|---|---|---|---|
| **1. Validation core and baseline** | `signal_intel/validation.py`, `cube.py` (metrics only); purge/embargo; leakage harness; frozen baseline | `backend/signal_intel/{__init__,validation,cube}.py`, `research/signal_intel_baseline.py`, `tests/test_signal_intel_validation.py` | parity with `research.metrics`/V8 numbers on the same trades (±0.001R); embargo excludes boundary trades; shuffled-label control ≈ 0; bootstrap determinism | baseline.json reproduces §3 within rounding |
| **2. MTF regime and strategy×regime matrix** | `regime_mtf.py`; preregistration file; H1 run | `signal_intel/regime_mtf.py`, `research/signal_intel_regime.py`, tests | no-future-bars equality on H4/H1/M15; class parity with `market_regime` on H1; matrix totals = baseline totals | H1 verdicts per strategy, Holm-adjusted, in `docs/SIGNAL_INTEL_PHASE2.md` |
| **3. MTF confirmation and false breakouts** | `mtf.py`, `breakout.py`; M5 resampling; H2, H3 | + tests (synthetic bars for each breakout case; causal checks) | | H2/H3 verdicts; M5 reported as limited |
| **4. Quality score v2 and calibration** | checklist + refitted evidence model, extended to engine strategies; calibration report; H4, H5 | `signal_intel/quality.py`; `signal_quality/features.py` gains buckets (additive; v1 model file kept) | v1 model still loads and grades identically; no "probability" wording; fold-only fitting | calibration report; H4/H5 verdicts |
| **5. Grades and alert policy (shadow)** | `grades.py`, `alert_policy.py`, `policy.json`; shadow hooks in both notifiers | small, flagged edits to `telegram_notifier.py` and `strategy_bank/telegram.py` | invariant tests (no B/C or RESEARCH path to production); shadow mode leaves notifier output byte-identical in existing tests; all existing Telegram tests pass | owner approves the wiring and restart; 2 weeks of shadow decisions recorded |
| **6. API and Market Radar** | routes, terminal radar panels, classic summary | `signal_intel/api.py`, `src/app/pages/radar.mjs` (edit), new view-model module | node tests and Playwright smoke | screenshots; numbers match the API |
| **7. Forward review** | after ≥ 60 forward trades per candidate: grade review, enforce decision | report only | | owner decision |

Phases 1–4 are research only: no live code paths change and no engine restart is needed. Phase 5 is the
first phase that touches the alert path, and it ships in shadow.

**Regression gate for every phase:** `python -m unittest discover -s tests` (minus the 15-minute
`RealStoreEquivalence` class; the 4 pre-existing `test_market_data` failures are noted, not new), plus
`npm test`.

---

## 8. Risks and limitations (known now)

- **No base edge.** The most likely result is that the gates reduce losses and alert volume. Any claim of
  improved accuracy waits for forward evidence (§4.7).
- **Contaminated holdout and multiple testing.** About 230 prior configurations were tested on overlapping
  data, and the holdout has been viewed. Only the post-freeze live forward sample is clean, and at about
  15–80 signals a month per strategy it needs months or years to detect +0.1R (≈ 900 trades at SD 1.2R).
- **M5 under-powered** (about 3 months of M1).
- **Cost understatement in early bars** (about 20% of development trades had a recorded spread of 0) makes
  development results optimistic.
- **Regime autocorrelation.** Regimes persist, so trades within one regime spell are not independent. CIs
  use a block bootstrap by week (Phase 1) to avoid overstating significance.
- **Compute and storage.** The streaming reads of 10 GB stores inside OneDrive are slow (V8: 64 chunks).
  Phases 1–4 use the replay and dataset files (about 50 MB) as their primary input. The large stores are
  used only for live-forward tagging and the comparable-setups lookups.
