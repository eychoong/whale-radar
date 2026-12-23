"""Pure logic: parse positions, detect changes, classify transfers. No I/O, so it is easy to test."""

OPEN, ADD, REDUCE, FLIP, CLOSE, LIQ = "OPEN", "ADD", "REDUCE", "FLIP", "CLOSE", "LIQUIDATED"
DEPOSIT, WITHDRAW, UNKNOWN, NEAR = "DEPOSIT", "WITHDRAW", "UNKNOWN", "NEAR_LIQ"
EPS = 1e-9


def parse_position(raw, dex=""):
    p = raw["position"]
    szi, value = float(p["szi"]), float(p["positionValue"])
    if abs(szi) < EPS:
        return None
    mark = value / abs(szi)
    liq = float(p["liquidationPx"]) if p.get("liquidationPx") else None
    return {"coin": p["coin"], "dex": dex, "szi": szi, "entry": float(p["entryPx"]), "mark": mark,
            "notional": value, "upnl": float(p["unrealizedPnl"]), "liq": liq,
            "dist": distance(szi, mark, liq), "lev": p["leverage"]["value"],
            "lev_type": p["leverage"]["type"], "margin": float(p["marginUsed"])}


def distance(szi, mark, liq):
    """Percent move against the position until liquidation. None = no liquidation price."""
    if not liq or liq <= 0:
        return None
    return max(0.0, (mark - liq if szi > 0 else liq - mark) / mark * 100)


def diff(base, new, mark, min_usd, min_pct):
    """Compare the last *reported* size with the current one. Returns (kind, delta_usd) or None."""
    b, n = (0.0 if abs(x) < EPS else x for x in (base, new))
    if b == n:
        return None
    usd = abs(n - b) * mark
    if b * n < 0:
        return FLIP, usd
    if b == 0:
        return (OPEN, usd) if usd >= min_usd else None
    if n == 0:
        return (CLOSE, usd) if usd >= min_usd else None
    if usd < min_usd or abs(n - b) / abs(b) * 100 < min_pct:
        return None
    return (ADD if abs(n) > abs(b) else REDUCE), usd


NEUTRAL = {"accountClassTransfer", "cStakingTransfer", "borrowLend", "vaultCreate", "spotGenesis",
           "accountActivationGas", "deployGasAuction", "gossipPriorityGasAuction", "reserveRequestWeight",
           "vaultLeaderCommission", "liquidation"}
INFLOW = {"deposit", "vaultWithdraw", "vaultDistribution", "rewardsClaim", "hip3LiquidatorWithdraw"}
OUTFLOW = {"withdraw", "vaultDeposit", "hip3LiquidatorDeposit"}
BETWEEN = {"send", "spotTransfer", "internalTransfer", "subAccountTransfer"}


def transfer_usd(d):
    for k in ("usdcValue", "usdc", "netWithdrawnUsd", "amount"):
        if d.get(k) is not None:
            return abs(float(d[k]))
    return 0.0


def classify_transfer(delta, wallet):
    """(+1 in / -1 out / 0 stays inside / None unknown, usd). Unknown types are surfaced, never dropped."""
    t, usd = delta["type"], transfer_usd(delta)
    if t in INFLOW:
        return 1, usd
    if t in OUTFLOW:
        return -1, usd
    if t in NEUTRAL:
        return 0, usd
    if t in BETWEEN:
        src, dst = delta.get("user", "").lower(), delta.get("destination", "").lower()
        if src == dst:
            return 0, usd
        if dst == wallet:
            return 1, usd
        if src == wallet:
            return -1, usd
    return None, usd


def order_fills(fills):
    """Time order; inside one millisecond follow the running position, since trade ids are random."""
    return sorted(fills, key=lambda f: (f["ts"], f["start"] if f["side"] == "B" else -f["start"]))


def after(f):
    e = f["start"] + (f["sz"] if f["side"] == "B" else -f["sz"])
    return 0.0 if abs(e) < 1e-6 else e


def direction_stats(fills, coin, szi, now_ms, days=7):
    """How long the current side has been held, and how often the wallet changed direction recently.

    `exact` is False when the opening trade is older than the available history.
    """
    since, exact, flips, last_side = None, False, 0, {}
    for f in order_fills(fills):
        end, c = after(f), f["coin"]
        side = (end > 0) - (end < 0)
        if side:
            if last_side.get(c) and side != last_side[c] and f["ts"] >= now_ms - days * 86400_000:
                flips += 1
            last_side[c] = side
        if c == coin and szi:
            want = 1 if szi > 0 else -1
            if side != want:
                since, exact = None, False
            elif since is None:
                since, exact = f["ts"], f["start"] * want <= 1e-6
    return {"since": since, "exact": exact, "flips": flips}
