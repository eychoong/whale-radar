import argparse, threading, time, traceback

from . import config, export, scan, sec, server, stocks, view
from .collector import Collector
from .hl import Budget, Client
from .store import Store

DB = config.ROOT / "data" / "whales.db"
SLOW_RESERVE, SCAN_RESERVE = 260, 300  # one round of 6 wallets needs about 250 weight


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def loop(every_sec, fn, name):
    """Run fn forever; an unexpected error is logged and the next round still happens."""
    while True:
        t = time.time()
        try:
            fn()
        except Exception:
            log(f"{name} round failed:\n{traceback.format_exc()}")
        time.sleep(max(1.0, every_sec() - (time.time() - t)))


def cmd_run(a):
    store, budget = Store(DB), Budget()
    col = Collector(Client(budget), store, config.load(), alerts=a.notify, log=log,
                    slow_client=Client(budget, SLOW_RESERVE))

    def tick():
        col.cfg = config.load()  # edits to config.json apply without a restart
        col.tick()

    def do_scan():
        last = store.q("SELECT MAX(ts) t FROM scans")[0]["t"] or 0
        if time.time() * 1000 - last < col.cfg["scan_every_min"] * 60_000:
            return  # a restart should not repeat a recent scan
        def flip(ts, coin, net):
            col.emit(ts, "*", "全市场", "COHORT_FLIP", coin, abs(net), {"net": net})
        scan.run(Client(budget, SCAN_RESERVE), store, col.cfg["scan_min_equity_usd"], log=log, on_flip=flip)

    httpd = server.make(store, a.host, a.port)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    log(f"page: http://localhost:{a.port}  (Ctrl+C to stop)")
    if not a.no_scan:
        threading.Thread(target=loop, args=(lambda: 60, do_scan, "scan"), daemon=True).start()
    threading.Thread(target=loop, args=(lambda: 30, col.tick_slow, "details"), daemon=True).start()
    loop(lambda: col.cfg["interval_sec"], tick, "watch")


def cmd_once(a):
    store, cfg = Store(DB), config.load()
    col = Collector(Client(), store, cfg, log=log)
    col.tick()
    log("reading trade history (about 3 minutes the first time, seconds after that)")
    col.tick_slow()
    print(view.text(view.build(store, cfg)))


def cmd_scan(a):
    cfg = config.load()
    d = scan.run(Client(), Store(DB), a.min_equity or cfg["scan_min_equity_usd"], a.limit, log=log)
    from . import fmt
    print(f"\n{'地址':<44}{'类型':<6}最大仓位")
    for r in d["top"][:a.top]:
        m = r["main"]
        dist = "" if m["dist"] is None else f"离强平 {m['dist']:.1f}%"
        print(f"{r['address']:<44}{r['label']:<6}{fmt.side(m['szi'])} {m['coin']} {fmt.usd(m['notional'])}  "
              f"30天盈亏 {fmt.usd(r['pnl30'])}  {dist}")


def cmd_add(a):
    cfg = config.load()
    cfg["wallets"].append({"name": a.name, "address": a.address.lower()})
    tmp = config.ROOT / "data" / "config.check.json"
    tmp.parent.mkdir(exist_ok=True)
    config.save(cfg, tmp)
    config.load(tmp)  # validates before touching the real file
    config.save(cfg)
    tmp.unlink()
    print(f"added {a.name}; watching {len(cfg['wallets'])} wallets")


def main():
    p = argparse.ArgumentParser(prog="whalemon", description="Hyperliquid whale monitor (read-only)")
    s = p.add_subparsers(dest="cmd", required=True)
    r = s.add_parser("run", help="monitor continuously and serve the page")
    r.add_argument("--port", type=int, default=8787)
    r.add_argument("--host", default="127.0.0.1", help="0.0.0.0 lets your phone open it on the same Wi-Fi")
    r.add_argument("--notify", action="store_true", help="macOS notifications (and Telegram if configured)")
    r.add_argument("--no-scan", action="store_true", help="skip the hourly market-wide scan")
    r.set_defaults(fn=cmd_run)
    s.add_parser("once", help="read the watchlist once and print it").set_defaults(fn=cmd_once)
    c = s.add_parser("scan", help="scan all large accounts to find whales")
    c.add_argument("--min-equity", type=float)
    c.add_argument("--limit", type=int, help="only the N largest accounts (quick test)")
    c.add_argument("--top", type=int, default=25)
    c.set_defaults(fn=cmd_scan)
    d = s.add_parser("add", help="add a wallet to the watchlist")
    d.add_argument("address")
    d.add_argument("name")
    d.set_defaults(fn=cmd_add)
    e = s.add_parser("export", help="scan and write the website's market.json")
    e.add_argument("--out", default=str(config.ROOT / "site" / "data" / "market.json"))
    e.add_argument("--prev", help="earlier market.json, to keep its history")
    e.add_argument("--max-age-min", type=float, default=0, help="reuse the previous scan if it is newer than this")
    e.add_argument("--limit", type=int)
    e.set_defaults(fn=lambda a: export.run(Client(), config.load(), a.out, a.prev, a.max_age_min, a.limit, log=log))
    k = s.add_parser("stocks", help="read SEC filings and write the website's stocks.json")
    k.add_argument("--out", default=str(config.ROOT / "site" / "data" / "stocks.json"))
    k.add_argument("--prev", help="earlier stocks.json: only missing days are read")
    k.add_argument("--budget-sec", type=float, default=600, help="start no further day after this long")
    k.set_defaults(fn=lambda a: stocks.run(sec.Sec(), config.load(), a.out, a.prev, a.budget_sec, log=log))
    a = p.parse_args()
    try:
        a.fn(a)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
