"""The eight QUANT laboratories and the honest state of every capability.

  AVAILABLE     implemented, tested and shown in the interface
  UTILITY       the mathematics is implemented and tested, but it has no laboratory view or experiment yet
  PLANNED       not implemented
  NO_DATA       cannot be researched: the platform does not have the inputs
"""
from __future__ import annotations

from typing import Any

A, U, P, N = "AVAILABLE", "UTILITY", "PLANNED", "NO_DATA"


def _lab(id: str, name: str, purpose: str, *caps: tuple[str, str, str], data: str) -> dict[str, Any]:
    states = [c[1] for c in caps]
    state = "OPERATIONAL" if A in states else "NO_DATA" if set(states) == {N} else "PLANNED"
    return {"id": id, "name": name, "purpose": purpose, "state": state, "data": data,
            "capabilities": [{"name": n, "status": s, "note": note} for n, s, note in caps]}


LABS = (
    _lab("volatility", "Volatility Lab", "How large tomorrow's move is likely to be.",
         ("GARCH models", A, "GARCH(1,1) with robust errors"), ("EWMA volatility", A, "RiskMetrics, λ = 0.94"), ("Realised volatility", A, "15-minute returns"),
         ("Volatility clustering", A, "autocorrelation of absolute returns, ARCH-LM test"), ("Volatility forecasting", A, "scored out of sample with QLIKE"),
         ("Conditional volatility", A, "daily path and 20-day term structure"), data="D1 and M15 bars, 16 instruments; D1 from 2000 for five"),
    _lab("probability", "Probability and Bayesian Lab", "What the evidence says about uncertain outcomes.",
         ("Bayesian inference", A, "Beta-Binomial and Normal-Inverse-Gamma"), ("Conditional probability", A, "up days and large moves by market condition"),
         ("Probability distributions", A, "return histogram against the normal, skewness, kurtosis"), ("Bayesian updating", A, "one day at a time"),
         ("Posterior probability", A, "including P(mean R > 0) for live strategies"), ("Probabilistic forecasting", A, "scored out of sample with the log score"),
         data="D1 bars, 16 instruments; resolved Strategy Bank signals"),
    _lab("regime", "Market Regime Lab", "Which state a market is in and how long states last.",
         ("Hidden Markov Models", A, "two Gaussian regimes, Baum-Welch"), ("Markov transition matrices", A, "with credible intervals"),
         ("Regime classification", A, "filtered probability, known on the day"), ("Regime persistence", A, "expected duration"),
         ("Volatility states", A, "low, normal and high range"), ("Trend states", P, "rule-based trend regimes exist in Strategy Participation; earlier gold research found they do not persist"),
         ("Transition probabilities", A, "one day ahead"), data="D1 bars, 16 instruments"),
    _lab("statistics", "Statistical Research Lab", "Relationships between variables, tested properly.",
         ("Linear regression", U, "OLS"), ("Robust standard errors", U, "White and Newey-West"), ("Residual analysis", U, "Ljung-Box, ARCH-LM, Jarque-Bera"),
         ("Hypothesis testing", U, "Diebold-Mariano, Holm, Benjamini-Hochberg"), ("Logistic regression", P, ""), ("Correlation and covariance", P, ""),
         ("Cointegration", P, "needs unit-root critical values"), ("Multicollinearity diagnostics", P, "collinear inputs are refused today"), data="Available: aligned D1 closes for 16 instruments"),
    _lab("timeseries", "Time-Series Lab", "Serial dependence and linear forecasting.",
         ("Autocorrelation", U, "ACF and Ljung-Box"), ("Forecast evaluation", U, "Diebold-Mariano, walk-forward protocol"), ("Partial autocorrelation", P, ""),
         ("ARIMA", P, ""), ("VAR", P, ""), ("Stationarity tests", P, ""), ("Lag analysis", P, ""), data="Available: D1 closes"),
    _lab("portfolio", "Portfolio and Risk Lab", "Combining exposures and measuring loss.",
         ("Drawdown analysis", U, "signal_intel.stats, used by Strategy Lab"), ("Risk-adjusted performance", U, "signal_intel.stats, used by Strategy Lab"),
         ("Covariance matrices", P, ""), ("Portfolio optimisation", P, "no validated strategy exists to allocate to"), ("Risk parity", P, ""), ("Value at Risk", P, ""),
         ("Expected shortfall", P, ""), data="Available: D1 closes"),
    _lab("derivatives", "Derivatives and Options Lab", "Option pricing and implied volatility.",
         ("Black-Scholes framework", N, "no option quotes to price against"), ("Option Greeks", N, "no option positions or quotes"),
         ("Implied volatility", N, "no option quotes"), ("Volatility surfaces", N, "no strikes or expiries"), ("Options pricing research", N, "no option quotes"),
         data="Missing. The broker feed carries spot and CFD prices only. An options data source is needed first"),
    _lab("montecarlo", "Monte Carlo Lab", "Distributions of outcomes by simulation.",
         ("Bootstrapping", U, "stationary bootstrap, seeded"), ("Confidence intervals", U, "used in every experiment"), ("Monte Carlo simulation", P, ""),
         ("Scenario analysis", P, ""), ("Risk distribution modelling", P, ""), ("Sensitivity analysis", P, "experiments already run fixed parameter variants"),
         data="Available: D1 closes and recorded trade results"),
)
