// Broker-reported account view (cTrader Open API, read-only, DEMO only).
// Pure helpers: they never invent a figure. When the engine says the broker link is not live,
// `live` is false and every metric is null; the last broker values stay under `lastKnown`
// with their timestamp so the page can show them clearly as not current.

export const BROKER_SOURCE_LABEL = "Broker-reported · IC Markets via cTrader Open API (read-only)";

const STATES = {
  connected: { label: "Live", tone: "good" },
  stale: { label: "Stale", tone: "warn" },
  connecting: { label: "Connecting", tone: "warn" },
  reconnecting: { label: "Reconnecting", tone: "warn" },
  needs_authorization: { label: "Authorise", tone: "muted" },
  needs_account_selection: { label: "Select account", tone: "muted" },
  not_configured: { label: "Not set up", tone: "muted" },
  error: { label: "Error", tone: "bad" },
  stopped: { label: "Engine paused", tone: "muted" },
};

const num = v => (v === null || v === undefined || v === "" || !Number.isFinite(Number(v)) ? null : Number(v));

// entry = the store entry { status, data, error }.
export function brokerView(entry) {
  const d = entry?.data || null;
  if (!d) {
    return { live: false, state: entry?.status === "error" ? "unreachable" : "loading", label: entry?.status === "error" ? "Unavailable" : "Loading", tone: entry?.status === "error" ? "bad" : "muted",
      reason: entry?.status === "error" ? (entry.error === "Engine returned 403" ? "Only available on the local owner machine" : entry.error === "Engine returned 404" ? "Restart the engine to load the cTrader Open API link" : entry.error) : null,
      metrics: null, account: null, positions: [], orders: [], closed: [], pnl: null, lastKnown: null };
  }
  const meta = STATES[d.state] || { label: d.state || "Unknown", tone: "muted" };
  // An errored poll keeps the previous payload in the store: never present that as live.
  const live = !!(d.connected && d.metrics) && entry.status !== "error";
  return {
    live, state: d.state, label: entry.status === "error" ? "Engine unreachable" : meta.label, tone: entry.status === "error" ? "bad" : meta.tone,
    reason: entry.status === "error" ? entry.error : d.health?.reason || (d.state === "stale" ? "No fresh broker update in the last 15 s" : null),
    metrics: live ? d.metrics : null, account: live ? d.account : null, asOf: live ? d.as_of : null,
    positions: live ? d.positions || [] : [], orders: live ? d.pending_orders || [] : [],
    closed: live ? d.closed_trades || [] : [], closedTotal: live ? d.closed_trades_total : null,
    pnl: live ? d.realized_pnl : null, symbols: live ? d.symbols || [] : [],
    lastKnown: live ? null : d.last_known || null, health: d.health || {}, token: d.token || {},
    scope: d.oauth_scope, provenance: d.field_provenance || {},
  };
}

// Daily / weekly / monthly realised P&L from broker closing deals, or null when not live.
export function brokerPeriods(view) {
  const p = view?.live ? view.pnl : null;
  if (!p) return null;
  const pick = k => ({ pnl: num(p[k]?.net), trades: p[k]?.trades ?? 0, wins: p[k]?.wins ?? 0, losses: p[k]?.losses ?? 0, complete: p.complete?.[k] !== false });
  return { today: pick("today"), week: pick("week"), month: pick("month"), timezone: p.timezone, weekStart: p.week_start, monthStart: p.month_start, historyFrom: p.history_loaded_from, daily: p.daily || [] };
}

export function marginLevelText(m) {
  const v = num(m?.margin_level_pct);
  return v === null ? "—" : v.toLocaleString("en-US", { maximumFractionDigits: 0 }) + "%";
}

export function volumeText(row) {
  const lots = num(row?.volume_lots), units = num(row?.volume_units);
  if (lots !== null) return lots.toLocaleString("en-US", { maximumFractionDigits: 2 }) + " lot" + (lots === 1 ? "" : "s");
  return units !== null ? units.toLocaleString("en-US") + " units" : "—";
}

export function tokenExpiryText(token, now = Date.now()) {
  const s = num(token?.access_token_expires_in_seconds);
  if (s === null) return "—";
  if (s <= 0) return "expired (refresh pending)";
  const days = Math.floor(s / 86400);
  return days >= 1 ? `${days} day${days === 1 ? "" : "s"} (auto-refresh)` : `${Math.max(1, Math.round(s / 3600))} h (auto-refresh)`;
}
