"""US stocks: filing parsers, the exporter and the stock part of the market scan. No network needed."""
import json, tempfile, unittest, unittest.mock
from datetime import datetime, timezone
from pathlib import Path

from tests.test_whalemon import raw
from whalemon import scan, sec as S, stocks
from whalemon.hl import ApiError
from whalemon.store import Store

NOW = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def tx(code, sh, px, after, day="2026-12-21", own="D"):
    return f"""<nonDerivativeTransaction><securityTitle><value>Common Stock</value></securityTitle>
<transactionDate><value>{day}</value></transactionDate>
<transactionCoding><transactionFormType>4</transactionFormType><transactionCode>{code}</transactionCode></transactionCoding>
<transactionAmounts><transactionShares><value>{sh}</value></transactionShares>
<transactionPricePerShare><value>{px}</value></transactionPricePerShare></transactionAmounts>
<postTransactionAmounts><sharesOwnedFollowingTransaction><value>{after}</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
<ownershipNature><directOrIndirectOwnership><value>{own}</value></directOrIndirectOwnership></ownershipNature></nonDerivativeTransaction>"""


def form4(*txs, sym="ACME", who="Doe Jane", title="Chief Executive Officer", plan=0, cik="0000000099", kind="4", fund=False, note=""):
    rel = f"<isOfficer>1</isOfficer><officerTitle>{title}</officerTitle>" if title else "<isDirector>true</isDirector>"
    rel = "<isTenPercentOwner>1</isTenPercentOwner>" if fund else rel
    return f"""<SEC-DOCUMENT><TYPE>4<TEXT><XML>
<?xml version="1.0"?>
<ownershipDocument><documentType>{kind}</documentType><issuer><issuerCik>{cik}</issuerCik><issuerName>Acme &amp; Co</issuerName>
<issuerTradingSymbol>{sym}</issuerTradingSymbol></issuer><reportingOwner><reportingOwnerId><rptOwnerCik>1</rptOwnerCik>
<rptOwnerName>{who}</rptOwnerName></reportingOwnerId><reportingOwnerRelationship>{rel}</reportingOwnerRelationship></reportingOwner>
<aff10b5One>{plan}</aff10b5One><nonDerivativeTable>{''.join(txs)}</nonDerivativeTable><footnotes><footnote id="F1">{note}</footnote></footnotes></ownershipDocument>
</XML></TEXT></SEC-DOCUMENT>"""


def form13f(*rows, kind=""):
    head = f"<XML><edgarSubmission xmlns='http://www.sec.gov/edgar/thirteenffiler'><amendmentType>{kind}</amendmentType></edgarSubmission></XML>"
    body = "".join(f"<n:infoTable><n:nameOfIssuer>{c}</n:nameOfIssuer><n:cusip>{c}</n:cusip><n:value>{usd}</n:value>"
                   f"<n:shrsOrPrnAmt><n:sshPrnamt>{sh}</n:sshPrnamt></n:shrsOrPrnAmt>{f'<n:putCall>{o}</n:putCall>' if o else ''}</n:infoTable>"
                   for c, sh, usd, o in rows)
    return f"{head}<XML><n:informationTable xmlns:n='http://www.sec.gov/edgar/document/thirteenf/informationtable'>{body}</n:informationTable></XML>"


class Parsers(unittest.TestCase):
    def test_only_open_market_trades_count(self):
        t = S.parse_form4(form4(tx("P", 100, 10, 1100), tx("P", 300, 12, 1400), tx("M", 5000, 1, 6400), tx("F", 10, 12, 6390)))
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["buy"], t[0]["sh"], t[0]["usd"], t[0]["px"]), (True, 400, 4600, 11.5))
        self.assertEqual((t[0]["role"], t[0]["co"], t[0]["cik"], t[0]["chg"]), ("CEO", "Acme & Co", "99", 40.0))

    def test_sale_share_of_holding_adds_up_each_way_of_holding(self):
        t = S.parse_form4(form4(tx("S", 100, 10, 900), tx("S", 100, 10, 800), tx("S", 200, 10, 800, own="I"), plan=1))[0]
        self.assertEqual((t["chg"], t["plan"]), (20.0, True))  # 400 of 2,000

    def test_unusable_forms(self):
        self.assertEqual(S.parse_form4(form4(tx("P", 1, 1, 1), sym="N/A")), [])
        self.assertEqual(S.parse_form4(form4(tx("P", 1, 1, 1), kind="4/A")), [])
        self.assertEqual(S.parse_form4(form4(tx("P", 1e6, 1e6, 1))), [])  # total typed in as the price
        with self.assertRaises(S.SecError):
            S.parse_form4("<html>busy</html>")

    def test_footnotes_tell_how_shares_were_bought(self):
        f = lambda note, **k: S.parse_form4(form4(tx("P", 100, 10, 1100), note=note, **k))
        self.assertTrue(f("These securities were purchased in an underwritten public offering.")[0]["deal"])
        self.assertTrue(f("Each share and warrant was purchased as a part of a unit that consists of one share and one-half of a warrant.")[0]["deal"])
        self.assertFalse(f("Weighted average price.")[0]["deal"])
        self.assertEqual(f("Common Shares purchased under the Employee Stock Purchase Plan (ESPP)."), [])
        self.assertEqual(f("", sym="PMPEX"), [])  # mutual fund

    def test_things_that_only_look_like_market_trades(self):
        self.assertEqual(S.parse_form4(form4(tx("P", 500, 108, 900), tx("S", 500, 108, 400))), [])  # between own accounts
        self.assertEqual(S.parse_form4(form4(tx("S", 2000, 56_340, 1))), [])  # total typed in as the price
        self.assertEqual(S.parse_form4(form4(tx("P", 600, 5000, 1).replace("Common Stock", "Term Preferred Shares"))), [])
        self.assertEqual(S.parse_form4(form4(tx("P", 100, 2, 1), note="in connection with a cashless exercise of vested stock options")), [])
        self.assertEqual(S.parse_form4(form4(tx("P", 2, 800_000, 5), sym="BRK.A"))[0]["usd"], 1_600_000)
        self.assertTrue(S.parse_form4(form4(tx("S", 9, 75, 0), note="closing under the Agreement and Plan of Merger"))[0]["deal"])

    def test_threads_share_one_pace(self):
        slept = []
        api = S.Sec(agent="x", sleep=slept.append, clock=lambda: 0.0)
        with unittest.mock.patch("urllib.request.urlopen", side_effect=lambda *a, **k: unittest.mock.MagicMock()):
            for _ in range(3):
                api.text("https://www.sec.gov/")
        self.assertEqual([round(s * S.RATE) for s in slept], [0, 1, 2])

    def test_a_fund_on_the_board_is_a_fund(self):
        self.assertEqual(S.parse_form4(form4(tx("P", 1, 1, 1), who="ORBIMED ADVISORS LLC", title=""))[0]["role"], "FUND")
        self.assertEqual(S.parse_form4(form4(tx("P", 1, 1, 1), who="Bonita David P", title=""))[0]["role"], "DIRECTOR")

    def test_index_lists_a_filing_once(self):
        text = ("Description: Master Index\nCIK|Company Name|Form Type|Date Filed|File Name\n-----\n"
                "9|ACME|4|20261222|edgar/data/9/0001-26-000001.txt\n1|Doe Jane|4|20261222|edgar/data/1/0001-26-000001.txt\n"
                "9|ACME|SCHEDULE 13D|20261222|edgar/data/9/0001-26-000002.txt\n")
        self.assertEqual([x["form"] for x in S.parse_index(text)], ["4", "SCHEDULE 13D"])
        self.assertEqual(S.page_of("edgar/data/9/0001-26-000001.txt"),
                         "https://www.sec.gov/Archives/edgar/data/9/000126000001/0001-26-000001-index.htm")

    def test_13d_takes_the_group_total_once(self):
        who = lambda n, pct: (f"<reportingPersonInfo><reportingPersonName>{n}</reportingPersonName><aggregateAmountOwned>1500000.00"
                              f"</aggregateAmountOwned><percentOfClass>{pct}</percentOfClass></reportingPersonInfo>")
        text = ("<XML><edgarSubmission xmlns='http://www.sec.gov/edgar/schedule13D'><formData><coverPageHeader><dateOfEvent>12/18/2026</dateOfEvent>"
                "<issuerInfo><issuerCIK>0000000099</issuerCIK><issuerName>Acme</issuerName></issuerInfo></coverPageHeader><reportingPersons>"
                + who("Fund LP", "6.4") + who("Boss", "6.4") + "</reportingPersons><items1To7><item4><transactionPurpose>Talk to\n the board"
                "</transactionPurpose></item4></items1To7></formData></edgarSubmission></XML>")
        d = S.parse_13d(text)
        self.assertEqual((d["co"], d["cik"], d["who"], d["n"], d["pct"], d["sh"], d["why"]), ("Acme", "99", "Fund LP", 2, 6.4, 1_500_000, "Talk to the board"))
        self.assertIsNone(S.parse_13d("<XML><edgarSubmission/></XML>"))

    def test_no_contact_means_no_request(self):
        with self.assertRaises(S.Refused):
            S.Sec(agent="").text("https://www.sec.gov/")

    def test_13f_keeps_options_apart_and_adds_split_rows(self):
        _, h = S.parse_13f(form13f(("AAA", 10, 100, ""), ("AAA", 5, 50, ""), ("AAA", 7, 70, "Put")))
        self.assertEqual({k: v["sh"] for k, v in h.items()}, {"AAA|": 15, "AAA|PUT": 7})

    def test_13f_reported_in_thousands_is_corrected(self):
        _, h = S.parse_13f(form13f(("AAA", 1000, 413, ""), ("BBB", 1000, 40, ""), ("CCC", 10, 9, "")))
        self.assertEqual([v["usd"] for v in h.values()], [413_000, 40_000, 9_000])

    def test_quarter_changes_follow_shares_not_value(self):
        h = lambda **k: {c: {"co": c, "cls": "", "opt": "", "sh": s, "usd": u} for c, (s, u) in k.items()}
        old = h(PRICE=(100, 1000), ADD=(100, 1000), CUT=(100, 1000), EXIT=(100, 1000), SPLIT=(100, 10_000), BOTH=(100, 10_000))
        new = h(PRICE=(100, 2000), ADD=(150, 1500), CUT=(40, 400), NEW=(10, 100), SPLIT=(1000, 11_000), BOTH=(600, 6_000))
        got = {m["co"]: (m["kind"], m["chg"]) for m in S.compare(old, new)}
        self.assertEqual(got, {"ADD": ("ADD", 50), "CUT": ("CUT", -60), "EXIT": ("EXIT", None), "NEW": ("NEW", None),
                               "BOTH": ("CUT", -40)})  # split 10 for 1, then sold 40%

    def test_halved_price_is_not_a_split(self):
        a, b = {"sh": 100, "usd": 1000}, {"sh": 100, "usd": 480}
        self.assertEqual(S.split_ratio(a, b), 1)
        self.assertEqual(S.split_ratio(a, {"sh": 130, "usd": 650}), 1)


class FakeSec:
    """Serves filings from a dict. A value that is an exception is raised."""

    def __init__(self):
        self.files, self.index, self.read, self.funds = {}, {}, [], {}

    def add(self, day, form, text):
        path = f"edgar/data/9/0001-26-{len(self.files):06d}.txt"
        self.files[path] = text
        self.index.setdefault(day, []).append({"form": form, "path": path})

    def tickers(self):
        return {"99": "ACME"}

    def days(self, y, q):
        return sorted(self.index)

    def day(self, d):
        self.read.append(d)
        if isinstance(self.index[d], Exception):
            raise self.index[d]
        return self.index[d]

    def filing(self, path):
        if isinstance(self.files[path], Exception):
            raise self.files[path]
        return self.files[path]

    def recent(self, cik):
        return self.funds[cik]


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out, self.api, self.logs = Path(self.tmp.name) / "stocks.json", FakeSec(), []

    def tearDown(self):
        self.tmp.cleanup()

    def go(self, funds=(), now=NOW, **k):
        stocks.run(self.api, {"funds": list(funds)}, self.out, self.out, log=self.logs.append, now=now, **k)
        return json.loads(self.out.read_text())

    def test_only_missing_days_are_read_and_old_ones_expire(self):
        self.api.add("20261211", "4", form4(tx("P", 1000, 20, 1)))
        self.api.add("20261222", "4", form4(tx("P", 1000, 30, 1)))
        self.api.add("20261224", "4", form4(tx("P", 1000, 40, 1)))  # index of the running day has not settled
        self.assertEqual(self.go()["days"], ["20261222", "20261211"])
        self.assertEqual(self.api.read, ["20261222", "20261211"])
        self.assertEqual(len(self.go()["trades"]), 2)
        self.assertEqual(len(self.api.read), 2)
        d = self.go(now=datetime(2026, 12, 26, 12, tzinfo=timezone.utc))
        self.assertEqual((d["days"], [t["usd"] for t in d["trades"]]), (["20261224", "20261222"], [40_000, 30_000]))

    def test_refusal_keeps_what_is_known(self):
        self.api.add("20261221", "4", form4(tx("P", 1000, 20, 1)))
        before = self.go()
        self.api.add("20261222", "4", S.Refused("HTTP 403"))
        after = self.go(now=datetime(2026, 12, 24, 18, tzinfo=timezone.utc))
        self.assertEqual((after["trades"], after["checked"]), (before["trades"], before["checked"]))

    def test_a_day_with_many_unreadable_filings_is_tried_again(self):
        for _ in range(3):
            self.api.add("20261222", "4", "garbage")
        self.assertEqual(self.go()["days"], [])
        self.go()
        self.assertEqual(self.api.read, ["20261222", "20261222"])

    def test_time_budget_stops_between_days(self):
        self.api.add("20261221", "4", form4(tx("P", 1000, 20, 1)))
        self.api.add("20261222", "4", form4(tx("P", 1000, 20, 1)))
        t = iter([0, 0, 999])
        self.assertEqual(self.go(clock=lambda: next(t))["days"], ["20261222"])

    def test_clusters_need_different_insiders_at_different_prices(self):
        for i, who in enumerate(("A", "B", "C")):
            self.api.add("20261222", "4", form4(tx("P", 1000, 20 + i, 1), who=who, title=""))
            self.api.add("20261222", "4", form4(tx("P", 1000 + i, 50, 1), who=who, title="", sym="DEAL", cik="77"))
            self.api.add("20261222", "4", form4(tx("P", 1000, 20 + i, 1), who="Same", title="", sym="ONE", cik="78"))
        d = self.go()
        self.assertEqual([(c["sym"], c["n"], c["usd"]) for c in d["clusters"]], [("ACME", 3, 63_000)])
        self.assertTrue(all(t["deal"] == (t["sym"] == "DEAL") for t in d["trades"]))

    def test_one_trade_reported_by_related_filers_counts_once(self):
        for who in ("Fund LP", "Fund GP"):
            self.api.add("20261222", "4", form4(tx("P", 1000, 20, 1), who=who, fund=True))
        self.assertEqual(len(self.go()["trades"]), 1)

    def test_shared_control_is_one_trade_under_an_insiders_name(self):
        for who, fund in (("Fund LP", True), ("Ann", False), ("Bob", False)):
            self.api.add("20261222", "4", form4(tx("P", 1000, 20, 1), who=who, title="", fund=fund))
        t, = self.go()["trades"]
        self.assertEqual((t["who"], t["by"], t["deal"]), ("Ann", ["Ann", "Bob", "Fund LP"], False))
        self.assertEqual(self.go()["trades"], [t])  # the same after a second run

    def test_insiders_on_both_sides_at_one_price_is_arranged(self):
        self.api.add("20261222", "4", form4(tx("P", 50_000, 126, 1), who="Fund LP", title="", fund=True))
        self.api.add("20261222", "4", form4(tx("S", 10_000, 126, 1), who="Boss"))
        self.assertEqual([t["deal"] for t in self.go()["trades"]], [True, True])

    def test_old_trades_are_dropped_and_late_ones_marked(self):
        for i, day in enumerate(("2024-09-25", "2026-11-20", "2026-12-21")):
            self.api.add("20261222", "4", form4(tx("P", 1000, 20 + i, 1, day=day)))
        self.assertEqual({t["t"]: t["late"] for t in self.go()["trades"]}, {"2026-11-20": True, "2026-12-21": False})

    def test_fund_changes_and_reuse(self):
        f = lambda acc, form, filed, period: {"accessionNumber": acc, "form": form, "filingDate": filed, "reportDate": period}
        self.api.funds[5] = ("BIG FUND LP", [f("a-3", "13F-HR/A", "2026-11-20", "2026-09-30"), f("a-2", "13F-HR", "2026-11-14", "2026-09-30"),
                                            f("a-1", "13F-HR", "2026-08-14", "2026-06-30"), f("a-0", "4", "2026-08-14", "")])
        self.api.files = {"edgar/data/5/a-1.txt": form13f(("AAA", 100, 1000, "")),
                          "edgar/data/5/a-2.txt": form13f(("AAA", 200, 2000, ""), ("BBB", 9, 900, "Put")),
                          "edgar/data/5/a-3.txt": form13f(("CCC", 10, 500, ""), kind="NEW HOLDINGS")}
        with unittest.mock.patch.object(S, "page_of", lambda p: p):
            d = self.go([{"name": "F", "cik": 5}])["funds"][0]
            self.assertEqual((d["total"], d["n"], d["period"], d["filed"]), (2500, 2, "2026-09-30", "2026-11-20"))
            self.assertEqual({(m["co"], m["kind"], m["opt"]) for m in d["moves"]}, {("AAA", "ADD", ""), ("BBB", "NEW", "PUT"), ("CCC", "NEW", "")})
            self.api.files = {}  # nothing new on file, so nothing is downloaded again
            self.assertEqual(self.go([{"name": "F", "cik": 5}])["funds"][0], d)


class StockScan(unittest.TestCase):
    def client(self, broken=False):
        asked = self.asked = []
        kinds = [["xyz:NVDA", "stocks"], ["xyz:SP500", "indices"], ["xyz:SMSN", "stocks"], ["xyz:GOLD", "commodities"]]
        about = {"xyz:NVDA": "1 share of NVIDIA (Nasdaq: NVDA), in USD.", "xyz:SMSN": "1 Samsung share (KRX: 005930)."}

        class Api:
            def leaderboard(self):
                w = {"pnl": "1", "vlm": "5"}
                return [{"ethAddress": "0x" + c * 40, "accountValue": "2e6", "windowPerformances": [["month", w], ["allTime", w]]} for c in "ab"]

            def info(self, t, user=None, dex="", **k):
                if t == "perpCategories":
                    if broken:
                        raise ApiError("x")
                    return kinds
                if t == "perpAnnotation":
                    asked.append(k["coin"])
                    return {"description": about[k["coin"]]}
                if not dex:
                    return {"assetPositions": [raw("BTC", 10, 100, 90)]}
                return {"assetPositions": [raw("xyz:NVDA", 100 if user[2] == "a" else -300, 200, 190 if user[2] == "a" else 260),
                                           raw("xyz:GOLD", 5, 4000), raw("xyz:SMSN", 9, 50)]}
        return Api()

    def scan(self, known=(), **k):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(Path(tmp) / "s.db")
            d = scan.run(self.client(**k), st, 1e6, 10, log=lambda m: None, stock_dexes=["xyz"], us_known=known)
            st.db.close()
            return d

    def test_only_us_stocks_and_separate_from_crypto(self):
        d = self.scan()
        self.assertEqual(list(d["agg"]), ["BTC"])
        s = d["stocks"]
        self.assertEqual((s["holding"], s["agg"]), (2, {"xyz:NVDA": {"long": 20_000, "short": 60_000, "n_long": 1, "n_short": 1}}))
        self.assertEqual((s["liq"]["xyz:NVDA"]["long"][1], s["liq"]["xyz:NVDA"]["short"][3]), (20_000, 60_000))
        self.assertEqual((s["top"][0]["address"][2], s["top"][0]["main"]["szi"]), ("b", -300))
        self.assertNotIn("stocks", d["top"][0])

    def test_known_listings_are_not_asked_again(self):
        self.assertEqual(self.scan()["stocks"]["us"], ["xyz:NVDA"])
        self.assertEqual(sorted(self.asked), ["xyz:NVDA", "xyz:SMSN"])
        self.scan(known=["xyz:NVDA"])
        self.assertEqual(self.asked, ["xyz:SMSN"])

    def test_main_scan_survives_without_stock_labels(self):
        d = self.scan(broken=True)
        self.assertIsNone(d["stocks"])
        self.assertEqual(d["accounts"], 2)


if __name__ == "__main__":
    unittest.main()
