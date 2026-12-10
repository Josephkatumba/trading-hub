import * as store from "../store.mjs";
import { esc, fmt, tone, icon, panel, badge, empty, unavailable, skeleton, stat, dir } from "../ui.mjs";
import { tradeCurve, ago } from "../model.mjs";
import { getTrades, getAccounts } from "../../data.js";
import { filtersHtml, bindFilters, applyFilters, perfDashboard } from "./perfkit.mjs";
import { brokerView, brokerPeriods, marginLevelText, volumeText, BROKER_SOURCE_LABEL } from "../brokerAccount.mjs";

export const subtitle = "Executed trades and broker accounts";
export const need = ["broker"];

export function mount(root) {
  const trades = getTrades();
  const rows = tradeCurve(trades).map(x => ({ t: x.t, v: x.pnl, symbol: x.trade.symbol, group: x.trade.account || "Unknown", trade: x.trade }));
  const symbols = [...new Set(rows.map(r => r.symbol))].sort(), accounts = [...new Set(rows.map(r => r.group))].sort();
  let destroy = () => {}, filters = {};
  root.innerHTML = `
    <div class="ph"><div><h1>Portfolio</h1><p>Broker-reported account data (cTrader Open API), your executed trades (journal) and the cTrader bot journal. No simulated, research or signal results appear on this page.</p></div>
      <div class="ph-a"><button class="btn" data-goto="history">${icon("upload")}Import trades</button></div></div>
    <div id="pfBroker"></div>
    <div id="pfAccounts" class="mt"></div>
    <div class="mt">${filtersHtml("pf", { symbols, groups: accounts, groupLabel: "Account" })}</div>
    <div class="mt" id="pfDash"></div>`;
  root.querySelector("[data-goto]").onclick = () => window.tdGo("history");

  function drawAccounts() {
    const sc = store.get("scalper"), d = sc.data;
    const accts = getAccounts(trades);
    const age = d?.heartbeat_age_seconds;
    const ct = !d ? (sc.status === "error" ? unavailable("cTrader account", sc.error) : skeleton(3)) : `
      <div class="kv">
        <div><span>Broker</span><b style="font-size:12px">${esc(d.account?.broker || "—")}</b></div>
        <div><span>Account</span><b>${esc(d.account?.account || "—")}</b></div>
        <div><span>Type</span><b>${d.account?.is_live === false ? "DEMO" : d.account?.is_live ? "LIVE" : "—"}</b></div>
        <div><span>Balance</span><b>${fmt.money(d.risk?.balance ?? d.account?.balance, d.account?.currency)}</b></div>
        <div><span>Equity</span><b>${fmt.money(d.risk?.equity, d.account?.currency)}</b></div>
        <div><span>Open positions</span><b>${(d.open_positions || []).length}</b></div>
        <div><span>Bot</span><b>${esc(d.bot_status)}</b></div>
        <div><span>Heartbeat</span><b>${Number.isFinite(age) ? ago(Date.now() - age * 1000) : "never"}</b></div>
      </div>
      <p class="source">${icon("info")}<span>${esc(d.account?.verification || "")} · leverage ${esc(d.account?.leverage || "—")} · ${d.risk?.halted ? "risk halt: " + esc(d.risk.halt_reason) : "no risk halt"} · values as of ${fmt.dt(d.risk?.ts || d.account?.ts)} UTC${Number.isFinite(age) && age > 600 ? " — <b>not live</b>" : ""}</span></p>`;
    root.querySelector("#pfAccounts").innerHTML = `<div class="grid g-12">
      <div class="c-6">${panel({ kicker: "cTrader bot journal (cBot files)", title: "cTrader scalper bot", actions: d ? badge(Number.isFinite(age) && age < 180 ? "Connected" : "Last report", Number.isFinite(age) && age < 180 ? "good" : "warn") : "", body: ct })}</div>
      <div class="c-6">${panel({ kicker: "Journal", title: "Accounts in your trade journal", cls: "flush", body: accts.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Account</th><th class="r">Trades</th><th class="r">Realised P&L</th></tr></thead><tbody>${accts.map(a => `<tr><td>${esc(a.name)}</td><td class="r">${a.trades}</td><td class="r ${tone(a.pnl)}">${fmt.money(a.pnl, "USD", true)}</td></tr>`).join("")}</tbody></table></div>` : empty("No journal trades", "Import an MT5 or broker CSV in Trade History.") })}</div>
    </div>`;
  }

  function exposure() {
    const pos = store.data("scalper")?.open_positions || [];
    return `<div class="mt">${panel({ kicker: "Risk exposure", title: "Open positions", cls: "flush", body: pos.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Symbol</th><th>Side</th><th class="r">Volume</th><th class="r">Entry</th><th class="r">SL</th><th class="r">TP</th><th class="r">P&L</th></tr></thead><tbody>${pos.map(p => `<tr><td class="sym">${esc(p.symbol)}</td><td>${esc(p.side || p.direction || "")}</td><td class="r">${fmt.num(p.volume ?? p.lots, 2)}</td><td class="r">${fmt.price(p.entry ?? p.entry_price, p.symbol)}</td><td class="r down">${fmt.price(p.sl ?? p.stop_loss, p.symbol)}</td><td class="r up">${fmt.price(p.tp ?? p.take_profit, p.symbol)}</td><td class="r ${tone(p.pnl ?? p.net_profit)}">${fmt.money(p.pnl ?? p.net_profit, "USD", true)}</td></tr>`).join("")}</tbody></table></div>` : empty("No open positions reported", store.data("scalper") ? `cTrader reports no open positions${store.data("scalper").risk ? ` · open risk ${fmt.money(store.data("scalper").risk.open_risk)}` : ""}. Exposure from other brokers is not connected.` : "Broker position data is unavailable.") })}</div>`;
  }

  function drawDash() {
    destroy();
    destroy = perfDashboard(root.querySelector("#pfDash"), applyFilters(rows, filters), { money: true, groupLabel: "Account", exposure: exposure(), note: `Journal: ${trades.length} executed trades (${trades.filter(t => t.session === "Unverified").length} with unverified session time). Times are UTC where the broker time zone is known.` });
  }
  function drawBroker() {
    const v = brokerView(store.get("broker"));
    const el = root.querySelector("#pfBroker");
    const cur = v.account?.currency || v.lastKnown?.account?.currency || "USD";
    const head = `${badge(v.label, v.tone)}${v.live ? ` <span class="chip mono">${esc(v.account?.broker || "")} · ${esc(v.account?.trader_login ?? "")} · ${v.account?.is_live === false ? "DEMO" : "?"}</span>` : ""}`;
    if (!v.live) {
      const lk = v.lastKnown;
      const setup = ["not_configured", "needs_authorization", "needs_account_selection"].includes(v.state);
      el.innerHTML = panel({ kicker: BROKER_SOURCE_LABEL, title: "Broker account", actions: head, body: `
        ${empty(setup ? "cTrader account not connected" : "Broker figures unavailable", esc(v.reason || "") + (setup ? ` <button class="btn sm" data-goto="settings">Connect in Settings</button>` : "") + " No account figures are shown while the broker link is not live.")}
        ${lk?.metrics ? `<p class="source">${icon("info")}<span>Last broker values (not current): balance ${fmt.money(lk.metrics.balance, cur)} · equity ${fmt.money(lk.metrics.equity, cur)} · as of ${fmt.dt(lk.as_of?.unrealized || lk.as_of?.account)} UTC</span></p>` : ""}` });
      el.querySelector("[data-goto]")?.addEventListener("click", () => window.tdGo("settings"));
      return;
    }
    const m = v.metrics, per = brokerPeriods(v);
    const pnlStat = (label, x) => stat({ label, value: `<span class="${tone(x.pnl)}">${fmt.money(x.pnl, cur, true)}</span>`, sub: `${x.trades} closed${x.complete ? "" : " · history incomplete"}` });
    const pos = v.positions, ord = v.orders, closed = v.closed;
    el.innerHTML = panel({ kicker: BROKER_SOURCE_LABEL, title: "Broker account · live", actions: head, body: `
      <div class="stats">
        ${stat({ label: "Balance", value: fmt.money(m.balance, cur), cls: "hero", title: v.provenance.balance || "" })}
        ${stat({ label: "Equity", value: m.equity == null ? '<span class="na">—</span>' : fmt.money(m.equity, cur), sub: "balance + unrealised", title: v.provenance.equity || "" })}
        ${stat({ label: "Unrealised P&L", value: `<span class="${tone(m.unrealized_net_pnl)}">${fmt.money(m.unrealized_net_pnl, cur, true)}</span>`, sub: `${m.open_positions} open`, title: v.provenance.unrealized_net_pnl || "" })}
        ${stat({ label: "Used margin", value: fmt.money(m.used_margin, cur), title: v.provenance.used_margin || "" })}
        ${stat({ label: "Free margin", value: m.free_margin == null ? '<span class="na">—</span>' : fmt.money(m.free_margin, cur), sub: "margin level " + marginLevelText(m), title: v.provenance.free_margin || "" })}
      </div>
      <div class="stats mt">
        ${pnlStat("Realised today", per.today)}${pnlStat("Realised this week", per.week)}${pnlStat("Realised this month", per.month)}
        ${stat({ label: "Deal history", value: fmt.int(v.closedTotal), sub: "closed since " + fmt.date(per.historyFrom) })}
      </div>
      <p class="source">${icon("shield")}<span>Figures come straight from the broker (${esc(v.scope)} scope, view-only; TRADEDEN cannot trade on this account). Realised P&L = broker closing deals (gross + swap + commission) in ${esc(per.timezone)} calendar days, weeks from ${esc(per.weekStart)}. Updated ${fmt.time(v.asOf?.unrealized)} · account ${fmt.time(v.asOf?.account)} · deals ${fmt.time(v.asOf?.deals_synced)}. Strategy research and signal results are hypothetical and are never mixed into these figures.</span></p>` })
      + `<div class="grid g-12 mt">
        <div class="c-12">${panel({ kicker: "Broker-reported", title: `Open positions (${pos.length})`, cls: "flush", body: pos.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Symbol</th><th>Side</th><th class="r">Volume</th><th class="r">Entry</th><th class="r">Current</th><th class="r">SL</th><th class="r">TP</th><th class="r">Swap</th><th class="r">Commission</th><th class="r">Margin</th><th class="r">Net P&L</th><th>Opened (UTC)</th></tr></thead><tbody>${pos.map(p => `<tr><td class="sym">${esc(p.symbol)}</td><td>${dir(p.side)}</td><td class="r">${volumeText(p)}</td><td class="r">${fmt.price(p.entry_price, p.symbol)}</td><td class="r">${fmt.price(p.current_price, p.symbol)}</td><td class="r down">${fmt.price(p.stop_loss, p.symbol)}</td><td class="r up">${fmt.price(p.take_profit, p.symbol)}</td><td class="r">${fmt.money(p.swap, cur, true)}</td><td class="r">${fmt.money(p.commission, cur, true)}</td><td class="r">${fmt.money(p.used_margin, cur)}</td><td class="r ${tone(p.unrealized_net_pnl)}">${fmt.money(p.unrealized_net_pnl, cur, true)}</td><td>${fmt.dt(p.open_time)}</td></tr>`).join("")}</tbody></table></div>` : empty("No open positions", "The broker reports no open positions on this account.") })}</div>
        <div class="c-12">${panel({ kicker: "Broker-reported", title: `Pending orders (${ord.length})`, cls: "flush", body: ord.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Symbol</th><th>Side</th><th>Type</th><th class="r">Volume</th><th class="r">Price</th><th class="r">SL</th><th class="r">TP</th><th>Expires</th><th>Created (UTC)</th></tr></thead><tbody>${ord.map(o => `<tr><td class="sym">${esc(o.symbol)}</td><td>${dir(o.side)}</td><td>${esc(o.type)}</td><td class="r">${volumeText(o)}</td><td class="r">${fmt.price(o.limit_price ?? o.stop_price, o.symbol)}</td><td class="r down">${fmt.price(o.stop_loss, o.symbol)}</td><td class="r up">${fmt.price(o.take_profit, o.symbol)}</td><td>${o.expiration_time ? fmt.dt(o.expiration_time) : "GTC"}</td><td>${fmt.dt(o.created_time)}</td></tr>`).join("")}</tbody></table></div>` : empty("No pending orders", "The broker reports no working limit or stop orders.") })}</div>
        <div class="c-12">${panel({ kicker: "Broker-reported", title: "Closed trades (latest 50 broker deals)", cls: "flush", body: closed.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Closed (UTC)</th><th>Symbol</th><th>Side</th><th class="r">Volume</th><th class="r">Entry</th><th class="r">Exit</th><th class="r">Gross</th><th class="r">Swap</th><th class="r">Commission</th><th class="r">Net</th><th class="r">Balance</th></tr></thead><tbody>${closed.map(d => `<tr><td>${fmt.dt(d.close_time)}</td><td class="sym">${esc(d.symbol)}</td><td>${dir(d.position_side)}</td><td class="r">${volumeText(d)}</td><td class="r">${fmt.price(d.entry_price, d.symbol)}</td><td class="r">${fmt.price(d.exit_price, d.symbol)}</td><td class="r">${fmt.money(d.gross_profit, cur, true)}</td><td class="r">${fmt.money(d.swap, cur, true)}</td><td class="r">${fmt.money(d.commission, cur, true)}</td><td class="r ${tone(d.net_profit)}">${fmt.money(d.net_profit, cur, true)}</td><td class="r">${fmt.money(d.balance_after, cur)}</td></tr>`).join("")}</tbody></table></div>` : empty("No closed trades in the loaded history", "Broker deal history since " + fmt.date(per.historyFrom) + " contains no closing deals.") })}</div>
        ${v.symbols.length ? `<div class="c-12">${panel({ kicker: "Broker-reported", title: "Symbol and volume information", cls: "flush", body: `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Symbol</th><th class="r">Digits</th><th class="r">Lot size (units)</th><th class="r">Min volume</th><th class="r">Volume step</th><th class="r">Max volume (units)</th></tr></thead><tbody>${v.symbols.map(s => `<tr><td class="sym">${esc(s.name)}</td><td class="r">${fmt.int(s.digits)}</td><td class="r">${fmt.int(s.lot_size_units)}</td><td class="r">${s.min_volume_lots != null ? fmt.num(s.min_volume_lots, 2) + " lots" : "—"}</td><td class="r">${s.step_volume_lots != null ? fmt.num(s.step_volume_lots, 2) + " lots" : "—"}</td><td class="r">${fmt.int(s.max_volume_units)}</td></tr>`).join("")}</tbody></table></div>` })}</div>` : ""}
      </div>`;
  }

  bindFilters(root, "pf", f => { filters = f; drawDash(); });
  drawBroker(); drawAccounts(); drawDash();
  return { keys: ["scalper", "broker"], update(key) { if (key === "broker") drawBroker(); else drawAccounts(); }, destroy: () => destroy() };
}
