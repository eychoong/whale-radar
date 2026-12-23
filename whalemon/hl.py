"""Hyperliquid public API client: shared rate budget, retries, no key, read-only."""
import json, random, threading, time, urllib.error, urllib.request
from collections import deque

INFO = "https://api.hyperliquid.xyz/info"
LEADERBOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
LIGHT = {"clearinghouseState", "spotClearinghouseState", "allMids"}  # weight 2; everything else 20
PER_ITEM = {"userFills", "userFillsByTime", "userTwapSliceFillsByTime"}  # +1 weight per 20 rows
PAGE = 2000


class ApiError(Exception):
    pass


class Budget:
    """Sliding 60 s window. `reserve` keeps that much free for higher-priority callers."""

    def __init__(self, limit=1100, clock=time.monotonic, sleep=time.sleep):
        self.limit, self.clock, self.sleep = limit, clock, sleep
        self.used, self.log, self.lock = 0, deque(), threading.Lock()

    def _expire(self):
        now = self.clock()
        while self.log and now - self.log[0][0] >= 60:
            self.used -= self.log.popleft()[1]

    def charge(self, weight):
        with self.lock:
            self.log.append((self.clock(), weight))
            self.used += weight

    def acquire(self, weight, reserve=0):
        while True:
            with self.lock:
                self._expire()
                if self.used + weight <= self.limit - reserve or not self.log:
                    self.log.append((self.clock(), weight))
                    self.used += weight
                    return
            self.sleep(0.25)


class Client:
    def __init__(self, budget=None, reserve=0, tries=4):
        self.budget, self.reserve, self.tries = budget or Budget(), reserve, tries

    def _http(self, req, timeout):
        err = None
        for i in range(self.tries):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                err = f"HTTP {e.code}"
                if e.code != 429 and e.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
                err = repr(e)
            if i < self.tries - 1:
                time.sleep(1.5 * 2 ** i + random.random())
        raise ApiError(err)

    def info(self, type_, **kw):
        self.budget.acquire(2 if type_ in LIGHT else 20, self.reserve)
        req = urllib.request.Request(INFO, json.dumps({"type": type_, **kw}).encode(),
                                     {"Content-Type": "application/json"})
        out = self._http(req, 20)
        if type_ in PER_ITEM and isinstance(out, list):
            self.budget.charge(len(out) // 20)
        if out is None:
            raise ApiError(f"{type_}: empty reply")
        return out

    def leaderboard(self):
        return self._http(urllib.request.Request(LEADERBOARD), 120)["leaderboardRows"]

    def dexes(self):
        """'' is the main exchange; the rest are builder-run sub-exchanges (stocks, etc.)."""
        return [""] + [d["name"] for d in self.info("perpDexs") if d]

    def _paged(self, type_, user, start, time_of, max_pages=8, **kw):
        """The API answers oldest-first, 2,000 rows at a time. Returns (rows, resume_ms); resume_ms is None
        when everything was read, else where the next call must continue so the newest rows are not lost."""
        rows, seen = [], set()
        for _ in range(max_pages):
            page = self.info(type_, user=user, startTime=start, **kw)
            fresh = [r for r in page if (k := json.dumps(r, sort_keys=True)) not in seen and not seen.add(k)]
            rows += fresh
            if len(page) < PAGE or not fresh:
                return rows, None
            start = max(time_of(r) for r in page)
        return rows, start

    def fills(self, user, start):
        """Normal fills plus TWAP slices: the normal feed silently leaves TWAPs out. Returns (fills, resume_ms)."""
        rows, a = self._paged("userFillsByTime", user, start, lambda r: r["time"], aggregateByTime=True)
        twap, b = self._paged("userTwapSliceFillsByTime", user, start, lambda r: r["fill"]["time"])
        merged = {f["tid"]: f for f in rows + [t["fill"] for t in twap]}
        return list(merged.values()), min((x for x in (a, b) if x), default=None)

    def ledger(self, user, start):
        return self._paged("userNonFundingLedgerUpdates", user, start, lambda r: r["time"], max_pages=50)[0]
