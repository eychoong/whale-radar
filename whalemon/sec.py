"""SEC EDGAR client and filing parsers. Free, no key, read-only. The parsers are pure, so they are easy to test."""
import json, os, re, statistics, threading, time, urllib.error, urllib.request
import xml.etree.ElementTree as ET

FILES, DATA = "https://www.sec.gov/Archives", "https://data.sec.gov"
RATE = 5  # requests per second. The SEC states a limit of 10, but answered 429 after ten minutes at 8
# The SEC refuses automated readers that do not say who they are: "name email". Never put it in the code, which is public.
AGENT = os.environ.get("SEC_USER_AGENT", "")


class SecError(Exception):
    pass


class Refused(SecError):
    """The SEC is turning us away. Asking again only makes the block longer, so callers stop."""


class Sec:
    def __init__(self, agent=AGENT, tries=3, sleep=time.sleep, clock=time.monotonic):
        self.agent, self.tries, self.sleep, self.clock, self.next = agent, tries, sleep, clock, 0.0
        self.lock = threading.Lock()

    def text(self, url):
        if not self.agent:
            raise Refused("set SEC_USER_AGENT to \"name email\", the SEC requires a contact")
        err = None
        for i in range(self.tries):
            with self.lock:  # threads share one pace: each takes the next free slot
                now = self.clock()
                slot = max(now, self.next)
                self.next = slot + 1 / RATE
            self.sleep(slot - now)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": self.agent}), timeout=30) as r:
                    return r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                if e.code in (403, 429):
                    raise Refused(f"HTTP {e.code}") from None
                err = f"HTTP {e.code}"
                if e.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                err = repr(e)
            if i < self.tries - 1:
                self.sleep(2 ** (i + 1))
        raise SecError(err)

    def json(self, url):
        try:
            return json.loads(self.text(url))
        except ValueError:
            raise SecError("unreadable reply") from None

    def days(self, year, quarter):
        """Days with a finished filing index, as YYYYMMDD. Weekends and holidays have none."""
        items = self.json(f"{FILES}/edgar/daily-index/{year}/QTR{quarter}/index.json")["directory"]["item"]
        return sorted(m[1] for x in items if (m := re.fullmatch(r"master\.(\d{8})\.idx", x["name"])))

    def day(self, day):
        q = (int(day[4:6]) + 2) // 3
        return parse_index(self.text(f"{FILES}/edgar/daily-index/{day[:4]}/QTR{q}/master.{day}.idx"))

    def filing(self, path):
        return self.text(f"{FILES}/{path}")

    def tickers(self):
        """Company number -> main ticker."""
        out = {}
        for r in self.json("https://www.sec.gov/files/company_tickers.json").values():
            out.setdefault(str(r["cik_str"]), r["ticker"])
        return out

    def recent(self, cik):
        """One filer's name and its recent filings, newest first."""
        d = self.json(f"{DATA}/submissions/CIK{int(cik):010d}.json")
        r = d["filings"]["recent"]
        keys = ("accessionNumber", "form", "filingDate", "reportDate")
        return d["name"], [dict(zip(keys, row)) for row in zip(*(r[k] for k in keys))]


def path_of(cik, acc):
    return f"edgar/data/{int(cik)}/{acc}.txt"


def page_of(path):
    """The human-readable page of a filing."""
    cik, acc = re.search(r"edgar/data/(\d+)/([\d-]+)\.txt", path).groups()
    return f"{FILES}/edgar/data/{cik}/{acc.replace('-', '')}/{acc}-index.htm"


def parse_index(text):
    """master.idx: CIK|Company|Form|Date|File. One filing is listed once per person involved, so keep the first."""
    out = {}
    for line in text.splitlines():
        p = line.split("|")
        if len(p) == 5 and p[4].endswith(".txt"):
            out.setdefault(p[4].rsplit("/", 1)[1], {"form": p[2], "path": p[4]})
    return list(out.values())


# ---------- XML ----------
def documents(text):
    """The XML documents inside a full submission file, without namespaces."""
    out = []
    for block in re.findall(r"<XML>\s*(.*?)\s*</XML>", text, re.S):
        try:
            root = ET.fromstring(block.encode())
        except ET.ParseError:
            continue
        for n in root.iter():
            n.tag = n.tag.rsplit("}", 1)[-1]
        out.append(root)
    return out


def val(node, path, default=""):
    """Text at a path. Forms 3/4/5 wrap most values in <value>."""
    n = node.find(path) if node is not None else None
    if n is None:
        return default
    v = n.find("value")
    return ((v if v is not None else n).text or "").strip() or default


def num(node, path):
    try:
        return float(val(node, path, "0").replace(",", ""))
    except ValueError:
        return 0.0


def yes(node, path):
    return val(node, path).lower() in ("1", "true", "y", "yes")


# ---------- Form 4: company insiders ----------
MAX_PRICE = 10_000  # above this the filer typed the total into the price box; only Berkshire's A shares really cost more
NOT_SHARES = re.compile(r"preferred|\bnotes?\b|debenture|\bbonds?\b|warrant", re.I)
NO_SYMBOL = {"", "NONE", "N/A", "NA", "NULL"}


ENTITY = re.compile(r"\b(LLC|L\.?L\.?C|LP|L\.P|LLP|INC|CORP|CORPORATION|LTD|LIMITED|PLC|TRUST|FUNDS?|PARTNERS|HOLDINGS?|ADVISORS|MANAGEMENT|CAPITAL|"
                    r"GROUP|FOUNDATION|INVESTMENTS?|VENTURES)\b", re.I)
# How the filer's own footnotes describe trades that were not made on the open market.
OFFERING = re.compile(r"public offering|underwritten|underwriting|merger agreement|plan of merger|tender offer|private placement|registered direct|securities purchase agreement|subscription agreement|"
                      r"rights offering|directed share|part of a unit|accompanying warrant|transactions contemplated by", re.I)
COMPANY_PLAN = re.compile(r"stock purchase plan|\bESPP\b|obligations pursuant to awards|cashless exercise|dividend was credited", re.I)


def role(owners):
    """The most telling role among the people on one form. A fund with a board seat is a fund, not a director."""
    rel = [o.find("reportingOwnerRelationship") for o in owners]
    titles = [val(r, "officerTitle") for r in rel if yes(r, "isOfficer")]
    text = " ".join(titles).upper()
    for key, pat in (("CEO", r"\bCEO\b|CHIEF EXEC"), ("CFO", r"\bCFO\b|CHIEF FINANC")):
        if re.search(pat, text):
            return key
    if titles:
        return "OFFICER"
    if owners and ENTITY.search(val(owners[0], "reportingOwnerId/rptOwnerName")):
        return "FUND"
    if any(yes(r, "isDirector") for r in rel):
        return "DIRECTOR"
    return "OWNER10" if any(yes(r, "isTenPercentOwner") for r in rel) else "OTHER"


def parse_form4(text):
    """Open-market buys (P) and sells (S) of the shares themselves, one row per side.

    Grants, option exercises, tax withholding and gifts have other codes and are not opinions, so they are left out.
    """
    root = next((d for d in documents(text) if d.tag == "ownershipDocument"), None)
    if root is None:
        raise SecError("no ownership document")
    sym = re.sub(r"^\W*(NYSE|NASDAQ|OTC)\w*\s*:\s*", "", val(root, "issuer/issuerTradingSymbol").upper()).strip("() ")
    if val(root, "documentType") != "4" or sym in NO_SYMBOL:
        return []
    sym = re.split(r"[,;/ ]", sym)[0]
    if re.fullmatch(r"[A-Z]{4}X", sym):  # an open-end mutual fund: it has no market price to have an opinion on
        return []
    notes = " ".join(t for n in root.iter("footnote") for t in n.itertext())
    owners, out = root.findall("reportingOwner"), []
    rows = root.findall("nonDerivativeTable/nonDerivativeTransaction")
    for code, buy in (("P", True), ("S", False)):
        shares = usd = 0.0
        last, held = "", {}
        for t in rows:
            if val(t, "transactionCoding/transactionCode") != code:
                continue
            n, px = num(t, "transactionAmounts/transactionShares"), num(t, "transactionAmounts/transactionPricePerShare")
            if px > MAX_PRICE and not sym.startswith("BRK") or NOT_SHARES.search(val(t, "securityTitle")):
                continue
            shares, usd, last = shares + n, usd + n * px, max(last, val(t, "transactionDate")[:10])
            # each way of holding (own name, trust...) has its own running balance; the last line of each is current
            held[val(t, "securityTitle"), val(t, "ownershipNature/directOrIndirectOwnership"),
                 val(t, "ownershipNature/natureOfOwnership")] = num(t, "postTransactionAmounts/sharesOwnedFollowingTransaction")
        if usd <= 0 or buy and COMPANY_PLAN.search(notes):
            continue
        left = sum(held.values())
        before = left - shares if buy else left + shares
        out.append({"sym": sym, "co": val(root, "issuer/issuerName"), "cik": val(root, "issuer/issuerCik").lstrip("0"),
                    "who": val(owners[0], "reportingOwnerId/rptOwnerName") if owners else "",
                    "role": role(owners), "buy": buy, "t": last, "sh": round(shares), "px": round(usd / shares, 4),
                    "usd": round(usd), "chg": round(shares / before * 100, 1) if before > 0 else None,
                    "plan": yes(root, "aff10b5One"), "deal": bool(OFFERING.search(notes))})
    if len(out) == 2 and out[0]["sh"] == out[1]["sh"] and out[0]["px"] == out[1]["px"]:
        return []  # moved between the insider's own accounts
    return out


# ---------- Schedule 13D: stakes over 5% held to influence the company ----------
def first(node, *names):
    """First non-empty element with any of these names, anywhere below node."""
    for name in names:
        for n in node.iter(name):
            if (n.text or "").strip():
                return n.text.strip()
    return ""


def parse_13d(text):
    root = next((d for d in documents(text) if d.tag == "edgarSubmission"), None)
    if root is None:
        raise SecError("no structured 13D")
    people = []
    for p in root.iter("reportingPersonInfo"):
        try:
            pct, sh = float(first(p, "percentOfClass").rstrip("% ") or 0), float(first(p, "aggregateAmountOwned").replace(",", "") or 0)
        except ValueError:
            continue
        people.append({"who": first(p, "reportingPersonName"), "pct": pct, "sh": sh})
    if not people:
        return None
    top = max(people, key=lambda p: p["pct"])  # a group repeats the same shares once per member
    return {"co": first(root, "issuerName"), "cik": first(root, "issuerCIK", "issuerCik").lstrip("0"), "who": people[0]["who"],
            "n": len(people), "pct": top["pct"], "sh": round(top["sh"]), "t": first(root, "dateOfEvent"),
            "why": " ".join(first(root, "transactionPurpose").split())[:400]}


# ---------- Form 13F: quarter-end holdings of large managers ----------
def parse_13f(text):
    """(kind of filing, holdings). Options are kept apart: their value is the underlying shares, not money invested."""
    kind, held, prices = "", {}, []
    for d in documents(text):
        kind = kind or first(d, "amendmentType").upper()
        for r in d.iter("infoTable"):
            key = f"{val(r, 'cusip').upper()}|{val(r, 'putCall').upper()}"
            h = held.setdefault(key, {"co": val(r, "nameOfIssuer"), "cls": val(r, "titleOfClass"), "opt": val(r, "putCall").upper(), "sh": 0.0, "usd": 0.0})
            h["sh"] += num(r, "shrsOrPrnAmt/sshPrnamt")
            h["usd"] += num(r, "value")
            if val(r, "shrsOrPrnAmt/sshPrnamtType").upper() != "PRN" and num(r, "shrsOrPrnAmt/sshPrnamt"):
                prices.append(num(r, "value") / num(r, "shrsOrPrnAmt/sshPrnamt"))
    # Values have been in dollars since 2023, but some managers still report thousands. Shares then seem to cost cents.
    if prices and statistics.median(prices) < 1:
        for h in held.values():
            h["usd"] *= 1000
    return kind, held


SPLITS = (2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 30, 40, 50)


def split_ratio(a, b):
    """Guess a stock split between two quarters, so it is not reported as a huge purchase.

    Either the share count rose by exactly a split ratio while the price fell by about as much, or the price fell
    so far (to a quarter or less) and the share count rose so much that trading alone does not explain it.
    """
    if not (a["sh"] and b["sh"] and a["usd"] and b["usd"]):
        return 1
    drop, grew = (a["usd"] / a["sh"]) / (b["usd"] / b["sh"]), b["sh"] / a["sh"]
    n = min(SPLITS, key=lambda s: abs(s / grew - 1))
    if abs(n / grew - 1) < 0.02 and abs(drop / n - 1) < 0.3:
        return n
    n = min(SPLITS, key=lambda s: abs(s / drop - 1))
    return n if n >= 4 and abs(drop / n - 1) < 0.3 and grew >= 0.5 * n else 1


def compare(old, new):
    """What a manager did in the quarter, by shares held: a price move alone is not a trade."""
    out = []
    for k in old.keys() | new.keys():
        a, b = old.get(k), new.get(k)
        n = split_ratio(a, b) if a and b else 1
        before, now = (a["sh"] * n if a else 0), (b["sh"] if b else 0)
        if before == now:
            continue
        ref = b or a
        px = ref["usd"] / ref["sh"] if ref["sh"] else 0
        if a and b and abs(now / before - 1) < 0.01:
            continue
        out.append({"co": ref["co"], "cls": ref["cls"], "opt": ref["opt"], "kind": "NEW" if not a else "EXIT" if not b else "ADD" if now > before else "CUT",
                    "chg": max(-99, round((now / before - 1) * 100)) if a and b else None,
                    "usd": round((now - before) * px), "now": round(b["usd"]) if b else 0})
    return sorted(out, key=lambda m: -abs(m["usd"]))
