"""QUANT: mathematics against closed forms and known parameters, causality, gates and registry guards."""
from __future__ import annotations

import importlib
import json
import math
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from quant_research import data, experiments, models, protocol, registry, runner, special, stats
from quant_research.models import bayes, ewma, garch, hmm, markov, realised, targeting
from signal_intel import validation as v

try:
    import scipy.special as scipy_special
except ImportError:
    scipy_special = None


def simulate_garch(n, omega=0.05, alpha=0.1, beta=0.85, seed=1):
    rng = np.random.default_rng(seed)
    s, out = omega / (1 - alpha - beta), []
    for z in rng.standard_normal(n):
        e = math.sqrt(s) * z
        out.append(e)
        s = omega + alpha * e * e + beta * s
    return np.array(out)


def simulate_regimes(n, seed=2, sd=(0.5, 2.0), stay=(0.98, 0.95)):
    rng = np.random.default_rng(seed)
    state, states = 0, []
    for u in rng.random(n):
        if u > stay[state]:
            state = 1 - state
        states.append(state)
    states = np.array(states)
    return rng.standard_normal(n) * np.array(sd)[states], states


def daily(r, start=None, symbol="EURUSD", seed=3):
    """A Daily series on weekdays-only-agnostic consecutive days ending inside the platform periods."""
    rng = np.random.default_rng(seed)
    n = len(r)
    close = 1.1 * np.exp(np.cumsum(r) / 100)
    t = (start or v.DEV_START - 300 * 86400) + 86400.0 * np.arange(n)
    span = np.abs(r) / 100 * (1 + rng.random(n)) + 1e-4
    rv = r ** 2 * 0.5 + 0.5 * np.convolve(r ** 2, np.ones(3) / 3, "same") + 1e-4
    return data.build(symbol, "cache", t, close, close * (1 + span / 2), close * (1 - span / 2), np.full(n, 1e-5), rv)


SETTINGS = {
    "ewma_variance": {"lambda": 0.94, "window": 21, "proxy": "rv15", "robust_proxies": ["r2"], "robust_lambdas": [0.9, 0.97]},
    "garch_variance": {"lambda": 0.94, "window": 21, "proxy": "rv15", "robust_proxies": ["r2", "parkinson"]},
    "vol_target": {"lambda": 0.94, "cap": 2.0, "gamma": 5.0, "spread_floor": {"EURUSD": 2e-5}},
    "bayes_direction": {"kappa": 20, "robust_kappas": [5, 100]},
    "bayes_large_move": {"kappa": 20, "robust_kappas": [5, 100], "quantile": 0.8},
    "hmm_density": {"lambda": 0.94, "states": 2, "robust_states": [3]},
    "markov_range": {"states": 3, "robust_states": [2]},
}


class SpecialFunctionTests(unittest.TestCase):
    def test_closed_forms(self):
        for x in (0.1, 1.0, 5.0, 30.0):
            self.assertAlmostEqual(special.chi2_sf(x, 2), math.exp(-x / 2), places=12)                       # chi2(2) is exponential
            self.assertAlmostEqual(special.chi2_sf(x, 1), math.erfc(math.sqrt(x / 2)), places=12)
        for x in (0.05, 0.4, 0.93):
            self.assertAlmostEqual(special.betainc(1, 1, x), x, places=12)
            self.assertAlmostEqual(special.betainc(3, 1, x), x ** 3, places=12)
        self.assertAlmostEqual(special.t_sf(1.0, 1), 0.25, places=12)                                        # Cauchy
        self.assertAlmostEqual(special.t_sf(-1.0, 1), 0.75, places=12)
        self.assertAlmostEqual(special.t_ppf(0.975, 10), 2.228139, places=5)
        self.assertAlmostEqual(special.betainc(7, 4, special.beta_ppf(0.3, 7, 4)), 0.3, places=10)
        self.assertAlmostEqual(special.norm_cdf(1.959964), 0.975, places=6)

    @unittest.skipUnless(scipy_special, "SciPy is optional")
    def test_against_scipy(self):
        for a, b, x in ((0.5, 0.5, 0.2), (200, 3, 0.97), (2.5, 400, 0.01), (50, 50, 0.5)):
            self.assertAlmostEqual(special.betainc(a, b, x), float(scipy_special.betainc(a, b, x)), places=10)
        for a, x in ((0.5, 3), (10, 4), (100, 130)):
            self.assertAlmostEqual(special.gammainc_upper(a, x), float(scipy_special.gammaincc(a, x)), places=10)


class InferenceTests(unittest.TestCase):
    def test_ols_recovers_coefficients_and_rejects_collinearity(self):
        rng = np.random.default_rng(0)
        x = np.column_stack([np.ones(4000), rng.standard_normal(4000)])
        fit = stats.ols(x @ [1.0, -2.0] + rng.standard_normal(4000), x, "classical")
        np.testing.assert_allclose(fit["beta"], [1, -2], atol=0.05)
        np.testing.assert_allclose(fit["se"], 1 / math.sqrt(4000), rtol=0.05)
        with self.assertRaises(ValueError):
            stats.ols(np.arange(5.0), np.ones((5, 2)))

    def test_white_errors_match_the_textbook_formula(self):
        rng = np.random.default_rng(4)
        x = np.column_stack([np.ones(200), rng.standard_normal(200)])
        y = rng.standard_normal(200) * (1 + np.abs(x[:, 1]))
        fit = stats.ols(y, x, "HC1")
        inv = np.linalg.inv(x.T @ x)
        meat = sum(e * e * np.outer(row, row) for e, row in zip(fit["resid"], x))
        np.testing.assert_allclose(fit["vcov"], inv @ meat @ inv * 200 / 198)

    def test_hac_is_wider_under_positive_autocorrelation(self):
        rng = np.random.default_rng(5)
        x = np.zeros(3000)
        for i in range(1, 3000):
            x[i] = 0.6 * x[i - 1] + rng.standard_normal()
        self.assertGreater(stats.long_run_variance(x, 20), 2.5 * x.var())       # theory: (1+.6)/(1-.6) = 4

    def test_diebold_mariano_size_under_the_null(self):
        rng = np.random.default_rng(6)
        p = [stats.diebold_mariano(rng.standard_normal(300))["p"] for _ in range(1500)]
        self.assertAlmostEqual(np.mean(np.array(p) < 0.05), 0.05, delta=0.02)
        self.assertLess(stats.diebold_mariano(rng.standard_normal(300) + 0.5)["p"], 1e-6)
        self.assertGreater(stats.diebold_mariano(rng.standard_normal(300) - 0.5)["p"], 0.999)

    def test_stationary_bootstrap_is_seeded_valid_and_covers(self):
        idx = stats.stationary_indices(500, 10, np.random.default_rng(0))
        self.assertTrue(((idx >= 0) & (idx < 500)).all())
        self.assertAlmostEqual(np.mean(np.diff(idx) % 500 == 1), 0.9, delta=0.05)
        x = np.random.default_rng(1).standard_normal(400)
        self.assertEqual(stats.stationary_ci(x), stats.stationary_ci(x))
        rng = np.random.default_rng(8)
        hit = [lo <= 0 <= hi for lo, hi in (stats.stationary_ci(rng.standard_normal(200), 5, 300) for _ in range(200))]
        self.assertGreater(np.mean(hit), 0.88)

    def test_arch_and_ljung_box(self):
        noise, clustered = np.random.default_rng(9).standard_normal(2000), simulate_garch(2000)
        self.assertGreater(stats.arch_lm(noise)["p"], 0.01)
        self.assertLess(stats.arch_lm(clustered)["p"], 1e-6)
        self.assertLess(stats.ljung_box(clustered ** 2)["p"], 1e-6)
        self.assertLess(stats.jarque_bera(np.random.default_rng(1).standard_t(3, 2000))["p"], 1e-6)


class ModelTests(unittest.TestCase):
    def test_ewma_equals_the_displayed_recursion(self):
        r = simulate_garch(200)
        s = ewma.variance_path(r, 0.94)
        self.assertTrue(np.isnan(s[:20]).all())
        for t in range(21, 200):
            self.assertAlmostEqual(s[t], 0.94 * s[t - 1] + 0.06 * r[t] ** 2, places=12)
        self.assertAlmostEqual(0.94 ** ewma.half_life(0.94), 0.5)

    def test_garch_filter_equals_the_displayed_recursion(self):
        e = simulate_garch(50)
        s = garch.filter_variance(e, 0.05, 0.1, 0.85, 1.0)
        for t in range(1, 51):
            self.assertAlmostEqual(s[t], 0.05 + 0.1 * e[t - 1] ** 2 + 0.85 * s[t - 1], places=12)
        self.assertAlmostEqual(garch._nll((e ** 2).tolist(), 0.05, 0.1, 0.85, 1.0),
                               0.5 * float(np.sum(math.log(2 * math.pi) + np.log(s[:-1]) + e ** 2 / s[:-1])), places=8)

    def test_garch_recovers_known_parameters(self):
        m = garch.fit(simulate_garch(8000, seed=11), errors=True)
        self.assertAlmostEqual(m["alpha"], 0.10, delta=0.025)
        self.assertAlmostEqual(m["beta"], 0.85, delta=0.04)
        self.assertAlmostEqual(m["long_run_variance"], 1.0, delta=0.2)
        self.assertTrue(0.003 < m["se"]["alpha"] < 0.03)
        self.assertLess(m["diagnostics"]["lr_vs_constant"]["p"], 1e-10)
        self.assertGreater(m["diagnostics"]["arch_lm_z"]["p"], 0.001)

    def test_garch_term_structure_and_constraints(self):
        m = garch.fit(simulate_garch(600, seed=12))
        self.assertTrue(m["omega"] > 0 and m["alpha"] >= 0 and m["beta"] >= 0 and m["persistence"] < 1)
        path = garch.term_structure(3 * m["long_run_variance"], m, 5)
        for h in range(4):                      # iterate E[s2_{t+h+1}] = omega + (a+b) E[s2_{t+h}]
            self.assertAlmostEqual(path[h + 1], m["omega"] + m["persistence"] * path[h], places=10)
        with self.assertRaises(ValueError):
            garch.fit(np.ones(100))

    def test_realised_variance_and_qlike(self):
        opens = np.array([0.0, 86400.0, 172800.0])
        t = np.arange(0, 259200, 900.0)
        close = np.exp(np.cumsum(np.random.default_rng(0).standard_normal(len(t))) / 1000)
        rv = realised.realised_variance(opens, t, close, 259200.0)
        r = 100 * np.diff(np.log(close))
        self.assertAlmostEqual(rv[1], float(np.sum(r[95:191] ** 2)))            # includes the gap from the previous close
        self.assertTrue(np.isnan(realised.realised_variance(opens, t[:200], close[:200], 259200.0)[2]))
        x = np.random.default_rng(1).chisquare(1, 200_000) * 2.0                 # QLIKE is minimised at the true mean
        losses = {h: realised.qlike(np.full(len(x), h), x).mean() for h in (1.5, 2.0, 2.6)}
        self.assertEqual(min(losses, key=losses.get), 2.0)
        roll = realised.rolling_variance(np.arange(1.0, 31), 21)
        self.assertAlmostEqual(roll[-1], np.mean(np.arange(10.0, 31) ** 2))

    def test_beta_updating_is_exact_and_sequential(self):
        cond, event = np.array([0, 0, 1, 0, 0, -1, 0]), np.array([0, 1, 0, 1, 1, 0, 1.0])
        p, n = bayes.sequential_probability(cond, event, 0.5, 2, kappa=2)
        # pairs (c[t-1] -> y[t]): 0->1, 0->0, 1->1, 0->1, 0->0, undefined
        np.testing.assert_allclose(p[1:6], [1 / 2, 2 / 3, 1 / 2, 2 / 4, 3 / 5])
        self.assertTrue(np.isnan(p[6]))
        self.assertEqual(n.tolist(), [[2, 4], [1, 1]])
        s = bayes.beta_summary(3, 1)
        self.assertAlmostEqual(s["low"], 0.025 ** (1 / 3), places=9)
        self.assertAlmostEqual(bayes.log_score(np.array([0.8]), np.array([1.0]))[0], -math.log(0.8))

    def test_normal_inverse_gamma(self):
        x = np.random.default_rng(3).standard_normal(5000) + 0.2
        post = bayes.normal_inverse_gamma(x)
        self.assertAlmostEqual(post["mean"], x.sum() / 5030)
        self.assertGreater(post["p_positive"], 0.999)
        self.assertAlmostEqual(post["high"] - post["low"], 2 * 1.96 / math.sqrt(5000), delta=0.003)
        self.assertAlmostEqual(bayes.normal_inverse_gamma(np.array([]))["p_positive"], 0.5)

    def test_markov(self):
        p = np.array([[0.9, 0.1], [0.3, 0.7]])
        np.testing.assert_allclose(markov.stationary(p), [0.75, 0.25])
        np.testing.assert_allclose(markov.durations(p), [10, 10 / 3])
        n = markov.counts(np.array([0, 0, 1, -1, 1, 0]), 2)
        self.assertEqual(n.tolist(), [[1, 1], [1, 0]])
        np.testing.assert_allclose(markov.transition_matrix(n), [[0.5, 0.5], [2 / 3, 1 / 3]])
        rng = np.random.default_rng(1)
        self.assertGreater(markov.independence_test(markov.counts(rng.integers(0, 3, 3000), 3))["p"], 0.01)
        _, states = simulate_regimes(3000)
        self.assertLess(markov.independence_test(markov.counts(states, 2))["p"], 1e-10)

    def test_hmm_matches_brute_force_likelihood(self):
        r = np.array([0.3, -1.2, 2.0, 0.1])
        m = {"mu": np.array([0.1, -0.2]), "var": np.array([0.5, 2.0]), "p": np.array([[0.9, 0.1], [0.2, 0.8]]), "start": np.array([0.6, 0.4])}
        f = hmm._densities(r, m["mu"], m["var"])
        total, best = 0.0, (0.0, None)
        for code in range(16):
            s = [(code >> i) & 1 for i in range(4)]
            w = m["start"][s[0]] * f[0, s[0]] * np.prod([m["p"][s[i - 1], s[i]] * f[i, s[i]] for i in range(1, 4)])
            total += w
            best = max(best, (w, s))
        filt, pred, scale = hmm.run_filter(r, m)
        self.assertAlmostEqual(float(np.prod(scale)), total, places=14)
        self.assertEqual(hmm.viterbi(r, m).tolist(), best[1])
        np.testing.assert_allclose(pred[1:], filt @ m["p"])

    def test_hmm_recovers_regimes_and_likelihood_rises(self):
        r, states = simulate_regimes(4000)
        m = hmm.fit(r)
        np.testing.assert_allclose(np.sqrt(m["var"]), [0.5, 2.0], rtol=0.08)
        np.testing.assert_allclose(np.diag(m["p"]), [0.98, 0.95], atol=0.02)
        self.assertGreater(np.mean(hmm.viterbi(r, m) == states), 0.95)
        last = -math.inf
        for iters in (2, 5, 20):
            ll = hmm._em(r[:800], np.zeros(2), np.array([0.5, 3.0]), np.full((2, 2), 0.5), np.full(2, 0.5), 0.01, iters, -math.inf)["loglik"]
            self.assertGreaterEqual(ll, last - 1e-9)
            last = ll

    def test_volatility_target_charges_turnover(self):
        w = targeting.exposure(1.0, np.array([0.25, 2.0, 1.0]), 2.0)
        self.assertEqual(w.tolist(), [2.0, 0.5, 1.0])
        u = targeting.utility(w, np.zeros(3), np.full(3, 0.01), 0.0)
        np.testing.assert_allclose(u, [-2.0, -1.5, -0.5])

    def test_cards_are_complete_and_point_at_real_code(self):
        cards = models.cards()
        self.assertEqual(len({c["id"] for c in cards}), len(cards))
        for c in cards:
            for key in ("equations", "variables", "assumptions", "parameters", "estimation", "data", "limitations", "interpretation"):
                self.assertTrue(c[key], (c["id"], key))
            module, name = c["implementation"].split(":")
            self.assertTrue(callable(getattr(importlib.import_module(module), name)))
            for e in c["equations"]:
                self.assertEqual(e["text"].count("{"), e["text"].count("}"))


class ProtocolTests(unittest.TestCase):
    def test_every_generator_is_causal(self):
        """Changing day k and everything after it must not change any loss before day k."""
        base = simulate_garch(700, seed=20)
        a = daily(base)
        cut = 560
        changed = base.copy()
        changed[cut:] = simulate_garch(700, seed=99)[cut:] * 3
        b = daily(changed, seed=3)
        b.spread[cut:] *= 5
        train = protocol.train_mask(a, a.t[400])
        self.assertLessEqual(a.t[train].max(), a.t[400] - v.EMBARGO_SECONDS)
        self.assertEqual(set(SETTINGS), set(experiments.KINDS))
        for kind, cfg in SETTINGS.items():
            x, y = experiments.KINDS[kind](a, train, cfg), experiments.KINDS[kind](b, train, cfg)
            for group in [("losses", x["losses"], y["losses"])] + [(n, x["variants"][n], y["variants"][n]) for n in x["variants"]]:
                for name in group[1]:
                    # realised variance in this fixture smooths one day ahead, so compare up to cut - 1
                    np.testing.assert_array_equal(group[1][name][:cut - 1], group[2][name][:cut - 1], err_msg=f"{kind} {group[0]} {name}")
                    self.assertTrue(np.isfinite(group[1][name][400:]).all(), f"{kind} {group[0]} {name}")

    def test_pure_noise_is_not_promoted(self):
        rng = np.random.default_rng(31)
        for kind in ("bayes_direction", "markov_range", "ewma_variance"):
            rows = [protocol.evaluate(kind, daily(rng.standard_normal(1000), symbol=s), SETTINGS[kind], "platform") for s in ("A", "B", "C")]
            for r in protocol.judge(rows):
                self.assertNotEqual(r["status"], "EXPERIMENTAL", (kind, r["symbol"]))

    def test_real_structure_is_detected_but_never_validated(self):
        r, _ = simulate_regimes(1000, seed=5, sd=(0.4, 2.5))
        row = protocol.judge([protocol.evaluate("bayes_large_move", daily(r), SETTINGS["bayes_large_move"], "platform")])[0]
        self.assertIn(row["status"], ("EXPERIMENTAL", "INCONCLUSIVE"))
        self.assertTrue(row["gates"]["significance"])
        self.assertEqual(len(row["folds"]), 6)
        self.assertEqual(row["n"], sum(f["n"] for f in row["folds"]))
        self.assertEqual(row["p"], max(t["p"] for t in row["tests"].values()))

    def _row(self, symbol="X", **over):
        good = {"symbol": symbol, "n": 400, "p": 0.0001, "gain": 0.1, "long_run_sd": 1.0, "fold_share": 1.0,
                "variants": {"a": {"gain": 0.1}}, "replication": {"tests": {"b": {"mean": 0.1}}}}
        return {**good, **over}

    def test_gates(self):
        cases = [({}, "EXPERIMENTAL"), ({"n": 100}, "INCONCLUSIVE"), ({"p": 0.2}, "REJECTED"), ({"gain": -0.1, "p": 0.9}, "REJECTED"),
                 ({"fold_share": 0.5}, "INCONCLUSIVE"), ({"variants": {"costs x2": {"gain": -0.01}}}, "INCONCLUSIVE"),
                 ({"replication": None}, "INCONCLUSIVE"), ({"replication": {"tests": {"b": {"mean": -1}}}}, "INCONCLUSIVE")]
        for over, want in cases:
            self.assertEqual(protocol.judge([self._row(**over)])[0]["status"], want, over)

    def test_holm_counts_instruments_without_data(self):
        rows = protocol.judge([self._row("A", p=0.02)] + [self._row(s, p=None, n=0, gain=None) for s in "BCD"])
        self.assertAlmostEqual(rows[0]["holm_p"], 0.08)
        self.assertEqual(rows[0]["status"], "REJECTED")

    def test_overall_status(self):
        def rows(*status):
            return [{"status": s, "gates": {"sample": g}} for s, g in status]
        self.assertEqual(protocol.overall(rows(("EXPERIMENTAL", True), ("REJECTED", True))), "EXPERIMENTAL")
        self.assertEqual(protocol.overall(rows(("EXPERIMENTAL", True), ("REJECTED", True), ("REJECTED", True))), "INCONCLUSIVE")
        self.assertEqual(protocol.overall(rows(("REJECTED", True), ("INCONCLUSIVE", False))), "REJECTED")
        self.assertEqual(protocol.overall(rows(("INCONCLUSIVE", False))), "INCONCLUSIVE")


def make_spec(**over):
    spec = {"id": "QX-TEST-1", "title": "t", "family": "f", "mechanism": "m", "instruments": ["EURUSD", "XAUUSD"], "rules": {"x": 1},
            "data": {"development": "d"}, "pass_criteria": ["p"], "max_configs": 1, "comparator": "c", "novelty": "n", "lab": "volatility", "model": "ewma",
            "kind": "ewma_variance", "question": "q", "folds": "platform", "source": "cache", "settings": SETTINGS["ewma_variance"], "baselines": ["constant"],
            "baseline_note": "b", "loss": "QLIKE"}
    return {**spec, **over}


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.reg = registry.QuantRegistry(Path(self.tmp.name) / "quant" / "experiments.jsonl")

    def _load(self, symbol, source="cache"):
        return daily(simulate_garch(1000, seed=len(symbol) + ord(symbol[0])), symbol=symbol)

    def _run(self, spec):
        self.reg.preregister(spec, {"matches": []}, "")
        with mock.patch.object(data, "load", self._load), mock.patch.object(data, "fingerprint", lambda *a: {"f": "1"}):
            return runner.run(spec, self.reg, workers=1)

    def test_run_records_provenance_and_reproduces(self):
        spec = make_spec()
        doc = self._run(spec)
        state = self.reg.state(spec["id"])
        self.assertEqual(state["status"], "verdict")
        self.assertEqual(set(state["findings"]), {"EURUSD", "XAUUSD"})
        self.assertEqual(runner.digest(doc["result"]), state["result_sha256"])
        for key in ("code_sha256", "data_sha256", "numpy", "bootstrap_seed", "git"):
            self.assertIn(key, doc["provenance"])
        with mock.patch.object(data, "load", self._load), mock.patch.object(data, "fingerprint", lambda *a: {"f": "1"}):
            check = runner.verify(spec, self.reg, workers=1)
            self.assertTrue(all(x for k, x in check.items() if k != "id"), check)
            with self.assertRaises(registry.RegistryError):
                runner.run(spec, self.reg, workers=1)                                  # one run per registered spec
        self.assertEqual(len(self.reg.events()), 3)                                   # verify wrote nothing

    def test_changed_spec_is_refused(self):
        self.reg.preregister(make_spec(), {"matches": []}, "")
        with self.assertRaises(registry.RegistryError):
            runner.run(make_spec(question="different"), self.reg, workers=1)

    def test_sealed_data_unknown_kind_and_trading_verdicts_are_refused(self):
        for bad in ({"data": {"development": "d", "sealed": ["x"]}}, {"kind": "nope"}, {"question": ""}):
            with self.assertRaises(registry.RegistryError):
                self.reg.preregister(make_spec(**bad), {"matches": []}, "")
        with self.assertRaises(registry.RegistryError):
            self.reg.verdict(make_spec(), "VALIDATED", "", 1, "")

    def _concluded(self, findings):
        spec = make_spec()
        self.reg.preregister(spec, {"matches": []}, "")
        self.reg.start(spec)
        self.reg.conclude(spec, "EXPERIMENTAL", findings, "f.json", "0", "s")
        return spec

    def test_history_cannot_validate(self):
        spec = make_spec()
        self.reg.preregister(spec, {"matches": []}, "")
        self.reg.start(spec)
        with self.assertRaises(registry.RegistryError):
            self.reg.conclude(spec, "VALIDATED", {"EURUSD": "EXPERIMENTAL", "XAUUSD": "REJECTED"}, "f", "0", "s")
        with self.assertRaises(registry.RegistryError):
            self.reg.conclude(spec, "EXPERIMENTAL", {"EURUSD": "VALIDATED", "XAUUSD": "REJECTED"}, "f", "0", "s")
        with self.assertRaises(registry.RegistryError):
            self.reg.conclude(spec, "EXPERIMENTAL", {"EURUSD": "EXPERIMENTAL"}, "f", "0", "s")

    def test_forward_validation_needs_days_significance_and_runs_once(self):
        spec = self._concluded({"EURUSD": "EXPERIMENTAL", "XAUUSD": "REJECTED"})
        good = {"sufficient": True, "n": 80, "p": 0.001, "ci95": [0.01, 0.2]}
        with self.assertRaises(registry.RegistryError):
            self.reg.validate_forward(spec, {"EURUSD": {**good, "n": 20}})
        self.reg.validate_forward(spec, {"EURUSD": good})
        state = self.reg.state(spec["id"])
        self.assertEqual(state["findings"], {"EURUSD": "VALIDATED", "XAUUSD": "REJECTED"})
        with self.assertRaises(registry.RegistryError):
            self.reg.validate_forward(spec, {"EURUSD": good})

    def test_confirm_waits_for_data_dated_after_registration(self):
        spec = self._concluded({"EURUSD": "EXPERIMENTAL", "XAUUSD": "REJECTED"})
        with mock.patch.object(data, "load", self._load):
            out = runner.confirm(spec, self.reg)
        self.assertEqual((out["ready"], out["required"]), (False, 60))
        self.assertNotIn("p", json.dumps(out["forward_days"]))

    def test_shipped_specs_are_valid_and_package_never_touches_sealed_or_execution(self):
        for spec in registry.specs().values():
            self.assertEqual(registry.validate(spec), [], spec["id"])
        for path in Path(registry.__file__).parent.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"bars_presample|bars_ctrader|open_bars|order_send|import MetaTrader5|execution_policy", text), path.name)


class ApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from quant_research import api
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patch = mock.patch.dict("os.environ", {"TRADING_HUB_DATA_DIR": str(Path(self.tmp.name).resolve())})
        patch.start()
        self.addCleanup(patch.stop)
        app = FastAPI()
        app.include_router(api.router)
        self.client = TestClient(app)

    def test_empty_store_shows_no_results(self):
        body = self.client.get("/api/quant/overview").json()
        self.assertEqual(sum(body["counts"].values()), 0)
        self.assertEqual(body["market"], [])
        self.assertTrue(all(e["status"] is None and e["findings"] == [] for e in body["experiments"]))
        self.assertFalse(self.client.get("/api/quant/diagnostics").json()["available"])
        self.assertEqual(self.client.get("/api/quant/experiments/nope").status_code, 404)
        self.assertEqual(len(self.client.get("/api/quant/models").json()["models"]), len(models.cards()))

    def test_routes_are_read_only_and_owner_only(self):
        from quant_research import api
        for route in api.router.routes:
            self.assertEqual(route.methods, {"GET"})
        with mock.patch.dict("os.environ", {"TRADING_HUB_AUTH_MODE": "oidc"}):
            for path in ("overview", "models", "diagnostics", "experiments/QX-VOL-1"):
                self.assertEqual(self.client.get(f"/api/quant/{path}").status_code, 403)

    def test_recorded_result_is_served_and_tampering_is_visible(self):
        spec = registry.specs()["QX-VOL-1"]
        reg = registry.QuantRegistry()
        reg.preregister(spec, {"matches": []}, "x")
        load = lambda symbol, source="cache": daily(simulate_garch(1000, seed=sum(map(ord, symbol))), symbol=symbol)
        with mock.patch.object(data, "load", load), mock.patch.object(data, "fingerprint", lambda *a: {}):
            runner.run(spec, reg, workers=1)
        body = self.client.get("/api/quant/experiments/QX-VOL-1").json()
        self.assertEqual(body["integrity"], {"spec_unchanged": True, "result_intact": True})
        self.assertEqual(len(body["result"]["instruments"]), 16)
        overview = self.client.get("/api/quant/overview").json()
        self.assertEqual(sum(overview["counts"].values()), 1)
        self.assertEqual(overview["coverage"]["instrument_tests"], 16)
        path = registry.root() / "runs" / reg.state("QX-VOL-1")["result_file"]
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["result"]["instruments"][0]["p"] = 0.0
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.assertFalse(self.client.get("/api/quant/experiments/QX-VOL-1").json()["integrity"]["result_intact"])

    def test_laboratories_do_not_overclaim(self):
        from quant_research import labs
        self.assertEqual([x["id"] for x in labs.LABS if x["state"] == "OPERATIONAL"], ["volatility", "probability", "regime"])
        self.assertEqual({c["status"] for c in next(x for x in labs.LABS if x["id"] == "derivatives")["capabilities"]}, {"NO_DATA"})

    def test_garch_pass_carries_the_constant_variance_caution(self):
        from quant_research import api
        rows = [{"id": "QX-VOL-2", "findings": [{"symbol": "US500", "status": "EXPERIMENTAL"}, {"symbol": "EURUSD", "status": "REJECTED"}]}]
        weak = {"instruments": {"US500": {"garch_vs_constant": {"p": 0.061}}}}
        self.assertIn("not evidence of dynamics", api.cautions(rows, weak)["QX-VOL-2"])
        self.assertNotIn("EURUSD", api.cautions(rows, weak)["QX-VOL-2"])
        self.assertIn("also beats", api.cautions(rows, {"instruments": {"US500": {"garch_vs_constant": {"p": 0.01}}}})["QX-VOL-2"])
        self.assertIn("not checked", api.cautions(rows, None)["QX-VOL-2"])
        self.assertEqual(api.cautions([{"id": "QX-VOL-2", "findings": []}], weak), {})

    def test_garch_vs_constant_detects_dynamics(self):
        from quant_research import diagnostics
        x = diagnostics.garch_vs_constant(daily(simulate_garch(1000, seed=5)))
        self.assertGreater(x["n"], 250)
        self.assertLess(x["p"], 0.05)

    def test_diagnostics_for_one_instrument(self):
        from quant_research import diagnostics
        with mock.patch.object(data, "load", lambda s: daily(simulate_garch(800), symbol=s)), mock.patch.object(data, "fingerprint", lambda *a: {}):
            out = diagnostics.one("EURUSD")
        json.dumps(out, allow_nan=False)
        self.assertAlmostEqual(sum(out["probability"]["distribution"]["normal"]), 1, places=6)
        self.assertAlmostEqual(sum(out["probability"]["distribution"]["observed"]), 1, places=6)
        self.assertEqual(len({len(x) for x in out["volatility"]["series"].values()}), 1)
        self.assertAlmostEqual(sum(out["regime"]["markov"]["stationary"]), 1, places=6)


if __name__ == "__main__":
    unittest.main()
