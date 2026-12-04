from datetime import date, timedelta
import unittest

from strategy_ledger import advance_day, estimated_cost, trade


class MarketFixture:
    def __init__(self, history):
        self.rows = history

    def history(self, code):
        return self.rows.get(code, {})

    def ranking(self, day, window):
        return {"signalDate": day, "candidates": []}


class StrategyLedgerTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
