import * as store from "../store.mjs";
import { getEngineUrl, setEngineUrl, DEFAULT_ENGINE_URL, engineFetch } from "../../engine.js";
import { brokerView, tokenExpiryText } from "../brokerAccount.mjs";
import { getBrokerTimeZone, setBrokerTimeZone } from "../../data.js";
import { isValidTimeZone } from "../../tradeTime.mjs";
import { esc, icon, panel, toast, badge, fmt } from "../ui.mjs";
import { ago } from "../model.mjs";
import { preference as themePref, setPreference as setTheme } from "../theme.mjs";

export const subtitle = "Workspace, connections and preferences";
export const need = ["broker"];
const pref = (k, d) => { try { return localStorage.getItem(k) ?? d; } catch { return d; } };
const setPref = (k, v) => { try { localStorage.setItem(k, v); } catch {} };

export function mount(root) {
  root.innerHTML = `
    <div class="ph"><div><h1>Settings</h1><p>Preferences are stored in this browser. Credentials and API keys are never entered or shown here.</p></div></div>
    <div class="grid g-12">
      <div class="c-6">${panel({ kicker: "Connections", title: "Market engine", body: `
        <div class="set-row"><div><b>Engine URL</b><small>Local engine address. Hosted deployments use the authenticated same-origin proxy.</small></div><div class="field"><input id="stUrl" value="${esc(getEngineUrl())}" style="width:200px"></div></div>
        <div class="set-row"><div><b>Connection test</b><small id="stTest">Checks /api/health and /api/ready</small></div><button class="btn" id="stTestBtn">${icon("refresh")}Test</button></div>
        <div class="set-row"><div><b>Broker server time zone</b><small>Used to convert MT5 export times to UTC.</small></div><div class="field"><input id="stTz" value="${esc(getBrokerTimeZone())}" placeholder="e.g. Europe/Athens" style="width:160px"></div></div>
        <div class="toolbar" style="justify-content:flex-end;margin-top:8px"><button class="btn ghost" id="stReset">Reset to default</button><button class="btn primary" id="stSave">Save</button></div>` })}</div>
      <div class="c-6">${panel({ kicker: "Diagnostics", title: "Connection status", body: `<div id="stDiag"></div>` })}</div>
      <div class="c-12">${panel({ kicker: "Broker account · read-only", title: "cTrader Open API (IC Markets demo)", id: "stCt", body: `<div id="stCtBody"></div>` })}</div>
      <div class="c-6">${panel({ kicker: "Interface", title: "Preferences", body: `
        <div class="set-row"><div><b>Theme</b><small>Dark terminal, light terminal, or follow your operating system. Saved in this browser; <kbd class="k">t</kbd> toggles.</small></div>
          <div class="seg" data-seg="stTheme" role="radiogroup" aria-label="Theme">${[["dark", "moon", "Dark"], ["light", "sun", "Light"], ["system", "monitor", "System"]].map(([v, ic, l]) => `<button role="radio" data-v="${v}" class="${themePref() === v ? "on" : ""}" aria-checked="${themePref() === v}">${icon(ic)} ${l}</button>`).join("")}</div></div>
        <div class="set-row"><div><b>Toast notifications</b><small>New signals, lifecycle changes, connection events. The notification centre always records them.</small></div><label class="switch"><input type="checkbox" id="stToast" ${pref("td_toasts", "on") !== "off" ? "checked" : ""}></label></div>
        <div class="set-row"><div><b>Motion</b><small>Page transitions, ticker scroll and number flashes.</small></div><label class="switch"><input type="checkbox" id="stMotion" ${pref("td_motion", "on") !== "off" ? "checked" : ""}></label></div>
        <div class="set-row"><div><b>Collapsed sidebar by default</b><small>Toggle any time with <kbd class="k">[</kbd></small></div><label class="switch"><input type="checkbox" id="stSb" ${pref("td_sidebar", "open") === "collapsed" ? "checked" : ""}></label></div>` })}</div>
      <div class="c-6">${panel({ kicker: "Keyboard", title: "Shortcuts", body: `<div class="keys">
        <kbd class="k">1</kbd><span>… <kbd class="k">0</kbd> jump to page (Overview → Settings)</span>
        <kbd class="k">t</kbd><span>Switch between dark and light mode</span>
        <kbd class="k">/</kbd><span>Focus the page search or filter</span>
        <kbd class="k">[</kbd><span>Collapse or expand the sidebar</span>
        <kbd class="k">r</kbd><span>Refresh all engine data</span>
        <kbd class="k">Esc</kbd><span>Close panel, drawer or menu</span></div>` })}</div>
      <div class="c-12">${panel({ kicker: "Safety", title: "Execution and data integrity", body: `<div class="kv">
        <div><span>Execution</span><b id="stExec">—</b></div><div><span>Data policy</span><b style="font-size:12px">No mock or placeholder data</b></div><div><span>Signal results</span><b style="font-size:12px">Labelled hypothetical</b></div><div><span>Research results</span><b style="font-size:12px">Labelled simulated</b></div></div>
        <p class="source">${icon("shield")}<span>The terminal is read-only: it never places, modifies or closes orders. The original Garden workspace (setup archive, quant labs, journal tools) remains available at <a href="./classic.html">Classic Garden</a>.</span></p>` })}</div>
    </div>`;
  const $ = id => root.querySelector("#" + id);
  $("stSave").onclick = () => {
    const url = $("stUrl").value.trim(), tz = $("stTz").value.trim();
    if (url && !/^https?:\/\/[^\s]+$/i.test(url)) { toast("Invalid engine URL", { kind: "bad", record: false }); return; }
    if (tz && tz.toUpperCase() !== "UTC" && !isValidTimeZone(tz)) { toast("Unknown time zone", { body: tz, kind: "bad", record: false }); return; }
    setEngineUrl(url === DEFAULT_ENGINE_URL ? "" : url); setBrokerTimeZone(tz);
    toast("Settings saved", { kind: "good", record: false }); store.refreshAll();
  };
  $("stReset").onclick = () => { $("stUrl").value = DEFAULT_ENGINE_URL; };
  $("stTestBtn").onclick = async () => {
    $("stTest").textContent = "Testing…";
    const t0 = performance.now();
    await store.load("health", { force: true });
    const h = store.get("health");
    $("stTest").innerHTML = h.status === "ok" ? `<span class="up">Connected · ${Math.round(performance.now() - t0)} ms</span>` : `<span class="down">${esc(h.error)}</span>`;
  };
  const themeBtns = root.querySelectorAll('[data-seg="stTheme"] button');
  const markTheme = () => themeBtns.forEach(b => { const on = b.dataset.v === themePref(); b.classList.toggle("on", on); b.setAttribute("aria-checked", String(on)); });
  themeBtns.forEach(b => b.onclick = () => { setTheme(b.dataset.v); markTheme(); });
  $("stToast").onchange = e => setPref("td_toasts", e.target.checked ? "on" : "off");
  $("stMotion").onchange = e => { setPref("td_motion", e.target.checked ? "on" : "off"); document.documentElement.dataset.motion = e.target.checked ? "on" : "off"; };
  $("stSb").onchange = e => { setPref("td_sidebar", e.target.checked ? "collapsed" : "open"); document.getElementById("td")?.classList.toggle("collapsed", e.target.checked); };

  function diag() {
    const h = store.get("health"), d = h.data, sc = store.get("scalper");
    const row = (name, ok, detail) => `<div class="set-row"><div><b>${name}</b><small class="mono">${esc(detail)}</small></div>${badge(ok === true ? "OK" : ok === false ? "DOWN" : "—", ok === true ? "good" : ok === false ? "bad" : "muted")}</div>`;
    $("stDiag").innerHTML = [
      row("Engine API", h.status === "ok", h.status === "ok" ? `${d.service} v${d.engine_version} · ${ago(h.updatedAt)}` : h.error || "connecting"),
      row("MT5 terminal", d ? !!d.mt5_connected : null, d ? `${d.mt5_status} · build ${d.terminal?.version || "—"} · time basis ${d.source_time_basis}` : "—"),
      row("Scanner", d ? d.data_freshness?.status === "FRESH" : null, d ? `${d.scanner_status} · last scan ${ago(d.data_freshness?.last_scan_at)}` : "—"),
      row("cTrader Open API", brokerView(store.get("broker")).live ? true : store.get("broker").status === "error" ? false : null, brokerView(store.get("broker")).label + (brokerView(store.get("broker")).reason ? " · " + brokerView(store.get("broker")).reason : "")),
      row("cTrader journal", sc.data ? sc.data.heartbeat_age_seconds < 180 : sc.status === "error" ? false : null, sc.data ? `${sc.data.bot_status} · ${sc.data.account?.verification || ""}` : sc.error || "—"),
      row("Fundamentals", null, "Economic calendar: " + (store.data("fundamentals")?.status || "not loaded")),
    ].join("");
    $("stExec").innerHTML = d ? (d.execution_enabled ? '<span class="down">ENABLED</span>' : '<span class="up">Disabled</span>') : "—";
  }
  // ---- cTrader Open API: authorise (view-only "accounts" scope), choose the demo account, disconnect.
  let ctAccounts = null, ctBusy = false, ctMsg = "";
  async function ctStatus() {
    try { const s = await engineFetch("/api/broker/ctrader/status"); ctAccounts = s.accounts || []; } catch { /* shown via the broker source */ }
    drawCt();
  }
  async function ctAction(fn, okMsg) {
    if (ctBusy) return; ctBusy = true; ctMsg = "Working…"; drawCt();
    try { await fn(); ctMsg = okMsg; } catch (e) { ctMsg = e?.status === 409 ? "Authorise first" : e?.status === 503 ? "cTrader Open API unreachable" : e?.status ? `Engine returned ${e.status}` : "Engine unreachable"; }
    ctBusy = false; await ctStatus(); store.load("broker", { force: true });
  }
  const post = (path, body) => engineFetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  function drawCt() {
    const el = $("stCtBody"); if (!el) return;
    const v = brokerView(store.get("broker")), d = store.data("broker"), h = v.health || {}, tk = v.token || {};
    const startUrl = getEngineUrl() + "/api/broker/ctrader/oauth/start?return_to=" + encodeURIComponent(location.href);
    const selected = d?.account_id;
    const accts = (ctAccounts || []).map(a => `<div class="set-row"><div><b>${esc(a.broker || "cTrader")} · ${esc(a.trader_login)}</b><small>${a.is_live ? "LIVE — refused (TRADEDEN reads demo accounts only)" : "DEMO"} · id ${esc(a.ctid_trader_account_id)}</small></div>${a.is_live ? badge("Live: refused", "bad") : a.ctid_trader_account_id === selected ? badge("Selected", "good") : `<button class="btn sm" data-ct-select="${esc(a.ctid_trader_account_id)}">Use this account</button>`}</div>`).join("");
    el.innerHTML = `
      <div class="set-row"><div><b>Status</b><small>${esc(v.reason || (v.live ? "Streaming broker data" : ""))}</small></div>${badge(v.label, v.tone)}</div>
      <div class="kv">
        <div><span>Permission</span><b style="font-size:12px">${esc(tk.scope || v.scope || "accounts")} (view only)</b></div>
        <div><span>App credentials</span><b style="font-size:12px">${tk.application_configured ? "Stored (" + esc(tk.application_source) + ")" : "Not set up"}</b></div>
        <div><span>Authorised</span><b style="font-size:12px">${tk.authorized ? "Yes" : "No"}</b></div>
        <div><span>Token expires</span><b style="font-size:12px">${esc(tokenExpiryText(tk))}</b></div>
        <div><span>Connected since</span><b style="font-size:12px">${h.connected_since ? fmt.dt(h.connected_since) : "—"}</b></div>
        <div><span>Last broker message</span><b style="font-size:12px">${h.last_message_at ? ago(h.last_message_at) : "—"}</b></div>
        <div><span>Reconnects</span><b>${fmt.int(h.reconnects)}</b></div>
        <div><span>Token refreshes</span><b>${fmt.int(h.token_refreshes)}</b></div>
      </div>
      ${h.last_error ? `<p class="source">${icon("info")}<span>Last error ${h.last_error_at ? fmt.dt(h.last_error_at) + " UTC" : ""}: ${esc(h.last_error)}</span></p>` : ""}
      ${!tk.application_configured ? `<p class="source">${icon("shield")}<span>One-time setup on this PC: create an app at openapi.ctrader.com with redirect URI <code>${esc(tk.redirect_uri || "")}</code>, then run <code>python -m ctrader_openapi setup</code> in the backend folder. The client secret is stored encrypted (Windows DPAPI), never in the browser.</span></p>` : ""}
      ${ctAccounts?.length ? `<div class="mt">${accts}</div>` : ""}
      <div class="toolbar" style="justify-content:flex-end;margin-top:8px">
        ${ctMsg ? `<small class="muted" style="margin-right:auto">${esc(ctMsg)}</small>` : ""}
        ${tk.application_configured ? `<a class="btn primary" href="${esc(startUrl)}">${icon("external")}${tk.authorized ? "Re-authorise" : "Connect cTrader"}</a>` : ""}
        ${tk.authorized ? `<button class="btn" id="stCtList">${icon("refresh")}Load accounts</button><button class="btn ghost" id="stCtOff">Disconnect</button>` : ""}
      </div>
      <p class="source">${icon("shield")}<span>Read-only: TRADEDEN requests only the cTrader <b>accounts</b> scope, blocks every order message in code, and refuses live accounts. Tokens stay in the engine's encrypted vault and are never sent to this page.</span></p>`;
    el.querySelectorAll("[data-ct-select]").forEach(b => b.onclick = () => ctAction(() => post("/api/broker/ctrader/select", { ctid_trader_account_id: Number(b.dataset.ctSelect) }), "Account selected; connecting…"));
    el.querySelector("#stCtList")?.addEventListener("click", () => ctAction(() => engineFetch("/api/broker/ctrader/accounts"), "Accounts loaded"));
    el.querySelector("#stCtOff")?.addEventListener("click", () => { if (confirm("Remove the stored cTrader tokens from this PC?")) ctAction(() => post("/api/broker/ctrader/disconnect", {}), "Disconnected"); });
  }

  store.load("fundamentals").then(diag);
  diag(); ctStatus();
  return { keys: ["health", "scalper", "broker"], update(key) { if (key === "broker") drawCt(); diag(); } };
}
