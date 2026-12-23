// Hyperliquid's public API from the browser: one shared rate budget, retries, at most 6 requests at once.
const URL_ = "https://api.hyperliquid.xyz/info", LIMIT = 1100, PAGE = 2000;
const LIGHT = new Set(["clearinghouseState"]);
const PER_ITEM = new Set(["userFillsByTime", "userTwapSliceFillsByTime"]);
const wait = ms => new Promise(r => setTimeout(r, ms));
let log = [], active = 0;

const used = () => { const t = Date.now() - 60e3; log = log.filter(x => x[0] > t); return log.reduce((a, x) => a + x[1], 0); };

// One attempt: takes a slot and rate budget, and always gives the slot back.
async function once(type, args) {
  const weight = LIGHT.has(type) ? 2 : 20;
  while (active >= 6 || used() + weight > LIMIT) await wait(120);
  active++;
  log.push([Date.now(), weight]);
  try {
    const r = await fetch(URL_, {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({type, ...args}), signal: AbortSignal.timeout(15e3)});
    if (!r.ok) throw Object.assign(new Error("HTTP " + r.status), {final: r.status !== 429 && r.status < 500});
    const out = await r.json();
    if (out === null) throw new Error("empty reply");
    if (PER_ITEM.has(type)) log.push([Date.now(), Math.floor(out.length / 20)]);
    return out;
  } finally { active--; }
}
// Waiting between tries does not hold a slot, so an outage shows quickly.
export async function info(type, args = {}, tries = 4) {
  for (let i = 1; ; i++) {
    try { return await once(type, args); } catch (e) {
      if (e.final || i >= tries) throw e;
      await wait(750 * 2 ** i + Math.random() * 800);
    }
  }
}

// The API answers oldest-first, 2,000 rows at a time.
async function paged(type, args, timeOf, maxPages = 6) {
  const rows = [];
  let start = args.startTime;
  for (let i = 0; i < maxPages; i++) {
    const page = await info(type, {...args, startTime: start});
    rows.push(...page);
    if (page.length < PAGE) break;
    const next = Math.max(...page.map(timeOf));
    if (next === start) break;
    start = next;
  }
  return rows;
}

// The normal feed leaves out TWAP orders (large orders split over time), so both are read. Callers merge by tid.
export async function fills(user, startTime) {
  const [a, b] = await Promise.all([
    paged("userFillsByTime", {user, startTime, aggregateByTime: true}, f => f.time),
    paged("userTwapSliceFillsByTime", {user, startTime}, t => t.fill.time)]);
  return a.concat(b.map(t => t.fill));
}
export const ledger = (user, startTime) => paged("userNonFundingLedgerUpdates", {user, startTime}, r => r.time, 20);
export const dexes = async () => ["", ...(await info("perpDexs")).filter(Boolean).map(d => d.name)];
