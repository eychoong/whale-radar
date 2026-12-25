"""Builds site/data/market.json: the market scan plus what a browser cannot cheaply work out itself."""
import json, tempfile, time
from pathlib import Path

from . import events as ev
from . import scan
from .hl import ApiError
from .store import Store

KEEP_MS = 7 * 86400_000
RUN_MS = 300_000


def compact(fills, wallet, since):
    """Recent trades with runs of slices joined, so a browser loads dozens of rows instead of thousands.

    A run is broken wherever the position reaches zero or changes side, so no move is hidden.
    Row: [first ms, last ms, coin, side, average price, size, position before, realised pnl, liquidated]
    """
    rows, last = [], {}
    recent = [{**f, "ts": f["time"], "sz": float(f["sz"]), "start": float(f["startPosition"])} for f in fills
              if f["time"] >= since and not f["coin"].startswith("@") and "/" not in f["coin"]]
    for f in ev.order_fills(recent):
        px, end = float(f["px"]), ev.after(f)
        liq = int((f.get("liquidation") or {}).get("liquidatedUser", "").lower() == wallet)
        r = last.get(f["coin"])
        if (r and r["side"] == f["side"] and f["ts"] - r["row"][1] <= RUN_MS and r["end"] * end > 0
                and abs(r["end"] - f["start"]) < 1e-6 and r["row"][8] == liq):
            row = r["row"]
            row[4] = (row[4] * row[5] + px * f["sz"]) / (row[5] + f["sz"])
            row[1], row[5], row[7], r["end"] = f["ts"], row[5] + f["sz"], row[7] + float(f["closedPnl"]), end
        else:
            row = [f["ts"], f["ts"], f["coin"], f["side"], px, f["sz"], f["start"], float(f["closedPnl"]), liq]
            rows.append(row)
            last[f["coin"]] = {"row": row, "side": f["side"], "end": end}
    return rows


def all_fills(client, addr, start):
    out = {}
    while start is not None:
        page, start = client.fills(addr, start)
        out.update({f["tid"]: f for f in page})
    return list(out.values())


def wallet_history(client, wallets, old_held, log=print):
    """For each default wallet: opening time of its positions, and its compact 7-day trades.

    Full history is read only when 7 days of trades plus the previous run cannot answer.
    """
    held, recent, dexes = {}, {}, client.dexes()
    for w in wallets:
        a, now = w["address"], int(time.time() * 1000)
        try:
            pos = [p for d in dexes for r in client.info("clearinghouseState", user=a, **({"dex": d} if d else {}))["assetPositions"]
                   if (p := ev.parse_position(r, d))]
            fills = all_fills(client, a, now - KEEP_MS)
            recent[a] = {"to": max((f["time"] + 1 for f in fills), default=now - 600_000), "rows": compact(fills, a, now - KEEP_MS)}
            found = opened(fills, pos)
            for p in pos:
                h, prev = found.get(p["coin"]), old_held.get(a, {}).get(p["coin"])
                if not (h and h["exact"]) and prev and prev["side"] == (1 if p["szi"] > 0 else -1):
                    found[p["coin"]] = prev
            if any(p["coin"] not in found or not found[p["coin"]]["exact"] and p["coin"] not in old_held.get(a, {}) for p in pos):
                found = opened(all_fills(client, a, 0), pos)
            if found:
                held[a] = found
        except ApiError as e:
            log(f"history for {w['name']}: {e}")
            if a in old_held:
                held[a] = old_held[a]
    return held, recent


def opened(fills, positions):
    rows = [{"ts": f["time"], "coin": f["coin"], "side": f["side"], "sz": float(f["sz"]), "start": float(f["startPosition"])}
            for f in fills]
    out = {}
    for p in positions:
        s = ev.direction_stats(rows, p["coin"], p["szi"], 0)
        if s["since"]:
            out[p["coin"]] = {"since": s["since"], "exact": s["exact"], "side": 1 if p["szi"] > 0 else -1}
    return out


def add_history(history, scan_data, now):
    row = {"ts": scan_data["ts"], **{c: [round(v["long"]), round(v["short"])] for c, v in scan_data["agg"].items() if c in scan.FOCUS}}
    return [h for h in history if now - KEEP_MS < h["ts"] < row["ts"]] + [row]


def run(client, cfg, out, prev=None, max_age_min=0, limit=None, log=print):
    old = {}
    if prev and Path(prev).exists():
        try:
            old = json.loads(Path(prev).read_text(encoding="utf-8"))
        except ValueError:
            log("previous market.json is unreadable, starting fresh")
    now = int(time.time() * 1000)
    data = {**old, "wallets": cfg["wallets"]}
    if old.get("scan") and now - old["generated"] < max_age_min * 60_000:
        log("previous scan is recent enough, reusing it")
    else:
        before = (old.get("scan") or {}).get("stocks") or {}
        held, recent = wallet_history(client, cfg["wallets"], old.get("held", {}), log)
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "scan.db")
            s = scan.run(client, store, cfg["scan_min_equity_usd"], limit, log=log, stock_dexes=cfg.get("stock_dexes", ()),
                         us_known=before.get("us", ()))
            store.db.close()
        if s["accounts"] < 100 and not limit or s["failed"] > 0.05 * max(1, s["accounts"]):
            raise SystemExit(f"scan too incomplete to publish: {s['accounts']} read, {s['failed']} failed")
        s["stocks"] = s["stocks"] or before or None  # it carries its own time
        data.update(generated=s["ts"], held=held, fills=recent, scan=s, history=add_history(old.get("history", []), s, now))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"wrote {out} ({Path(out).stat().st_size / 1024:.0f} KB)")
