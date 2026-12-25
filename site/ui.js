// Drawing helpers shared by both pages. No network, no state.
import {say} from "./lang.js";
import {sideText, usd} from "./logic.js";

export const $ = id => document.getElementById(id);
// Text always goes in as plain text: some of it is written by strangers.
export function el(tag, cls, ...kids) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  for (const k of kids) if (k != null) n.append(k);
  return n;
}
export const hm = t => new Date(t).toLocaleString(say("zh-CN", "en-US"),
  {month: say("2-digit", "short"), day: say("2-digit", "numeric"), hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
export const px = v => v == null ? "—" : "$" + (v >= 1000 ? v.toLocaleString("en-US", {maximumFractionDigits: 0}) : v.toPrecision(4));
export const side = z => el("span", z > 0 ? "up" : "down", sideText(z));
export const signed = v => el("span", v >= 0 ? "up" : "down", usd(v));
export const pct = d => d == null ? "—" : d.toFixed(1) + "%";
export function link(text, href) {
  const n = el("a", "", text);
  n.href = href;
  n.target = "_blank";
  n.rel = "noopener noreferrer";
  return n;
}
export function button(text, cls, fn) {
  const b = el("button", "btn " + cls, text);
  b.type = "button";
  b.onclick = fn;
  return b;
}
export function tip(n, text) {
  const show = e => {
    const t = $("tip");
    t.textContent = typeof text === "function" ? text(e) : text;
    t.style.display = "block";
    t.style.left = Math.max(4, Math.min(e.clientX + 12, innerWidth - t.offsetWidth - 8)) + "px";
    t.style.top = Math.max(4, e.clientY - t.offsetHeight - 10) + "px";
  };
  n.addEventListener("pointermove", show);
  n.addEventListener("pointerdown", show);
  n.addEventListener("pointerleave", () => { $("tip").style.display = "none"; });
}
export function table(heads, rows) {
  return el("table", "", el("thead", "", el("tr", "", ...heads.map(h => el("th", "", h)))),
    el("tbody", "", ...rows.map(r => el("tr", "", ...r.map(c => el("td", "", c))))));
}
// One line with a zero baseline. Colour says whether it ends above or below zero; the label says it in words.
export function line(d, W, H, label) {
  const ns = "http://www.w3.org/2000/svg", s = document.createElementNS(ns, "svg");
  s.setAttribute("viewBox", `0 0 ${W} ${H}`);
  s.setAttribute("width", "100%");
  if (d.length < 2) return s;
  const v = d.map(p => p[1]), lo = Math.min(0, ...v), hi = Math.max(0, ...v), k = hi - lo || 1;
  const t0 = d[0][0], t1 = d.at(-1)[0], last = v.at(-1);
  const X = t => 2 + (t - t0) / (t1 - t0 || 1) * (W - 4), Y = y => H - 3 - (y - lo) / k * (H - 6);
  const add = (name, a) => {
    const e = document.createElementNS(ns, name);
    for (const q in a) e.setAttribute(q, a[q]);
    s.append(e);
  };
  add("line", {x1: 0, x2: W, y1: Y(0), y2: Y(0), stroke: "var(--line)", "stroke-width": 1});
  add("polyline", {points: d.map(p => X(p[0]).toFixed(1) + "," + Y(p[1]).toFixed(1)).join(" "), fill: "none",
    stroke: lo === hi ? "var(--ink2)" : last >= 0 ? "var(--long)" : "var(--short)",
    "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round"});
  s.setAttribute("role", "img");
  s.setAttribute("aria-label", label + " " + usd(last));
  tip(s, e => {
    const b = s.getBoundingClientRect(), t = t0 + (e.clientX - b.left) / b.width * (t1 - t0);
    const p = d.reduce((a, c) => Math.abs(c[0] - t) < Math.abs(a[0] - t) ? c : a);
    return hm(p[0]) + "\n" + label + " " + usd(p[1]);
  });
  return s;
}
export function butterfly(box, rows) {
  const max = Math.max(1, ...rows.flatMap(r => [r.l, r.s]));
  const bar = v => { const b = el("div", "bar"); b.style.width = `calc((100% - 62px) * ${(v / max).toFixed(4)})`; return b; }, num = v => v ? usd(v) : "";
  box.replaceChildren(el("div", "legend", el("span", "", el("i", "kl"), say("多单", "Long")), el("span", "", el("i", "ks"), say("空单", "Short"))), ...rows.map(r => {
    const n = el("div", "bf", el("div", "half l", num(r.l), bar(r.l)), el("div", "c", r.name), el("div", "half s", bar(r.s), num(r.s)));
    tip(n, r.tip);
    return n;
  }));
}
// A row of choices; exactly one is pressed.
export function choices(box, items, picked, onPick) {
  box.replaceChildren(...items.map(([key, text]) => {
    const b = el("button", "", text);
    b.type = "button";
    b.setAttribute("aria-pressed", key === picked);
    b.onclick = () => { onPick(key); [...box.children].find(x => x.textContent === text)?.focus(); };
    return b;
  }));
}
export function exposure(box, agg, name) {
  const accounts = n => n + (n === 1 ? " account" : " accounts");
  butterfly(box, Object.entries(agg).map(([c, v]) => ({name: name(c), l: v.long, s: v.short,
    tip: name(c) + "\n" + say(`多 ${usd(v.long)}（${v.n_long} 人）\n空 ${usd(v.short)}（${v.n_short} 人）\n净 ${usd(v.long - v.short)}`,
      `Long ${usd(v.long)} (${accounts(v.n_long)})\nShort ${usd(v.short)} (${accounts(v.n_short)})\nNet ${usd(v.long - v.short)}`)})));
}
export function liquidations(box, L, buckets) {
  butterfly(box, buckets.map((b, i) => {
    const n = (i ? buckets[i - 1] : 0) + "–" + b + "%";
    return {name: n, l: L.long[i], s: L.short[i], tip: say(`跌 ${n}：多单被强平 ${usd(L.long[i])}\n涨 ${n}：空单被强平 ${usd(L.short[i])}`,
      `Down ${n}: ${usd(L.long[i])} of longs liquidated\nUp ${n}: ${usd(L.short[i])} of shorts liquidated`)};
  }));
}
