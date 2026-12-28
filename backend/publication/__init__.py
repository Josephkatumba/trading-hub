"""TradeDen signal publication pipeline (V7 overhaul).

One path decides what may be published, separate from scanning and from any execution:

  candidate (strategy signal) -> scoring (0-100, transparent components, hard vetoes)
    -> gate (strategy stage, frequency, cooldowns, duplicates, correlated exposure, loss limits)
    -> signal (entry zone, SL, TP1-3, R:R, EAT timestamp) -> lifecycle store (append-only)
    -> community Telegram outbox (dry-run by default; optional admin approval)

Nothing in this package places, modifies or closes a trade. It has no broker order API imports.
"""
