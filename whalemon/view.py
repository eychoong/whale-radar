"""Turns the database into one JSON state for the page and the terminal."""
import json, time

from . import events as ev
from . import fmt


def wallet_view(store, w, now):
    a = w["address"]
    st = store.get(f"state:{a}")
    slow = store.get(f"slow:{a}", {})
    out = {"name": w["name"], "address": a, "ready": st is not None, "positions": [], "main": None, "dist": None}
    if not st:
        return out
    ps = sorted(st["positions"], key=lambda p: -p["notional"])
    gross = sum(p["notional"] for p in ps)
    near = [p["dist"] for p in ps if p["dist"] is not None and p["notional"] >= 0.1 * gross]
    main = ps[0] if ps else None
    fills = store.q("SELECT ts,coin,side,sz,start FROM fills WHERE wallet=?", a)
    stats = ev.direction_stats(fills, main["coin"] if main else None, main["szi"] if main else 0, now)
    if main and stats["since"] is None:  # no opening trade on record: fall back to our own first sighting
        r = store.q("SELECT MIN(ts) t FROM snapshots WHERE wallet=? AND coin=? AND szi*?>0", a, main["coin"], main["szi"])
        stats["since"], stats["exact"] = r[0]["t"], False
    flow = store.q("SELECT COALESCE(SUM(CASE WHEN dir=1 THEN usd END),0) i, COALESCE(SUM(CASE WHEN dir=-1 THEN usd END),0) o "
                   "FROM ledger WHERE wallet=?", a)[0]
    recent = store.q("SELECT * FROM events WHERE wallet=? AND ts_end>? AND kind!='NEAR_LIQ' ORDER BY ts_end DESC LIMIT 1",
                     a, now - 86400_000)
    out.update(ts=st["ts"], stale=st["stale"], positions=ps, main=main, extra=max(0, len(ps) - 1),
               dist=min(near) if near else None, gross=gross, upnl=sum(p["upnl"] for p in ps),
               equity=slow.get("equity"), pnl7d=slow.get("pnl7d", []), pnl_all=slow.get("pnl_all"),
               orders=slow.get("orders", []), held_ms=now - stats["since"] if stats["since"] else None,
               held_exact=stats["exact"], flips7d=stats["flips"], deposited=flow["i"], withdrawn=flow["o"],
               tag=None)
    if recent:
        e = recent[0]
        e["detail"] = json.loads(e["detail"])
        out["tag"] = {"kind": e["kind"], "text": f"{fmt.KIND[e['kind']]} {fmt.usd(e['usd'])}", "ts": e["ts_end"]}
    return out


def build(store, cfg):
    now = int(time.time() * 1000)
    ws = [wallet_view(store, w, now) for w in cfg["wallets"]]
    ws.sort(key=lambda w: (w["main"] is None, w["dist"] is None, w["dist"] or 0))
    names = {w["address"]: w["name"] for w in cfg["wallets"]}
    feed = []
    for e in store.q("SELECT * FROM events ORDER BY ts_end DESC, id DESC LIMIT 60"):
        e["detail"] = json.loads(e["detail"])
        feed.append({"ts": e["ts"], "ts_end": e["ts_end"], "n": e["n"], "kind": e["kind"], "usd": e["usd"],
                     "name": names.get(e["wallet"], "全市场" if e["wallet"] == "*" else e["wallet"][:8]),
                     "text": fmt.describe(e)})
    r = store.q("SELECT data FROM scans ORDER BY ts DESC LIMIT 1")
    return {"now": now, "last_tick": store.get("last_tick"), "interval": cfg["interval_sec"],
            "near_liq_pct": cfg["near_liq_pct"], "wallets": ws, "events": feed,
            "scan": json.loads(r[0]["data"]) if r else None, "watch": list(names)}


def text(state):
    lines = [f"大户强平雷达  {time.strftime('%Y-%m-%d %H:%M', time.localtime(state['now'] / 1000))}", ""]
    for w in state["wallets"]:
        m = w["main"]
        if not w["ready"]:
            lines.append(f"{w['name']}: 还没读到")
        elif not m:
            lines.append(f"{w['name']:<8} 空仓")
        else:
            d = "无强平价" if w["dist"] is None else f"离强平 {w['dist']:.1f}%" + (" ⚠" if w["dist"] < state["near_liq_pct"] else "")
            held = f"持有{'' if w['held_exact'] else '≥'}{w['held_ms'] / 86400_000:.1f}天" if w["held_ms"] is not None else ""
            more = f" +{w['extra']}" if w["extra"] else ""
            lines.append(f"{w['name']:<8} {fmt.side(m['szi'])} {fmt.coin(m['coin'])} {fmt.usd(m['notional'])}{more} | "
                         f"{'浮盈' if w['upnl'] >= 0 else '浮亏'} {fmt.usd(abs(w['upnl']))} | {d} | {held} | 7天反手{w['flips7d']}次"
                         + (f" | {w['tag']['text']}" if w["tag"] else ""))
    lines += ["", "最近动作:"]
    for e in state["events"][:12]:
        lines.append(f"  {time.strftime('%m-%d %H:%M', time.localtime(e['ts_end'] / 1000))} {e['name']} {e['text']}")
    return "\n".join(lines)
