"""Market-wide scan: every active Hyperliquid account above a size, on the main exchange."""
import json, time

from . import events as ev
from .hl import ApiError

FOCUS = ["BTC", "ETH", "HYPE", "SOL"]
BUCKETS = [5, 10, 20, 35]
SPOT = {"BTC": {"UBTC"}, "ETH": {"UETH"}, "SOL": {"USOL"}, "HYPE": {"HYPE"}}


def label(positions, month_volume, spot_usd=0.0):
    """Rough type of trader. Hedges on other exchanges cannot be seen."""
    gross = sum(p["notional"] for p in positions)
    if not gross:
        return "空仓"
    net = sum(p["notional"] if p["szi"] > 0 else -p["notional"] for p in positions)
    if month_volume / gross > 100 or (len(positions) >= 15 and abs(net) / gross < 0.5):
        return "疑似做市"
    if abs(net) / gross < 0.3 or (net < 0 and spot_usd >= 0.5 * abs(net)):
        return "疑似对冲"
    return "单边"


def aggregate(accounts):
    """Long/short totals per coin and a liquidation map for the focus coins."""
    agg, liq = {}, {c: {"long": [0.0] * len(BUCKETS), "short": [0.0] * len(BUCKETS)} for c in FOCUS}
    for a in accounts:
        for p in a["positions"]:
            s = "long" if p["szi"] > 0 else "short"
            r = agg.setdefault(p["coin"], {"long": 0.0, "short": 0.0, "n_long": 0, "n_short": 0})
            r[s] += p["notional"]
            r["n_" + s] += 1
            if p["coin"] in liq and p["dist"] is not None:
                for i, b in enumerate(BUCKETS):
                    if p["dist"] < b:
                        liq[p["coin"]][s][i] += p["notional"]
                        break
    return agg, liq


def run(client, store, min_equity=1e6, limit=None, log=print, on_flip=None):
    t0 = time.time()
    rows = []
    for r in client.leaderboard():
        w = dict(r["windowPerformances"])
        if float(r["accountValue"]) >= min_equity and float(w["allTime"]["vlm"]) > 0:
            rows.append({"address": r["ethAddress"].lower(), "name": r.get("displayName"),
                         "equity": float(r["accountValue"]), "pnl30": float(w["month"]["pnl"]),
                         "pnl_all": float(w["allTime"]["pnl"]), "vol30": float(w["month"]["vlm"])})
    rows.sort(key=lambda r: -r["equity"])
    rows = rows[:limit]
    log(f"scan: reading {len(rows)} accounts with equity >= ${min_equity:,.0f}")
    failed, done = 0, []
    for i, r in enumerate(rows, 1):
        try:
            raw = client.info("clearinghouseState", user=r["address"])
            r["positions"] = [p for x in raw["assetPositions"] if (p := ev.parse_position(x))]
            done.append(r)
        except ApiError:
            failed += 1
        if i % 500 == 0:
            log(f"scan: {i}/{len(rows)}")
    agg, liq = aggregate(done)
    marks = {p["coin"]: p["mark"] for r in done for p in r["positions"]}
    for r in done:
        r["gross"] = sum(p["notional"] for p in r["positions"])
    top = sorted((r for r in done if r["gross"]), key=lambda r: -max(p["notional"] for p in r["positions"]))[:60]
    for r in top:
        spot = 0.0
        if any(p["szi"] < 0 and p["coin"] in SPOT for p in r["positions"]):
            try:
                for b in client.info("spotClearinghouseState", user=r["address"])["balances"]:
                    spot += sum(float(b["total"]) * marks.get(c, 0) for c, names in SPOT.items() if b["coin"] in names)
            except ApiError:
                pass
        r["label"] = label(r["positions"], r["vol30"], spot)
        r["main"] = max(r["positions"], key=lambda p: p["notional"])
        r["n_pos"] = len(r.pop("positions"))
    ts = int(time.time() * 1000)
    focus = sorted(agg, key=lambda c: -(agg[c]["long"] + agg[c]["short"]))[:12]
    data = {"ts": ts, "accounts": len(done), "holding": sum(1 for r in done if r["gross"]), "failed": failed,
            "min_equity": min_equity, "partial": bool(limit), "seconds": round(time.time() - t0),
            "agg": {c: agg[c] for c in focus}, "liq": liq, "buckets": BUCKETS, "top": top}
    if limit is None and failed <= 0.05 * max(1, len(rows)):
        for c in FOCUS:
            now = agg.get(c)
            prev = store.q("SELECT long-short net FROM scan_agg WHERE coin=? ORDER BY ts DESC LIMIT 1", c)
            net = now["long"] - now["short"] if now else 0
            # ignore tiny crossings: net must be at least 5% of the group's exposure
            if on_flip and prev and net * prev[0]["net"] < 0 and abs(net) >= 0.05 * (now["long"] + now["short"]):
                on_flip(ts, c, net)
        store.db.executemany("INSERT INTO scan_agg VALUES(?,?,?,?,?,?)",
                             [(ts, c, v["long"], v["short"], v["n_long"], v["n_short"]) for c, v in agg.items()])
    store.db.execute("INSERT INTO scans VALUES(?,?)", (ts, json.dumps(data, ensure_ascii=False)))
    store.db.execute("DELETE FROM scans WHERE ts NOT IN (SELECT ts FROM scans ORDER BY ts DESC LIMIT 48)")
    log(f"scan: done in {data['seconds']}s, {data['holding']} accounts hold positions, {failed} failed")
    return data
