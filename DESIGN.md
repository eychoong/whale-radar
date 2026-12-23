# Whale monitor: system design

Replicates 大户强平雷达 from [投机实验室's X article](https://x.com/LabSpeculation/status/2135596854352261208)
(23 Dec 2026) and extends it from 6 hand-picked wallets to a scan of every large Hyperliquid account.

## 1. Requirements

**Functional (from the article)**

| # | The article asks for | Here |
|---|---|---|
| 1 | Which way each whale is betting (往哪边押) | side, coin, size, PnL per wallet |
| 2 | Distance to liquidation (离爆仓还有多远), nearest first, red under 10% | sorted radar |
| 3 | What just changed (刚刚动了什么) | open / add / cut / flip / close / liquidated events |
| 4 | Deposits and withdrawals, because they move the liquidation price with no trade | ledger classifier |
| 5 | 7-day PnL curve | sparkline |
| 6 | How often a whale changes direction (多久换一次方向) | holding time and 7-day flip count |
| 7 | Find whales from the leaderboard | `scan` |

**Added:** optional alerts (the article's widget cannot push), whole-market long/short totals, a liquidation
map, and a filter for market makers and hedgers.

**Non-functional:** detect a change within about 60 s; no API key; no paid data; no third-party Python
packages; survives restarts and network loss without inventing events; read-only (it cannot trade).

**Assumptions:** one user, one Mac, up to about 18 watched wallets at a 60 s interval.

**Out of scope:** centralised exchanges (Binance, OKX...). Their accounts are private, so nobody can watch
individual whales there. "全网" here means all of Hyperliquid.

## 2. High-level design

```
        Hyperliquid public API (read-only, no key)
   /info: positions, spot, transfers, fills        /leaderboard (48k accounts)
                │                                            │
        ┌───────▼────────────── rate budget ─────────────────▼───────┐
        │ hl.py   1,100 weight/min shared; collector has priority     │
        └───────┬────────────────────────────────────────────┬───────┘
     every 60 s │                                   every 60 min│
        ┌───────▼────────┐                          ┌─────────▼────────┐
        │ collector.py   │                          │ scan.py          │
        │ 6 wallets, all │                          │ accounts ≥ $1M:  │
        │ sub-exchanges  │                          │ board, totals,   │
        └───────┬────────┘                          │ liquidation map  │
        ┌───────▼────────┐                          └─────────┬────────┘
        │ events.py      │ pure functions: diff, classify     │
        └───────┬────────┘                                    │
        ┌───────▼────────────────── SQLite (WAL) ─────────────▼──────┐
        │ store.py   snapshots · events · ledger · fills · scans · kv │
        └───────┬───────────────────────────┬────────────────────────┘
        ┌───────▼────────┐          ┌───────▼────────┐
        │ notify.py      │          │ view.py        │→ terminal table
        │ macOS/Telegram │          │ one JSON state │→ server.py → web page
        └────────────────┘          └────────────────┘
```

**Own API:** `GET /` (page) and `GET /api/state` (everything the page shows). Localhost only by default.

## 3. Deep dive

### Four traps found by testing the live API
1. **Sub-exchanges.** `clearinghouseState` returns only the main exchange unless `dex` is given. On 23 Dec the
   article's "ETH新户" had closed ETH and held about $10M of META and GOOGL on `xyz`. Reading only the main
   exchange shows 空仓. *Every wallet is read on every sub-exchange.*
2. **TWAP fills are missing from `userFills`.** They live in `userTwapSliceFills`. *Both feeds are merged, and
   the position itself, never the fills, decides what changed.*
3. **Unified accounts.** The perp "account value" is not meaningful for them (per the docs). *Equity comes from
   the `portfolio` endpoint.*
4. **Many transfer types.** The article's first version missed one. *Moves between a wallet's own pockets are
   ignored, and an unrecognised type is shown as 未知转账 instead of being dropped.*

### Distance to liquidation
`|mark − liquidation price| ÷ mark`, with mark = position value ÷ size. A wallet's rank uses its nearest
position that is at least 10% of its total exposure, so a tiny position cannot take over the ranking.

### Change detection
- Each poll is compared with the last *reported* size, not the last poll. A whale adding 0.5% a minute is
  still caught once the total passes the threshold (≥ $250k and ≥ 1% of the position).
- Same action, same coin, within 15 min: merged into one event.
- Near-liquidation alert fires below 10% and re-arms above 12%, so it does not repeat at the boundary.

### Data model (SQLite)
| Table | Key | Purpose |
|---|---|---|
| `snapshots` | ts, wallet, coin | position history, kept 30 days |
| `events` | id | the action feed |
| `ledger` | hash-based key | transfers, deduplicated |
| `fills` | wallet, tid | both fill feeds, for flips and holding time |
| `scans`, `scan_agg` | ts (, coin) | market scans and long/short history |
| `kv` | key | last reported sizes, cursors, latest state |

### Errors
| Failure | Behaviour |
|---|---|
| 429, 5xx, timeout | 4 tries with exponential backoff |
| One sub-exchange fails | its old positions are kept and marked stale. **No false "closed" event** |
| Process was off | the first poll compares with the saved size; the event is marked 离线期间 |
| Transfer indexed late | each query re-reads the previous 10 minutes; the key removes duplicates |

## 4. Scale and reliability

Limit: 1,200 weight/min per IP.

| Job | Weight | Per minute |
|---|---|---|
| Positions: 11 exchanges × 2 | 22 / wallet | 132 for 6 wallets |
| Spot + transfers | 22 / wallet | 132 |
| Portfolio, open orders, fills (every 10 min) | ~100 / wallet | ~60 |
| **Monitor, 6 wallets** | | **~325** |
| Scan, 1,553 accounts × 2 (23 Dec) | ~3,100 | uses what is left; measured at 410 s |

It is one process on one machine. If the Mac sleeps, monitoring stops; on wake it catches up on net changes,
but a position opened and closed in between shows only in the fills. An always-on server fixes that.

## 5. Trade-offs

| Decision | Gained | Given up |
|---|---|---|
| Poll every 60 s, not WebSocket | simple, recovers by itself, no 10-wallet limit | up to 60 s delay |
| SQLite | zero setup, one file to back up | one writer machine |
| Standard library only | nothing to install or break | hand-written HTTP and page code |
| Local web page, not a phone widget | 1-min data, alerts, history, market scan | not on the home screen |
| Scan reads the main exchange only | ~7 min instead of over an hour | stock-perp whales are missing from the scan (the watchlist covers them) |
| Rules to label market makers | explainable | some mislabels; hedges on other exchanges are invisible |

**Revisit when:** watching > 18 wallets (use WebSocket `allDexsClearinghouseState`); needing < 10 s alerts;
running 24/7 (move to a small server); wanting to *trade* on this (first test whether following these wallets
makes money at all, as `cta-trend` did for its signals).
