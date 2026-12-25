// Pure rules: no network, no page. Mirrors whalemon/events.py; tested by tests/logic.test.mjs.
import {lang, say} from "./lang.js";

export const MOVE_GAP = 15 * 60e3, DAY = 864e5;
const EPS = 1e-6;
const NEUTRAL = new Set(["accountClassTransfer", "cStakingTransfer", "borrowLend", "vaultCreate", "spotGenesis",
  "accountActivationGas", "deployGasAuction", "gossipPriorityGasAuction", "reserveRequestWeight",
  "vaultLeaderCommission", "liquidation"]);
const INFLOW = new Set(["deposit", "vaultWithdraw", "vaultDistribution", "rewardsClaim", "hip3LiquidatorWithdraw"]);
const OUTFLOW = new Set(["withdraw", "vaultDeposit", "hip3LiquidatorDeposit"]);
const BETWEEN = new Set(["send", "spotTransfer", "internalTransfer", "subAccountTransfer"]);

export function distance(szi, mark, liq) {
  if (!liq || liq <= 0) return null;
  return Math.max(0, (szi > 0 ? mark - liq : liq - mark) / mark * 100);
}

export function parsePosition(raw, dex = "") {
  const p = raw.position, szi = +p.szi, notional = +p.positionValue;
  if (Math.abs(szi) < 1e-9) return null;
  const mark = notional / Math.abs(szi), liq = p.liquidationPx ? +p.liquidationPx : null;
  return {coin: p.coin, dex, szi, entry: +p.entryPx, mark, notional, upnl: +p.unrealizedPnl, liq,
    dist: distance(szi, mark, liq), lev: p.leverage.value, isolated: p.leverage.type === "isolated"};
}

// The nearest liquidation among positions that matter: at least 10% of the wallet's exposure.
export function walletDistance(positions) {
  const gross = positions.reduce((a, p) => a + p.notional, 0);
  const near = positions.filter(p => p.dist != null && p.notional >= 0.1 * gross).map(p => p.dist);
  return near.length ? Math.min(...near) : null;
}

// dir: 1 in, -1 out, 0 stays inside the wallet, null unknown (shown, never dropped)
export function classifyTransfer(d, wallet) {
  const usd = Math.abs(+(d.usdcValue ?? d.usdc ?? d.netWithdrawnUsd ?? d.amount ?? 0));
  if (INFLOW.has(d.type)) return {dir: 1, usd};
  if (OUTFLOW.has(d.type)) return {dir: -1, usd};
  if (NEUTRAL.has(d.type)) return {dir: 0, usd};
  if (BETWEEN.has(d.type)) {
    const from = (d.user || "").toLowerCase(), to = (d.destination || "").toLowerCase();
    if (from === to) return {dir: 0, usd};
    if (to === wallet) return {dir: 1, usd};
    if (from === wallet) return {dir: -1, usd};
  }
  return {dir: null, usd};
}

export function parseFill(f, wallet) {
  return {tid: f.tid, ts: f.time, coin: f.coin, buy: f.side === "B", px: +f.px, sz: +f.sz, start: +f.startPosition,
    pnl: +f.closedPnl, liq: (f.liquidation?.liquidatedUser || "").toLowerCase() === wallet};
}

// A row of the hourly job's compact history: a run of trades joined into one.
export const parseRow = r => ({ts: r[0], end: r[1], coin: r[2], buy: r[3] === "B", px: r[4], sz: r[5], start: r[6], pnl: r[7], liq: !!r[8]});

const isSpot = c => c.startsWith("@") || c.includes("/");
const sign = x => Math.abs(x) < EPS ? 0 : Math.sign(x);
export const after = f => { const e = f.start + (f.buy ? f.sz : -f.sz); return Math.abs(e) < EPS ? 0 : e; };

// Within one millisecond, follow the running position: trade ids are random.
export function orderFills(fills) {
  return fills.filter(f => !isSpot(f.coin))
    .sort((a, b) => a.ts - b.ts || (a.buy ? a.start : -a.start) - (b.buy ? b.start : -b.start));
}

// Turns trades into moves: open, add, cut, flip, close, liquidated.
export function moves(fills, minUsd = 250e3) {
  const out = [], cur = {}, closed = {};
  const finish = g => {
    const from = sign(g.from) ? g.from : 0, to = sign(g.to) ? g.to : 0, usd = Math.abs(to - from) * g.value / g.size;
    let kind = !from ? "OPEN" : !to ? (g.liq ? "LIQ" : "CLOSE") : from * to < 0 ? "FLIP" : Math.abs(to) > Math.abs(from) ? "ADD" : "REDUCE";
    if (g.liq && kind === "REDUCE") kind = "LIQ";
    const last = closed[g.coin];
    if (kind === "OPEN" && last && last.side * to < 0 && g.ts - last.ts < DAY) kind = "FLIP";
    if (!to) closed[g.coin] = {side: Math.sign(from), ts: g.end};
    if (usd >= minUsd) out.push({kind, coin: g.coin, ts: g.ts, end: g.end, from, to, usd, pnl: g.pnl, n: g.n});
  };
  for (const f of orderFills(fills)) {
    let g = cur[f.coin];
    if (g && (f.ts - g.end > MOVE_GAP || !sign(g.to) || g.from * g.to < 0)) { finish(g); g = null; }
    if (!g) g = cur[f.coin] = {coin: f.coin, ts: f.ts, from: f.start, value: 0, size: 0, pnl: 0, n: 0, liq: false};
    g.end = f.end ?? f.ts; g.to = after(f); g.value += f.px * f.sz; g.size += f.sz; g.pnl += f.pnl; g.n++; g.liq ||= f.liq;
  }
  Object.values(cur).forEach(finish);
  return out.sort((a, b) => b.end - a.end);
}

// When the current side was opened (exact only if the opening trade is in the data) and recent direction changes.
export function directionStats(fills, coin, szi, from) {
  let since = null, exact = false, flips = 0;
  const last = {}, want = Math.sign(szi || 0);
  for (const f of orderFills(fills)) {
    const side = sign(after(f));
    if (side) {
      if (last[f.coin] && side !== last[f.coin] && f.ts >= from) flips++;
      last[f.coin] = side;
    }
    if (f.coin === coin && want) {
      if (side !== want) { since = null; exact = false; }
      else if (since === null) { since = f.ts; exact = f.start * want <= EPS; }
    }
  }
  return {since: exact ? since : null, flips};
}

export const kindText = k => ({OPEN: say("开仓", "Opened"), ADD: say("加仓", "Added"), REDUCE: say("减仓", "Reduced"), FLIP: say("反手", "Flipped"),
  CLOSE: say("平仓", "Closed"), LIQ: say("被强平", "Liquidated"), IN: say("转入", "Deposited"), OUT: say("转出", "Withdrew"), UNKNOWN: say("未知转账", "Unknown transfer")})[k];
export const sideText = z => z > 0 ? say("做多", "Long") : say("做空", "Short");
export const coinText = c => c.includes(":") ? c.split(":")[1] + "(" + c.split(":")[0] + ")" : c;
const SHORT = new Intl.NumberFormat("en-US", {notation: "compact", maximumSignificantDigits: 3});
export function usd(v) {
  const a = Math.abs(v);
  const s = a >= 1e8 ? (a / 1e8).toFixed(2) + "亿" : a >= 1e5 ? Math.round(a / 1e4) + "万" : a >= 1e4 ? (a / 1e4).toFixed(1) + "万" : String(Math.round(a));
  return (v < 0 ? "-$" : "$") + say(s, SHORT.format(Math.round(a)));
}
export function describe(e) {
  if (e.kind === "IN" || e.kind === "OUT") return kindText(e.kind) + " " + usd(e.usd);
  if (e.kind === "UNKNOWN") return kindText(e.kind) + " " + usd(e.usd) + say(`（${e.type}）`, ` (${e.type})`);
  const what = z => (lang === "en" ? sideText(z).toLowerCase() : sideText(z)) + " " + coinText(e.coin) + " " + usd(e.usd)
    + (Math.abs(e.pnl) >= 1000 ? say("，实现盈亏 ", ", realized P/L ") + usd(e.pnl) : "");
  if (e.kind === "FLIP") return say("反手", "Flipped to ") + what(e.to);
  if (e.kind === "CLOSE") return say("平掉", "Closed ") + what(e.from);
  return (e.kind === "ADD" ? say("加仓", "Added to") : kindText(e.kind)) + " " + what(e.to || e.from);
}

export function cleanWallets(list) {
  const seen = new Set();
  return (Array.isArray(list) ? list : []).map(w => ({address: String(w?.address || "").trim().toLowerCase(), name: String(w?.name || "").trim().slice(0, 16)}))
    .filter(w => /^0x[0-9a-f]{40}$/.test(w.address) && !seen.has(w.address) && seen.add(w.address))
    .map(w => ({...w, name: w.name || w.address.slice(0, 6) + "…" + w.address.slice(-4)}));
}
