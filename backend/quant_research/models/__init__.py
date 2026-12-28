"""Mathematical models. Every module exports CARD: the definition shown in the interface.

Equation notation in cards is plain text with ^{..} superscripts, _{..} subscripts and \\frac{a}{b}; the
interface typesets it. Time convention everywhere: a value indexed t uses information up to the close of
day t; a forecast for day t uses information up to the close of day t-1.
"""
from __future__ import annotations

from typing import Any


def cards() -> list[dict[str, Any]]:
    from quant_research.models import bayes, ewma, garch, hmm, markov, realised, targeting
    return [ewma.CARD, garch.CARD, realised.CARD, bayes.BETA_CARD, bayes.NIG_CARD, markov.CARD, hmm.CARD, targeting.CARD]
