// The US stock page's SEC filings: insider trades, stakes over 5%, and what big funds hold.
import {DAY, usd} from "./logic.js";
import {$, choices, el, hm, link, px, table} from "./ui.js";

const ROLE = {CEO: "CEO", CFO: "CFO", OFFICER: "高管", DIRECTOR: "董事", OWNER10: "10% 大股东", OTHER: "其他"};
const MOVE = {NEW: "新买入", ADD: "加仓", CUT: "减仓", EXIT: "清仓"};
const OPTION = {PUT: "看跌期权", CALL: "看涨期权"};
const SHOW_BUY = 1e5; // smaller purchases only count towards "several insiders buying"
const open = new Set();
let data = null, failed = false, way = "buy";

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
  if (!data) return failed ? ["美股申报数据暂时读不到", true] : ["正在读取…", false];
  if (!data.checked) return ["还没有读到 SEC 的申报数据", true];
  const late = Date.now() - data.checked > DAY, left = data.days.length < data.want;
  return [`申报数据 ${hm(data.checked)} 核对过` + (late ? "，已过时" : "") + (left ? `，历史还在补：${data.days.length}/${data.want} 天` : ""), late];
}

const day = d => d.length === 8 ? d.slice(4, 6) + "/" + d.slice(6) : d.slice(5).replace("-", "/");
// Opens in the visitor's own TradingView, with their plan and layout.
const chart = sym => link(sym, "https://www.tradingview.com/chart/?symbol=" + encodeURIComponent(sym.replace("-", ".")));
const row = (when, ...kids) => el("div", "e", el("time", "", when), el("div", "", ...kids));
// "Nothing happened" is only true for days that were read.
const none = () => el("div", "mut", data.days.length ? "这段时间没有" : "还没有读到");

export function drawFilings() {
  if (!data) return;
  insiders(); stakes(); funds();
}
function insiders() {
  choices($("ways"), [["buy", "买入"], ["sell", "卖出"]], way, k => { way = k; insiders(); });
  const buy = way === "buy", rows = data.trades.filter(t => t.buy === buy && (!buy || t.usd >= SHOW_BUY)).slice(0, 80);
  $("clusters").replaceChildren(...(buy && data.clusters?.length ? [el("p", "sub", "两周内有 3 位以上高管或董事各自买入："),
    el("div", "chips", ...data.clusters.slice(0, 12).map(c => el("span", "chip", chart(c.sym), ` ${c.n} 人 ${usd(c.usd)}`)))] : []));
  $("insiders").replaceChildren(...(rows.length ? rows.map(t => row(day(t.d), el("b", "", chart(t.sym)), ` ${ROLE[t.role]} ${t.who} `,
    el("span", buy ? "up" : "down", (buy ? "买入 " : "卖出 ") + usd(t.usd)), `，均价 ${px(t.px)}` + (t.chg == null ? "" : `，持股 ${buy ? "+" : "−"}${t.chg}%`) + " ",
    link("原文", t.url), t.plan ? el("span", "tag", "预定计划") : null, t.deal ? el("span", "tag", "疑似认购增发") : null)) : [none()]));
}
function stakes() {
  $("stakes").replaceChildren(...(data.stakes.length ? data.stakes.slice(0, 60).map(s => row(day(s.d), el("b", "", s.co), ` ${s.who}${s.n > 1 ? " 等" : ""} `,
    el("span", "", s.new ? "新披露持股 " : "更新为 ", el("b", "", s.pct + "%")), " ", link("原文", s.url), s.new ? el("span", "tag", "新") : null)) : [none()]));
}
function funds() {
  $("funds").replaceChildren(...(data.funds.length ? data.funds.flatMap(f => {
    const isOpen = open.has(f.cik), b = el("button", "w f"), top = f.moves?.[0];
    b.type = "button";
    b.setAttribute("aria-expanded", isOpen);
    b.append(el("div", "", el("div", "name", f.name), el("div", "mut", top ? `最大动作：${MOVE[top.kind]} ${top.co}${top.opt ? " " + OPTION[top.opt] : ""}` : `${f.n} 个持仓`)),
      el("div", "r", el("div", "dist", usd(f.total)), el("div", "mut", quarter(f.period))));
    b.onclick = () => { isOpen ? open.delete(f.cik) : open.add(f.cik); funds(); [...$("funds").querySelectorAll(".w")][data.funds.indexOf(f)].focus(); };
    return isOpen ? [b, fund(f)] : [b];
  }) : [el("div", "mut", "还没有读到")]));
}
const quarter = p => `${p.slice(0, 4)} 年 ${Math.ceil(+p.slice(5, 7) / 3)} 季度末`;
const holding = h => h.co + (h.opt ? "（" + OPTION[h.opt] + "）" : "");
function fund(f) {
  const box = el("div", "more");
  box.append(el("p", "sub", `${f.co}，${f.filed} 申报。`, link("原文", f.url)));
  if (f.moves) box.append(el("div", "scroll", table(["这个季度的变动", "动作", "股数变化", "约合"], f.moves.map(m =>
    [holding(m), el("span", m.kind === "NEW" || m.kind === "ADD" ? "up" : "down", MOVE[m.kind]), m.chg == null ? "—" : (m.chg > 0 ? "+" : "") + m.chg + "%", usd(Math.abs(m.usd))]))));
  box.append(el("div", "scroll", table(["最大持仓", "市值", "占比"], f.top.map(h => [holding(h), usd(h.usd), h.opt ? "—" : (h.usd / f.total * 100).toFixed(1) + "%"]))));
  return box;
}
