import json, sqlite3, threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots(ts INT, wallet TEXT, coin TEXT, szi REAL, entry REAL, mark REAL,
  notional REAL, upnl REAL, liq REAL, dist REAL, PRIMARY KEY(wallet, coin, ts)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS snap_ts ON snapshots(ts);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts INT, ts_end INT, wallet TEXT, kind TEXT, coin TEXT,
  usd REAL, n INT DEFAULT 1, detail TEXT);
CREATE INDEX IF NOT EXISTS ev_ts ON events(ts_end);
CREATE TABLE IF NOT EXISTS ledger(key TEXT PRIMARY KEY, ts INT, wallet TEXT, type TEXT, dir INT, usd REAL, raw TEXT);
CREATE TABLE IF NOT EXISTS fills(wallet TEXT, tid INT, ts INT, coin TEXT, side TEXT, px REAL, sz REAL,
  start REAL, pnl REAL, fee REAL, liq INT, PRIMARY KEY(wallet, tid)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scans(ts INT PRIMARY KEY, data TEXT);
CREATE TABLE IF NOT EXISTS scan_agg(ts INT, coin TEXT, long REAL, short REAL, n_long INT, n_short INT,
  PRIMARY KEY(ts, coin)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    """One SQLite file; each thread gets its own connection."""

    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path, self.local = str(path), threading.local()
        self.db.executescript(SCHEMA)

    @property
    def db(self):
        c = getattr(self.local, "c", None)
        if c is None:
            c = self.local.c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
        return c

    def q(self, sql, *a):
        return [dict(r) for r in self.db.execute(sql, a)]

    def get(self, key, default=None):
        r = self.db.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def set(self, key, value):
        self.db.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value, ensure_ascii=False)))

    def add_event(self, ts, wallet, kind, coin, usd, detail, merge_ms=0):
        """Returns (id, is_new). A repeat of the wallet's latest action on a coin extends that event."""
        if merge_ms:
            r = self.db.execute("SELECT * FROM events WHERE wallet=? AND coin=? ORDER BY ts_end DESC, id DESC LIMIT 1",
                                (wallet, coin)).fetchone()
            if r and r["kind"] == kind and 0 <= ts - r["ts_end"] <= merge_ms:
                d = {**json.loads(r["detail"]), **detail, "from": json.loads(r["detail"]).get("from")}
                self.db.execute("UPDATE events SET ts_end=?, usd=usd+?, n=n+1, detail=? WHERE id=?",
                                (ts, usd, json.dumps(d, ensure_ascii=False), r["id"]))
                return r["id"], False
        cur = self.db.execute("INSERT INTO events(ts,ts_end,wallet,kind,coin,usd,detail) VALUES(?,?,?,?,?,?,?)",
                              (ts, ts, wallet, kind, coin, usd, json.dumps(detail, ensure_ascii=False)))
        return cur.lastrowid, True

    def add_ledger(self, key, ts, wallet, type_, dir_, usd, raw):
        return self.db.execute("INSERT OR IGNORE INTO ledger VALUES(?,?,?,?,?,?,?)",
                               (key, ts, wallet, type_, dir_, usd, json.dumps(raw))).rowcount == 1

    def add_fills(self, wallet, fills):
        self.db.execute("BEGIN")
        self.db.executemany("INSERT OR IGNORE INTO fills VALUES(?,?,?,?,?,?,?,?,?,?,?)", [
            (wallet, f["tid"], f["time"], f["coin"], f["side"], float(f["px"]), float(f["sz"]),
             float(f["startPosition"]), float(f["closedPnl"]), float(f["fee"]),
             int((f.get("liquidation") or {}).get("liquidatedUser", "").lower() == wallet)) for f in fills])
        self.db.execute("COMMIT")

    def prune(self, before_ts):
        self.db.execute("DELETE FROM snapshots WHERE ts<?", (before_ts,))
