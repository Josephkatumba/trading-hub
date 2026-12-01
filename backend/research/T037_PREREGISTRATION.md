# T-037 long-history research: pre-registration

Written 2026-12-01, BEFORE any long-history result was computed.

## Why
V6, T-033 and the bank report all concluded the binding constraint is data (2 years of MT5
history cannot see edges of +0.05-0.10R) and that cost per trade (~0.15R with ~1 M15-ATR stops)
eats whatever the entries carry. This round changes both:
1. Data: Dukascopy H1 bid AND ask candles, 2012-01 -> 2026-10 (~15 years), 16 instruments.
   Real per-bar spread from ask-bid; the same commission table as research/simulate.py.
2. Structure: test families whose risk unit is large relative to costs (H4/D1, wider stops),
   where published long-sample evidence exists.

## Splits (fixed)
- train       2012-01-01 -> 2019-01-01
- validation  2019-01-01 -> 2022-01-01
- test        2022-01-01 -> 2026-11-01   (scored ONCE per family, after validation choice)

## Execution model (fixed)
- Decide on CLOSED bars only; enter at the next H1 bar open: LONG at ask, SHORT at bid.
- LONG exits on bid prices, SHORT on ask prices. A bar opening beyond a level fills at the open.
- If one H1 bar touches stop and target: STOP (pessimistic, no intrabar data).
- Stop slippage 0.5 x that bar's spread. Commission per research/simulate.COMMISSION_PRICE.
- Financing cost on every 17:00 New York rollover held (both sides charged, triple on Wednesday;
  weekends for crypto charged daily): FX 1.0%/yr, metals 2.5%/yr, indices 4.0%/yr, crypto 15%/yr
  of price. (No historical swap tables; deliberately pessimistic.)
- One open position per strategy x instrument. R = planned |entry - stop|.

## Part A: re-test existing bank rules unchanged on 15 years
All bank H1 strategies (#4-10, #14-20) via strategy_bank.rules decide(), with engine.confirm()
gates. Verdict per strategy over all periods + per period. No tuning.
A2 (one filter, fixed now): take bank H1 signals only when the H1 direction agrees with the D1
close vs D1 SMA200. Same verdict rules.

## Part B: new families (small grids, fixed now)
B1 D1 Donchian trend (Turtle-style). Entry: D1 close beyond prior N-day high/low, N in {20, 55}.
   Stop 2 x ATR20(D1). Exit: trailing opposite M-day channel, M in {10, 20}; no fixed target.
B2 D1 EMA trend. EMA50/EMA200 state change on D1 close; stop 3 x ATR(D1), trailing 3 ATR
   chandelier from the extreme close; variants trail in {3, 4} ATR.
B3 D1 RSI(2) pullback (Connors). LONG when close > SMA200 and RSI2 < T; SHORT mirror (> 100-T)
   T in {5, 10}. Exit: close beyond SMA5 or after 10 days. Catastrophe stop 2.5 x ATR(D1)
   (variants {2.5, 3.5}).
B4 Turn of month (indices + metals, LONG only). Enter at the close of the 2nd-to-last trading day
   of the month, exit at the close of trading day 3. Stop 2 x ATR(D1). Variant: last day / day 2.
B5 H1 Bollinger reversion (V6-R1): bank #9 as is; neighbours z in {2.0, 3.0}.
B6 D1 IBS reversion (indices + metals). LONG when IBS=(C-L)/(H-L) < X and close > SMA200;
   exit at the next daily close > previous high or after 5 days; stop 2.5 ATR. X in {0.15, 0.25}.
B7 H4 Donchian trend, N in {20, 55}, stop 2 ATR(H4), trailing opposite 10/20-bar channel.

## Selection & credibility (same protocol as V6/T-033)
1. Train: >= 60 trades, E > 0, and >= half of one-parameter neighbours positive -> shortlist.
2. Validation: one config per family, >= 30 trades, best E, must be > 0.
3. Test once. CREDIBLE requires ALL of: test E > 0 with 95% CI lower bound > 0 (bootstrap by
   month to respect clustering), positive at x2 costs on dev and test, >= 60% of calendar years
   positive across 2012-2026, and Holm-adjusted p < 0.05 across every test scoring in this round.
4. Weaker tier "PROMISING": test E > 0, x2 costs > 0, >= 60% years positive, CI includes 0.
   PROMISING may enter the bank only as RESEARCH (shadow), never as alerting.
5. No instrument selection; no regime switching beyond what is written here.
