import { test, expect } from "@playwright/test";

// Test fixture only: shapes match backend/quant_research/api.py. Never shipped in the app.
const finding = (symbol, status, o = {}) => ({ symbol, asset_class: "Metals", n: 386, gain: 0.06, ci95: [0.02, 0.1], t: 3.7, p: 0.0001, holm_p: 0.001, binding: "frequencies", fold_share: 0.83, failed: status === "REJECTED" ? ["significance"] : [], status, ...o });
const exp = (id, status, findings, o = {}) => ({ id, title: "Title " + id, lab: "regime", model: "markov", question: "Q?", baselines: ["frequencies"], source: "cache", instruments: findings.map(f => f.symbol), loss: "log", stage: "verdict", status, summary: "Summary " + id, updated_at: "2026-12-28T10:00:00+00:00", findings, ...o });
const experiments = [exp("QX-REG-2", "EXPERIMENTAL", [finding("XAUUSD", "EXPERIMENTAL"), finding("EURUSD", "REJECTED", { gain: -0.01, ci95: [-0.05, 0.03], t: -0.4, p: 0.6, holm_p: 1 })]),
  exp("QX-VOL-2", "INCONCLUSIVE", [finding("XAUUSD", "EXPERIMENTAL")], { lab: "volatility", model: "garch11" })];
const labs = [["volatility", "Volatility Lab", "OPERATIONAL"], ["derivatives", "Derivatives and Options Lab", "NO_DATA"]].map(([id, name, state]) => ({ id, name, state, purpose: "p", data: "d", capabilities: [{ name: "Black-Scholes", status: state === "NO_DATA" ? "NO_DATA" : "AVAILABLE", note: "" }] }));
const overview = { counts: { EXPERIMENTAL: 1, INCONCLUSIVE: 1, REJECTED: 0, VALIDATED: 0 }, experiments, finding_counts: { EXPERIMENTAL: 2, INCONCLUSIVE: 0, REJECTED: 1, VALIDATED: 0 },
  coverage: { instrument_tests: 3, enough_data: 3, out_of_sample_days: 1158, instruments: 2, forward_confirmed: 0 }, programme: { tests: 3, passed_gates: 2, survive: ["QX-REG-2|XAUUSD"], adjusted: {} },
  cautions: { "QX-VOL-2": "Not evidence of dynamics." }, labs, market: [], diagnostics_at: null, gates: "gates", min_forward_days: 60 };
const model = { id: "markov", lab: "regime", name: "Markov transition matrix", equations: [{ label: "Estimate", text: "p_{ij} = \\frac{n_{ij}}{n_{i}}" }], variables: { n: "count" }, parameters: [], assumptions: ["a"], limitations: ["l"], estimation: "e", data: "d", interpretation: "i", implementation: "x:y" };
const tests = { frequencies: { mean: 0.06, p: 0.0001 } }, gates = { sample: true, significance: true, stability: true, robustness: true, replication: true };
const detail = { spec: { ...experiments[0], mechanism: "m", novelty: "n", data: { development: "dev" }, rules: { estimation: "e", information: "i", costs: "none" }, baseline_note: "b", kind: "markov_range" }, state: { verdict: "EXPERIMENTAL", summary: "Summary", hash: "a".repeat(64), result_sha256: "b".repeat(64), findings: { XAUUSD: "EXPERIMENTAL", EURUSD: "REJECTED" } }, history: [{ event: "preregistered", at: "2026-12-28T10:00:00+00:00" }],
  result: { instruments: experiments[0].findings.map(f => ({ ...f, tests, mean_loss: { model: 1, frequencies: 1.06 }, folds: [{ start: 1.73e9, end: 1.738e9, n: 64, n_train: 285, gains: { frequencies: 0.1 }, params: { diagonal: [0.4, 0.3] } }], variants: { "2 states": { gain: 0.05 } }, in_sample: null, replication: null, curve: [[1.73e9, 0], [1.731e9, 1], [1.732e9, 2]], gates, days_for_80pct_power: 300 })) },
  provenance: { run_at: "2026-12-28T10:00:00+00:00", bootstrap_seed: 7, code_sha256: "c".repeat(64), git: { commit: "abcdef" } }, model, caution: null, integrity: { spec_unchanged: true, result_intact: true } };

async function open(page, path, quant = true) {
  const errors = [], writes = [];
  page.on("pageerror", e => errors.push(e.message));
  page.on("request", r => { if (r.url().includes("/api/quant") && r.method() !== "GET") writes.push(r.url()); });
  await page.addInitScript(() => localStorage.setItem("th_engine_url", location.origin));
  await page.route("**/api/**", route => {
    const p = new URL(route.request().url()).pathname;
    if (p.startsWith("/api/quant") && !quant) return route.fulfill({ status: 404, contentType: "application/json", body: "{}" });
    const body = p === "/api/quant/overview" ? overview : p === "/api/quant/models" ? { models: [{ ...model, experiments: [experiments[0]] }] } : p.startsWith("/api/quant/experiments/") ? detail : p === "/api/quant/diagnostics" ? { available: false, reason: "No diagnostics recorded yet." } : {};
    return route.fulfill({ contentType: "application/json", body: JSON.stringify(body) });
  });
  await page.goto(path);
  return { errors, writes };
}

test("quant: dashboard, comparison, record and models come from the registry", async ({ page }) => {
  const seen = await open(page, "/#/overview");
  await page.keyboard.press("q");
  await expect(page.locator(".page h1")).toHaveText("QUANT");
  await expect(page.locator("#qBody")).toContainText("No QUANT model is validated.");
  await expect(page.locator("#qBody")).toContainText("Caution, QX-VOL-2.");
  await expect(page.locator(".q-matrix .q-cell")).toHaveCount(3);
  await page.locator('[data-seg="qView"] [data-v="experiments"]').click();
  await page.locator('[data-pick="QX-REG-2"]').check();
  await page.locator('[data-pick="QX-VOL-2"]').check();
  await expect(page.locator("#qCmp")).toContainText("not tested");
  await page.locator('.q-link[data-exp="QX-REG-2"]').click();
  await expect(page.locator(".q-sec")).toHaveCount(13);
  await expect(page.locator(".mfrac").first()).toBeVisible();
  await page.locator('.q-forest button', { hasText: "EURUSD" }).click();
  await expect(page.locator(".q-paper")).toContainText("No better against the hardest baseline");
  await page.locator('[data-seg="qView"] [data-v="models"]').click();
  await expect(page.locator(".q-model")).toContainText("Markov transition matrix");
  await page.locator('[data-seg="qView"] [data-v="reports"]').click();
  await expect(page.locator(".q-paper")).toContainText("survives the correction");
  expect(seen.errors).toEqual([]); expect(seen.writes).toEqual([]);
});

test("quant: missing data, diagnostics or endpoint is stated, never filled in", async ({ page }) => {
  const seen = await open(page, "/#/quant?view=labs&lab=derivatives");
  await expect(page.locator("#qBody")).toContainText("This laboratory cannot run");
  await page.locator('[data-seg="qLab"] [data-v="volatility"]').click();
  await expect(page.locator("#qDiag")).toContainText("No diagnostics recorded yet.");
  expect(seen.errors).toEqual([]);
});

test("quant: an engine without the endpoint asks for a restart", async ({ page }) => {
  const seen = await open(page, "/#/quant", false);
  await expect(page.locator("#qBody")).toContainText("Restart the engine");
  expect(seen.errors).toEqual([]);
});
