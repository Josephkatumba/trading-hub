# TradeDen edge research, Phase 2: hypothesis registry, dedupe, Obsidian integration (2026-12-03)

**Bottom line.**
- The research process is now enforced in code. A hypothesis cannot run until it passes a dedupe check
  against every earlier ledger and its spec is frozen with a SHA-256 hash. A changed spec is refused,
  and so is evaluating more configurations than were declared. VALIDATED is impossible without
  ≥ 60 forward trades and a lower bound above zero.
- Two hypotheses are pre-registered for Phase 3, each on data that no price rule of its kind has touched:
  - **H-G1**: gold H1 momentum, 2021-01 → 2024-08.
  - **H-R1**: regime-gated breakouts, FX H1 2011 → 2024-08.
- **Two of my first four ideas turned out to be duplicates** of earlier work and were withdrawn before
  running. That is the dedupe step doing its job.
- A Phase 1 finding is corrected: the zero FX bar spreads are mostly real on this Raw account. The real
  cost defects are gold (bars record half the live spread) and BTC (zero bars). The new spread floor
  moves the live strategies' expectancy by at most −0.017R, so **no earlier verdict changes**.

## Measured change against the frozen baseline

Only one measurement in this phase changes performance figures, the spread floor (EXP-002):

| Strategy | Dev exp R (baseline) | With live-spread floor | Change |
|---|---:|---:|---:|
| trendline_v5 | −0.2046 | −0.2212 | −0.017 |
| support_resistance | −0.1600 | −0.1715 | −0.012 |
| trend_momentum | −0.2670 | −0.2697 | −0.003 |
| smc | +0.0393 | +0.0339 | −0.005 |

Floors (median live quoted spread, 2026-10-19 → 12-03): XAUUSD 0.10 (bars: 0.05), BTCUSD 5 (bars: 0 in
61–74% of some quarters), ETHUSD 2.96, NAS100 1.0, GER40 0.5, US500 0.5, EURUSD 0, GBPUSD 0.00002.
The run without the floor reproduces the frozen baseline exactly. Reproduce: `python -m research.edge_costs`.

## Hypotheses

| ID | Status | Data | Why |
|---|---|---|---|
| **H-G1** Gold H1 momentum persists on unused data | pre-registered, hash `079c909e…` | XAUUSD H1 2021-01 → 2024-08 | Confirmatory test of the one lead earlier work kept finding (EDv1, baseline). The rule is the existing `macd_momentum`, unchanged; 1 configuration. It must beat a drift-matched random-entry comparator, because gold rose. |
| **H-R1** Breakout rules pay only in their design regime | pre-registered, hash `54b267af…` | EURUSD, GBPUSD, USDJPY, USDCHF H1 2011 → 2024-08 | First test of regime gating as a rule. It uses the existing design-intent map and classifier unchanged (nothing fitted), on 13.7 years of FX that no price rule has traded; 4 configurations (one per rule). |
| H-G2 Gold momentum only in expanding volatility | **withdrawn** | — | Duplicate of V3 `C1_regime_conditional` (momentum in high volatility/trend on gold, −0.09R). |
| H-S1 Gold previous-session sweeps reverse in New York | **withdrawn** | — | Duplicate of EDv2 `H2_sweep_reversal`, `H8_failed_breakout` and EDv1 `stop_hunt_pdhl`, `failed_asian_breakout`. |
| H-X1 BTC leads ETH | queued | needs the data refresh | Cross-market: never tested. |
| H-X2 Nasdaq risk-off leads BTC | queued | needs the data refresh | Cross-market: never tested. |

Multiple-testing family for Phase 3: `phase3-2026-12`, **5 tests** (H-G1: 1, H-R1: 4), Holm-adjusted.

### Data facts that shaped the specs
- Gold H1 before 2016 has about 260 bars a year: it is daily data in an H1 file and unusable at H1.
- Gold H1 2016–2020 was used by V3 C1 (with momentum as a control), so it is excluded from H-G1.
- 2021-01 → 2022-08 was V3's sealed holdout (opened once, FOMC rule A7). 2022-09 → 2024-08 was EDv2's
  early holdout (opened once, news momentum H7). Both are disclosed in H-G1's spec.
- The USD-pair H1 files (2010 →) were used only as a dollar-index input for gold, never to trade a rule.

## Files

| File | What |
|---|---|
| `backend/signal_intel/registry.py` | Append-only registry with hash locking, queue → withdrawn / preregistered → running → verdict, and the guards above |
| `backend/signal_intel/dedupe.py` | Index over the main ledger, EDv1/EDv2/V3 ledgers, all bank/ICT/upgrade/expansion specs and the registry: 308 entries, about 2,360 counted trials. Concept matching with an instrument filter; targeted vault line search |
| `backend/signal_intel/obsidian.py` | Writes notes into the research folder only, inside `tradeden:` markers; never deletes; sets `updated:` |
| `backend/signal_intel/costs.py` | Live-spread floor (`FlooredHistory`, `floored_signal`) without changing `research/simulate.py` |
| `backend/signal_intel/research_cli.py` | `status`, `dedupe`, `queue`, `withdraw`, `preregister`, `sync --vault` |
| `backend/signal_intel/hypotheses/H-*.json` | The six specs |
| `backend/research/edge_costs.py` | EXP-002 measurement |
| `backend/tests/test_signal_intel_registry.py` | 20 tests |
| Data (new, append-only) | `data/research/signal_intel/hypotheses.jsonl`, `cost_floor-2026-12-03.json` |
| Obsidian | `Hypotheses/` (6 generated notes), EXP-002, updated registry, hypotheses, failed experiments, data quality, decisions, XAUUSD, index |

No existing source file was modified.

## Tests

- `tests/test_signal_intel_registry.py`, 20 tests:
  - registry: canonical hash; full lifecycle; required fields, dedupe and novelty; a frozen spec cannot change or be re-registered; order of events and configuration budget; VALIDATED refused without forward evidence; withdrawal; the repo specs are valid and the family size adds up;
  - dedupe: concept mapping; instrument filter and declared-concept precedence; the real index finds the known duplicates (V3 C1 for H-G2, EDv2 H2 for H-S1); vault search returns lines only;
  - Obsidian: the folder must be given explicitly; manual text is preserved and `updated:` set; writes outside the folder are refused; a sync creates notes with aligned table columns and is idempotent;
  - costs: floors from live quotes, the original history is not mutated, a floored LONG costs more in `simulate()`.
- Phase 1 tests (19) still pass. Full backend suite (minus the slow `RealStoreEquivalence` class): 882 run,
  13 failures, 0 errors. All 13 are the `test_market_data` subtests that already failed on a clean HEAD; nothing new.

## Limitations

- The dedupe matches concepts, not code. It finds candidates for a human to judge; the novelty
  statement is still written by hand and stored with the hash.
- The spread floor comes from 6 weeks of autumn-2026 quotes; earlier spreads were probably wider, so it is a lower bound.
- The H1 simulator H-G1 and H-R1 need does not exist yet. Phase 3 builds it and checks it against
  `research/simulate.py` on overlapping data before any pre-registered run.
- H-X1 and H-X2 cannot run until the bar cache is refreshed (owner decision).
