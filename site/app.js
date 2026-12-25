import {info, fills, ledger, dexes} from "./api.js";
import {firstLang, lang, say, setLang, translate} from "./lang.js";
import {DAY, classifyTransfer, cleanWallets, coinText, describe, directionStats, kindText, moves, parseFill, parsePosition, parseRow,
  usd, walletDistance} from "./logic.js";
import {drawFilings, filingsStatus, readFilings} from "./stocks.js";
import {$, button, choices, el, exposure, hm, line, link, liquidations, pct, px, side, signed, table} from "./ui.js";

const FAST = 30e3, SLOW = 300e3, OVERLAP = 600e3, MAX_WALLETS = 15, NEAR = 10, WEEK = 7 * DAY;
const open = new Set(), data = new Map();   // address -> everything known about that wallet
const account = a => link(a.slice(0, 6) + "…" + a.slice(-4), "https://hypurrscan.io/address/" + a);
let market = null, wallets = [], dexList = null, dexAt = 0, pick = "BTC", stockPick = "", page = "", lastRead = 0, failing = false, busy = false;
let ready = false; // the first read of the scan is over, whether it worked or not

/* ---------- watchlist, kept in this browser ---------- */
function loadWallets() {
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem("wallets")); } catch { /* blocked or damaged: use the defaults */ }
  const list = cleanWallets(saved);
  return list.length ? list : cleanWallets(market?.wallets);
}
// The default wallets are named in both languages. A name typed by the visitor stays as it is.
function nameOf(w) {
  const d = market?.wallets?.find(x => x.address === w.address);
  return d?.en && d.name === w.name ? say(w.name, d.en) : w.name;
}
function saveWallets(list) {
  wallets = list;
  try { list.length ? localStorage.setItem("wallets", JSON.stringify(list)) : localStorage.removeItem("wallets"); } catch { /* still works until reload */ }
  if (!list.length) wallets = loadWallets();
  render();
  refresh();
}
function watch(address, name) {
  if (wallets.length >= MAX_WALLETS) return say(`最多盯 ${MAX_WALLETS} 个，请先移除一个`, `You can follow up to ${MAX_WALLETS}. Remove one first`);
  const [w] = cleanWallets([{address, name}]);
  if (!w) return say("地址不对，应该是 0x 开头、后面 40 位字母或数字", "This address is not valid. It should be 0x followed by 40 letters or digits");
  if (wallets.some(x => x.address === w.address)) return say("这个地址已经在盯了", "You already follow this address");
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
  } catch { /* keep the last one; the page shows its age */ }
}

/* ---------- drawing ---------- */
function render() {
  const key = document.activeElement?.dataset?.k;
  status(); radar(); feed();
  $("tip").style.display = "none";
  if (key) document.querySelector(`[data-k="${CSS.escape(key)}"]`)?.focus({preventScroll: true});
}
function status() {
  if (!ready) return;
  const s = $("status"), late = lastRead && Date.now() - lastRead > 4 * FAST;
  if (page === "us") {
    const [text, bad] = filingsStatus();
    s.textContent = text;
    s.classList.toggle("late", bad);
    return;
  }
  s.textContent = !wallets.length ? say("读不到默认名单，请点「添加」输入地址", "The default list can't be loaded. Tap “Add” to enter an address")
    : failing ? say("连不上 Hyperliquid，正在重试", "Can't reach Hyperliquid, retrying")
      + (lastRead ? say(`。下面是 ${hm(lastRead)} 的数据`, `. Showing data from ${hm(lastRead)}`) : say("，请检查网络", ". Check your connection"))
    : !lastRead ? say("正在读取…", "Loading…")
    : say(`${hm(lastRead)} 读到，每 30 秒更新`, `Updated ${hm(lastRead)}, refreshes every 30 seconds`) + (late ? say("，数据已过时", ". Out of date") : "");
  s.classList.toggle("late", !wallets.length || failing || !!late);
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
      el("div", "", el("div", "who", el("span", "name", nameOf(w), n > 1 ? el("small", "", "+" + (n - 1)) : null),
        recent ? el("span", "tag", kindText(recent.kind) + " " + usd(recent.usd)) : null),
      el("div", "mut", ...(m ? [side(m.szi), " " + coinText(m.coin) + " " + usd(m.notional)] : [d?.positions ? say("无持仓", "No positions") : say("读取中", "Loading")]))),
      line(d?.pnl7d || [], 104, 34, say("7 天盈亏", "7-day P/L")),
      el("div", "r", el("div", "dist" + (red ? " down" : ""), !m ? (d?.positions ? say("空仓", "Flat") : "—") : dist == null ? say("无强平价", "No liq. price") : (red ? "⚠ " : "") + pct(dist)),
        m ? el("div", upnl >= 0 ? "up" : "down", (upnl >= 0 ? say("浮盈 ", "Profit ") : say("浮亏 ", "Loss ")) + usd(Math.abs(upnl))) : el("div", "mut", "—")));
    b.onclick = () => { isOpen ? open.delete(w.address) : open.add(w.address); render(); };
    return isOpen && d?.positions ? [b, detail(w, d)] : [b];
  }));
}
function detail(w, d) {
  const box = el("div", "more"), f = (k, v) => el("div", "", el("dt", "", k), el("dd", "", v)), days = t => ((Date.now() - t) / DAY).toFixed(1) + say(" 天", " days");
  const gross = d.positions.reduce((a, p) => a + p.notional, 0), ready = !!d.slowAt, wait = say("读取中", "Loading");
  box.append(el("dl", "", f(say("地址", "Address"), account(w.address)), f(say("账户权益", "Account equity"), !ready ? wait : isNaN(d.equity) ? "—" : usd(d.equity)),
    f(say("实际杠杆", "Effective leverage"), ready && d.equity > 0 ? (gross / d.equity).toFixed(1) + say(" 倍", "x") : "—"),
    f(say("主仓持有", "Main position held"), !ready ? wait : d.since ? days(d.since) : d.sinceAtLeast ? "≥ " + days(d.sinceAtLeast) : "—"),
    f(say("7 天换方向", "Flips in 7 days"), ready ? d.flips + say(" 次", "") : wait), f(say("累计转入", "Total deposited"), ready ? usd(d.in) : wait), f(say("累计转出", "Total withdrawn"), ready ? usd(d.out) : wait),
    f(say("本金", "Principal"), !ready ? wait : d.out >= d.in ? say("已拿回，多 ", "Taken out, plus ") + usd(d.out - d.in) : say("还在场内 ", "Still in: ") + usd(d.in - d.out)),
    f(say("历史总盈亏", "All-time P/L"), !ready ? wait : isNaN(d.pnlAll) ? "—" : usd(d.pnlAll))));
  if (d.positions.length) box.append(el("div", "scroll", table([say("仓位", "Position"), say("大小", "Size"), say("开仓价", "Entry"), say("现价", "Price"), say("强平价", "Liq. price"), say("离强平", "To liq."), say("浮动盈亏", "Open P/L")], d.positions.slice(0, 20).map(p =>
    [el("span", "", side(p.szi), " " + coinText(p.coin) + " " + p.lev + "x" + (p.isolated ? say(" 逐仓", " isolated") : "")), usd(p.notional), px(p.entry), px(p.mark), px(p.liq), pct(p.dist), signed(p.upnl)]))));
  for (const o of (d.orders || []).slice(0, 5)) {
    const cond = o.triggerCondition && o.triggerCondition !== "N/A" ? " · " + o.triggerCondition : "";
    box.append(el("div", "mut", say("挂单：", "Order: ") + (o.side === "B" ? say("买 ", "buy ") : say("卖 ", "sell ")) + coinText(o.coin) + " " + o.sz + " · " + o.orderType + cond));
  }
  if (d.stale.length) box.append(el("div", "down", say("部分子交易所没读到，显示的是上一次的数据", "Some sub-exchanges could not be read, so their last known positions are shown")));
  if (wallets.length > 1) {
    const b = button(say("不再盯", "Unfollow"), "plain", () => { open.delete(w.address); saveWallets(wallets.filter(x => x.address !== w.address)); });
    b.style.marginLeft = "-12px";
    box.append(b);
  }
  return box;
}
function feed() {
  const all = wallets.flatMap(w => (data.get(w.address)?.events || []).map(e => ({...e, name: nameOf(w)}))).sort((a, b) => b.ts - a.ts);
  const left = wallets.filter(w => !data.get(w.address)?.slowAt).length;
  $("feedsub").textContent = say("近 7 天的开平仓、加减仓、反手和转账", "Positions opened, closed, changed or flipped, and transfers, in the last 7 days")
    + (left ? say(`，还有 ${left} 个在读取`, `. ${left} still loading`) : "");
  $("feed").replaceChildren(...(all.length ? all.slice(0, 80).map(e => el("div", "e", el("time", "", hm(e.ts)), el("div", "", el("b", "", e.name), " " + describe(e))))
    : [el("div", "mut", left ? say("读取中", "Loading") : say("近 7 天没有大动作", "No big moves in the last 7 days"))]));
}
function drawMarket() {
  const s = market?.scan;
  if (!s) {
    for (const id of ["aggsub", "usaggsub"]) $(id).textContent = say("全网扫描暂时读不到", "The market scan can't be loaded right now");
    return;
  }
  scanned($("aggsub"), s.ts, say(`权益 ${usd(s.min_equity)} 以上的 ${s.accounts} 个账户，${s.holding} 个有仓位。`,
    `${s.accounts.toLocaleString("en-US")} accounts with over ${usd(s.min_equity)} in equity, ${s.holding} with open positions. `));
  exposure($("agg"), s.agg, coinText);
  choices($("coins"), Object.keys(s.liq).map(c => [c, c]), pick, c => { pick = c; drawMarket(); });
  liquidations($("liq"), s.liq[pick], s.buckets);
  const h = (market.history || []).map(x => [x.ts, (x[pick]?.[0] || 0) - (x[pick]?.[1] || 0)]), net = h.at(-1)?.[1] ?? 0;
  $("net").replaceChildren(el("span", "", say(`${pick} 大户合计 `, `${pick}, all whales together: `), el("b", net >= 0 ? "up" : "down", net >= 0 ? say("净多 ", "net long ") : say("净空 ", "net short "), usd(Math.abs(net)))),
    h.length >= 6 ? line(h, 440, 70, say("净仓位", "Net position")) : el("div", "sub", say("净仓位的变化曲线会在扫描几次以后出现", "A curve of the net position appears after a few scans")));
  board($("board"), s.top, coinText);
  drawStockContracts(s);
}
function scanned(box, ts, text) {
  const late = Date.now() - ts > 3 * 36e5;
  box.textContent = text + say(`${hm(ts)} 扫描，约每小时一次`, `Scanned ${hm(ts)}, about hourly`) + (late ? say("，已过时", ". Out of date") : "");
  box.classList.toggle("down", late);
}
function drawStockContracts(s) {
  const u = s.stocks, name = c => c.split(":").pop();
  if (!u || !u.holding) { $("usaggsub").textContent = u ? say("这次扫描里没有大户持有美股合约", "No whale held US stock contracts in this scan") : say("下一次全网扫描后出现", "Appears after the next market scan"); return; }
  scanned($("usaggsub"), u.ts, say(`权益 ${usd(s.min_equity)} 以上的账户里，${u.holding} 个有美股合约。`,
    `${u.holding} accounts with over ${usd(s.min_equity)} in equity hold US stock contracts. `));
  exposure($("usagg"), u.agg, name);
  const coins = Object.keys(u.liq);
  if (!coins.includes(stockPick)) stockPick = coins[0];
  choices($("uscoins"), coins.map(c => [c, name(c)]), stockPick, c => { stockPick = c; drawStockContracts(s); });
  liquidations($("usliq"), u.liq[stockPick], s.buckets);
  board($("usboard"), u.top, name);
}
// Written by the scan in Chinese.
const TYPE_EN = {"空仓": "Flat", "疑似做市": "Likely market maker", "疑似对冲": "Likely hedged", "单边": "One-sided"};
function board(box, top, name) {
  box.replaceChildren(table([say("账户", "Account"), say("最大仓位", "Biggest position"), say("大小", "Size"), say("离强平", "To liquidation"), say("浮动盈亏", "Open P/L"),
    say("30 天盈亏", "30-day P/L"), say("持仓数", "Positions"), say("类型", "Type")], top.map(r => {
    const m = r.main, a = el("span", "", account(r.address)), on = wallets.some(w => w.address === r.address);
    a.append(on ? el("span", "tag", say("已盯", "Following")) : button(say("盯", "Follow"), "small", () => { const e = watch(r.address, ""); e ? alert(e) : drawMarket(); }));
    return [a, el("span", "", side(m.szi), " " + name(m.coin)), usd(m.notional), pct(m.dist), signed(m.upnl), signed(r.pnl30), String(r.n_pos), say(r.label, TYPE_EN[r.label] || r.label)];
  })));
}

/* ---------- pages ---------- */
function drawPages() {
  $("pages").setAttribute("aria-label", say("市场", "Market"));
  choices($("pages"), [["", say("加密货币", "Crypto")], ["us", say("美股", "US stocks")]], page, k => { history.replaceState(null, "", k ? "#" + k : location.pathname + location.search); show(k); });
}
async function show(next) {
  page = next;
  $("crypto").hidden = page === "us";
  $("us").hidden = page !== "us";
  drawPages();
  status();
  if (page !== "us") return void refresh();
  await readFilings();
  drawFilings();
  status();
}

/* ---------- language ---------- */
function speak(next) { // everything already loaded is drawn again, nothing is read again
  setLang(next);
  translate();
  $("lang").lang = say("en", "zh-CN"); // the button names the other language
}
$("lang").onclick = () => {
  speak(say("en", "zh"));
  try { localStorage.setItem("lang", lang); } catch { /* kept until reload */ }
  drawPages();
  if (!ready) return;
  drawMarket();
  drawFilings();
  render();
};

/* ---------- start ---------- */
let saved = null;
try { saved = localStorage.getItem("lang"); } catch { /* blocked: go by the browser */ }
speak(firstLang(saved, navigator.languages));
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
ready = true;
wallets = loadWallets();
drawMarket();
render();
show(location.hash === "#us" ? "us" : "");
