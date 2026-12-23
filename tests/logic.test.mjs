// Run: node --test "tests/*.test.mjs"
import test from "node:test";
import assert from "node:assert/strict";
import * as L from "../site/logic.js";

const ME = "0x" + "a".repeat(40), OTHER = "0x" + "b".repeat(40), M = 60e3, T0 = 1.8e12;
const fill = (min, buy, sz, start, o = {}) => ({tid: Math.random(), ts: T0 + min * M, coin: "BTC", buy, px: 50_000, sz, start, pnl: 0, liq: false, ...o});
const kinds = f => L.moves(f).reverse().map(m => m.kind);

test("distance matches the article's HYPE example", () => {
  assert.equal(L.distance(1, 65.89, 56.68).toFixed(1), "14.0");
  assert.equal(L.distance(-1, 100, 130), 30);
  assert.equal(L.distance(1, 100, null), null);
});
test("a tiny position cannot take over the ranking", () => {
  assert.equal(L.walletDistance([{notional: 1e7, dist: 20}, {notional: 1e4, dist: 0.1}]), 20);
});
test("transfers: in, out, internal, unknown", () => {
  const c = d => L.classifyTransfer(d, ME).dir;
  assert.equal(c({type: "deposit", usdc: "1"}), 1);
  assert.equal(c({type: "send", user: ME, destination: OTHER, usdcValue: "1"}), -1);
  assert.equal(c({type: "send", user: ME, destination: ME, usdcValue: "1"}), 0);
  assert.equal(c({type: "brandNew", amount: "1"}), null);
});
test("open, add, cut, close", () => {
  assert.deepEqual(kinds([fill(0, true, 100, 0), fill(60, true, 50, 100), fill(120, false, 30, 150), fill(180, false, 120, 120)]),
    ["OPEN", "ADD", "REDUCE", "CLOSE"]);
});
test("close then open the other side 17 minutes later is a flip", () => {
  assert.deepEqual(kinds([fill(0, true, 100, 0), fill(60, false, 100, 100), fill(77, false, 80, 0)]), ["OPEN", "CLOSE", "FLIP"]);
  assert.deepEqual(kinds([fill(0, true, 100, 0), fill(60, false, 180, 100)]), ["OPEN", "FLIP"]);
});
test("many slices become one move, and small ones are left out", () => {
  const slices = Array.from({length: 50}, (_, i) => fill(i, true, 2, i * 2));
  const m = L.moves(slices);
  assert.equal(m.length, 1);
  assert.equal(m[0].n, 50);
  assert.equal(m[0].usd, 100 * 50_000);
  assert.equal(L.moves([fill(0, true, 1, 0)]).length, 0);
});
test("liquidation is named", () => {
  assert.deepEqual(kinds([fill(0, false, 100, 100, {liq: true})]), ["LIQ"]);
});
test("trades in the same millisecond follow the running position", () => {
  const f = [fill(0, true, 30, 70), fill(0, true, 70, 0)];
  assert.equal(L.moves(f)[0].to, 100);
  assert.equal(L.directionStats(f, "BTC", 100, 0).since, T0);
});
test("spot trades are ignored; opening time only when seen", () => {
  assert.equal(L.moves([fill(0, true, 100, 0, {coin: "@142"})]).length, 0);
  assert.equal(L.directionStats([fill(0, true, 1, 50)], "BTC", 51, 0).since, null);
  assert.equal(L.directionStats([fill(0, true, 9, 0), fill(5, false, 18, 9), fill(9, true, 18, -9)], "BTC", 9, 0).flips, 2);
});
test("saved wallet lists are cleaned", () => {
  assert.deepEqual(L.cleanWallets([{address: ME.toUpperCase().replace("0X", "0x"), name: " a "}, {address: ME, name: "dup"}, {address: "0x1"}, null]), [{address: ME, name: "a"}]);
  assert.deepEqual(L.cleanWallets("junk"), []);
});
test("money format", () => {
  assert.equal(L.usd(90_800_000), "$9080万");
  assert.equal(L.usd(-345e6), "-$3.45亿");
});
