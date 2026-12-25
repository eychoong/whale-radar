// The page's two languages. Every text is a pair, say("中文", "English"), so neither can be forgotten.
export let lang = "zh";
export const setLang = l => { lang = l === "en" ? "en" : "zh"; };
export const say = (zh, en) => lang === "en" ? en : zh;

// The visitor's saved choice, else the first of the browser's languages that the page has.
export const firstLang = (saved, browser = []) =>
  [saved, ...browser.map(l => l.slice(0, 2).toLowerCase())].find(l => l === "zh" || l === "en") || "en";

// Text written in index.html: the Chinese is in the element, the English in its data-en.
export function translate() {
  document.documentElement.lang = say("zh-CN", "en");
  for (const n of document.querySelectorAll("[data-en]")) {
    const part = {META: "content", LINK: "href"}[n.tagName] || "textContent";
    n.dataset.zh ??= n[part];
    n[part] = say(n.dataset.zh, n.dataset.en);
  }
  document.body.classList.remove("wait");
}
