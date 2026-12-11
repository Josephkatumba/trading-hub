"""Signal Intelligence / edge research layer (research only; never imported by the live engine).

    stats.py         one definition of every trade-list metric (R, win rate, PF, drawdown, streaks,
                     Sharpe, iid and weekly-block bootstrap CIs)
    validation.py    fixed research periods, the clean forward cut-off, purged walk-forward folds,
                     Holm / Benjamini-Hochberg corrections, power, causality check
    data_quality.py  read-only audit of the cached bar history and the live stores

Reuses research/simulate.py, research/replay.py and research/lab.py; nothing here places orders,
sends notifications or writes to a historical store. See docs/SIGNAL_INTELLIGENCE_PLAN.md.
"""
