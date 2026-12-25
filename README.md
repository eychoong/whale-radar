# Whale monitor (大户强平雷达)

Watches large Hyperliquid traders: which way they bet, how close they are to liquidation, and what they just
did. The website also has a US stock page (美股): stock positions on Hyperliquid, company insiders, activist stakes and
big funds. Built from [投机实验室's X article](https://x.com/LabSpeculation/status/2135596854352261208). It is read-only,
needs no API key, and uses only Python's standard library (tested on 3.11).

There are two versions:

| | Website (`site/`) | Local monitor (`whalemon/`) |
|---|---|---|
| Works without your Mac | yes, once published | no |
| Language | 中文 and English, button at the top right | 中文 |
| Phone | any browser, can be added to the home screen | same Wi-Fi only |
| Alerts | no | Mac notifications, Telegram |
| Design | [DESIGN-WEBSITE.md](DESIGN-WEBSITE.md) | [DESIGN.md](DESIGN.md) |

## Website

Try it on your Mac (the first command takes about 8 minutes, limited by Hyperliquid):

```bash
python3 -m whalemon export
```

```bash
python3 -m http.server 8790 --bind 127.0.0.1 --directory site
```

Then open http://localhost:8790.

Once this folder is a public GitHub repository with Pages set to "GitHub Actions",
`.github/workflows/site.yml` tests it, scans the market and republishes on every push to `main`. The default wallets
are the ones in `config.json`. Two settings, made once on GitHub, complete it:

| Setting | Where | Value |
|---|---|---|
| Hourly scans | Settings → Environments → `hourly` → Wait timer → Save protection rules | `59` |
| US stock filings | Settings → Secrets and variables → Actions → New repository secret, named `SEC_USER_AGENT` | `Your Name you@example.com` |

On an iPhone: open the site in Safari, tap Share, then Add to Home Screen.

### Hourly scans

GitHub's own schedule started the scan only every 4 to 8 hours. So `hourly.yml` keeps time itself: it waits in the
`hourly` environment, which uses no computing time, then starts a scan and its own next round. Every scan starts the clock
again if it finds it stopped.

- **Without the wait timer** the clock stops with a warning in the Actions tab. Then only `backup.yml` starts scans, on
  GitHub's irregular schedule. GitHub switches that one off after 60 days without a commit; the clock does not need it.
- **To scan right now:** Actions → site → Run workflow.
- **To pause the hourly scans:** Actions → hourly → ⋯ → Disable workflow, and the same for backup. To go on, enable both
  and run site once.

### US stock page

| Section | Source | How late |
|---|---|---|
| 链上大户的美股多空, 强平地图, 最大仓位 (whales, liquidation map, biggest positions) | Hyperliquid stock contracts (`xyz`), US listings only | the last market scan |
| 公司内部人买卖 (insider trades) | SEC Form 4, open-market trades only | up to 2 business days, plus one night |
| 举牌 (stakes over 5%) | SEC Schedule 13D | up to 5 business days, plus one night |
| 大机构持仓 (big funds) | SEC Form 13F, for the funds in `config.json` | up to 45 days after the quarter ends |

Everything is free. The SEC needs no key, but it refuses automated readers that do not state a contact, hence the secret
`SEC_USER_AGENT` above. Without it the rest of the site works and the three SEC sections stay empty. The first runs fill
in two weeks of filings, newest day first.

To try it on your Mac: `SEC_USER_AGENT="Your Name you@example.com" python3 -m whalemon stocks`

A fund marked 没有新申报 (no new filing) has missed a quarter, usually because it now reports under another SEC number.
Look it up on [EDGAR](https://www.sec.gov/edgar/searchedgar/companysearch) and change its `cik` in `config.json`.

Clicking a ticker opens it in your own TradingView. The site takes no data from TradingView.

## Local monitor

```bash
cd ~/strategy/whale-monitor && python3 -m whalemon run --notify
```

Open http://localhost:8787. Positions show within a minute. The first run also downloads trade history
(about 3 min) and scans the whole market (about 7 min). Leave out `--notify` for no pop-ups.

| Command | What it does |
|---|---|
| `python3 -m whalemon run` | monitor every 60 s, scan the market every hour, serve the page |
| `python3 -m whalemon once` | read the watchlist once and print it |
| `python3 -m whalemon scan` | find whales: the biggest positions among all accounts over $1M |
| `python3 -m whalemon add 0x... 名字` | watch another wallet (a running monitor picks it up) |
| `python3 -m whalemon export` | build the website's data file |
| `python3 -m whalemon stocks` | build the US stock page's filings file |
| `python3 -m unittest` and `node --test "tests/*.test.mjs"` | tests, no network needed |

To keep it running after you close the terminal:

```bash
cd ~/strategy/whale-monitor && mkdir -p data && nohup python3 -m whalemon run --notify > data/run.log 2>&1 &
```

Stop it with `pkill -f "whalemon run"`. It pauses while the Mac sleeps.

**On your phone:** add `--host 0.0.0.0` and open `http://<your Mac's IP>:8787` on the same Wi-Fi. Anyone on that
Wi-Fi can then see the page.

**Telegram alerts:** set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` before starting with `--notify`.

## Reading the page (both versions)

- **离强平** (to liquidation): how far the price must move against the whale before liquidation. Nearest is on top; red is
  under 10%.
- **Curve**: profit and loss over the last 7 days.
- **+1**: the wallet holds more positions. Click the row for all of them.
- **持有 ≥ N 天** (held ≥ N days): the opening trade is older than the history Hyperliquid provides.
- **疑似做市 / 疑似对冲** (likely market maker / likely hedged): probably a market maker or a hedger, so its side is not a
  real opinion. This is a guess from trading volume, long/short balance and spot holdings.

Thresholds and wallets are in `config.json`. Edits apply without a restart.

## Limits

- **Hyperliquid only.** Accounts on Binance, OKX and similar are private. A whale that looks long here may be
  hedged there.
- **Up to 60 s late.** Fast moves that reverse within a minute can be missed.
- The market scan covers the main exchange and, for the website, US stocks on `xyz`; the watchlist covers all sub-exchanges.
- **US stock filings are public but late, and never show the whole book.** 13F leaves out short positions and cash.
- **No evidence yet that copying these wallets makes money.** The article's own example, the "1011 内幕巨鲸", made
  over $100M in a day, then lost it all plus $128M. Test it like any other signal before trading on it.

Not investment advice.
