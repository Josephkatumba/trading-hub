// Small SVG charts for QUANT, drawn at the container's real width, with hover, keyboard focus and a data table.
import { esc } from "./ui.mjs";
import { niceTicks, tradingDay } from "./quantModel.mjs";

const M = { l: 46, r: 14, t: 10, b: 22 };
const table = (head, rows) => `<details class="q-data"><summary>View data</summary><div class="tbl-wrap"><table class="tbl"><thead><tr>${head.map((h, i) => `<th class="${i ? "r" : ""}">${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.map(r => `<tr>${r.map((c, i) => `<td class="${i ? "r" : ""}">${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div></details>`;
const legend = s => s.length < 2 ? "" : `<div class="q-legend">${s.map(x => `<span><i class="${x.cls}${x.dots ? " dots" : ""}"></i>${esc(x.name)}</span>`).join("")}</div>`;

function frame(host, height, draw) {
  let last = 0;
  const render = () => {
    const w = Math.max(260, Math.floor(host.clientWidth));
    if (!host.clientWidth || w === last) return;
    last = w;
    draw(host.querySelector(".q-plot"), w, height);
  };
  const ro = new ResizeObserver(render);
  ro.observe(host);
  render();
  return () => ro.disconnect();
}
function axes(w, h, y, ticks, fmt) {
  return ticks.map(v => `<line class="q-grid" x1="${M.l}" x2="${w - M.r}" y1="${y(v)}" y2="${y(v)}"/><text class="q-tick" x="${M.l - 7}" y="${y(v) + 3}" text-anchor="end">${fmt(v)}</text>`).join("");
}
function tip(plot) {
  const el = document.createElement("div");
  el.className = "q-tip"; el.hidden = true; plot.appendChild(el);
  return { show(x, title, rows) {
    el.textContent = "";
    const head = document.createElement("small"); head.textContent = title; el.append(head);
    for (const r of rows) { const line = document.createElement("div"); if (r.cls) { const k = document.createElement("i"); k.className = r.cls; line.append(k); } const b = document.createElement("b"); b.textContent = r.value; const s = document.createElement("span"); s.textContent = r.name; line.append(b, s); el.append(line); }
    el.hidden = false;
    el.style.left = Math.min(Math.max(0, x + 12), plot.clientWidth - el.offsetWidth - 2) + "px";
    if (x + 12 + el.offsetWidth > plot.clientWidth) el.style.left = Math.max(0, x - el.offsetWidth - 12) + "px";
  }, hide() { el.hidden = true; } };
}

// series: [{name, cls: "s1"|"s2"|"s3", values, dots}] aligned with t (seconds). zero: include 0.
export function lineChart(host, { t, series, fmt = v => v.toFixed(2), height = 220, min = null, max = null, label, dateFmt = tradingDay }) {
  host.innerHTML = `${legend(series)}<div class="q-plot"></div>${table(["Day", ...series.map(s => s.name)], t.map((x, i) => [dateFmt(x), ...series.map(s => s.values[i] == null ? "—" : fmt(s.values[i]))]).reverse())}`;
  return frame(host, height, (plot, w, h) => {
    const all = series.flatMap(s => s.values.filter(v => v != null));
    let lo = min ?? Math.min(...all), hi = max ?? Math.max(...all);
    if (hi === lo) { hi += 1; lo -= 1; }
    const x = i => M.l + (t.length < 2 ? 0 : i / (t.length - 1)) * (w - M.l - M.r), y = v => h - M.b - ((v - lo) / (hi - lo)) * (h - M.t - M.b);
    const path = vals => { let pen = false, d = ""; vals.forEach((v, i) => { if (v == null) { pen = false; return; } d += (pen ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1); pen = true; }); return d; };
    const marks = [...new Set((w < 520 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]).map(q => Math.round(q * (t.length - 1))))];
    plot.innerHTML = `<svg width="${w}" height="${h}" role="img" tabindex="0" aria-label="${esc(label)}">${axes(w, h, y, niceTicks(lo, hi), fmt)}
      ${marks.map((i, k) => `<text class="q-tick" x="${x(i)}" y="${h - 5}" text-anchor="${k === 0 ? "start" : k === marks.length - 1 ? "end" : "middle"}">${dateFmt(t[i])}</text>`).join("")}
      ${series.map(s => s.dots ? s.values.map((v, i) => v == null ? "" : `<circle class="q-dot ${s.cls}" cx="${x(i).toFixed(1)}" cy="${y(v).toFixed(1)}" r="1.8"/>`).join("") : `<path class="q-line ${s.cls}" d="${path(s.values)}"/>`).join("")}
      <line class="q-cross" y1="${M.t}" y2="${h - M.b}" visibility="hidden"/></svg>`;
    const svg = plot.firstElementChild, cross = svg.querySelector(".q-cross"), tt = tip(plot);
    let at = t.length - 1;
    const show = i => { at = Math.max(0, Math.min(t.length - 1, i)); cross.setAttribute("x1", x(at)); cross.setAttribute("x2", x(at)); cross.setAttribute("visibility", "visible"); tt.show(x(at), dateFmt(t[at]), series.map(s => ({ cls: s.cls, name: s.name, value: s.values[at] == null ? "—" : fmt(s.values[at]) }))); };
    const hide = () => { cross.setAttribute("visibility", "hidden"); tt.hide(); };
    svg.onpointermove = e => show(Math.round((e.clientX - svg.getBoundingClientRect().left - M.l) / (w - M.l - M.r) * (t.length - 1)));
    svg.onpointerleave = hide; svg.onfocus = () => show(at); svg.onblur = hide;
    svg.onkeydown = e => { const k = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (k) { show(at + k); e.preventDefault(); } };
  });
}

// bars: [{label, value, title}], optional overlay line (same scale) and symmetric reference band.
export function barChart(host, { bars, overlay = null, band = null, fmt = v => v.toFixed(2), height = 190, label, every = 1, names = ["Observed", "Normal"], xTitle = "" }) {
  const head = [xTitle || "Item", names[0], ...(overlay ? [names[1]] : [])];
  host.innerHTML = `${overlay ? legend([{ name: names[0], cls: "s1" }, { name: names[1], cls: "s2" }]) : ""}<div class="q-plot"></div>${table(head, bars.map((b, i) => [b.label, fmt(b.value), ...(overlay ? [fmt(overlay[i])] : [])]))}`;
  return frame(host, height, (plot, w, h) => {
    const all = [0, ...bars.map(b => b.value), ...(overlay || []), ...(band ? [band, -band] : [])], lo = Math.min(...all), hi = Math.max(...all);
    const step = (w - M.l - M.r) / bars.length, bw = Math.min(24, Math.max(1, step - 2)), y = v => h - M.b - ((v - lo) / (hi - lo || 1)) * (h - M.t - M.b), cx = i => M.l + step * (i + 0.5);
    plot.innerHTML = `<svg width="${w}" height="${h}" role="img" aria-label="${esc(label)}">${axes(w, h, y, niceTicks(lo, hi, 3), fmt)}
      ${bars.map((b, i) => { const top = Math.min(y(b.value), y(0)), ht = Math.max(1, Math.abs(y(b.value) - y(0))); return `<rect class="q-bar" x="${(cx(i) - bw / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${bw.toFixed(1)}" height="${ht.toFixed(1)}" rx="${Math.min(2, bw / 3)}"/>${i % (w < 520 ? every * 2 : every) ? "" : `<text class="q-tick" x="${cx(i)}" y="${h - 5}" text-anchor="middle">${esc(b.label)}</text>`}`; }).join("")}
      <line class="q-zero" x1="${M.l}" x2="${w - M.r}" y1="${y(0)}" y2="${y(0)}"/>
      ${band ? [band, -band].map(v => `<line class="q-ref" x1="${M.l}" x2="${w - M.r}" y1="${y(v)}" y2="${y(v)}"/>`).join("") : ""}
      ${overlay ? `<path class="q-line s2" d="${overlay.map((v, i) => (i ? "L" : "M") + cx(i).toFixed(1) + " " + y(v).toFixed(1)).join("")}"/>` : ""}
      ${bars.map((b, i) => `<rect class="q-hit" data-i="${i}" x="${(M.l + step * i).toFixed(1)}" y="${M.t}" width="${step.toFixed(1)}" height="${h - M.t - M.b}"/>`).join("")}</svg>`;
    const tt = tip(plot);
    plot.querySelectorAll(".q-hit").forEach(r => { const i = +r.dataset.i; r.onpointerenter = () => tt.show(cx(i), bars[i].title || bars[i].label, [{ cls: "s1", name: names[0], value: fmt(bars[i].value) }, ...(overlay ? [{ cls: "s2", name: names[1], value: fmt(overlay[i]) }] : [])]); r.onpointerleave = tt.hide; });
  });
}
