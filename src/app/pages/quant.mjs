// QUANT: mathematical and statistical research. Read-only view of recorded experiments and diagnostics.
import "../quant.css";
import * as store from "../store.mjs";
import { engineFetch } from "../../engine.js";
import { esc, fmt, icon, badge, guard, empty, unavailable, skeleton, seg, stat, panel, sourceNote } from "../ui.mjs";
import { STATUS, GATE_LABEL, typeset, pValue, signed, day, tradingDay, headline, conclusion, compareRows, experimentStats } from "../quantModel.mjs";
import { lineChart, barChart } from "../quantCharts.mjs";

export const subtitle = "Mathematical and statistical research";
export const need = ["quant", "quantModels"];

const VIEWS = [["dashboard", "Dashboard"], ["labs", "Laboratories"], ["experiments", "Experiments"], ["models", "Models"], ["reports", "Reports"]];
const CAP = { AVAILABLE: ["good", "Available"], UTILITY: ["info", "Maths only"], PLANNED: ["muted", "Not built"], NO_DATA: ["warn", "No data"] };
const LAB_STATE = { OPERATIONAL: ["good", "Operational"], PLANNED: ["muted", "Not built"], NO_DATA: ["warn", "No data"] };
const PROXY_UNIT = "lower loss is better; gain = baseline loss − model loss";
const words = s => String(s ?? "").replace(/_/g, " ");
const status = s => s ? badge(s, STATUS[s]?.kind) : badge("Not run", "muted");
const pct = (v, d = 0) => v == null ? "—" : (100 * v).toFixed(d) + "%";
const equations = m => `<dl class="q-eqs">${m.equations.map(e => `<dt>${esc(e.label)}</dt><dd class="q-eq">${typeset(e.text)}</dd>`).join("")}</dl>`;
const list = x => `<ul class="q-list">${x.map(v => `<li>${esc(v)}</li>`).join("")}</ul>`;

function modelCard(m, open = false) {
  return `<details class="q-model" ${open ? "open" : ""}><summary><b>${esc(m.name)}</b><span class="muted">${esc(m.interpretation)}</span></summary><div class="q-model-b">
    ${equations(m)}
    <div class="q-cols"><div><h4>Variables</h4><dl class="q-vars">${Object.entries(m.variables).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl></div>
    <div><h4>Parameters</h4><dl class="q-vars">${m.parameters.map(p => `<dt>${esc(p.name)}</dt><dd><b>${esc(p.value)}</b> · ${esc(p.meaning)}</dd>`).join("")}</dl></div>
    <div><h4>Assumptions</h4>${list(m.assumptions)}</div><div><h4>Limitations</h4>${list(m.limitations)}</div>
    <div><h4>Estimation</h4><p>${esc(m.estimation)}</p></div><div><h4>Data</h4><p>${esc(m.data)}</p><p class="mono muted">${esc(m.implementation)}</p></div></div></div></details>`;
}

const caution = (id, t) => t ? `<div class="banner warn mt">${icon("info")}<div><b>Caution, ${esc(id)}.</b> ${esc(t)}</div></div>` : "";
const labCard = l => `<button class="q-lab" data-lab="${l.id}"><span class="q-lab-h"><b>${esc(l.name)}</b>${badge(LAB_STATE[l.state][1], LAB_STATE[l.state][0])}</span><p>${esc(l.purpose)}</p><small>${l.capabilities.filter(c => c.status === "AVAILABLE").length} of ${l.capabilities.length} capabilities available</small></button>`;
const capabilities = l => `<ul class="q-caps">${l.capabilities.map(c => `<li>${badge(CAP[c.status][1], CAP[c.status][0])}<span><b>${esc(c.name)}</b>${c.note ? `<small>${esc(c.note)}</small>` : ""}</span></li>`).join("")}</ul>${sourceNote("Data: " + esc(l.data) + ". “Maths only” means tested code without a laboratory view.")}`;

// Instruments × experiments. Letters carry the status as well as colour.
function matrix(rows) {
  const done = rows.filter(e => e.findings.length);
  if (!done.length) return empty("No finished experiment");
  const groups = {};
  for (const e of done) for (const f of e.findings) (groups[f.asset_class] ||= new Set()).add(f.symbol);
  return `<div class="tbl-wrap"><table class="tbl q-matrix"><thead><tr><th>Instrument</th>${done.map(e => `<th class="c"><button data-exp="${e.id}" title="${esc(e.title)}">${esc(e.id.replace("QX-", ""))}</button></th>`).join("")}</tr></thead><tbody>
    ${Object.entries(groups).sort().map(([g, set]) => `<tr class="grp"><td colspan="${done.length + 1}">${esc(g)}</td></tr>` + [...set].sort().map(s => `<tr><td><b>${esc(s)}</b></td>${done.map(e => {
      const f = e.findings.find(x => x.symbol === s);
      return `<td class="c">${f ? `<button class="q-cell ${STATUS[f.status].kind}" data-exp="${e.id}" data-sym="${esc(s)}" title="${esc(`${e.title} · ${s}: ${f.status}. ${conclusion(f)}`)}" aria-label="${esc(`${e.id} ${s} ${f.status}`)}">${STATUS[f.status].mark}</button>` : '<span class="na">·</span>'}</td>`;
    }).join("")}</tr>`).join("")).join("")}</tbody></table></div>
    <div class="q-key">${Object.entries(STATUS).map(([k, v]) => `<span><i class="q-cell ${v.kind}">${v.mark}</i><b>${k[0] + k.slice(1).toLowerCase()}</b> ${v.text}</span>`).join("")}</div>`;
}

const experimentTable = (rows, pick = null) => `<div class="tbl-wrap"><table class="tbl"><thead><tr>${pick ? "<th></th>" : ""}<th>Experiment</th><th>Status</th><th class="r">Passed</th><th class="r">Beat baseline</th><th class="r">Median t</th><th>Completed</th></tr></thead><tbody>
  ${rows.map(e => { const s = experimentStats(e); return `<tr class="click" data-exp="${e.id}">${pick ? `<td><input type="checkbox" data-pick="${e.id}" aria-label="Compare ${e.id}" ${pick.includes(e.id) ? "checked" : ""}></td>` : ""}
    <td><button class="q-link" data-exp="${e.id}">${esc(e.title)}</button><br><span class="muted mono">${esc(e.id)}</span></td><td>${status(e.status)}</td><td class="r">${s.tests ? `${s.passed} / ${s.tests}` : "—"}</td><td class="r">${s.tests ? `${s.better} / ${s.tests}` : "—"}</td><td class="r">${signed(s.medianT, 2)}</td><td class="muted">${e.status ? fmt.date(e.updated_at) : "—"}</td></tr>`; }).join("")}</tbody></table></div>`;

// Confidence intervals on one scale. All rows of one experiment share the same loss, so they are comparable.
function forest(rows, sym) {
  const ok = rows.filter(r => r.ci95);
  if (!ok.length) return empty("No instrument had enough data");
  const lim = Math.max(...ok.flatMap(r => r.ci95.map(Math.abs))), x = v => 50 + 50 * v / lim;
  return `<div class="q-forest"><div class="q-axis"><span></span><span class="q-ax"><i>baseline better</i><i>0</i><i>model better</i></span><span>gain</span><span>t</span><span>Holm p</span><span></span></div>${rows.map(r => `<button data-pickSym="${esc(r.symbol)}" class="${r.symbol === sym ? "on" : ""}" title="${esc(conclusion(r))}"><b>${esc(r.symbol)}</b>
    <span class="q-track"><em></em>${r.ci95 ? `<i style="left:${x(r.ci95[0])}%;width:${Math.max(.4, x(r.ci95[1]) - x(r.ci95[0]))}%"></i><u style="left:${x(r.gain)}%"></u>` : ""}</span><span class="num">${signed(r.gain)}</span><span class="num">${signed(r.t, 2)}</span><span class="num">${pValue(r.holm_p)}</span>${status(r.status)}</button>`).join("")}</div>`;
}

export function mount(root, { params, go }) {
  const view = VIEWS.some(v => v[0] === params.view) ? params.view : "dashboard";
  let clean = [], alive = true, pick = [], token = 0;
  const reset = () => { clean.forEach(f => f()); clean = []; };
  const nav = p => go("quant", p);
  root.innerHTML = `<div class="ph"><div><h1>QUANT</h1><p>Volatility, probability and market regimes, studied with registered experiments. Every result is compared with simple baselines out of sample. Research only: nothing here creates signals or orders.</p></div>
    <div class="ph-a">${seg("qView", VIEWS, view)}</div></div><div id="qBody"></div>`;
  const body = root.querySelector("#qBody");
  root.querySelectorAll('[data-seg="qView"] button').forEach(b => b.onclick = () => nav({ view: b.dataset.v }));
  // Delegated navigation: experiments, laboratories.
  root.addEventListener("click", e => {
    if (e.target.closest("[data-pick], summary")) return;
    const x = e.target.closest("[data-exp]"), l = e.target.closest("[data-lab]");
    if (x) nav({ view: "experiments", id: x.dataset.exp, ...(x.dataset.sym ? { symbol: x.dataset.sym } : {}) });
    else if (l) nav({ view: "labs", lab: l.dataset.lab, ...(params.symbol ? { symbol: params.symbol } : {}) });
  });

  const overview = render => {
    const e = store.get("quant");
    if (e.data && !e.data.experiments) { body.innerHTML = unavailable("QUANT research", "This engine version has no QUANT endpoint yet. Restart the engine to load it."); return; }
    if (!e.data && /404/.test(e.error || "")) { body.innerHTML = unavailable("QUANT research", "This engine version has no QUANT endpoint yet. Restart the engine to load it."); return; }
    body.innerHTML = guard(e, render, "QUANT research");
  };

  function dashboard() {
    overview(o => {
      const h = headline(o), c = o.counts, m = o.market, done = o.experiments.filter(e => e.status);
      const latest = [...done].sort((a, b) => String(b.updated_at).localeCompare(String(a.updated_at)));
      const survive = o.programme.survive.map(k => k.replace("|", " · "));
      return `<div class="banner ${h.tone}">${icon("info")}<div><b>${esc(h.title)}</b> ${esc(h.body)}</div></div>
        ${Object.entries(o.cautions || {}).map(([k, t]) => caution(k, t)).join("")}<div class="stats mt">${stat({ label: "Experiments", value: done.length, sub: `${o.experiments.length} specified`, cls: "hero" })}${["EXPERIMENTAL", "INCONCLUSIVE", "REJECTED", "VALIDATED"].map(s => stat({ label: s[0] + s.slice(1).toLowerCase(), value: c[s], sub: `${o.finding_counts[s]} instrument tests`, title: STATUS[s].text })).join("")}${stat({ label: "Out-of-sample days", value: fmt.int(o.coverage.out_of_sample_days), sub: `${o.coverage.enough_data} of ${o.coverage.instrument_tests} tests had enough`, title: "Sum over every instrument test" })}</div>
        <div class="grid g-12 mt">
          <div class="c-7">${panel({ kicker: "Validation coverage", title: "Findings by instrument and experiment", cls: "accent", body: matrix(o.experiments) })}
          <div class="mt">${panel({ kicker: "Statistical confidence", title: "What survives a correction for every test", body: `<p>${o.programme.passed_gates} instrument tests passed their own experiment's gates. Correcting for all ${o.programme.tests} tests together leaves <b>${survive.length}</b>.</p>${survive.length ? `<div class="q-chips">${survive.map(s => `<span class="chip">${esc(s)}</span>`).join("")}</div>` : ""}` })}</div></div>
          <div class="c-5">${panel({ kicker: "Latest", title: "Completed experiments", body: done.length ? `<div class="q-latest">${latest.map(e => `<button data-exp="${e.id}"><span><b>${esc(e.title)}</b>${status(e.status)}</span><p>${esc(e.summary)}</p></button>`).join("")}</div>` : empty("No finished experiment") })}
          </div>
          <div class="c-12">${panel({ kicker: "Volatility and regimes", title: "Market state on the last day of stored data", body: m.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Instrument</th><th>Class</th><th class="r">EWMA vol, yearly</th><th class="r">GARCH vol, yearly</th><th class="r">EWMA percentile</th><th class="r">GARCH <span class="q-sym">α + β</span></th><th class="r">P(turbulent)</th><th>Daily range</th><th>Data to</th></tr></thead><tbody>${m.map(x => `<tr class="click" data-diag="${esc(x.symbol)}"><td><button class="q-link">${esc(x.symbol)}</button></td><td class="muted">${esc(x.asset_class)}</td><td class="r">${(x.ewma * x.annualisation).toFixed(1)}%</td><td class="r">${(x.garch * x.annualisation).toFixed(1)}%</td><td class="r">${pct(x.percentile)}</td><td class="r">${x.persistence.toFixed(3)}</td><td class="r">${pct(x.turbulent)}</td><td>${esc(x.range_state)}</td><td class="muted">${tradingDay(x.last_day)}</td></tr>`).join("")}</tbody></table></div>${sourceNote("Full-sample descriptive fits, not live values. The bar store is refreshed manually, so check the date. Yearly = daily volatility × √252 (√365 for crypto).")}` : empty("No diagnostics recorded", "Run: python -m quant_research.cli diagnostics") })}</div>
          <div class="c-12"><h3 class="q-h">Laboratories</h3><div class="q-labs">${o.labs.map(labCard).join("")}</div></div>
        </div>`;
    });
    body.querySelectorAll("[data-diag]").forEach(r => r.onclick = () => nav({ view: "labs", lab: "volatility", symbol: r.dataset.diag }));
  }

  // ----- laboratories -----
  async function labs() {
    const my = ++token;
    overview(o => {
      const l = o.labs.find(x => x.id === params.lab) || o.labs[0], ex = o.experiments.filter(e => e.lab === l.id);
      const mods = (store.data("quantModels")?.models || []).filter(m => m.lab === l.id);
      return `<div class="toolbar">${seg("qLab", o.labs.map(x => [x.id, esc(x.name.replace(/ Lab$/, ""))]), l.id)}</div>
        <div class="q-labhead"><div><h2>${esc(l.name)}</h2><p>${esc(l.purpose)}</p></div>${badge(LAB_STATE[l.state][1], LAB_STATE[l.state][0])}</div>
        ${l.state === "OPERATIONAL" ? '<div id="qDiag">' + skeleton(6) + "</div>" : `<div class="banner">${icon("info")}<div><b>${l.state === "NO_DATA" ? "This laboratory cannot run: its data does not exist on the platform." : "This laboratory is not built yet."}</b> The list shows what exists and what is missing.</div></div>`}
        <div class="grid g-12 mt">${ex.length ? `<div class="c-12">${panel({ kicker: "Evidence", title: "Registered experiments", cls: "flush", body: experimentTable(ex) })}${ex.map(e => caution(e.id, o.cautions?.[e.id])).join("")}</div>` : ""}
          ${mods.length ? `<div class="c-7">${panel({ kicker: "Mathematics", title: "Models used here", body: mods.map(m => modelCard(m)).join("") })}</div>` : ""}
          <div class="${mods.length ? "c-5" : "c-12"}">${panel({ kicker: "Capabilities", title: "What is implemented", body: capabilities(l) })}</div></div>`;
    });
    body.querySelectorAll('[data-seg="qLab"] button').forEach(b => b.onclick = () => nav({ view: "labs", lab: b.dataset.v, ...(params.symbol ? { symbol: params.symbol } : {}) }));
    const box = body.querySelector("#qDiag");
    if (!box) return;
    let d;
    try { d = await engineFetch("/api/quant/diagnostics?symbol=" + encodeURIComponent(params.symbol || "XAUUSD")); }
    catch (e) { if (alive && my === token) box.innerHTML = unavailable("Diagnostics", e.status ? `Engine returned ${e.status}.` : "Engine unreachable."); return; }
    if (!alive || my !== token) return;
    if (!d.available) { box.innerHTML = unavailable("Diagnostics", d.reason || "None recorded."); return; }
    reset();
    const lab = params.lab || "volatility";
    box.innerHTML = `<div class="toolbar"><label class="field">Instrument <select id="qSym">${d.symbols.map(s => `<option ${s.symbol === d.symbol ? "selected" : ""}>${esc(s.symbol)}</option>`).join("")}</select></label><span class="chip">Data ${tradingDay(d.first_day)} to <b>${tradingDay(d.last_day)}</b></span><span class="chip">${fmt.int(d.days)} days</span><span class="chip">Describes the past, in sample</span></div><div id="qLabBody"></div>`;
    box.querySelector("#qSym").onchange = e => nav({ view: "labs", lab, symbol: e.target.value });
    ({ volatility: volLab, probability: probLab, regime: regLab })[lab](box.querySelector("#qLabBody"), d);
  }

  const test = (name, t, note) => `<tr><td>${name}</td><td class="r">${t.stat.toFixed(2)}</td><td class="r">${pValue(t.p)}</td><td class="muted">${note}</td></tr>`;
  function volLab(el, d) {
    const v = d.volatility, g = v.garch, k = v.annualisation, yr = x => (x * k).toFixed(1) + "%";
    const se = n => g.se ? ` ± ${(1.96 * g.se[n]).toFixed(3)}` : "";
    el.innerHTML = `<div class="stats s5">${stat({ label: "EWMA, next day", value: v.next.ewma.toFixed(2) + "%", sub: yr(v.next.ewma) + " yearly" })}${stat({ label: "GARCH, next day", value: v.next.garch.toFixed(2) + "%", sub: yr(v.next.garch) + " yearly" })}${stat({ label: "21-day average", value: v.next.rolling.toFixed(2) + "%", sub: yr(v.next.rolling) + " yearly" })}${stat({ label: "Long-run level", value: Math.sqrt(g.long_run_variance).toFixed(2) + "%", sub: "GARCH, daily" })}${stat({ label: "Shock half-life", value: g.half_life ? g.half_life.toFixed(1) + " d" : "—", sub: `EWMA ${v.ewma_half_life.toFixed(1)} d` })}</div>
      <div class="grid g-12 mt"><div class="c-12">${panel({ kicker: "Daily volatility, percent", title: "One-day forecasts and what then happened", body: '<div id="qc1"></div>' })}</div>
      <div class="c-6">${panel({ kicker: "Volatility clustering", title: "Autocorrelation of absolute returns", body: '<div id="qc2"></div>' + sourceNote("Dashed lines: 95% band for no autocorrelation. Bars above it for many lags mean large moves follow large moves.") })}</div>
      <div class="c-6">${panel({ kicker: "GARCH", title: "Expected daily volatility over the next 20 days", body: '<div id="qc3"></div>' })}</div>
      <div class="c-6">${panel({ kicker: "GARCH(1,1)", title: "Estimated parameters, 95% robust intervals", body: `<div class="kv"><div><span>ω</span><b>${g.omega.toFixed(4)}${se("omega")}</b></div><div><span>α</span><b>${g.alpha.toFixed(3)}${se("alpha")}</b></div><div><span>β</span><b>${g.beta.toFixed(3)}${se("beta")}</b></div><div><span>α + β</span><b>${g.persistence.toFixed(3)}</b></div></div>${g.se ? "" : sourceNote("A parameter sits at its limit, so standard errors are not defined.")}` })}</div>
      <div class="c-6">${panel({ kicker: "Diagnostics", title: "Tests", cls: "flush", body: `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Test</th><th class="r">Statistic</th><th class="r">p</th><th>Small p means</th></tr></thead><tbody>${test("ARCH-LM, returns", v.arch_lm, "volatility clusters")}${test("GARCH vs constant variance", g.diagnostics.lr_vs_constant, "GARCH fits better")}${test("ARCH-LM, residuals", g.diagnostics.arch_lm_z, "clustering left unexplained")}${test("Ljung-Box, squared residuals", g.diagnostics.ljung_box_z2, "clustering left unexplained")}${test("Jarque-Bera, residuals", g.diagnostics.jarque_bera_z, "residuals are not normal")}</tbody></table></div>` })}</div></div>`;
    const s = v.series, c = id => el.querySelector(id);
    clean.push(lineChart(c("#qc1"), { t: s.t, label: "Volatility forecasts and realised volatility", min: 0, height: 250, series: [{ name: "Realised, 15-minute", cls: "s3", values: s.realised, dots: true }, { name: "EWMA forecast", cls: "s1", values: s.ewma }, { name: "GARCH forecast", cls: "s2", values: s.garch }] }),
      barChart(c("#qc2"), { bars: v.acf_abs.map((x, i) => ({ label: String(i + 1), title: `Lag ${i + 1}`, value: x })), band: v.acf_band, label: "Autocorrelation of absolute returns by lag", names: ["Autocorrelation"], xTitle: "Lag", every: 2 }),
      lineChart(c("#qc3"), { t: v.term_structure.map((_, i) => i + 1), dateFmt: n => "Day " + n, fmt: v => v.toFixed(3), label: "GARCH volatility term structure", height: 190, series: [{ name: "Expected volatility", cls: "s2", values: v.term_structure }] }));
  }

  const posterior = (x, title, note) => `<table class="tbl"><thead><tr><th>${title}</th><th class="r">Days</th><th class="r">Events</th><th class="r">Probability</th><th class="r">95% interval</th></tr></thead><tbody>${x.cells.map((c, i) => `<tr class="${i === x.today ? "q-today" : ""}"><td>${esc(c.condition)}${i === x.today ? " " + badge("Last day", "info") : ""}</td><td class="r">${c.days}</td><td class="r">${c.events}</td><td class="r"><b>${pct(c.mean, 1)}</b></td><td class="r">${pct(c.low, 1)} to ${pct(c.high, 1)}</td></tr>`).join("")}<tr><td class="muted">Any day (base rate)</td><td></td><td></td><td class="r">${pct(x.base_rate, 1)}</td><td></td></tr></tbody></table>${sourceNote(note)}`;
  function probLab(el, d) {
    const p = d.probability, x = p.distribution, st = d.strategy_posteriors;
    el.innerHTML = `<div class="grid g-12"><div class="c-6">${panel({ kicker: "Conditional probability", title: "Next day closes up", cls: "flush", body: `<div class="tbl-wrap">${posterior(p.up_day, "Today was a…", "If an interval contains the base rate, the condition tells you nothing reliable. The out-of-sample test is QX-BAY-1.")}</div>` })}</div>
      <div class="c-6">${panel({ kicker: "Conditional probability", title: `Next day moves more than ${p.large_move.threshold_pct.toFixed(2)}%`, cls: "flush", body: `<div class="tbl-wrap">${posterior(p.large_move, "Today was a…", "A large move is in the biggest 20% of this sample, in either direction. The out-of-sample test is QX-BAY-2.")}</div>` })}</div>
      <div class="c-5">${panel({ kicker: "Distribution", title: "Daily returns against a normal distribution", body: `<div id="qc1"></div>${sourceNote(`Mean ${signed(x.mean, 3)}%, standard deviation ${x.sd.toFixed(2)}%, skewness ${signed(x.jarque_bera.skew, 2)}, excess kurtosis ${signed(x.jarque_bera.excess_kurtosis, 2)}, Jarque-Bera p ${pValue(x.jarque_bera.p)}. Worst day ${signed(x.worst, 2)}%, best day ${signed(x.best, 2)}%.`)}` })}</div>
      <div class="c-7">${panel({ kicker: "All instruments · live signal record", title: "Probability that a strategy's mean R is positive", cls: "flush", body: `<div class="tbl-wrap q-scroll"><table class="tbl"><thead><tr><th>Strategy</th><th class="r">Resolved</th><th class="r">Posterior mean R</th><th class="r">95% interval</th><th class="r">P(mean &gt; 0)</th></tr></thead><tbody>${st.strategies.map(s => `<tr><td>${esc(s.name)}</td><td class="r">${s.n}</td><td class="r">${signed(s.mean, 3)}</td><td class="r">${signed(s.low, 2)} to ${signed(s.high, 2)}</td><td class="r"><b>${pct(s.p_positive, 1)}</b></td></tr>`).join("")}</tbody></table></div>${sourceNote(`Hypothetical signal outcomes, no orders. The prior is sceptical: mean 0 with the weight of 30 results. ${st.examined} strategies are compared, so the highest values are partly luck, and overlapping signals make intervals too narrow. This does not change any strategy's status.`)}` })}</div></div>`;
    clean.push(barChart(el.querySelector("#qc1"), { bars: x.observed.map((v, i) => ({ label: x.edges[i].toFixed(1), title: `${x.edges[i].toFixed(2)} to ${x.edges[i + 1].toFixed(2)} sd`, value: v })), overlay: x.normal, fmt: v => (100 * v).toFixed(1) + "%", every: 4, label: "Histogram of standardised returns", xTitle: "Bin start (sd)" }));
  }

  const grid = (names, m, ci) => `<table class="tbl q-trans"><thead><tr><th>From \\ to</th>${names.map(n => `<th class="r">${esc(n)}</th>`).join("")}</tr></thead><tbody>${m.map((r, i) => `<tr><td><b>${esc(names[i])}</b></td>${r.map((v, j) => `<td class="r" style="--p:${Math.round(v * 42)}%"><b>${pct(v, 1)}</b>${ci ? `<small>${pct(ci[i][j][0])}–${pct(ci[i][j][1])}</small>` : ""}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
  function regLab(el, d) {
    const h = d.regime.hmm, m = d.regime.markov, best = Object.entries(h.bic).sort((a, b) => a[1] - b[1])[0][0];
    el.innerHTML = `<div class="stats s5">${stat({ label: "P(turbulent), last day", value: pct(h.turbulent_now), sub: `next day ${pct(h.turbulent_next)}` })}${stat({ label: "Calm volatility", value: h.sd[0].toFixed(2) + "%", sub: `lasts ${h.durations[0].toFixed(1)} days on average` })}${stat({ label: "Turbulent volatility", value: h.sd[1].toFixed(2) + "%", sub: `lasts ${h.durations[1].toFixed(1)} days on average` })}${stat({ label: "Time in turbulence", value: pct(h.stationary[1]), sub: "long-run share" })}${stat({ label: "Regimes preferred", value: best, sub: "lowest BIC of 1, 2, 3" })}</div>
      <div class="grid g-12 mt"><div class="c-12">${panel({ kicker: "Hidden Markov Model", title: "Probability of the turbulent regime, using returns up to each day", body: '<div id="qc1"></div>' + sourceNote("The probabilities use only past returns, but the parameters were fitted to the whole sample. Out-of-sample evidence is in QX-REG-1.") })}</div>
      <div class="c-12">${panel({ kicker: "Same days", title: "Absolute daily return, percent", body: '<div id="qc2"></div>' })}</div>
      <div class="c-5">${panel({ kicker: "Hidden Markov Model", title: "Regime transition probabilities, one day", cls: "flush", body: `<div class="tbl-wrap">${grid(["Calm", "Turbulent"], h.matrix)}</div>` })}</div>
      <div class="c-7">${panel({ kicker: "Observable Markov chain", title: "Daily range transitions, with 95% credible intervals", cls: "flush", body: `<div class="tbl-wrap">${grid(m.states, m.matrix, m.intervals)}</div>${sourceNote(`Last day: <b>${esc(m.states[m.today])}</b>. Expected duration in days: ${m.states.map((s, i) => `${s.toLowerCase()} ${m.durations[i].toFixed(1)}`).join(", ")}. Test of no memory: LR ${m.independence.stat.toFixed(1)}, p ${pValue(m.independence.p)}. States are terciles of the daily high-low range.`)}` })}</div></div>`;
    clean.push(lineChart(el.querySelector("#qc1"), { t: h.series.t, min: 0, max: 1, fmt: v => pct(v), height: 190, label: "Filtered probability of the turbulent regime", series: [{ name: "P(turbulent)", cls: "s1", values: h.series.turbulent }] }),
      barChart(el.querySelector("#qc2"), { bars: h.series.abs_return.map((v, i) => ({ label: tradingDay(h.series.t[i]), value: v })), every: Math.ceil(h.series.t.length / 5), height: 150, label: "Absolute daily returns", names: ["Absolute return"], xTitle: "Day" }));
  }

  // ----- experiments -----
  function experiments() {
    overview(o => `<div class="grid g-12"><div class="c-12">${panel({ kicker: "Registry", title: "All experiments · tick two or more to compare", cls: "flush", body: experimentTable(o.experiments, pick) })}</div><div class="c-12" id="qCmp"></div>
      <div class="c-12"><details class="q-model"><summary><b>How a status is decided</b><span class="muted">Gates fixed before any run</span></summary><pre class="q-pre">${esc(o.gates)}</pre></details></div></div>`);
    const draw = () => {
      const box = body.querySelector("#qCmp"); if (!box) return;
      const { picked, rows } = compareRows(store.data("quant").experiments, pick);
      box.innerHTML = picked.length < 2 ? "" : panel({ kicker: "Comparison", title: "t statistic against the hardest baseline, and status", cls: "flush", body: `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Instrument</th>${picked.map(e => `<th class="r">${esc(e.id)}</th>`).join("")}</tr></thead><tbody>${rows.map(r => `<tr><td><b>${esc(r.symbol)}</b></td>${r.cells.map(c => `<td class="r">${c ? `${signed(c.t, 2)} ${status(c.status)}` : '<span class="na">not tested</span>'}</td>`).join("")}</tr>`).join("")}</tbody></table></div>${sourceNote("The t statistic is comparable across experiments; raw gains are not, because each experiment has its own loss.")}` });
    };
    body.querySelectorAll("[data-pick]").forEach(i => i.onchange = () => { pick = i.checked ? [...pick, i.dataset.pick] : pick.filter(x => x !== i.dataset.pick); draw(); });
    draw();
  }

  async function detail(id) {
    const my = ++token;
    body.innerHTML = skeleton(8);
    let d;
    try { d = await engineFetch("/api/quant/experiments/" + encodeURIComponent(id)); }
    catch (e) { if (alive && my === token) body.innerHTML = unavailable("Experiment", e.status === 404 ? "Unknown experiment, or an engine without QUANT." : "Engine unreachable."); return; }
    if (!alive || my !== token) return;
    const s = d.spec, rows = d.result?.instruments || [], st = d.state?.findings || {};
    rows.forEach(r => { r.status = st[r.symbol] || r.status; });
    let sym = rows.find(r => r.symbol === params.symbol)?.symbol || rows.find(r => r.curve)?.symbol;
    const sec = (n, title, html) => `<section class="q-sec"><h3><i>${n}</i>${title}</h3>${html}</section>`;
    const ok = d.integrity;
    const draw = () => {
      reset();
      const r = rows.find(x => x.symbol === sym);
      const has = r?.curve;
      const costs = s.kind === "vol_target";
      body.innerHTML = `<button class="btn sm ghost" id="qBack">← All experiments</button>
        <div class="q-labhead"><div><h2>${esc(s.title)}</h2><p>${esc(s.question)}</p><small class="mono muted">${esc(s.id)}</small></div>${status(d.state?.verdict)}</div>
        ${d.state?.summary ? `<div class="banner">${icon("info")}<div><b>${esc(d.state.summary)}</b> ${esc(STATUS[d.state.verdict]?.text || "")}</div></div>` : `<div class="banner">${icon("info")}<div><b>Not run yet.</b> Only the specification is shown.</div></div>`}
        ${caution(s.id, d.caution)}
        <div class="q-paper">
        ${sec(1, "Hypothesis", `<p>${esc(s.mechanism)}</p><p class="muted">${esc(s.novelty)}</p>`)}
        ${sec(2, "Data", `<dl class="q-vars">${Object.entries(s.data).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}<dt>instruments</dt><dd>${s.instruments.map(esc).join(", ")}</dd></dl>`)}
        ${sec(3, "Mathematical model", d.model ? equations(d.model) : "")}
        ${sec(4, "Estimation", `<p>${esc(d.model?.estimation || "")}</p><p>Folds: ${esc(s.rules.estimation)}. Timing: ${esc(s.rules.information)}.</p>`)}
        ${sec(5, "Baselines", `<p>${esc(s.baseline_note)}</p><p class="muted">Loss: ${esc(s.loss)}. ${PROXY_UNIT}.</p>`)}
        ${rows.length ? sec(6, "Out-of-sample results by instrument", forest(rows, sym) + sourceNote("Dot: mean daily gain over the hardest baseline. Bar: 95% stationary-bootstrap interval, not corrected for multiple tests. Select an instrument for the sections below.")) : ""}
        ${r ? `<h2 class="q-h">${esc(sym)} ${status(r.status)}</h2><p>${esc(conclusion(r))}</p>` : ""}
        ${has ? sec(7, "Cumulative gain over the hardest baseline", `<div id="qc1"></div>`)
        + sec(8, "In sample and out of sample", `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Forecast</th><th class="r">Loss in sample</th><th class="r">Loss out of sample</th><th class="r">Loss, later period</th><th class="r">Model gain</th><th class="r">p, one-sided</th></tr></thead><tbody>${Object.keys(r.mean_loss).map(k => `<tr><td>${k === "model" ? "<b>Model</b>" : esc(words(k))}</td><td class="r">${fmt.num(r.in_sample?.[k], 4)}</td><td class="r">${fmt.num(r.mean_loss[k], 4)}</td><td class="r">${fmt.num(r.replication?.mean_loss?.[k], 4)}</td><td class="r">${k === "model" ? "" : signed(r.tests[k].mean)}</td><td class="r">${k === "model" ? "" : pValue(r.tests[k].p)}</td></tr>`).join("")}</tbody></table></div>${sourceNote("In sample = training days of the last fold. Losses of different periods are not comparable with each other; compare rows within a column.")}`)
        + sec(9, "Walk-forward folds", `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Test period</th><th class="r">Training days</th><th class="r">Test days</th>${Object.keys(r.folds[0].gains).map(k => `<th class="r">Gain vs ${esc(words(k))}</th>`).join("")}<th>Fitted parameters</th></tr></thead><tbody>${r.folds.map(f => `<tr><td>${day(f.start)} to ${day(f.end)}</td><td class="r">${f.n_train}</td><td class="r">${f.n}</td>${Object.values(f.gains).map(g => `<td class="r ${g > 0 ? "up" : "down"}">${signed(g)}</td>`).join("")}<td class="mono muted q-params">${esc(Object.entries(f.params).map(([k, v]) => `${words(k)} ${Array.isArray(v) ? v.join(", ") : v}`).join(" · "))}</td></tr>`).join("")}</tbody></table></div><p class="muted">Better than every baseline in ${pct(r.fold_share)} of folds; at least 67% is required.</p>`)
        + sec(10, costs ? "Transaction costs and robustness" : "Robustness", `${costs ? "" : `<p class="muted">Transaction costs. ${esc(s.rules.costs)}</p>`}<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Variant</th><th class="r">Gain over hardest baseline</th></tr></thead><tbody>${Object.entries(r.variants).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="r ${v.gain > 0 ? "up" : "down"}">${signed(v.gain)}</td></tr>`).join("")}</tbody></table></div>`)
        + sec(11, "Statistical significance", `<div class="kv"><div><span>t, HAC</span><b>${signed(r.t, 2)}</b></div><div><span>p, one-sided</span><b>${pValue(r.p)}</b></div><div><span>Holm p, ${rows.length} instruments</span><b>${pValue(r.holm_p)}</b></div><div><span>Days for 80% power</span><b>${r.days_for_80pct_power ? fmt.int(r.days_for_80pct_power) : "—"}</b></div></div>${sourceNote(`${r.n} days were available. “Days for 80% power” is how many would be needed to detect a gain of the size observed.`)}`)
        + sec(12, "Verdict", `<ul class="q-gates">${Object.entries(r.gates).map(([k, v]) => `<li>${badge(v ? "Pass" : "Fail", v ? "good" : "bad")}${GATE_LABEL[k]}</li>`).join("")}</ul><p>${esc(conclusion(r))} ${esc(STATUS[r.status].text)}</p>`) : ""}
        ${sec("·", "Traceability", `<dl class="q-vars"><dt>specification</dt><dd class="mono">${esc((d.state?.hash || "not registered").slice(0, 16))} ${ok.spec_unchanged == null ? "" : badge(ok.spec_unchanged ? "Unchanged" : "Changed", ok.spec_unchanged ? "good" : "bad")}</dd>${d.provenance ? `<dt>result</dt><dd class="mono">${esc(d.state.result_sha256.slice(0, 16))} ${badge(ok.result_intact ? "Intact" : "Altered", ok.result_intact ? "good" : "bad")}</dd><dt>code</dt><dd class="mono">${esc(d.provenance.code_sha256.slice(0, 16))}</dd><dt>git</dt><dd class="mono">${esc((d.provenance.git.commit || "—").slice(0, 10))}${d.provenance.git.package_uncommitted ? " · package not committed at run time" : ""}</dd><dt>run</dt><dd>${fmt.dt(d.provenance.run_at)} UTC · seed ${d.provenance.bootstrap_seed}</dd>` : ""}<dt>history</dt><dd>${d.history.map(h => `${esc(h.event)} ${fmt.dt(h.at)}`).join(" → ") || "—"}</dd></dl><p class="mono muted">python -m quant_research.cli verify ${esc(s.id)}</p>`)}
        </div>`;
      body.querySelector("#qBack").onclick = () => nav({ view: "experiments" });
      body.querySelectorAll("[data-pickSym]").forEach(b => b.onclick = () => { sym = b.dataset.picksym; const y = scrollY; draw(); scrollTo({ top: y }); });
      if (has) clean.push(lineChart(body.querySelector("#qc1"), { t: r.curve.map(c => c[0]), fmt: v => v.toFixed(2), label: `Cumulative loss gain, ${sym}`, min: Math.min(0, ...r.curve.map(c => c[1])), series: [{ name: "Cumulative gain", cls: "s1", values: r.curve.map(c => c[1]) }] }));
    };
    draw();
  }

  function modelsView() {
    body.innerHTML = guard(store.get("quantModels"), d => (d.models || []).map(m => `<section class="q-reg">${modelCard(m, d.models[0] === m)}
      ${m.experiments.length ? m.experiments.map(e => `<div class="q-regrow"><button class="q-link" data-exp="${e.id}">${esc(e.title)}</button>${status(e.status)}<span class="muted">${["VALIDATED", "EXPERIMENTAL", "INCONCLUSIVE", "REJECTED"].map(k => [k, e.findings.filter(f => f.status === k).map(f => f.symbol)]).filter(x => x[1].length).map(([k, v]) => `<b>${k[0] + k.slice(1).toLowerCase()}:</b> ${v.map(esc).join(", ")}`).join(" · ")}</span></div>${caution(e.id, store.data("quant")?.cautions?.[e.id])}`).join("") : '<p class="muted q-regrow">Used for measurement or description. It has no experiment of its own, so it has no research status.</p>'}</section>`).join("") || empty("No models"), "Model registry");
  }

  function reports() {
    overview(o => {
      const done = o.experiments.filter(e => e.status);
      return done.length ? `<div class="q-paper">${sourceNote("Written from the recorded numbers of each experiment. A forecasting result is not a trading edge.")}${done.map(e => {
        const by = k => e.findings.filter(f => f.status === k);
        return `<section class="q-sec"><h3>${esc(e.title)} ${status(e.status)}</h3><p><b>Question.</b> ${esc(e.question)}</p><p><b>Answer.</b> ${esc(e.summary)}</p>${caution(e.id, o.cautions?.[e.id])}
          ${["EXPERIMENTAL", "INCONCLUSIVE"].flatMap(by).length ? `<ul class="q-list">${["EXPERIMENTAL", "INCONCLUSIVE"].flatMap(by).map(f => `<li><b>${esc(f.symbol)}.</b> ${esc(conclusion(f))}${f.status === "EXPERIMENTAL" ? (o.programme.survive.includes(`${e.id}|${f.symbol}`) ? " It also survives the correction for all tests." : " It does not survive the correction for all tests.") : ""}</li>`).join("")}</ul>` : ""}
          <p class="muted">Baselines: ${e.baselines.map(words).map(esc).join(", ")}. Loss: ${esc(e.loss)}. Completed ${fmt.date(e.updated_at)}. <button class="q-link" data-exp="${e.id}">Full record</button></p></section>`;
      }).join("")}</div>` : empty("No finished experiment", "Reports appear after an experiment is run.");
    });
  }

  const render = () => {
    if (view === "experiments" && params.id) return detail(params.id);
    reset();
    return ({ dashboard, labs, experiments, models: modelsView, reports })[view]();
  };
  render();
  // Detail pages load their own record; the others redraw when the engine answers or its content changes.
  const stamp = () => JSON.stringify([store.get("quant").status, store.data("quant")?.diagnostics_at, store.data("quant")?.experiments?.map(e => e.updated_at), !!store.data("quantModels")]);
  let seen = stamp();
  return {
    keys: need,
    update() { const now = stamp(); if (now === seen || (view === "experiments" && params.id)) return; seen = now; render(); },
    destroy() { alive = false; reset(); },
  };
}
