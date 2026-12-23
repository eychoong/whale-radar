"""Polls the watchlist, records what changed."""
import time

from . import events as ev
from . import fmt, notify
from .hl import ApiError

SLOW_MS = 600_000       # portfolio and open orders
MERGE_MS = 900_000      # same action within 15 min = one event
OVERLAP_MS = 600_000    # re-read window for late-indexed transfers
KEEP_MS = 30 * 86400_000
ALWAYS = {ev.FLIP, ev.LIQ, ev.NEAR, "COHORT_FLIP"}


def now_ms():
    return int(time.time() * 1000)


class Collector:
    def __init__(self, client, store, cfg, alerts=False, log=print, slow_client=None):
        self.c, self.s, self.cfg, self.alerts, self.log = client, store, cfg, alerts, log
        self.slow_c = slow_client or client
        self.dexes, self.dexes_at = [""], 0

    # ---- one round -------------------------------------------------------
    def tick(self):
        t = now_ms()
        if t - self.dexes_at > 3600_000:
            try:
                self.dexes, self.dexes_at = self.c.dexes(), t
            except ApiError as e:
                self.log(f"exchange list failed, using {len(self.dexes)} known: {e}")
        for w in self.cfg["wallets"]:
            try:
                self.poll(w["address"], w["name"])
            except ApiError as e:
                self.log(f"{w['name']}: {e}")
        self.s.prune(t - KEEP_MS)
        self.s.set("last_tick", now_ms())

    def tick_slow(self):
        """PnL curve, open orders, trade history. Separate so a long first download never delays positions."""
        for w in self.cfg["wallets"]:
            st = self.s.get(f"state:{w['address']}")
            if st:
                try:
                    self.slow(w["address"], st["positions"], now_ms())
                except ApiError as e:
                    self.log(f"{w['name']} details: {e}")

    def poll(self, addr, name):
        prev = self.s.get(f"state:{addr}")
        t = now_ms()
        positions, stale = [], []
        for dex in self.dexes:
            try:
                raw = self.c.info("clearinghouseState", user=addr, **({"dex": dex} if dex else {}))
                positions += [p for r in raw["assetPositions"] if (p := ev.parse_position(r, dex))]
            except ApiError:
                stale.append(dex)
                positions += [p for p in (prev or {}).get("positions", []) if p["dex"] == dex]
        if len(stale) == len(self.dexes):
            raise ApiError("no exchange answered")

        gap = (t - prev["ts"]) if prev else 0
        offline = gap > max(3 * self.cfg["interval_sec"], 300) * 1000
        self.positions_changed(addr, name, positions, stale, t, first=prev is None, offline=offline)
        self.near_liquidation(addr, name, positions, t)
        for p in positions:
            self.s.db.execute("INSERT OR REPLACE INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                              (t, addr, p["coin"], p["szi"], p["entry"], p["mark"], p["notional"], p["upnl"],
                               p["liq"], p["dist"]))
        self.s.set(f"state:{addr}", {"ts": t, "positions": positions, "stale": stale})
        self.transfers(addr, name, t)

    # ---- positions -------------------------------------------------------
    def positions_changed(self, addr, name, positions, stale, t, first, offline):
        key = f"base:{addr}"
        base = self.s.get(key, {})
        cur = {p["coin"]: p for p in positions}
        if first:
            self.s.set(key, {c: {"szi": p["szi"], "dex": p["dex"], "mark": p["mark"]} for c, p in cur.items()})
            return
        changes = []
        for coin in sorted(set(base) | set(cur)):
            b, p = base.get(coin), cur.get(coin)
            if p is None and b["dex"] in stale:
                continue
            old, new = (b["szi"] if b else 0.0), (p["szi"] if p else 0.0)
            hit = ev.diff(old, new, p["mark"] if p else b["mark"], self.cfg["event_min_usd"], self.cfg["event_min_pct"])
            if hit:
                changes.append((coin, *hit, old, new, p))
            if p is None:
                base.pop(coin)
            elif hit:
                base[coin] = {"szi": new, "dex": p["dex"], "mark": p["mark"]}
            elif b:
                b["mark"] = p["mark"]
            else:
                base[coin] = {"szi": 0.0, "dex": p["dex"], "mark": p["mark"]}  # small, may still grow past the threshold
        if changes:
            self.refresh_fills(addr)
        for coin, kind, usd, old, new, p in changes:
            f = self.s.q("SELECT SUM(pnl) pnl, MAX(liq) liq FROM fills WHERE wallet=? AND coin=? AND ts>?",
                         addr, coin, self.s.get(f"fillmark:{addr}:{coin}", t - 2 * self.cfg["interval_sec"] * 1000))[0]
            if f["liq"] and kind in (ev.CLOSE, ev.REDUCE):
                kind = ev.LIQ
            detail = {"from": old, "to": new, "pnl": f["pnl"] or 0, "px": p["mark"] if p else None}
            if offline:
                detail["offline"] = True
            self.emit(t, addr, name, kind, coin, usd, detail, MERGE_MS)
            self.s.set(f"fillmark:{addr}:{coin}", t)
        self.s.set(key, base)

    def near_liquidation(self, addr, name, positions, t):
        key = f"near:{addr}"
        was = set(self.s.get(key, []))
        now, gross = set(), sum(p["notional"] for p in positions)
        for p in positions:
            if p["dist"] is None or p["notional"] < 0.1 * gross:
                continue
            if p["dist"] < self.cfg["near_liq_pct"]:
                now.add(p["coin"])
                if p["coin"] not in was:
                    self.emit(t, addr, name, ev.NEAR, p["coin"], p["notional"],
                              {"to": p["szi"], "dist": p["dist"], "liq": p["liq"]})
            elif p["coin"] in was and p["dist"] < self.cfg["near_liq_rearm_pct"]:
                now.add(p["coin"])
        self.s.set(key, sorted(now))

    # ---- transfers -------------------------------------------------------
    def transfers(self, addr, name, t):
        key = f"ledger_ts:{addr}"
        last = self.s.get(key)
        for r in self.c.ledger(addr, max(0, last - OVERLAP_MS) if last else 0):
            d = r["delta"]
            dir_, usd = ev.classify_transfer(d, addr)
            uid = f"{addr}:{r['hash']}:{r['time']}:{d['type']}:{d.get('nonce', '')}:{usd}"
            new = self.s.add_ledger(uid, r["time"], addr, d["type"], dir_, usd, d)
            if new and dir_ != 0 and (usd >= self.cfg["transfer_min_usd"] or dir_ is None):
                kind = {1: ev.DEPOSIT, -1: ev.WITHDRAW, None: ev.UNKNOWN}[dir_]
                self.emit(r["time"], addr, name, kind, None, usd,
                          {"type": d["type"], "token": d.get("token", "USDC")}, quiet=last is None)
        self.s.set(key, t)

    # ---- slower data -----------------------------------------------------
    def slow(self, addr, positions, t):
        key = f"slow:{addr}"
        old = self.s.get(key, {"ts": 0})
        if t - old["ts"] < SLOW_MS:
            return
        pf = dict(self.slow_c.info("portfolio", user=addr))
        orders = []
        for dex in {""} | {p["dex"] for p in positions}:
            for o in self.slow_c.info("frontendOpenOrders", user=addr, **({"dex": dex} if dex else {})):
                if o.get("reduceOnly") or o.get("isTrigger"):
                    orders.append({k: o.get(k) for k in ("coin", "side", "sz", "limitPx", "triggerPx",
                                                         "triggerCondition", "orderType")})
        self.s.set(key, {"ts": t, "orders": orders,
                         "equity": float(pf["week"]["accountValueHistory"][-1][1]) if pf["week"]["accountValueHistory"] else None,
                         "pnl7d": [[a, float(b)] for a, b in pf["perpWeek"]["pnlHistory"]],
                         "pnl_all": float(pf["allTime"]["pnlHistory"][-1][1]) if pf["allTime"]["pnlHistory"] else None})
        self.refresh_fills(addr, self.slow_c)

    def refresh_fills(self, addr, client=None):
        key = f"fills_ts:{addr}"
        t = now_ms()
        try:
            fills, resume = (client or self.c).fills(addr, max(0, self.s.get(key, 0) - OVERLAP_MS))
            self.s.add_fills(addr, fills)
            self.s.set(key, resume + OVERLAP_MS if resume else t)  # long history: carry on next time
            if resume:
                self.s.set(f"slow:{addr}", {**self.s.get(f"slow:{addr}", {}), "ts": 0})
        except ApiError as e:
            self.log(f"fills {addr[:8]}: {e}")

    # ---- output ----------------------------------------------------------
    def emit(self, ts, addr, name, kind, coin, usd, detail, merge_ms=0, quiet=False):
        _, new = self.s.add_event(ts, addr, kind, coin, usd, detail, merge_ms)
        if quiet:
            return
        line = fmt.describe({"kind": kind, "coin": coin, "usd": usd, "detail": detail})
        self.log(f"{time.strftime('%m-%d %H:%M', time.localtime(ts / 1000))} {name} {line}")
        if self.alerts and new and (kind in ALWAYS or usd >= self.cfg["notify_min_usd"]):
            notify.send(f"巨鲸监控 · {name}", line, self.log)
