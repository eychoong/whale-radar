import {info, fills, ledger, dexes} from "./api.js";
import {DAY, KIND, classifyTransfer, cleanWallets, coinText, describe, directionStats, moves, parseFill, parsePosition, parseRow,
  usd, walletDistance} from "./logic.js";
import {drawFilings, filingsStatus, readFilings} from "./stocks.js";
import {$, button, choices, el, exposure, hm, line, link, liquidations, pct, px, side, signed, table} from "./ui.js";

const FAST = 30e3, SLOW = 300e3, OVERLAP = 600e3, MAX_WALLETS = 15, NEAR = 10, WEEK = 7 * DAY;
const open = new Set(), data = new Map();   // address -> everything known about that wallet
const account = a => link(a.slice(0, 6) + "…" + a.slice(-4), "https://hypurrscan.io/address/" + a);
let market = null, wallets = [], dexList = null, dexAt = 0, pick = "BTC", stockPick = "", page = "", lastRead = 0, failing = false, busy = false;

/* ---------- watchlist, kept in this browser ---------- */
function loadWallets() {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem("wallets")); } catch { /* blocked or damaged: use the defaults */ }
  const list = cleanWallets(saved);
  return list.length ? list : cleanWallets(market?.wallets);
}
function saveWallets(list) {
  wallets = list;
  try { list.length ? localStorage.setItem("wallets", JSON.stringify(list)) : localStorage.removeItem("wallets"); } catch { /* still works until reload */ }
  if (!list.length) wallets = loadWallets();
  render();
  refresh();
}
function watch(address, name) {
  if (wallets.length >= MAX_WALLETS) return `最多盯 ${MAX_WALLETS} 个，请先移除一个`;
  const [w] = cleanWallets([{address, name}]);
  if (!w) return "地址不对，应该是 0x 开头、后面 40 位字母或数字";
  if (wallets.some(x => x.address === w.address)) return "这个地址已经在盯了";
  saveWallets([...wallets, w]);
  return "";
}

/* ---------- reading ---------- */
async function readPositions(w) {
  const d = data.get(w.address) || {}, got = await Promise.allSettled(dexList.map(x => info("clearinghouseState", {user: w.address, ...(x && {dex: x})}, 2)));
  if (got.every(r => r.status === "rejected")) throw got[0].reason;
  const positions = [], stale = [];
  got.forEach((r, i) => {
    if (r.status === "fulfilled") positions.push(...r.value.assetPositions.map(p => parsePosition(p, dexList[i])).filter(Boolean));
    else { stale.push(dexList[i]); positions.push(...(d.positions || []).filter(p => p.dex === dexList[i])); }
  });
  positions.sort((a, b) => b.notional - a.notional);
  data.set(w.address, {...data.get(w.address), positions, stale});
}
async function readDetails(w) {
  const a = w.address, d = data.get(a), now = Date.now();
  if (!d || now - (d.slowAt || 0) < SLOW) return;
  const main = d.positions[0]?.dex || "", ready = market?.fills?.[a];
  if (!d.fmap && ready && ready.to > now - WEEK) { // start from the hourly job's history, fetch only what is newer
    d.fmap = new Map(ready.rows.map((r, i) => ["row" + i, parseRow(r)]));
    d.fillsTo = d.floor = ready.to; // never re-read before this: joined rows cannot be matched to single trades
  }
  const [pf, orders, fl, led] = await Promise.all([
    info("portfolio", {user: a}), info("frontendOpenOrders", {user: a, ...(main && {dex: main})}),
    fills(a, Math.max(d.fillsTo ? d.fillsTo - OVERLAP : 0, d.floor || 0, now - WEEK)), ledger(a, d.ledgerTo ? d.ledgerTo - OVERLAP : 0)]);
  const p = Object.fromEntries(pf), fmap = d.fmap || new Map(), lmap = d.lmap || new Map();
  for (const f of fl) fmap.set(f.tid, parseFill(f, a));
  for (const [k, f] of fmap) if (f.ts < now - WEEK) fmap.delete(k);
  for (const r of led) {
    const c = classifyTransfer(r.delta, a);
    lmap.set([r.hash, r.time, r.delta.type, r.delta.nonce, c.usd].join(), {...c, ts: r.time, type: r.delta.type});
  }
  Object.assign(data.get(a), {slowAt: now, fillsTo: now, ledgerTo: now, fmap, lmap,
    fills: [...fmap.values()], transfers: [...lmap.values()], orders: orders.filter(o => o.reduceOnly || o.isTrigger),
    equity: +(p.week?.accountValueHistory.at(-1)?.[1] ?? NaN), pnl7d: (p.perpWeek?.pnlHistory || []).map(([t, v]) => [t, +v]),
    pnlAll: +(p.allTime?.pnlHistory.at(-1)?.[1] ?? NaN)});
  derive(w);
}
// Everything worked out from trades and transfers.
function derive(w) {
  const d = data.get(w.address), now = Date.now(), m = d.positions[0];
  const st = directionStats(d.fills, m?.coin, m?.szi, now - WEEK), h = m && market?.held?.[w.address]?.[m.coin];
  d.flips = st.flips;
  // The hourly job knows opening times older than 7 days; it only counts if the side is still the same.
  d.since = st.since || (h && h.side === Math.sign(m.szi) && h.exact ? h.since : null);
  d.sinceAtLeast = m && !d.since ? (h && h.side === Math.sign(m.szi) ? h.since : now - WEEK) : null;
  d.in = d.out = 0;
  d.events = moves(d.fills).map(e => ({...e, ts: e.end}));
  for (const t of d.transfers) {
    if (t.dir === 1) d.in += t.usd;
    if (t.dir === -1) d.out += t.usd;
    if (t.ts > now - WEEK && t.dir !== 0 && (t.usd >= 5e4 || t.dir === null))
      d.events.push({kind: t.dir === 1 ? "IN" : t.dir === -1 ? "OUT" : "UNKNOWN", ts: t.ts, usd: t.usd, type: t.type});
  }
  d.events.sort((x, y) => y.ts - x.ts);
}
async function refresh() {
  if (busy || document.hidden || page === "us" || !wallets.length) return;
  busy = true;
  try {
    if (!dexList || Date.now() - dexAt > 36e5) { dexList = await dexes(); dexAt = Date.now(); }
    const got = await Promise.allSettled(wallets.map(w => readPositions(w)));
    failing = got.every(r => r.status === "rejected");
    if (!failing) lastRead = Date.now();
    render();
    for (const w of wallets) { // one after another, so the page fills in steadily
      try { await readDetails(w); } catch { /* the next round tries again */ }
      render();
    }
  } catch { failing = true; render(); } finally { busy = false; }
}
async function readMarket() {
  try {
    const r = await fetch("data/market.json", {cache: "no-cache"});
    if (!r.ok) throw new Error(r.status);
    market = await r.json();
  } catch { if (!market) $("aggsub").textContent = "全网扫描暂时读不到"; }
}

/* ---------- drawing ---------- */
function render() {
  const key = document.activeElement?.dataset?.k;
  status(); radar(); feed();
  $("tip").style.display = "none";
  if (key) document.querySelector(`[data-k="${CSS.escape(key)}"]`)?.focus({preventScroll: true});
}
function status() {
  const s = $("status"), late = lastRead && Date.now() - lastRead > 4 * FAST;
  if (page === "us") {
    const [text, bad] = filingsStatus();
    s.textContent = text;
    s.classList.toggle("late", bad);
    return;
  }
  s.textContent = failing ? "连不上 Hyperliquid，正在重试" + (lastRead ? `。下面是 ${hm(lastRead)} 的数据` : "，请检查网络")
    : !lastRead ? "正在读取…" : `${hm(lastRead)} 读到，每 30 秒更新` + (late ? "，数据已过时" : "");
  s.classList.toggle("late", failing || !!late);
}
function radar() {
  const rows = wallets.map(w => ({w, d: data.get(w.address)})).map(x => ({...x, m: x.d?.positions?.[0], dist: x.d?.positions ? walletDistance(x.d.positions) : null}));
  rows.sort((a, b) => !a.m - !b.m || (a.dist ?? 1e9) - (b.dist ?? 1e9));
  $("radar").replaceChildren(...rows.flatMap(({w, d, m, dist}) => {
    const isOpen = open.has(w.address), red = dist != null && dist < NEAR, b = el("button", "w"), n = d?.positions?.length || 0;
    const upnl = m ? d.positions.reduce((a, p) => a + p.upnl, 0) : 0, recent = d?.events?.find(e => e.ts > Date.now() - DAY);
    b.type = "button";
    b.dataset.k = w.address;
    b.setAttribute("aria-expanded", isOpen);
    b.append(
      el("div", "", el("div", "", el("span", "name", w.name, n > 1 ? el("small", "", "+" + (n - 1)) : null),
        recent ? el("span", "tag", KIND[recent.kind] + " " + usd(recent.usd)) : null),
      el("div", "mut", ...(m ? [side(m.szi), " " + coinText(m.coin) + " " + usd(m.notional)] : [d?.positions ? "无持仓" : "读取中"]))),
      line(d?.pnl7d || [], 104, 34, "7 天盈亏"),
      el("div", "r", el("div", "dist" + (red ? " down" : ""), !m ? (d?.positions ? "空仓" : "—") : dist == null ? "无强平价" : (red ? "⚠ " : "") + pct(dist)),
        m ? el("div", upnl >= 0 ? "up" : "down", (upnl >= 0 ? "浮盈 " : "浮亏 ") + usd(Math.abs(upnl))) : el("div", "mut", "—")));
    b.onclick = () => { isOpen ? open.delete(w.address) : open.add(w.address); render(); };
    return isOpen && d?.positions ? [b, detail(w, d)] : [b];
  }));
}
function detail(w, d) {
  const box = el("div", "more"), f = (k, v) => el("div", "", el("dt", "", k), el("dd", "", v)), days = t => ((Date.now() - t) / DAY).toFixed(1) + " 天";
  const gross = d.positions.reduce((a, p) => a + p.notional, 0), ready = !!d.slowAt, wait = "读取中";
  box.append(el("dl", "", f("地址", account(w.address)), f("账户权益", !ready ? wait : isNaN(d.equity) ? "—" : usd(d.equity)),
    f("实际杠杆", ready && d.equity > 0 ? (gross / d.equity).toFixed(1) + " 倍" : "—"),
    f("主仓持有", !ready ? wait : d.since ? days(d.since) : d.sinceAtLeast ? "≥ " + days(d.sinceAtLeast) : "—"),
    f("7 天换方向", ready ? d.flips + " 次" : wait), f("累计转入", ready ? usd(d.in) : wait), f("累计转出", ready ? usd(d.out) : wait),
    f("本金", !ready ? wait : d.out >= d.in ? "已拿回，多 " + usd(d.out - d.in) : "还在场内 " + usd(d.in - d.out)),
    f("历史总盈亏", !ready ? wait : isNaN(d.pnlAll) ? "—" : usd(d.pnlAll))));
  if (d.positions.length) box.append(el("div", "scroll", table(["仓位", "大小", "开仓价", "现价", "强平价", "离强平", "浮动盈亏"], d.positions.slice(0, 20).map(p =>
    [el("span", "", side(p.szi), " " + coinText(p.coin) + " " + p.lev + "x" + (p.isolated ? " 逐仓" : "")), usd(p.notional), px(p.entry), px(p.mark), px(p.liq), pct(p.dist), signed(p.upnl)]))));
  for (const o of (d.orders || []).slice(0, 5)) {
    const cond = o.triggerCondition && o.triggerCondition !== "N/A" ? " · " + o.triggerCondition : "";
    box.append(el("div", "mut", "挂单：" + (o.side === "B" ? "买 " : "卖 ") + coinText(o.coin) + " " + o.sz + " · " + o.orderType + cond));
  }
  if (d.stale.length) box.append(el("div", "down", "部分子交易所没读到，显示的是上一次的数据"));
  if (wallets.length > 1) {
    const b = button("不再盯", "plain", () => { open.delete(w.address); saveWallets(wallets.filter(x => x.address !== w.address)); });
    b.style.marginLeft = "-12px";
    box.append(b);
  }
  return box;
}
function feed() {
  const all = wallets.flatMap(w => (data.get(w.address)?.events || []).map(e => ({...e, name: w.name}))).sort((a, b) => b.ts - a.ts);
  const left = wallets.filter(w => !data.get(w.address)?.slowAt).length;
  $("feedsub").textContent = "近 7 天的开平仓、加减仓、反手和转账" + (left ? `，还有 ${left} 个在读取` : "");
  $("feed").replaceChildren(...(all.length ? all.slice(0, 80).map(e => el("div", "e", el("time", "", hm(e.ts)), el("div", "", el("b", "", e.name), " " + describe(e))))
    : [el("div", "mut", left ? "读取中" : "近 7 天没有大动作")]));
}
function drawMarket() {
  const s = market?.scan;
  if (!s) return;
  scanned($("aggsub"), s.ts, `权益 ${usd(s.min_equity)} 以上的 ${s.accounts} 个账户，${s.holding} 个有仓位。`);
  exposure($("agg"), s.agg, coinText);
  choices($("coins"), Object.keys(s.liq).map(c => [c, c]), pick, c => { pick = c; drawMarket(); });
  liquidations($("liq"), s.liq[pick], s.buckets);
  const h = (market.history || []).map(x => [x.ts, (x[pick]?.[0] || 0) - (x[pick]?.[1] || 0)]), net = h.at(-1)?.[1] ?? 0;
  $("net").replaceChildren(el("span", "", `${pick} 大户合计 `, el("b", net >= 0 ? "up" : "down", net >= 0 ? "净多 " : "净空 ", usd(Math.abs(net)))),
    h.length >= 6 ? line(h, 440, 70, "净仓位") : el("div", "sub", "净仓位的变化曲线会在扫描几次以后出现"));
  board($("board"), s.top, coinText);
  drawStockContracts(s);
}
function scanned(box, ts, text) {
  const late = Date.now() - ts > 3 * 36e5;
  box.textContent = `${text}${hm(ts)} 扫描，约每小时一次` + (late ? "，已过时" : "");
  box.classList.toggle("down", late);
}
function drawStockContracts(s) {
  const u = s.stocks, name = c => c.split(":").pop();
  if (!u || !u.holding) { $("usaggsub").textContent = u ? "这次扫描里没有大户持有美股合约" : "下一次全网扫描后出现"; return; }
  scanned($("usaggsub"), u.ts, `权益 ${usd(s.min_equity)} 以上的账户里，${u.holding} 个有美股合约。`);
  exposure($("usagg"), u.agg, name);
  const coins = Object.keys(u.liq);
  if (!coins.includes(stockPick)) stockPick = coins[0];
  choices($("uscoins"), coins.map(c => [c, name(c)]), stockPick, c => { stockPick = c; drawStockContracts(s); });
  liquidations($("usliq"), u.liq[stockPick], s.buckets);
  board($("usboard"), u.top, name);
}
function board(box, top, name) {
  box.replaceChildren(table(["账户", "最大仓位", "大小", "离强平", "浮动盈亏", "30 天盈亏", "持仓数", "类型"], top.map(r => {
    const m = r.main, a = el("span", "", account(r.address)), on = wallets.some(w => w.address === r.address);
    a.append(on ? el("span", "tag", "已盯") : button("盯", "small", () => { const e = watch(r.address, ""); e ? alert(e) : drawMarket(); }));
    return [a, el("span", "", side(m.szi), " " + name(m.coin)), usd(m.notional), pct(m.dist), signed(m.upnl), signed(r.pnl30), String(r.n_pos), r.label];
  })));
}

/* ---------- pages ---------- */
async function show(next) {
  page = next;
  $("crypto").hidden = page === "us";
  $("us").hidden = page !== "us";
  choices($("pages"), [["", "加密货币"], ["us", "美股"]], page, k => { history.replaceState(null, "", k ? "#" + k : location.pathname + location.search); show(k); });
  status();
  if (page !== "us") return void refresh();
  await readFilings();
  drawFilings();
  status();
}

/* ---------- start ---------- */
$("add").onclick = () => { $("addr").value = $("name").value = $("err").textContent = ""; $("dlg").showModal(); };
$("cancel").onclick = () => $("dlg").close();
$("reset").onclick = () => { saveWallets([]); drawMarket(); $("dlg").close(); };
$("ok").onclick = () => { const e = watch($("addr").value, $("name").value); $("err").textContent = e; if (!e) { drawMarket(); $("dlg").close(); } };
$("dlg").addEventListener("keydown", e => { if (e.key === "Enter" && e.target.tagName === "INPUT") { e.preventDefault(); $("ok").click(); } });
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(refresh, FAST);
setInterval(status, 15e3);
setInterval(async () => { if (!document.hidden) { await readMarket(); drawMarket(); if (page === "us") show(page); } }, 6e5);
addEventListener("hashchange", () => show(location.hash === "#us" ? "us" : ""));
await readMarket();
wallets = loadWallets();
drawMarket();
render();
show(location.hash === "#us" ? "us" : "");
if (!wallets.length && !page) { $("status").textContent = "读不到默认名单，请点「添加」输入地址"; $("status").classList.add("late"); }
