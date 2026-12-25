// The US stock page's SEC filings: insider trades, stakes over 5%, and what big funds hold.
import {say} from "./lang.js";
import {DAY, usd} from "./logic.js";
import {$, choices, el, hm, link, px, table} from "./ui.js";

const role = k => ({CEO: "CEO", CFO: "CFO", OFFICER: say("高管", "Officer"), DIRECTOR: say("董事", "Director"),
  OWNER10: say("10% 大股东", "10% owner"), FUND: say("机构股东", "Institution"), OTHER: say("其他", "Other")})[k];
const moved = k => ({NEW: say("新买入", "New"), ADD: say("加仓", "Added"), CUT: say("减仓", "Cut"), EXIT: say("清仓", "Sold out")})[k];
const option = k => ({PUT: say("看跌期权", "puts"), CALL: say("看涨期权", "calls")})[k];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const ROWS = 100; // the largest ones, so a big trade is not pushed out by many small newer ones
const SHOW_BUY = 1e5; // smaller purchases only count towards "several insiders buying"
const open = new Set();
let data = null, failed = false, way = "buy", kind = "new";

export async function readFilings() {
  try {
    const r = await fetch("data/stocks.json", {cache: "no-cache"});
    if (!r.ok) throw new Error(r.status);
    data = await r.json();
    failed = false;
  } catch { failed = true; }
}
// [text, whether it is a problem]
export function filingsStatus() {
  if (!data) return failed ? [say("美股申报数据暂时读不到", "The US filings can't be loaded right now"), true] : [say("正在读取…", "Loading…"), false];
  if (!data.checked) return [say("还没有读到 SEC 的申报数据", "No SEC filings have been read yet"), true];
  const late = Date.now() - data.checked > DAY, left = data.days.length < data.want;
  return [say(`申报数据 ${hm(data.checked)} 核对过`, `Filings checked ${hm(data.checked)}`) + (late ? say("，已过时", ". Out of date") : "")
    + (left ? say(`，历史还在补：${data.days.length}/${data.want} 天`, `. Older days are still being added: ${data.days.length} of ${data.want}`) : ""), late];
}

// 20261222 or 2026-12-22
const day = d => {
  const [m, n] = d.length === 8 ? [d.slice(4, 6), d.slice(6)] : [d.slice(5, 7), d.slice(8, 10)];
  return say(m + "/" + n, MONTHS[m - 1] + " " + +n);
};
// Opens in the visitor's own TradingView, with their plan and layout.
const chart = sym => link(sym, "https://www.tradingview.com/chart/?symbol=" + encodeURIComponent(sym.replace("-", ".")));
const row = (when, ...kids) => el("div", "e", el("time", "", when), el("div", "", ...kids));
// "Nothing happened" is only true for days that were read.
const none = () => el("div", "mut", data.days.length ? say("这段时间没有", "None in this period") : say("还没有读到", "Not loaded yet"));

export function drawFilings() {
  if (!data) return;
  insiders(); stakes(); funds();
}
function insiders() {
  choices($("ways"), [["buy", say("买入", "Buys")], ["sell", say("卖出", "Sells")]], way, k => { way = k; insiders(); });
  const buy = way === "buy", rows = data.trades.filter(t => t.buy === buy && (!buy || t.usd >= SHOW_BUY))
    .sort((a, b) => b.usd - a.usd).slice(0, ROWS).sort((a, b) => b.d.localeCompare(a.d) || b.usd - a.usd);
  $("clusters").replaceChildren(...(buy && data.clusters?.length ? [el("p", "sub", say("两周内有 3 位以上高管或董事各自买入：", "Three or more officers or directors each bought within two weeks:")),
    el("div", "chips", ...data.clusters.slice(0, 12).map(c => el("span", "chip", chart(c.sym), say(` ${c.n} 人 ${usd(c.usd)}`, ` ${c.n} people, ${usd(c.usd)}`))))] : []));
  $("insiders").replaceChildren(...(rows.length ? rows.map(t => row(day(t.d), el("b", "", chart(t.sym)), ` ${role(t.role)} ${t.who}` + (t.by.length > 1 ? say(` 等 ${t.by.length} 方`, ` and ${t.by.length - 1} more`) : "") + " ",
    el("span", buy ? "up" : "down", (buy ? say("买入 ", "bought ") : say("卖出 ", "sold ")) + usd(t.usd)), say(`，均价 ${px(t.px)}`, `, average ${px(t.px)}`) + change(t) + " ",
    link(say("原文", "Source"), t.url), t.plan ? el("span", "tag", say("预定计划", "Pre-planned")) : null, t.deal ? el("span", "tag", say("发行或协议成交", "Offering or private deal")) : null,
    t.late ? el("span", "tag", say("迟报 ", "Reported late, traded ") + day(t.t)) : null)) : [none()]));
}
function change(t) {
  if (t.chg == null) return "";
  if (t.chg > 999) return say("，持股 增到 10 倍以上", ", stake up more than 10x");
  return say(`，持股 ${t.buy ? "+" : "−"}${t.chg}%`, `, stake ${t.buy ? "up" : "down"} ${t.chg}%`);
}
function stakes() {
  choices($("kinds"), [["new", say("新举牌", "New")], ["update", say("增减更新", "Updates")]], kind, k => { kind = k; stakes(); });
  const rows = data.stakes.filter(s => s.new === (kind === "new")).slice(0, 80);
  $("stakes").replaceChildren(...(rows.length ? rows.map(s => row(day(s.d), s.sym ? el("b", "", chart(s.sym)) : null, el("span", "", (s.sym ? " " : "") + s.co + say("：", ": ")),
    s.who + (s.n > 1 ? say(" 等 持股 ", " and others own ") : say(" 持股 ", " owns ")), el("b", "", s.pct + "%"), " ", link(say("原文", "Source"), s.url),
    s.late ? el("span", "tag", say("迟报", "Reported late")) : null)) : [none()]));
}
function funds() {
  $("funds").replaceChildren(...(data.funds.length ? data.funds.flatMap(f => {
    const isOpen = open.has(f.cik), b = el("button", "w f"), top = f.moves?.[0];
    b.type = "button";
    b.setAttribute("aria-expanded", isOpen);
    b.append(el("div", "", el("div", "name", say(f.name, f.en || f.name), quiet(f) ? el("span", "tag", say("没有新申报", "No new filing")) : null),
      el("div", "mut", top ? say(`最大动作：${moved(top.kind)}`, "Biggest move: " + {NEW: "bought", ADD: "added", CUT: "cut", EXIT: "sold all"}[top.kind]) + ` ${top.co}${top.opt ? " " + option(top.opt) : ""}`
        : say(`${f.n} 个持仓`, `${f.n} holdings`))),
      el("div", "r", el("div", "dist", usd(f.total)), el("div", "mut", quarter(f.period))));
    b.onclick = () => { isOpen ? open.delete(f.cik) : open.add(f.cik); funds(); [...$("funds").querySelectorAll(".w")][data.funds.indexOf(f)].focus(); };
    return isOpen ? [b, fund(f)] : [b];
  }) : [el("div", "mut", say("还没有读到", "Not loaded yet"))]));
}
// A quarter's report is due 45 days after it ends, so the newest one is never older than about 137 days. An older one
// usually means the manager now reports under another SEC number (CIK).
const quiet = f => Date.now() - Date.parse(f.period) > 142 * DAY;
const quarter = p => {
  const y = p.slice(0, 4), q = Math.ceil(+p.slice(5, 7) / 3);
  return say(`${y} 年 ${q} 季度末`, `end of Q${q} ${y}`);
};
const holding = h => h.co + (h.opt ? say(`（${option(h.opt)}）`, ` (${option(h.opt)})`) : "");
function fund(f) {
  const box = el("div", "more");
  box.append(el("p", "sub", say(`${f.co}，${f.filed} 申报。总额不含期权。`, `${f.co}, filed ${f.filed}. The total leaves out options. `), link(say("原文", "Source"), f.url)));
  if (f.moves) box.append(el("div", "scroll", table([say("这个季度的变动", "Changes this quarter"), say("动作", "Action"), say("股数变化", "Shares"), say("约合", "About")], f.moves.map(m =>
    [holding(m), el("span", m.opt ? "" : m.kind === "NEW" || m.kind === "ADD" ? "up" : "down", moved(m.kind)), m.chg == null ? "—" : (m.chg > 0 ? "+" : "") + m.chg + "%", usd(Math.abs(m.usd))]))));
  box.append(el("div", "scroll", table([say("最大持仓", "Biggest holdings"), say("市值", "Value"), say("占比", "Of total")], f.top.map(h => [holding(h), usd(h.usd), h.opt ? "—" : (h.usd / f.total * 100).toFixed(1) + "%"]))));
  return box;
}
