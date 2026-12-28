// QUANT view logic without DOM access: equation typesetting, scales and wording. Numbers come only from
// the engine's recorded results; missing values stay missing.
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

export const STATUS = {
  EXPERIMENTAL: { kind: "info", mark: "E", text: "Passed every historical gate. Not yet confirmed on new data." },
  INCONCLUSIVE: { kind: "warn", mark: "I", text: "Too little data, or significant but unstable." },
  REJECTED: { kind: "bad", mark: "R", text: "No significant improvement over the baselines." },
  VALIDATED: { kind: "good", mark: "V", text: "Also confirmed on data dated after registration. Not a trading approval." },
};
export const GATE_LABEL = { sample: "Enough data", significance: "Significant", stability: "Stable across folds", robustness: "Robust to variants", replication: "Holds in later period" };

// Card notation -> HTML: ^{..} superscript, _{..} subscript (stacked when adjacent), \frac{a}{b}.
export function typeset(text) {
  let i = 0;
  const s = String(text);
  const group = () => {
    if (s[i] !== "{") return esc(s[i++] ?? "");
    i++;
    const out = run("}");
    i++;
    return out;
  };
  function run(end) {
    let out = "";
    while (i < s.length && s[i] !== end) {
      if (s.startsWith("\\frac", i)) {
        i += 5;
        const a = group(), b = group();
        out += `<span class="mfrac"><span>${a}</span><span>${b}</span></span>`;
      } else if (s[i] === "^" || s[i] === "_") {
        const part = {};
        while ((s[i] === "^" || s[i] === "_") && !(s[i] in part)) { const k = s[i++]; part[k] = group(); }
        out += part["^"] != null && part._ != null ? `<span class="mstack"><sup>${part["^"]}</sup><sub>${part._}</sub></span>`
          : part["^"] != null ? `<sup>${part["^"]}</sup>` : `<sub>${part._}</sub>`;
      } else out += esc(s[i++]);
    }
    return out;
  }
  return run("");
}

export function niceTicks(lo, hi, count = 4) {
  if (!(hi > lo)) { hi = lo + 1; }
  const raw = (hi - lo) / count, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(k => k * mag).find(k => k >= raw);
  const out = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) out.push(Number(v.toPrecision(12)));
  return out;
}

export const pValue = p => p == null || !Number.isFinite(p) ? "—" : p < 0.0001 ? "< 0.0001" : p.toFixed(4);
export const signed = (v, d = 4) => v == null || !Number.isFinite(v) ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v).toFixed(d);
export const day = sec => Number.isFinite(sec) ? new Date(sec * 1000).toISOString().slice(0, 10) : "—";
// Daily bars open at 21:00/22:00 UTC the evening before: show the trading day they belong to.
export const tradingDay = sec => Number.isFinite(sec) ? day(sec + 10800) : "—";

export function headline(o) {
  const done = o.experiments.filter(e => e.status);
  if (!done.length) return { tone: "", title: "No QUANT experiment has been run yet.", body: "Specifications are listed below. Nothing is shown in place of results." };
  const f = o.finding_counts, forward = f.VALIDATED;
  return {
    tone: forward ? "info" : "",
    title: forward ? `${forward} of ${o.coverage.instrument_tests} instrument tests are confirmed on new data.` : "No QUANT model is validated.",
    body: `${done.length} experiments, ${o.coverage.instrument_tests} instrument tests: ${f.EXPERIMENTAL} passed every historical gate, ${f.INCONCLUSIVE} are inconclusive, ${f.REJECTED} were rejected. ` +
      `${o.programme.survive.length} still pass when corrected for all ${o.programme.tests} tests together. Validation needs ${o.min_forward_days} days of data recorded after registration.`,
  };
}

// One finding in words, from its own numbers.
export function conclusion(f) {
  if (!f || f.p == null) return "Not enough history to test.";
  const holm = `Holm-adjusted p ${pValue(f.holm_p)}`;
  const against = `against the hardest baseline (${String(f.binding).replace(/_/g, " ")})`;
  const failed = (f.failed || []).filter(g => g !== "significance" && g !== "sample").map(g => GATE_LABEL[g].toLowerCase());
  if (f.failed?.includes("sample")) return `Only ${f.n} out-of-sample days. No conclusion.`;
  if (f.status === "REJECTED") return f.gain > 0 ? `Slightly better ${against}, but not significantly (${holm}).` : `No better ${against}.`;
  if (f.status === "INCONCLUSIVE") return `Significant ${against} (${holm}), but fails: ${failed.join(", ") || "forward confirmation"}.`;
  return `Better ${against} (${holm}) and passes every historical gate.`;
}

export function compareRows(experiments, ids) {
  const picked = ids.map(id => experiments.find(e => e.id === id)).filter(Boolean);
  const symbols = [...new Set(picked.flatMap(e => e.findings.map(f => f.symbol)))];
  return { picked, rows: symbols.map(symbol => ({ symbol, cells: picked.map(e => e.findings.find(f => f.symbol === symbol) || null) })) };
}

export function experimentStats(e) {
  const t = e.findings.filter(f => f.p != null).map(f => f.t).sort((a, b) => a - b);
  const mid = t.length >> 1;
  return { tests: e.findings.length, passed: e.findings.filter(f => f.status === "EXPERIMENTAL" || f.status === "VALIDATED").length,
    better: e.findings.filter(f => f.gain > 0).length, medianT: t.length ? (t.length % 2 ? t[mid] : (t[mid - 1] + t[mid]) / 2) : null };
}
