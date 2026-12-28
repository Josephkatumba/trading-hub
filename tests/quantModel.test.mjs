import test from "node:test";
import assert from "node:assert/strict";
import { typeset, niceTicks, pValue, signed, headline, conclusion, compareRows, experimentStats, STATUS } from "../src/app/quantModel.mjs";

test("typeset renders scripts and fractions, and escapes text", () => {
  assert.equal(typeset("σ^{2}_{t-1}"), 'σ<span class="mstack"><sup>2</sup><sub>t-1</sub></span>');
  assert.equal(typeset("r_{t}"), "r<sub>t</sub>");
  assert.equal(typeset("\\frac{a_{0}}{b}"), '<span class="mfrac"><span>a<sub>0</sub></span><span>b</span></span>');
  assert.equal(typeset("x < y"), "x &lt; y");
  assert.equal(typeset("<img>_{<b>}"), "&lt;img&gt;<sub>&lt;b&gt;</sub>");
});
test("ticks are round and inside the range", () => {
  assert.deepEqual(niceTicks(0, 1), [0, 0.25, 0.5, 0.75, 1]);
  for (const v of niceTicks(-0.37, 2.9)) assert.ok(v >= -0.37 && v <= 2.9);
  assert.ok(niceTicks(3, 3).length);
});
test("missing numbers are never shown as zero", () => {
  assert.equal(pValue(null), "—"); assert.equal(signed(undefined), "—"); assert.equal(signed(NaN), "—");
  assert.equal(pValue(0.00001), "< 0.0001"); assert.equal(signed(-0.5, 1), "−0.5");
});
const f = o => ({ symbol: "XAUUSD", n: 400, p: 0.001, holm_p: 0.01, t: 3, gain: 0.1, binding: "base_rate", failed: [], status: "EXPERIMENTAL", ...o });
const overview = (experiments, counts) => ({ experiments, finding_counts: { EXPERIMENTAL: 0, INCONCLUSIVE: 0, REJECTED: 0, VALIDATED: 0, ...counts }, coverage: { instrument_tests: 3 }, programme: { survive: [], tests: 3 }, min_forward_days: 60 });
test("headline never claims validation from history", () => {
  assert.match(headline(overview([{ status: null }])).title, /No QUANT experiment has been run/);
  assert.equal(headline(overview([{ status: "EXPERIMENTAL" }], { EXPERIMENTAL: 3 })).title, "No QUANT model is validated.");
  assert.match(headline(overview([{ status: "VALIDATED" }], { VALIDATED: 1 })).title, /^1 of 3/);
});
test("conclusions follow the recorded gates", () => {
  assert.match(conclusion(f({ n: 64, failed: ["sample", "significance"], status: "INCONCLUSIVE" })), /Only 64/);
  assert.match(conclusion(f({ status: "REJECTED", failed: ["significance"], holm_p: 0.4 })), /not significantly/);
  assert.match(conclusion(f({ status: "REJECTED", failed: ["significance"], gain: -1 })), /^No better/);
  assert.match(conclusion(f({ status: "INCONCLUSIVE", failed: ["stability"] })), /fails: stable across folds/);
  assert.equal(conclusion(f({ p: null })), "Not enough history to test.");
});
test("comparison keeps untested instruments empty", () => {
  const a = { id: "A", findings: [f({}), f({ symbol: "EURUSD", t: 1, gain: -1, status: "REJECTED" })] }, b = { id: "B", findings: [f({})] };
  const c = compareRows([a, b], ["A", "B", "gone"]);
  assert.equal(c.picked.length, 2);
  assert.equal(c.rows.find(r => r.symbol === "EURUSD").cells[1], null);
  assert.deepEqual(experimentStats(a), { tests: 2, passed: 1, better: 1, medianT: 2 });
  assert.equal(experimentStats({ findings: [] }).medianT, null);
  assert.deepEqual(Object.keys(STATUS), ["EXPERIMENTAL", "INCONCLUSIVE", "REJECTED", "VALIDATED"]);
});
