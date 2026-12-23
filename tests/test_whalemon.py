"""Run: python3 -m unittest   (no network needed)"""
import json, tempfile, time, unittest
from pathlib import Path

from whalemon import config, events as ev, export, fmt, scan, view
from whalemon.collector import Collector
from whalemon.hl import ApiError, Budget, Client
from whalemon.store import Store

ME, OTHER = "0x" + "a" * 40, "0x" + "b" * 40
CFG = {"interval_sec": 60, "event_min_usd": 250_000, "event_min_pct": 1.0, "transfer_min_usd": 50_000,
       "near_liq_pct": 10, "near_liq_rearm_pct": 12, "notify_min_usd": 1e6, "wallets": [{"name": "W", "address": ME}]}


def raw(coin, szi, mark, liq=None, upnl=0):
    return {"type": "oneWay", "position": {
        "coin": coin, "szi": str(szi), "positionValue": str(abs(szi) * mark), "entryPx": str(mark), "marginUsed": "1",
        "unrealizedPnl": str(upnl), "liquidationPx": None if liq is None else str(liq),
        "leverage": {"type": "cross", "value": 20}}}


class Fake:
    """Stands in for the API. dex -> positions, or an exception to raise."""

    def __init__(self):
        self.pos, self.led, self.fill = {"": []}, [], []

    def dexes(self):
        return list(self.pos)

    def info(self, t, user, dex="", **k):
        if t == "clearinghouseState":
            if isinstance(self.pos[dex], Exception):
                raise self.pos[dex]
            return {"assetPositions": self.pos[dex]}
        if t == "portfolio":
            h = {"accountValueHistory": [[1, "5"]], "pnlHistory": [[1, "0"], [2, "7"]]}
            return [[k, h] for k in ("week", "perpWeek", "allTime")]
        return []

    def ledger(self, user, start):
        return self.led

    def fills(self, user, start):
        return self.fill, None


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.api, self.s = Fake(), Store(Path(self.tmp.name) / "t.db")
        self.c = Collector(self.api, self.s, CFG, log=lambda m: None)

    def tearDown(self):
        self.s.db.close()
        self.tmp.cleanup()

    def step(self, dex="", *ps):
        self.api.pos[dex] = list(ps)
        self.c.dexes_at = 0
        self.c.tick()
        self.c.tick_slow()

    def kinds(self):
        return [e["kind"] for e in self.s.q("SELECT kind FROM events ORDER BY id")]

    def test_first_read_is_silent_then_full_cycle(self):
        self.step("", raw("BTC", 100, 50_000))
        self.assertEqual(self.kinds(), [])
        self.step("", raw("BTC", 150, 50_000))
        self.step("", raw("BTC", 120, 50_000))
        self.step("", raw("BTC", -80, 50_000))
        self.step("")
        self.assertEqual(self.kinds(), ["ADD", "REDUCE", "FLIP", "CLOSE"])

    def test_slow_adding_is_caught_and_merged(self):
        self.step("", raw("BTC", 1000, 50_000))
        for i in range(1, 21):  # 0.4% a poll, each below the 1% threshold
            self.step("", raw("BTC", 1000 + 4 * i, 50_000))
        rows = self.s.q("SELECT kind,usd,n FROM events")
        self.assertEqual([r["kind"] for r in rows], ["ADD"])
        self.assertGreater(rows[0]["n"], 1)
        self.assertGreaterEqual(rows[0]["usd"], 0.9 * 80 * 50_000)

    def test_failed_exchange_is_not_a_close(self):
        self.api.pos = {"": [], "xyz": [raw("xyz:META", 10_000, 700)]}
        self.c.tick()
        self.api.pos["xyz"] = ApiError("down")
        self.c.tick()
        self.assertEqual(self.kinds(), [])
        self.assertEqual(self.s.get(f"state:{ME}")["stale"], ["xyz"])
        self.api.pos["xyz"] = []
        self.c.tick()
        self.assertEqual(self.kinds(), ["CLOSE"])

    def test_liquidation_is_named(self):
        self.step("", raw("ETH", 5000, 2000))
        t = view.time.time() * 1000
        self.api.fill = [{"tid": 1, "time": int(t), "coin": "ETH", "side": "A", "px": "1900", "sz": "5000",
                          "startPosition": "5000", "closedPnl": "-500000", "fee": "1",
                          "liquidation": {"liquidatedUser": ME}}]
        self.step("")
        self.assertEqual(self.kinds(), ["LIQUIDATED"])

    def test_near_liquidation_fires_once_until_rearmed(self):
        for liq in (95, 91, 89, 91, 87, 92):  # distance 5, 9, 11, 9, 13, 8
            self.step("", raw("BTC", 1_000_000, 100, liq))
        self.assertEqual(self.kinds(), ["NEAR_LIQ", "NEAR_LIQ"])

    def test_transfers_once_and_unknown_surfaced(self):
        row = {"time": 1, "hash": "h", "delta": {"type": "send", "user": ME, "destination": OTHER,
                                                 "token": "USDC", "usdcValue": "3000000", "nonce": 1}}
        odd = {"time": 2, "hash": "i", "delta": {"type": "brandNewThing", "amount": "5"}}
        self.api.led = [row, odd]
        self.step("")
        self.step("")
        self.assertEqual(self.kinds(), ["WITHDRAW", "UNKNOWN"])

    def test_view_builds_and_sorts(self):
        self.step("", raw("BTC", 100, 50_000, 45_000), raw("ETH", 1, 2000, 1999))
        st = view.build(self.s, CFG)
        self.assertAlmostEqual(st["wallets"][0]["dist"], 10.0)  # the dust ETH position is ignored
        self.assertIn("离强平 10.0%", view.text(st))


class Pure(unittest.TestCase):
    def test_distance_matches_article(self):
        self.assertAlmostEqual(ev.distance(1, 65.89, 56.68), 14.0, places=1)
        self.assertAlmostEqual(ev.distance(-1, 100, 130), 30)
        self.assertIsNone(ev.distance(1, 100, None))

    def test_transfer_direction(self):
        def c(**d):
            return ev.classify_transfer(d, ME)[0]
        self.assertEqual(c(type="deposit", usdc="1"), 1)
        self.assertEqual(c(type="withdraw", usdc="1"), -1)
        self.assertEqual(c(type="send", user=ME, destination=ME, usdcValue="1"), 0)
        self.assertEqual(c(type="spotTransfer", user=OTHER, destination=ME, usdcValue="1"), 1)
        self.assertIsNone(c(type="somethingNew", usdc="1"))

    def test_direction_stats(self):
        day = 86400_000
        now = 100 * day

        def f(ts, side, sz, start, coin="BTC"):
            return {"ts": ts, "side": side, "sz": sz, "start": start, "coin": coin}
        rows = [f(now - 5 * day, "B", 2, 0), f(now - 4 * day, "A", 3, 2), f(now - 3 * day, "B", 1, -1),
                f(now - 2 * day, "B", 5, 0)]
        r = ev.direction_stats(rows, "BTC", 5, now)
        self.assertEqual((r["flips"], r["since"], r["exact"]), (2, now - 2 * day, True))
        old = ev.direction_stats([f(now - day, "B", 1, 50)], "BTC", 51, now)
        self.assertFalse(old["exact"])

    def test_budget_waits_and_reserves(self):
        t = [0.0]
        b = Budget(100, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
        b.acquire(60)
        b.acquire(30, reserve=40)
        self.assertGreaterEqual(t[0], 60)

    def test_twap_fills_are_merged(self):
        def f(tid):
            return {"tid": tid, "time": tid}
        c = Client()
        c.info = lambda t, **k: [f(1), f(2)] if t == "userFillsByTime" else [{"fill": f(2)}, {"fill": f(3)}]
        self.assertEqual(sorted(x["tid"] for x in c.fills(ME, 0)[0]), [1, 2, 3])

    def test_long_history_reports_where_to_resume(self):
        """Regression: a page cap once dropped the newest fills of busy wallets."""
        rows = [{"tid": i, "time": i} for i in range(30_000)]
        c = Client()
        c.info = lambda t, startTime, **k: [r for r in rows if r["time"] >= startTime][:2000] if t == "userFillsByTime" else []
        got, start = {}, 0
        for _ in range(10):
            page, resume = c.fills(ME, start)
            got.update({r["tid"]: r for r in page})
            if not resume:
                break
            start = resume
        self.assertEqual(len(got), 30_000)

    def test_scan_labels_and_map(self):
        def p(coin, szi, n, d):
            return {"coin": coin, "szi": szi, "notional": n, "dist": d}
        self.assertEqual(scan.label([p("BTC", 1, 1e7, 5)], 1e7), "单边")
        self.assertEqual(scan.label([p("BTC", 1, 1e7, 5)], 5e9), "疑似做市")
        self.assertEqual(scan.label([p("BTC", -1, 1e7, 5)], 1e7, spot_usd=9e6), "疑似对冲")
        agg, liq = scan.aggregate([{"positions": [p("BTC", 1, 10, 4), p("BTC", -1, 7, 50)]}])
        self.assertEqual((agg["BTC"]["long"], agg["BTC"]["short"]), (10, 7))
        self.assertEqual((liq["BTC"]["long"][0], sum(liq["BTC"]["short"])), (10, 0))

    def test_format(self):
        self.assertEqual(fmt.usd(90_800_000), "$9080万")
        self.assertEqual(fmt.usd(-345_000_000), "-$3.45亿")

    def test_shipped_config_is_valid(self):
        self.assertGreaterEqual(len(config.load()["wallets"]), 1)


class Export(unittest.TestCase):
    class Api(Fake):
        def leaderboard(self):
            w = [[k, {"pnl": "1", "vlm": "5"}] for k in ("month", "allTime")]
            return [{"ethAddress": ME, "accountValue": "2000000", "windowPerformances": w}]

    CFG = {"scan_min_equity_usd": 1e6, "wallets": [{"name": "W", "address": ME}]}

    def go(self, prev=None, **k):
        api = self.Api()
        api.pos = {"": [raw("BTC", 100, 50_000)]}
        api.fill = [{"tid": 1, "time": 5, "coin": "BTC", "side": "B", "sz": "100", "startPosition": "0", "px": "1", "closedPnl": "0"}]
        with tempfile.TemporaryDirectory() as d:
            p, o = Path(d) / "prev.json", Path(d) / "out.json"
            if prev is not None:
                p.write_text(prev if isinstance(prev, str) else json.dumps(prev))
            export.run(api, self.CFG, o, p, limit=5, log=lambda m: None, **k)
            return json.loads(o.read_text())

    def test_first_run(self):
        d = self.go()
        self.assertEqual(d["held"][ME]["BTC"], {"since": 5, "exact": True, "side": 1})
        self.assertEqual(d["history"][0]["BTC"], [5_000_000, 0])

    def test_history_grows_drops_old_and_survives_a_damaged_file(self):
        now = int(time.time() * 1000)
        d = self.go({"generated": now - 3600_000, "scan": {"x": 1}, "history": [{"ts": 1}, {"ts": now - 3600_000}]})
        self.assertEqual(len(d["history"]), 2)
        self.assertEqual(len(self.go("not json")["history"]), 1)

    def test_compact_joins_slices_but_keeps_flips(self):
        def f(i, side, sz, start):
            return {"tid": i, "time": 1000 + i * 1000, "coin": "BTC", "side": side, "sz": str(sz), "startPosition": str(start),
                    "px": "10", "closedPnl": "1"}
        run = [f(i, "B", 1, i) for i in range(100)] + [f(100, "A", 60, 100), f(101, "A", 40, 40), f(102, "A", 5, 0)]
        rows = export.compact(run, ME, 0)
        self.assertEqual([(r[3], r[5], r[6]) for r in rows], [("B", 100.0, 0.0), ("A", 60.0, 100.0), ("A", 40.0, 40.0), ("A", 5.0, 0.0)])
        self.assertEqual((rows[0][0], rows[0][1], rows[0][7]), (1000, 100_000, 100.0))

    def test_recent_scan_is_reused(self):
        prev = {"generated": int(time.time() * 1000), "scan": {"x": 1}, "history": [{"ts": 1}]}
        d = self.go(prev, max_age_min=45)
        self.assertEqual((d["scan"], d["wallets"][0]["name"]), ({"x": 1}, "W"))


if __name__ == "__main__":
    unittest.main()
