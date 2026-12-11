// Signal Desk: the V7 publication pipeline. What qualified, what was rejected and why, which
// strategies may publish, how published and paper signals performed, and the Telegram outbox.
// Sources: /api/publication/* (backend/publication). Every R figure is a hypothetical signal
// result after costs and partial exits — never an executed trade. Nothing here can place an order.
import * as store from "../store.mjs";
import { esc, fmt, tone, badge, guard, empty, panel, stat, openDrawer, hbars, sourceNote } from "../ui.mjs";

export const subtitle = "Publication gate, strategy lifecycle, signal performance and Telegram delivery";
export const need = ["pubOverview", "pubStrategies", "pubPerf", "pubTelegram", "pubLeaderboard", "pubPaper", "pubPaperWeekly", "pubGovernance"];

const STAGE_TONE = { PRODUCTION: "good", VALIDATION: "info", PAPER_TESTING: "info", EXPERIMENTAL: "muted", RESEARCH: "muted", SUSPENDED: "bad" };
const OUT_TONE = { published: "good", paper: "info", awaiting_approval: "warn", watchlist: "warn", rejected: "muted" };
const VERDICT_TONE = { CANDIDATE: "good", RESEARCH: "info", WEAK: "warn", ABANDON: "bad" };
const STAGES = ["PRODUCTION", "VALIDATION", "PAPER_TESTING", "EXPERIMENTAL", "RESEARCH", "SUSPENDED"];
const eat = iso => iso ? new Date(iso).toLocaleString("en-GB", { timeZone: "Africa/Nairobi", day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }) + " EAT" : "—";
const rr = v => Number.isFinite(v) ? (v >= 0 ? "+" : "") + v.toFixed(2) + "R" : "—";

export function mount(root) {
  root.innerHTML = `
    <div class="ph"><div><h1>Signal Desk</h1><p>Strategies earn their own stage through evidence: every evening TradeDen's governance checks each strategy's historical, independent out-of-sample and forward paper record and promotes, demotes or suspends it automatically. Only PRODUCTION strategies may publish, at most 2 signals a day, and only to a verified Telegram destination. Candidates are still checked against hard vetoes, cooldowns, duplicates, correlated exposure and loss limits. A day with nothing good publishes nothing.</p></div></div>
    <div id="pdBanner"></div>
    <div class="stats s5" id="pdStats"></div>
    <div class="grid g-12 mt">
      <div class="c-12">${panel({ kicker: "Autonomous governance", title: "Evidence-only promotion · publication safety · today's report", body: `<div id="pdGov"></div>` })}</div>
      <div class="c-12">${panel({ kicker: "Strategy lifecycle", title: "Research → Experimental → Paper testing → Validation → Production · Suspended", body: `<div id="pdStages"></div>` })}</div>
      <div class="c-12">${panel({ kicker: "Strategy leaderboard", title: "Every strategy on all the evidence: historical, independent out-of-sample, live forward", body: `<div class="tbl-wrap" id="pdBoard"></div>` })}</div>
      <div class="c-12">${panel({ kicker: "Paper record", title: "Every signal of a paper-testing strategy: levels, spread, score, gate verdict, outcome", body: `<div class="tbl-wrap" id="pdPaper"></div>` })}</div>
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
    drawGov(); drawStages(); drawBoard(); drawPaper(); drawDecisions(); drawPerf(); drawOpen(); drawTelegram();
  }

  function drawGov() {
    const g = store.data("pubGovernance");
    if (!g) { $("pdGov").innerHTML = guard(store.get("pubGovernance"), () => "", "Governance"); return; }
    const st = g.status || {}, rep = g.report || {};
    const stop = st.emergency_stop || {};
    const list = (rows, empty) => (rows || []).length
      ? `<ul class="dsub">${rows.map(r => `<li><b>${esc(r.strategy)}</b> ${esc(r.from || "")} → ${esc(r.to || "")}${(r.failed || []).length ? " — " + esc(r.failed.slice(0, 2).join("; ")) : ""}</li>`).join("")}</ul>`
      : `<div class="dsub">${empty}</div>`;
    $("pdGov").innerHTML = `<div class="banner">
        ${badge(st.armed ? "Publication ARMED" : "Publication not armed", st.armed ? "warn" : "muted")}
        ${badge(stop.active ? "EMERGENCY STOP ON" : "Emergency stop off", stop.active ? "bad" : "good")}
        ${badge(st.telegram_verified ? "Destination verified" : "Destination not verified", st.telegram_verified ? "good" : "muted")}
        ${badge("Data quality " + ((st.data_quality || {}).ok ? "OK" : "unreliable"), (st.data_quality || {}).ok ? "good" : "bad")}
        <div>${st.armed ? "Production signals will publish automatically." : "Nothing will be published: " + esc((st.reasons || []).join("; "))}</div></div>
      <div class="grid g-12 mt">
        <div class="c-4"><h3>Promoted today</h3>${list(rep.promoted, "none")}</div>
        <div class="c-4"><h3>Demoted or suspended today</h3>${list([...(rep.demoted || []), ...(rep.suspended || [])], "none")}</div>
        <div class="c-4"><h3>Production</h3><div class="dsub">${esc((st.production_strategies || []).join(", ") || "none: no strategy has earned it")}</div>
          <div class="dsub">Last run: ${esc(rep.run_id || "not yet run today (22:30 EAT)")} · ${fmt.int(rep.evaluated || 0)} evaluated · ${fmt.int((rep.rejected || []).length)} did not earn their next stage</div></div>
      </div>`;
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

  function drawBoard() {
    const b = store.data("pubLeaderboard");
    if (!b) { $("pdBoard").innerHTML = guard(store.get("pubLeaderboard"), () => "", "Leaderboard"); return; }
    const c = b.counts || {};
    const top = list => (list || []).map(x => `${esc(x.name)} ${rr(x.expectancy_r)}`).join(", ") || "—";
    $("pdBoard").innerHTML = `<p class="dsub">${["CANDIDATE", "RESEARCH", "WEAK", "ABANDON"].map(k => `${badge(k, VERDICT_TONE[k])} ${c[k] || 0}`).join(" ")}</p>
      <table class="tbl"><thead><tr><th>Strategy</th><th>Verdict</th><th>Stage</th><th class="r">Evidence floor</th><th class="r">Dev</th><th class="r">Test</th>
      <th class="r">2× costs</th><th class="r">Hist. n</th><th class="r">PF</th><th class="r">Max DD</th><th class="r">Independent</th><th class="r">Forward</th><th>Best instruments (hist.)</th><th>Best sessions (hist.)</th></tr></thead><tbody>${b.strategies.map(r => {
        const h = r.historical || {}, i = r.independent, f = r.forward || {};
        return `<tr><td>${esc(r.strategy)}<div class="dsub">${esc(r.timeframe || "")} ${esc(r.family || "")}</div></td><td>${badge(r.verdict, VERDICT_TONE[r.verdict])}</td>
        <td>${badge((r.stage || "").replace("_", " "), STAGE_TONE[r.stage])}</td><td class="r ${tone(r.evidence_floor_r)}"><b>${rr(r.evidence_floor_r)}</b></td>
        <td class="r ${tone(h.development_r)}">${rr(h.development_r)}</td><td class="r ${tone(h.test_r)}">${rr(h.test_r)}</td><td class="r ${tone(h.x2_costs_r)}">${rr(h.x2_costs_r)}</td>
        <td class="r">${fmt.int(h.trades || 0)}</td><td class="r">${fmt.num(h.profit_factor, 2)}</td><td class="r">${fmt.num(h.max_drawdown_r, 1)}R</td>
        <td class="r ${tone(i?.expectancy_r)}" title="${esc(i?.source || "not tested on independent data")}">${i ? `${rr(i.expectancy_r)}<div class="dsub">n=${fmt.int(i.trades || 0)} ${esc(i.verdict || "")}</div>` : "—"}</td>
        <td class="r ${tone(f.expectancy_r)}">${f.signals ? `${rr(f.expectancy_r)}<div class="dsub">n=${fmt.int(f.signals)}</div>` : "—"}</td>
        <td class="dsub">${top(r.best_instruments)}</td><td class="dsub">${top(r.best_sessions)}</td></tr>`; }).join("")}</tbody></table>
      ${sourceNote(`Evidence floor = the lowest expectancy among development, test, independent out-of-sample and forward (≥ ${b.min_forward} signals) samples. Forward = live Strategy Bank signals since ${eat(b.forward_since)}, after commission. Instrument and session columns are descriptive historical figures, not validated filters (pre-registered test H-M2 rejected them). All R figures are hypothetical signal results.`)}`;
  }

  function weekly() {
    const w = store.data("pubPaperWeekly");
    if (!w || !(w.rows || []).length) return "";
    const ok = w.integrity?.ok;
    return `<h3 class="mt">Forward paper performance by week (outcome week, EAT) ${badge(ok ? "hash chain intact" : "hash chain BROKEN", ok ? "good" : "bad")}</h3>
      <table class="tbl"><thead><tr><th>Week</th><th class="r">Recorded</th><th class="r">Resolved</th><th class="r">Open</th><th class="r">Expired / unresolvable</th><th class="r">Duplicates</th><th class="r">Net R</th><th class="r">Avg R</th><th class="r">Gate-passing</th></tr></thead><tbody>${w.rows.slice(-12).reverse().map(r => `
      <tr><td>${esc(r.period)}</td><td class="r">${fmt.int(r.recorded)}</td><td class="r">${fmt.int(r.resolved)}</td><td class="r">${fmt.int(r.open)}</td>
      <td class="r">${fmt.int(r.expired_or_unresolvable)}</td><td class="r">${fmt.int(r.duplicates)}</td><td class="r ${tone(r.net_r)}">${rr(r.net_r)}</td>
      <td class="r ${tone(r.expectancy_r)}">${rr(r.expectancy_r)}</td><td class="r">${fmt.int(r.gate_passing_resolved)}</td></tr>`).join("")}</tbody></table>`;
  }

  function drawPaper() {
    const p = store.data("pubPaper");
    if (!p) { $("pdPaper").innerHTML = guard(store.get("pubPaper"), () => "", "Paper record"); return; }
    const by = p.summary?.by_strategy || {};
    const head = Object.entries(by).map(([k, v]) => `<div><span>${esc(k)}</span><b>${fmt.int(v.recorded)} recorded · ${fmt.int(v.resolved)} resolved · ${rr(v.all?.expectancy_r)} · gate-passing ${fmt.int(v.policy_pass)}</b></div>`).join("");
    const rows = p.signals || [];
    $("pdPaper").innerHTML = `<div class="kv">${head || "<div><span>Paper record</span><b>empty</b></div>"}<div><span>Recorder</span><b>${p.recorder_enabled ? "on" : "off (engine restart needed)"}</b></div></div>`
      + (rows.length ? `<table class="tbl mt"><thead><tr><th>Confirmed</th><th>Strategy</th><th>Instrument</th><th>Side</th><th class="r">Entry</th><th class="r">Stop</th><th class="r">Target</th><th class="r">Spread</th><th class="r">Score</th><th>Gate</th><th>Outcome</th><th class="r">Net R</th></tr></thead><tbody>${rows.map(r => {
        const o = r.outcome;
        return `<tr><td>${eat(r.confirmed_at)}</td><td>${esc(r.strategy)}</td><td>${esc(r.symbol)}</td><td>${r.direction === "LONG" ? "BUY" : "SELL"}</td>
        <td class="r">${fmt.num(r.entry, 5)}</td><td class="r">${fmt.num(r.stop_loss, 5)}</td><td class="r">${fmt.num(r.take_profit, 5)}</td><td class="r">${fmt.num(r.spread, 5)}</td>
        <td class="r">${fmt.num(r.score, 0)}</td><td title="${esc([...(r.vetoes || []), ...(r.gate_reasons || [])].join("; "))}">${badge(r.policy_pass ? "pass" : "blocked", r.policy_pass ? "good" : "muted")}</td>
        <td>${o ? esc(o.outcome_status.replace("_", " ")) : "open"}</td><td class="r ${tone(o?.net_r)}">${o ? rr(o.net_r) : "—"}</td></tr>`; }).join("")}</tbody></table>` : empty("No paper signal recorded yet."))
      + weekly()
      + sourceNote("Paper signals are never sent anywhere. Gate = the publication policy (score, vetoes incl. net R:R ≥ 1.5, frequency and exposure limits) applied as it stood at the signal's time. Only gate-passing signals count toward promotion.");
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
