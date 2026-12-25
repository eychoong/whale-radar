"""Builds site/data/stocks.json from SEC filings: insider trades, activist stakes and what big funds hold.

The previous file is the only memory: each run reads the days it is missing, newest first, until its time is up.
"""
import json, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import sec as S

WINDOW_DAYS = 14
BUY_MIN, SELL_MIN = 10_000, 1_000_000  # small buys are kept because several together are the signal
STALE_DAYS, LATE_DAYS = 90, 10  # a trade reported this long after it happened is dropped / marked
WORKERS = 3
FORM4, FORM13D = {"4"}, {"SCHEDULE 13D", "SCHEDULE 13D/A"}


def wanted_days(sec, now, first):
    """Finished filing days inside the window, newest first. A day counts once its nightly index has settled."""
    quarters = {(d.year, (d.month + 2) // 3) for d in (first, now)}
    settled = (now - timedelta(days=1, hours=6)).strftime("%Y%m%d")
    out = []
    for y, q in quarters:
        try:
            out += sec.days(y, q)
        except S.Refused:
            raise
        except S.SecError:
            if now.month % 3 != 1 or now.day > 5 or (y, q) != (now.year, (now.month + 2) // 3):
                raise  # only a brand-new quarter may have no index yet
    return sorted((d for d in out if first.strftime("%Y%m%d") <= d <= settled), reverse=True)


def age(event, day):
    """Days between an event (2026-12-21 or 12/21/2026) and the day it was filed."""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return (datetime.strptime(day, "%Y%m%d") - datetime.strptime(event, fmt)).days
        except ValueError:
            pass
    return 0


def read_day(sec, day, tickers, log):
    """(insider trades, stakes) filed on one day. Raises if too many filings could not be read."""
    items = [x for x in sec.day(day) if x["form"] in FORM4 | FORM13D]
    trades, stakes, failed = [], [], 0

    def fetch(x):
        try:
            return sec.filing(x["path"])
        except S.Refused:
            raise
        except S.SecError:
            return ""

    with ThreadPoolExecutor(WORKERS) as pool:
        texts = list(pool.map(fetch, items))
    for x, text in zip(items, texts):
        try:
            if x["form"] in FORM4:
                trades += [{**t, "d": day, "late": age(t["t"], day) > LATE_DAYS, "url": S.page_of(x["path"])} for t in S.parse_form4(text)
                           if t["usd"] >= (BUY_MIN if t["buy"] else SELL_MIN) and age(t["t"], day) <= STALE_DAYS]
            elif s := S.parse_13d(text):
                stakes.append({**s, "sym": tickers.get(s["cik"], ""), "d": day, "late": age(s["t"], day) > 30, "new": x["form"] == "SCHEDULE 13D", "url": S.page_of(x["path"])})
        except S.SecError:
            failed += 1
    log(f"sec: {day}: {len(items)} filings, {len(trades)} trades, {len(stakes)} stakes, {failed} unreadable")
    if failed > 0.02 * max(50, len(items)):
        raise S.SecError(f"{day}: {failed} of {len(items)} filings unreadable")
    return trades, stakes


def insider(t):
    return t["role"] not in ("FUND", "OWNER10", "OTHER")


def tidy(trades):
    """People who control a stake together each report the same trade: same day, shares and amount. That is one trade,
    shown under an insider's name if there is one, with `n` people reporting it.

    A trade is also marked as not made on the open market if three or more different amounts were bought on one day at
    one price, or if insiders bought and sold at the same price that day: that is a share sale arranged by the company."""
    rows, price = {}, {}
    for t in sorted(trades, key=lambda t: (not insider(t), t["d"], t["url"])):
        r = rows.setdefault((t["cik"], t["buy"], t["t"], t["sh"], t["usd"]), {**t, "by": []})
        r["by"] = sorted({*r["by"], *t.get("by", []), t["who"]})
    for t in rows.values():
        price.setdefault((t["cik"], t["t"], t["px"]), []).append(t["buy"])
    for t in rows.values():
        ways = price[t["cik"], t["t"], t["px"]]
        t["deal"] = t["deal"] or sum(ways) >= 3 or 0 < sum(ways) < len(ways)
    return sorted(rows.values(), key=lambda t: (t["d"], t["usd"]), reverse=True)


def clusters(trades):
    """Companies where three or more officers or directors each bought in the window."""
    by = {}
    for t in trades:
        if t["buy"] and not t["deal"] and not t["late"] and insider(t):
            by.setdefault(t["cik"], []).append(t)
    out = [{"sym": ts[0]["sym"], "co": ts[0]["co"], "n": len({t["who"] for t in ts}), "usd": sum(t["usd"] for t in ts),
            "from": min(t["t"] for t in ts), "to": max(t["t"] for t in ts)} for ts in by.values()]
    return sorted((c for c in out if c["n"] >= 3), key=lambda c: (-c["n"], -c["usd"]))


def holdings(sec, cik, filings):
    """One quarter's holdings, with later corrections applied in the order they were filed."""
    held = {}
    for f in sorted(filings, key=lambda f: (f["filingDate"], f["accessionNumber"])):
        kind, h = S.parse_13f(sec.filing(S.path_of(cik, f["accessionNumber"])))
        if f["form"] == "13F-HR/A" and "NEW" in kind:
            for k, v in h.items():
                held.setdefault(k, v)
        elif h:
            held = h
    return held


def read_fund(sec, fund, old):
    co, filings = sec.recent(fund["cik"])
    by = {}
    for f in filings:
        if f["form"] in ("13F-HR", "13F-HR/A"):
            by.setdefault(f["reportDate"], []).append(f)
    if not by:
        raise S.SecError("no 13F on file")
    now_q, *rest = sorted(by, reverse=True)
    prev_q = rest[0] if rest and (datetime.fromisoformat(now_q) - datetime.fromisoformat(rest[0])).days < 100 else None
    acc = sorted(f["accessionNumber"] for q in (now_q, prev_q) if q for f in by[q])
    if old and old["acc"] == acc:
        return {**old, "name": fund["name"], "en": fund.get("en", "")}
    new = holdings(sec, fund["cik"], by[now_q])
    if not new:
        raise S.SecError("13F without holdings")
    was = holdings(sec, fund["cik"], by[prev_q]) if prev_q else None
    total = sum(h["usd"] for h in new.values() if not h["opt"])
    top = sorted(new.values(), key=lambda h: -h["usd"])[:12]
    moves = S.compare(was, new)[:15] if was else None
    classes = {}
    for h in [*new.values(), *(was or {}).values()]:
        classes.setdefault(h["co"], set()).add(h["cls"])
    title = lambda h: f"{h['co']} {h['cls']}" if len(classes[h["co"]]) > 1 else h["co"]  # Alphabet has two kinds of shares
    latest = max(by[now_q], key=lambda f: f["filingDate"])
    return {"name": fund["name"], "en": fund.get("en", ""), "cik": fund["cik"], "co": co, "period": now_q, "filed": latest["filingDate"], "acc": acc,
            "url": S.page_of(S.path_of(fund["cik"], latest["accessionNumber"])), "total": round(total),
            "n": sum(1 for h in new.values() if not h["opt"]),
            "top": [{"co": title(h), "opt": h["opt"], "usd": round(h["usd"])} for h in top],
            "moves": moves and [{**{k: v for k, v in m.items() if k != "cls"}, "co": title(m)} for m in moves]}


def run(sec, cfg, out, prev=None, budget_sec=600, log=print, now=None, clock=time.monotonic):
    now, start, old = now or datetime.now(timezone.utc), clock(), {}
    if prev and Path(prev).exists():
        try:
            old = json.loads(Path(prev).read_text(encoding="utf-8"))
        except ValueError:
            log("previous stocks.json is unreadable, starting fresh")
    ms, data = int(now.timestamp() * 1000), {"funds": [], "days": [], "trades": [], "stakes": [], **old}
    try:
        funds, have = [], {f["cik"]: f for f in data["funds"]}
        for f in cfg.get("funds", []):
            try:
                funds.append(read_fund(sec, f, have.get(f["cik"])))
            except S.Refused:
                raise
            except S.SecError as e:
                log(f"sec: {f['name']}: {e}")
                if f["cik"] in have:
                    funds.append(have[f["cik"]])
        data["funds"] = funds
        first = now - timedelta(days=WINDOW_DAYS)
        want = wanted_days(sec, now, first)
        tickers = sec.tickers() if set(want) - set(data["days"]) else {}
        done = [d for d in data["days"] if d >= first.strftime("%Y%m%d")]
        trades = [t for t in data["trades"] if t["d"] in done]
        stakes = [s for s in data["stakes"] if s["d"] in done]
        for day in want:
            if day in done:
                continue
            if clock() - start > budget_sec:
                log("sec: time is up, the next run continues with older days")
                break
            try:
                t, s = read_day(sec, day, tickers, log)
            except S.Refused:
                raise
            except S.SecError as e:
                log(f"sec: {e}")
                continue
            done, trades, stakes = done + [day], trades + t, stakes + s
            # saved after every day, so a refusal later in this run loses nothing
            data.update(days=sorted(done, reverse=True), trades=tidy(trades), stakes=sorted(stakes, key=lambda s: s["d"], reverse=True))
        data.update(checked=ms, want=len(want))
    except S.SecError as e:  # publish what is known; the page shows how old it is
        log(f"sec: stopped: {e}")
    data["clusters"] = clusters(data["trades"])
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"wrote {out} ({Path(out).stat().st_size / 1024:.0f} KB): {len(data['days'])} days, {len(data['trades'])} trades, {len(data['funds'])} funds")
