# Website: system design

Turns the local monitor into a public website that opens on any phone or computer and does not need your Mac
to be on. The local version ([DESIGN.md](DESIGN.md)) stays as an optional companion for push alerts.

## 1. Requirements

**Functional:** the radar, recent moves, market long/short, liquidation map and biggest positions, as in the local
version. New: each visitor can choose their own wallets, and the page can be saved to a phone's home screen.

**Non-functional**

| | Target |
|---|---|
| Cost | $0 a month |
| Freshness | watched wallets 30 s, market scan hourly |
| Language | 中文 and English |
| First view | positions within about 5 s |
| Upkeep | none: no server, no database, no keys |
| Privacy | no login, no tracking; a visitor's wallet list stays in their browser |

**Constraint that decides the design:** Hyperliquid's API accepts requests straight from a browser (checked
23 Dec 2026), and its limit of 1,200 weight/min applies per visitor's IP address.

## 2. High-level design

```
   Visitor's browser                                     GitHub (free)
 ┌──────────────────────────┐    page + market.json   ┌──────────────────────────────┐
 │ index.html · style.css   │◄────────────────────────│ Pages: static hosting        │
 │ app.js    screen         │                         └──────────────▲───────────────┘
 │ api.js    rate limit     │                                        │ publish
 │ logic.js  pure rules     │                         ┌──────────────┴───────────────┐
 │ lang.js   two languages  │                         │ Actions: hourly job          │
 │ localStorage: wallets    │                         │ tests → export.py → deploy   │
 └───────────┬──────────────┘                         └──────────────┬───────────────┘
             │ every 30 s: positions, fills, transfers               │ ~14 min per run
             ▼                                                       ▼
        ┌────────────────────── Hyperliquid public API ──────────────────────┐
        └────────────────────────────────────────────────────────────────────┘
```

**Why two paths:** watching 6 wallets is about 130 weight per refresh, so each browser does it alone. Scanning
1,553 accounts is about 3,100 weight and a 40 MB download, so one job does it for everyone.

## 3. Deep dive

### Contract: `data/market.json`
| Field | Content |
|---|---|
| `generated` | time of the scan, ms |
| `wallets` | default watchlist, from `config.json` |
| `held` | per default wallet and coin: opening time and side, from full trade history |
| `fills` | per default wallet: 7 days of trades with split orders joined, so browsers fetch only newer ones |
| `scan` | long/short totals, liquidation map, 60 biggest positions |
| `history` | 7 days of long/short totals for BTC, ETH, HYPE, SOL |

There is no database. Each run reads the previous `market.json` from the live site and appends to `history`.

### Moves come from trades, not from polling
The local version compares readings, so it only knows what happened while it ran. A website has no memory, so
it rebuilds the last 7 days from the trades themselves: fills on one coin less than 15 min apart form one move,
and the position before and after says what it was.

| Before → after | Shown as |
|---|---|
| 0 → position | 开仓, or 反手 if the opposite side was closed within 24 h |
| position → 0 | 平仓, or 被强平 if the fill is marked as a liquidation |
| larger / smaller | 加仓 / 减仓 |

A new visitor therefore sees full history at once. TWAP trades are fetched separately and merged, and all
sub-exchanges are read, for the reasons in DESIGN.md.

### The hourly clock
GitHub drops most runs of a scheduled workflow: with an hourly schedule this one ran every 4 to 8 hours (23 to 25 Dec
2026). Three small workflows replace the schedule:

| File | Started by | Does |
|---|---|---|
| `hourly.yml` | itself | waits 59 min in an environment with a wait timer, then starts its next round and `site.yml` |
| `site.yml` | the clock, a push to `main`, or by hand | scans and publishes; starts the clock if no round is waiting |
| `backup.yml` | GitHub's schedule | starts `site.yml` if the last run began over 75 min ago |

- **A wait timer uses no runner.** Sleeping inside a job would keep a machine busy all day for nothing.
- **It cannot run away.** Without the timer a round ends in seconds, so it goes on only if one of the last three waited.
- **One clock at a time.** All rounds share one concurrency group, so a second one waits and is then replaced.
- **The schedule has its own file** because GitHub switches a scheduled workflow off after 60 days without a commit.

Considered and left out: a more frequent schedule alone (the gaps look like a limit per repository, not bad luck), and an
outside timer service (it would need an account and a token that can start workflows).

### Two languages
Every text is written as a pair, `say("中文", "English")`, and the fixed parts of `index.html` carry their English in
`data-en`. There are no text files to keep in step, and tests fail if a Chinese text has no English. Money (亿/万 or
M/B), dates, fund names and the default wallets' names follow the language; names typed by a visitor and names from SEC
filings do not. The page opens in the visitor's saved choice, else the browser's language, and is not painted before the
language is set. Switching draws everything again from what is already loaded.

### Errors
| Failure | What the visitor sees |
|---|---|
| Rate limit or timeout | automatic retry with backoff |
| One sub-exchange fails | last known positions, marked as old |
| Hyperliquid unreachable | a clear message; the last data stays on screen |
| Hourly job fails | the previous site stays up; the clock goes on; the scan is marked old after 3 h |
| Tab hidden | refreshing pauses, and resumes when it is opened again |

### Security
The only secret is the contact sent to the SEC; it never reaches the page. A content security policy limits the page to its own files and the
Hyperliquid API. All outside text is inserted as plain text. The site cannot trade.

### US stocks
A second page (`#us`) on the same site. Nobody can see a private brokerage account, so "whales" here means the people
and funds the law makes report, plus stock contracts on Hyperliquid, where every position is public.

| Source considered | Decision |
|---|---|
| Hyperliquid stock contracts (`xyz`) | **used**: free, no key, and the only one with live positions and liquidation prices |
| SEC EDGAR: Form 4, 13D, 13F | **used**: free, official, may be republished; needs a contact in each request |
| TradingView | **links only**: there is no data API, and its terms do not allow using its data in another product |
| FINRA daily short volume | left out: free for non-commercial use, but republishing is unclear, and it mostly reflects market makers |
| Paid feeds (options flow, dark pools) | left out: cost, and they may not be shown on a public page |

`stocks.py` writes `data/stocks.json`, which is also its only memory: each run reads the filing days it lacks, newest
first, for up to 10 minutes. `scan.py` reads each account's `xyz` positions right after its main ones.

Traps handled, each with a test:
1. **Most Form 4 lines are not opinions.** Grants, exercises, tax and gifts are dropped; only codes P and S count, and employee purchase plans are dropped by footnote.
2. **One trade, several forms.** People who control a stake together each report it; the same day, shares and amount is one trade.
3. **Trades that were not made on the market.** Offerings, private placements and mergers, by footnote or because insiders bought and sold at one price that day, are marked 发行或协议成交 and do not count as several insiders buying. Transfers between someone's own accounts, preferred shares and totals typed into the price box are dropped, and so are trades over 90 days old.
4. **13F values move with the price.** Changes are measured in shares, corrected for stock splits by a guess from price and share count.
5. **13F options** are listed at the value of the underlying shares, so they are kept out of the total.
6. **Some 13F filers still report thousands** instead of dollars. Shares that seem to cost cents give them away.
7. **"Stocks" on Hyperliquid include Samsung and Tencent.** The listing named in each contract's description decides.

If the SEC refuses or fails, the previous file is published again and the page shows its age. The rest of the site is not affected.

## 4. Scale and reliability

| | Load | Limit |
|---|---|---|
| First load, 6 wallets | ~750 weight | 1,200 / min per visitor |
| Steady state, 6 wallets | ~360 / min | same |
| Visitors | static files only | GitHub Pages' soft 100 GB a month |
| Hourly job | about 14 min × 24 a day, a few more when a new day of filings arrives | free for public repositories |

More visitors cost nothing extra because each one uses their own rate limit. The watchlist is capped at 15.

**Known weak points:** if GitHub loses a round of the clock, the next scan waits for the irregular backup. Visitors in
networks that block Hyperliquid get no live data.

## 5. Trade-offs

| Decision | Gained | Given up |
|---|---|---|
| Browser reads the API directly | free, no server, scales by itself | no push alerts; nothing is watched while no one is looking |
| GitHub Pages and Actions | free, uses your existing account | code must be public; the hourly clock is home-made |
| Plain HTML and JavaScript | no build step, nothing to update | hand-written screen code |
| Moves rebuilt from trades | complete 7-day history from the first visit | moves under $250k are left out |
| Wallet list in the browser | no accounts, private | does not follow a visitor to another device |

**Revisit when:** you want phone push alerts or sub-minute history (add a small always-on worker), or a private
site (paid GitHub plan, or Cloudflare Pages with a login).
