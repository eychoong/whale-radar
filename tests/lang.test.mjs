import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync, readdirSync} from "node:fs";
import {firstLang, say, setLang} from "../site/lang.js";
import * as L from "../site/logic.js";

const site = new URL("../site/", import.meta.url), read = f => readFileSync(new URL(f, site), "utf8");
const CHINESE = /[\u3000-\u303f\u3400-\u9fff\uff00-\uffef]/; // includes its punctuation
const english = f => { setLang("en"); try { return f(); } finally { setLang("zh"); } };

test("the page opens in the saved language, else in the browser's", () => {
  assert.equal(firstLang("en", ["zh-CN"]), "en");
  assert.equal(firstLang(null, ["zh-TW", "en-US"]), "zh");
  assert.equal(firstLang(null, ["ms-MY", "en-GB", "zh-CN"]), "en");
  assert.equal(firstLang("junk", ["fr-FR"]), "en");
});
test("English money has three digits and the right unit", () => {
  assert.deepEqual(english(() => [0, 950, 12_345, 999_950, 90_800_000, -345e6, 2.6e11].map(L.usd)),
    ["$0", "$950", "$12.3K", "$1M", "$90.8M", "-$345M", "$260B"]);
});
test("moves read the same in both languages", () => {
  const both = (kind, o) => {
    const e = {coin: "xyz:NVDA", usd: 5.2e6, pnl: 0, from: 10, to: 20, kind, ...o};
    return [L.describe(e), english(() => L.describe(e))];
  };
  assert.deepEqual(both("OPEN", {from: 0}), ["开仓 做多 NVDA(xyz) $520万", "Opened long NVDA(xyz) $5.2M"]);
  assert.deepEqual(both("ADD"), ["加仓 做多 NVDA(xyz) $520万", "Added to long NVDA(xyz) $5.2M"]);
  assert.deepEqual(both("REDUCE", {from: -20, to: -10, pnl: -4e5}), ["减仓 做空 NVDA(xyz) $520万，实现盈亏 -$40万", "Reduced short NVDA(xyz) $5.2M, realized P/L -$400K"]);
  assert.deepEqual(both("FLIP", {to: -20}), ["反手做空 NVDA(xyz) $520万", "Flipped to short NVDA(xyz) $5.2M"]);
  assert.deepEqual(both("CLOSE", {to: 0}), ["平掉做多 NVDA(xyz) $520万", "Closed long NVDA(xyz) $5.2M"]);
  assert.deepEqual(both("LIQ", {to: 0}), ["被强平 做多 NVDA(xyz) $520万", "Liquidated long NVDA(xyz) $5.2M"]);
  assert.deepEqual(both("OUT"), ["转出 $520万", "Withdrew $5.2M"]);
  assert.deepEqual(both("UNKNOWN", {type: "brandNew"}), ["未知转账 $520万（brandNew）", "Unknown transfer $5.2M (brandNew)"]);
});

// Guards for later changes: a Chinese text without an English one fails here.
test("every Chinese text in index.html has an English one", () => {
  let n = 0;
  for (const [, tag, attrs, text] of read("index.html").matchAll(/<(\/?\w+)([^>]*)>([^<]*)/g)) {
    const en = attrs.match(/ data-en="([^"]+)"/)?.[1];
    if (tag === "noscript") continue; // says it in both
    if (CHINESE.test(text) || CHINESE.test(attrs.replace(/ data-en="[^"]*"/, ""))) assert.ok(en, `<${tag}${attrs}>${text}`);
    if (en && en !== "中文") assert.doesNotMatch(en, CHINESE);
    n += !!en;
  }
  assert.ok(n > 30, `only ${n} found`);
});
test("every Chinese text in the scripts is the first half of a pair", () => {
  for (const f of readdirSync(site).filter(f => f.endsWith(".js") && f !== "lang.js")) {
    const rest = read(f).replace(/\/\*.*?\*\//gs, "").replace(/(^|\s)\/\/.*$/gm, "")
      .replace(/\bsay\(("[^"]*"|`[^`]*`),/g, "").replace(/^const TYPE_EN = .*$/m, "").replace(/"[亿万]"/g, "");
    assert.equal(rest.split("\n").filter(l => CHINESE.test(l)).join("\n"), "", f);
  }
  assert.equal(say("中", "e"), "中");
});
test("both manifests describe the same app", () => {
  const [zh, en] = ["manifest.webmanifest", "manifest.en.webmanifest"].map(f => JSON.parse(read(f)));
  assert.deepEqual({...en, name: zh.name, short_name: zh.short_name, lang: zh.lang}, zh);
});
