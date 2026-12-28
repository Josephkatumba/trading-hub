import test from "node:test";
import assert from "node:assert/strict";
import { brokerView, brokerPeriods, volumeText, marginLevelText, tokenExpiryText } from "../src/app/brokerAccount.mjs";

const live = {
  state: "connected", connected: true, oauth_scope: "accounts",
  metrics: { balance: 10000, equity: 10013.1, unrealized_net_pnl: 13.1, used_margin: 40, free_margin: 9973.1, margin_level_pct: 25032.75 },
  account: { trader_login: 9000, is_live: false, currency: "USD" },
  positions: [{ position_id: 5, symbol: "XAUUSD", volume_lots: 0.1 }], pending_orders: [{ order_id: 9 }],
  closed_trades: [{ deal_id: 77, net_profit: 24.2 }], closed_trades_total: 1,
  realized_pnl: { today: { net: 24.2, trades: 1 }, week: { net: 30, trades: 2 }, month: { net: -5, trades: 4 }, complete: { today: true, week: true, month: false }, timezone: "UTC" },
  health: {}, token: {},
};

test("live broker data is shown as live", () => {
  const v = brokerView({ status: "ok", data: live });
  assert.equal(v.live, true);
  assert.equal(v.metrics.equity, 10013.1);
  assert.equal(v.positions.length, 1);
  assert.equal(v.orders.length, 1);
});

test("disconnected broker never yields figures", () => {
  const v = brokerView({ status: "ok", data: { state: "reconnecting", connected: false, metrics: null, last_known: { metrics: { balance: 10000 }, as_of: { account: "2026-12-10T10:00:00Z" } }, health: { reason: "connection closed" } } });
  assert.equal(v.live, false);
  assert.equal(v.metrics, null);
  assert.deepEqual(v.positions, []);
  assert.equal(v.lastKnown.metrics.balance, 10000);
  assert.equal(v.label, "Reconnecting");
  assert.equal(brokerPeriods(v), null);
});

test("a failed poll with an old payload is not presented as live", () => {
  const v = brokerView({ status: "error", error: "Engine unreachable", data: live });
  assert.equal(v.live, false);
  assert.equal(v.metrics, null);
  assert.equal(v.label, "Engine unreachable");
});

test("no payload: loading or unavailable, nothing invented", () => {
  assert.equal(brokerView({ status: "loading", data: null }).label, "Loading");
  const v = brokerView({ status: "error", error: "Engine returned 403", data: null });
  assert.equal(v.reason, "Only available on the local owner machine");
  assert.equal(v.metrics, null);
});

test("periods come from broker deals and flag incomplete history", () => {
  const p = brokerPeriods(brokerView({ status: "ok", data: live }));
  assert.deepEqual([p.today.pnl, p.week.pnl, p.month.pnl], [24.2, 30, -5]);
  assert.equal(p.month.complete, false);
  assert.equal(p.today.complete, true);
});

test("formatting helpers", () => {
  assert.equal(volumeText({ volume_lots: 0.1, volume_units: 10 }), "0.1 lots");
  assert.equal(volumeText({ volume_lots: null, volume_units: 1000 }), "1,000 units");
  assert.equal(volumeText({}), "—");
  assert.equal(marginLevelText({ margin_level_pct: null }), "—");
  assert.equal(tokenExpiryText({ access_token_expires_in_seconds: 86400 * 20 }), "20 days (auto-refresh)");
  assert.equal(tokenExpiryText({}), "—");
});
