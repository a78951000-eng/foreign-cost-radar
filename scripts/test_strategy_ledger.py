from copy import deepcopy
from datetime import date, timedelta
import unittest

from strategy_ledger import MARKET_GAP_RULE, add_long_accounts, advance_day, estimated_cost, repair_halt_marks, replay_market_gap, trade
from ledger_performance import account_closes


class MarketFixture:
    def __init__(self, history):
        self.rows = history

    def history(self, code):
        return self.rows.get(code, {})

    def ranking(self, day, window, period=60):
        return {"signalDate": day, "candidates": []}


class StrategyLedgerTests(unittest.TestCase):
    def test_daily_assets_replay_fills_and_skip_unquoted_holdings(self):
        capital = 100_000
        account = {"cashTwd": capital, "holdings": [], "trades": []}
        fees = {"minimumTwd": 20, "rate": 0.001425}
        dates = ["2026-12-04", "2026-12-07", "2026-12-08"]
        trade(account, dates[0], "2434", "buy", 1000, 36.10, fees)
        trade(account, dates[2], "2434", "sell", 1000, 40, fees)
        marks = {
            dates[0]: {"closeTwdByCode": {"2434": 35.4}},
            dates[1]: {"closeTwdByCode": {}},
            dates[2]: {"closeTwdByCode": {}},
        }
        self.assertEqual(account_closes(account, capital, marks, dates),
                         {dates[0]: 99_249, dates[2]: 103_672})

    def test_preserves_existing_cost_and_books_one_round_trip(self):
        fees = {"minimumTwd": 20, "rate": 0.001425}
        account = {"cashTwd": 100_000, "holdings": [], "trades": [], "feesAndTaxTwd": 0}
        self.assertTrue(trade(account, "2026-12-04", "2434", "buy", 1000, 36.10, fees))
        self.assertEqual(account["holdings"][0]["costIncludingFeeTwd"], 36_151)
        self.assertTrue(trade(account, "2026-12-07", "2434", "sell", 1000, 40, fees))
        self.assertEqual(account["cashTwd"], 103_672)
        self.assertEqual(account["trades"][-1]["realizedTwd"], 3672)
        self.assertFalse(account["holdings"])

    def test_uses_next_open_and_keeps_missing_prices_unfilled(self):
        first = date(2026, 9, 1)
        days = [(first + timedelta(days=index)).isoformat() for index in range(61)]
        previous, today = days[-2:]
        data = {
            "accounts": [{"account": "A", "threshold": 0.30, "cashTwd": 60_000,
                          "holdings": [], "trades": []}],
            "buyFeeAssumptions": {"minimumTwd": 20, "rate": 0.001425},
            "nextOpeningPlan": {"signalDate": previous, "executionDate": today,
                                "candidates": [{"code": "2330", "gapPct": 40},
                                               {"code": "1303", "gapPct": 37}]},
            "valuation": {"date": previous, "closeTwdByCode": {}},
            "accountD": {"entryPriceTwd": 20, "closeTwd": 21},
        }
        market = MarketFixture({"2330": {today: {"open": 21, "close": 22}},
                                "0050": {today: {"close": 25}}})
        advance_day(data, market, today, previous, days)
        trades = data["accounts"][0]["trades"]
        self.assertEqual([(x["date"], x["code"], x["priceTwd"], x["shares"]) for x in trades],
                         [(today, "2330", 21, 1000)])
        self.assertEqual(data["sessionStatus"][today]["missingOpeningQuotes"], ["1303"])
        self.assertEqual(data["valuation"]["closeTwdByCode"], {"2330": 22})
        self.assertEqual(data["accountD"]["closeTwd"], 25)
        self.assertEqual(data["signalHistory"][previous]["signalDate"], previous)

    def test_cost_requires_every_session_and_uses_daily_market_average(self):
        days = [str(index) for index in range(60)]
        rows = {day: {"volume": 10, "amount": 200, "foreignBuy": 3} for day in days}
        self.assertEqual(estimated_cost(rows, days), 20)
        del rows[days[-1]]
        self.assertIsNone(estimated_cost(rows, days))

    def test_replay_sells_on_signal_close_gap_at_the_following_open(self):
        start = date(2026, 6, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(122)]
        signal, bought, sold = days[-3:]
        ledger = {
            "accounts": [dict(account=code, threshold=threshold, trades=[])
                         for codes in ("ABC", "EFG") for code, threshold in zip(codes, (.30, .40, .50))],
            "firstSignalDate": signal,
            "earliestExecutionDate": bought,
            "initialCapitalPerAccountTwd": 100_000,
            "valuation": {"date": sold},
            "accountD": {"closeTwd": 90},
            "buyFeeAssumptions": {"minimumTwd": 20, "rate": 0.001425},
            "performance": {"closes": {sold: {"A": 12, "D": 34, "TAIEX": 56}}},
        }
        rows = {day: {"close": 100, "volume": 10, "amount": 1000, "foreignBuy": 1}
                for day in days}
        rows[bought]["open"] = 50
        rows[sold].update(open=30, close=30)
        market = MarketFixture({"2330": rows})
        market.ranking = lambda day, window, period: {
            "signalDate": day,
            "candidates": [{"code": "2330", "gapPct": 60}] if day == signal else [],
        }
        replay_market_gap(ledger, market, days, set(days))
        self.assertEqual(ledger["tradingRule"], MARKET_GAP_RULE)
        for account in ledger["accounts"]:
            self.assertEqual([(t["date"], t["side"], t["priceTwd"]) for t in account["trades"]],
                             [(bought, "buy", 50), (sold, "sell", 30)])
        self.assertEqual(ledger["accountD"], {"closeTwd": 90})
        self.assertEqual(ledger["performance"]["closes"][sold], {"D": 34, "TAIEX": 56})

    def test_repairs_known_halt_without_inventing_trades_or_erasing_other_gaps(self):
        day = "2026-12-11"
        data = {
            "accounts": [{"account": "A", "trades": [{"date": "2026-12-04", "code": "6141",
                                                      "side": "buy", "shares": 1000}]}],
            "valuation": {"date": day, "closeTwdByCode": {}},
            "sessionStatus": {day: {"missingOpeningQuotes": [], "missingHoldingCosts": ["6141", "2330"]}},
        }
        market = MarketFixture({"6141": {"2026-12-09": {"close": 26.75}}})
        self.assertTrue(repair_halt_marks(data, market))
        self.assertEqual(data["valuation"]["closeTwdByCode"], {"6141": 26.75})
        self.assertEqual(data["sessionStatus"][day]["missingHoldingCosts"], ["2330"])
        self.assertEqual(data["sessionStatus"][day]["suspended"], ["6141"])
        self.assertEqual(len(data["accounts"][0]["trades"]), 1)
        self.assertFalse(repair_halt_marks(data, market))

    def test_long_accounts_replay_original_dates_once_without_rewriting_abc_or_d(self):
        start = date(2026, 6, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(121)]
        signal, execute = days[-2:]
        ledger = {
            "accounts": [{"account": id, "cashTwd": 5000} for id in "ABC"],
            "firstSignalDate": signal,
            "earliestExecutionDate": execute,
            "initialCapitalPerAccountTwd": 100_000,
            "valuation": {"date": execute},
            "accountD": {"closeTwd": 90},
            "buyFeeAssumptions": {"minimumTwd": 20, "rate": 0.001425},
        }
        original = deepcopy(ledger)
        market = MarketFixture({"2330": {execute: {"open": 50, "close": 53}}})
        market.ranking = lambda day, window, period: {
            "signalDate": day,
            "candidates": [{"code": "2330", "gapPct": 35}] if day == signal else [],
        }
        self.assertTrue(add_long_accounts(ledger, market, days, set(days)))
        self.assertFalse(add_long_accounts(ledger, market, days, set(days)))
        self.assertEqual(ledger["accounts"][:3], original["accounts"])
        self.assertEqual(ledger["accountD"], original["accountD"])
        self.assertEqual(ledger["valuation"], original["valuation"])
        e, f, g = ledger["accounts"][3:]
        self.assertEqual([len(a["trades"]) for a in (e, f, g)], [1, 0, 0])
        self.assertEqual(e["trades"][0]["date"], execute)
        self.assertEqual(ledger["valuation120"]["closeTwdByCode"], {"2330": 53})


if __name__ == "__main__":
    unittest.main()
