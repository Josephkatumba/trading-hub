// Signal Desk: the V7 publication pipeline. What qualified, what was rejected and why, which
// strategies may publish, how published and paper signals performed, and the Telegram outbox.
// Sources: /api/publication/* (backend/publication). Every R figure is a hypothetical signal
// result after costs and partial exits — never an executed trade. Nothing here can place an order.
import * as store from "../store.mjs";
import { esc, fmt, tone, badge, guard, empty, panel, stat, openDrawer, hbars, sourceNote } from "../ui.mjs";

export const subtitle = "Publication gate, strategy lifecycle, signal performance and Telegram delivery";
export const need = ["pubOverview", "pubStrategies", "pubPerf", "pubTelegram"];

const STAGE_TONE = { PRODUCTION: "good", VALIDATION: "info", PAPER_TESTING: "info", EXPERIMENTAL: "muted", RESEARCH: "muted", SUSPENDED: "bad" };
const OUT_TONE = { published: "good", paper: "info", awaiting_approval: "warn", watchlist: "warn", rejected: "muted" };
const STAGES = ["PRODUCTION", "VALIDATION", "PAPER_TESTING", "EXPERIMENTAL", "RESEARCH", "SUSPENDED"];
const eat = iso => iso ? new Date(iso).toLocaleString("en-GB", { timeZone: "Africa/Nairobi", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) + " EAT" : "—";
const rr = v => Number.isFinite(v) ? (v >= 0 ? "+" : "") + v.toFixed(2) + "R" : "—";

export function mount(root) {
  root.innerHTML = `
    <div class="ph"><div><h1>Signal Desk</h1><p>Every candidate from every strategy is scored 0–100 and checked against hard vetoes, the strategy's lifecycle stage and the frequency limits (at most 3 a day, cooldowns, no duplicates or correlated exposure, loss limits). Only PRODUCTION strategies may publish; PAPER_TESTING strategies are tracked internally to build forward evidence. A day with nothing good publishes nothing.</p></div></div>
    <div id="pdBanner"></div>
    <div class="stats s5" id="pdStats"></div>
    <div class="grid g-12 mt">
      <div class="c-12">${panel({ kicker: "Strategy lifecycle", title: "Research → Experimental → Paper testing → Validation → Production · Suspended", body: `<div id="pdStages"></div>` })}</div>
      <div class="c-12">${panel({ kicker: "Why a setup qualified or was rejected", title: "Recent decisions (click a row for the score breakdown)", body: `<div class="tbl-wrap" id="pdDecisions"></div>` })}</div>
      <div class="c-6">${panel({ kicker: "Performance", title: "Signals: community and paper (after costs, partial exits)", body: `<div id="pdPerf"></div>` })}</div>
      <div class="c-6">${panel({ kicker: "Open and pending", title: "Open signals · awaiting admin approval", body: `<div id="pdOpen"></div>` })}</div>
      <div class="c-12">${panel({ kicker: "Distribution", title: "Telegram community outbox", body: `<div id="pdTelegram"></div>` })}</div>
    </div>`;
  const $ = id => root.querySelector("#" + id);
  const O = () => store.data("pubOverview"), S = () => store.data("pubStrategies"), P = () => store.data("pubPerf"), T = () => store.data("pubTelegram");

  function draw() {
    const o = O();
    if (!o) { $("pdBanner").innerHTML = guard(store.get("pubOverview"), () => "", "Publication status"); return; }
    const mode = o.telegram_mode;
    $("pdBanner").innerHTML = `<div class="banner">${badge(o.enabled ? "Pipeline on" : "Pipeline off", o.enabled ? "good" : "muted")}
      ${badge("Telegram: " + mode.replace("_", " "), mode === "production" ? "warn" : "info")} ${badge(o.manual_approval ? "Admin approval required" : "Auto-publish", o.manual_approval ? "info" : "warn")}
      ${badge("Execution disabled", "good")}<div>Execution ${esc(o.execution)}. Signal results are hypothetical.</div></div>`;
    const t = o.today || {}, by = t.by_outcome || {};
    $("pdStats").innerHTML = [
      stat({ label: "Candidates today", value: fmt.int(t.candidates || 0) }),
      stat({ label: "Published today", value: `${fmt.int(t.published || 0)} / ${o.policy.max_per_day}`, sub: "community limit" }),
      stat({ label: "Paper-tracked today", value: fmt.int(by.paper || 0) }),
      stat({ label: "Watchlist (70–79)", value: fmt.int(by.watchlist || 0) }),
      stat({ label: "Rejected today", value: fmt.int(by.rejected || 0) }),
    ].join("");
    drawStages(); drawDecisions(); drawPerf(); drawOpen(); drawTelegram();
  }

  function drawStages() {
    const s = S();
    if (!s) { $("pdStages").innerHTML = guard(store.get("pubStrategies"), () => "", "Strategy stages"); return; }
    const rows = [...s.strategies].sort((a, b) => STAGES.indexOf(a.stage) - STAGES.indexOf(b.stage) || a.strategy.localeCompare(b.strategy));
    const prod = rows.filter(r => r.stage === "PRODUCTION").length;
    $("pdStages").innerHTML = (prod ? "" : sourceNote("No strategy is in PRODUCTION: no strategy has demonstrated a validated edge after costs, so nothing is published to the community. This is intended."))
      + `<table class="tbl"><thead><tr><th>Strategy</th><th>Stage</th><th>Evidence tier</th><th class="r">Forward n</th><th class="r">Forward avg R</th><th>Flags</th><th>Next step needs</th></tr></thead><tbody>${rows.map(r => `
      <tr><td>${esc(r.strategy)}</td><td>${badge(r.stage.replace("_", " "), STAGE_TONE[r.stage])}</td><td>${esc(r.tier || "—")}</td>
      <td class="r">${fmt.int(r.forward.resolved || 0)}</td><td class="r ${tone(r.forward.expectancy_r)}">${rr(r.forward.expectancy_r)}</td>
      <td>${(r.flags || []).map(f => badge(f.flag.replace("_", " "), f.severity === "suspend" ? "bad" : "warn")).join(" ") || "—"}</td>
      <td class="dsub">${r.stage === "SUSPENDED" ? esc(r.reason) : r.next_check ? esc((r.next_check.failed || []).slice(0, 2).join("; ") || "ready for review") : "—"}</td></tr>`).join("")}</tbody></table>`;
  }

  function drawDecisions() {
    const o = O();
    const rows = o.recent_decisions || [];
    if (!rows.length) { $("pdDecisions").innerHTML = empty("No candidates scored yet. The pipeline starts when TRADEDEN_PUBLICATION_ENABLED=1 and the engine restarts."); return; }
    $("pdDecisions").innerHTML = `<table class="tbl hover"><thead><tr><th>Time</th><th>Strategy</th><th>Instrument</th><th>Side</th><th class="r">Score</th><th>Stage</th><th>Outcome</th><th>Main reason</th></tr></thead><tbody>${rows.map((d, i) => `
      <tr data-i="${i}" style="cursor:pointer"><td>${eat(d.at)}</td><td>${esc(d.strategy)}</td><td>${esc(d.symbol)}</td><td>${d.direction === "LONG" ? "BUY" : "SELL"}</td>
      <td class="r"><b>${fmt.num(d.score, 0)}</b></td><td>${badge((d.stage || "").replace("_", " "), STAGE_TONE[d.stage])}</td>
      <td>${badge(d.outcome.replace("_", " "), OUT_TONE[d.outcome])}</td><td class="dsub">${esc((d.reasons || [])[0] || (d.outcome === "published" ? "passed every check" : ""))}</td></tr>`).join("")}</tbody></table>`;
    $("pdDecisions").querySelectorAll("tr[data-i]").forEach(tr => tr.onclick = () => decision(rows[+tr.dataset.i]));
  }

  function drawPerf() {
    const p = P();
    if (!p) { $("pdPerf").innerHTML = guard(store.get("pubPerf"), () => "", "Performance"); return; }
    const m = p.overall || {};
    if (!m.signals) { $("pdPerf").innerHTML = empty("No closed signal yet.") + sourceNote("Results count partial exits: TP1 followed by a stop on the remainder is a blended result, never a full win."); return; }
    const kv = pairs => `<div class="kv">${pairs.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join("")}</div>`;
    const st = p.by?.stage || {};
    $("pdPerf").innerHTML = kv([["Closed", fmt.int(m.signals)], ["Won / lost / BE", `${m.wins} / ${m.losses} / ${m.breakeven}`], ["Win rate", fmt.ratio(m.win_rate, 0)],
      ["Expectancy", rr(m.expectancy_r)], ["Net", rr(m.net_r)], ["Profit factor", fmt.num(m.profit_factor, 2)], ["Max drawdown", fmt.num(m.max_drawdown_r, 1) + "R"],
      ["Avg planned R:R", fmt.num(m.avg_planned_rr, 2)], ["Max losing streak", fmt.int(m.max_consecutive_losses)]])
      + `<h3 class="mt">By stage at publication</h3>` + hbars(Object.entries(st).map(([k, v]) => ({ label: esc(k), value: v.expectancy_r, meta: `n=${v.signals}` })), { fmtV: v => rr(v) })
      + sourceNote(esc(p.label));
  }

  function drawOpen() {
    const o = O();
    const open = o.open_signals || [], pend = o.pending_approvals || [];
    if (!open.length && !pend.length) { $("pdOpen").innerHTML = empty("No open or pending signals."); return; }
    $("pdOpen").innerHTML = pend.map(a => `<div class="zrow"><span class="t">${badge("approval", "warn")} ${esc(a.candidate.symbol)} ${a.candidate.direction === "LONG" ? "BUY" : "SELL"} · ${esc(a.candidate.strategy)}</span><span>score ${fmt.num(a.assessment.score, 0)}</span><b>expires ${eat(a.expires_at)}</b></div>`).join("")
      + open.map(s => `<div class="zrow"><span class="t">${badge(s.scope, s.scope === "community" ? "good" : "info")} ${esc(s.signal_id)} · ${esc(s.symbol)} ${s.direction === "LONG" ? "BUY" : "SELL"}</span><span>${esc((s.state || "").replace(/_/g, " "))}</span><b>${eat(s.published_at)}</b></div>`).join("");
  }

  function drawTelegram() {
    const t = T();
    if (!t) { $("pdTelegram").innerHTML = guard(store.get("pubTelegram"), () => "", "Telegram"); return; }
    const c = t.configured;
    const box = Object.entries(t.outbox || {}).map(([k, v]) => `${badge(k, k === "failed" || k === "unknown" ? "bad" : "muted")} ${v}`).join(" ") || "empty";
    $("pdTelegram").innerHTML = `<div class="kv"><div><span>Mode</span><b>${esc(t.mode)}</b></div><div><span>Bot token</span><b>${c.bot_token ? "configured" : "missing"}</b></div>
      <div><span>Community chat</span><b>${c.community_chat ? "configured" : "missing"}</b></div><div><span>Test chat</span><b>${c.test_chat ? "configured" : "missing"}</b></div>
      <div><span>Admin approval</span><b>${t.manual_approval ? "on" : "off"}</b></div><div><span>Invite links</span><b>${(t.invites || []).filter(i => !i.revoked).length} active</b></div></div>
      <p class="mt">Outbox: ${box}</p>
      ${(t.delivery_log || []).length ? `<table class="tbl mt"><thead><tr><th>Time</th><th>Message</th><th>Mode</th><th>Result</th></tr></thead><tbody>${t.delivery_log.slice(0, 15).map(l => `<tr><td>${eat(l.at)}</td><td>${esc(l.key)}</td><td>${esc(l.mode)}</td><td>${esc(l.result)}${l.error ? " — " + esc(l.error) : ""}</td></tr>`).join("")}</tbody></table>` : empty("No delivery attempts yet.")}
      ${sourceNote("Admin actions (test message, invites, members, approvals) use the API with the X-TradeDen-Admin header; see docs/TRADEDEN_V7_OVERHAUL.md.")}`;
  }

  function decision(d) {
    openDrawer(`<div class="dh"><h2 style="font-family:var(--sans)">${esc(d.symbol)} ${d.direction === "LONG" ? "BUY" : "SELL"} · ${esc(d.strategy)}</h2>${badge(d.outcome.replace("_", " "), OUT_TONE[d.outcome])}</div>
      <p class="dsub">${eat(d.at)} · ${esc(d.timeframe || "")} · stage ${esc(d.stage)} · score <b>${fmt.num(d.score, 0)}</b>/100 (${esc(d.classification)}) · net R:R ${fmt.num(d.net_rr, 2)}</p>
      <div class="dsec"><h3>Score components</h3>${hbars((d.components || []).map(c => ({ label: `${c.name.replace(/_/g, " ")} (${c.points}/${c.max})`, value: c.points, title: c.detail })), { fmtV: v => fmt.num(v, 1), max: 15 })}</div>
      ${(d.vetoes || []).length ? `<div class="dsec"><h3>Hard vetoes</h3><ul class="evid neg">${d.vetoes.map(v => `<li>${esc(v)}</li>`).join("")}</ul></div>` : ""}
      ${(d.reasons || []).length ? `<div class="dsec"><h3>Gate reasons</h3><ul class="evid warn">${d.reasons.map(v => `<li>${esc(v)}</li>`).join("")}</ul></div>` : ""}
      ${(d.not_measured || []).length ? `<div class="dsec"><h3>Not measured</h3><ul class="evid">${d.not_measured.map(v => `<li>${esc(v)}</li>`).join("")}</ul></div>` : ""}`, { wide: true });
  }

  draw();
  return { keys: need, update: draw };
}
