import unittest
from datetime import date, timedelta

from listed_daily import decode, encode, flows, holding, merge_day, stock_dates


class ListedDailyTests(unittest.TestCase):
    def test_keep_exactly_150_sessions_without_losing_other_symbols(self):
        first = date(2025, 1, 1)
        days = [(first + timedelta(days=offset)).isoformat() for offset in range(151)]
        history = {
            "2330": {"name": "台積電", "rows": [{"date": day, "close": 10} for day in days[:-1]]},
            "0050": {"name": "元大台灣50", "rows": [{"date": days[0]}, {"date": days[1]}]},
        }
        daily = {"2330": {"name": "台積電", "market": "TWSE", "date": days[-1], "close": 11}}
        merged = merge_day(history, daily)
        self.assertEqual(stock_dates(merged), days[1:])
        self.assertEqual(merged["0050"]["rows"], [{"date": days[1]}])
        self.assertEqual(merged["2330"]["rows"][-1], {"date": days[-1], "close": 11})
        self.assertEqual(merge_day(merged, daily), merged)

    def test_missing_flow_and_holding_are_distinct_from_reported_zero(self):
        self.assertEqual(flows([], 1000), {})
        self.assertEqual(holding([]), {})
        self.assertEqual(flows([{"name": "Foreign_Investor", "buy": 0, "sell": 0}], 1000),
                         {"foreignBuy": 0, "foreignSell": 0})
        self.assertEqual(holding([{"ForeignInvestmentSharesRatio": 0, "ForeignInvestmentShares": 0}]),
                         {"holdingPct": 0, "holdingShares": 0})

    def test_encrypted_snapshot_round_trip(self):
        snapshot = {"0050": {"name": "元大台灣50", "rows": []}}
        key = bytes(range(32))
        payload = encode(snapshot, key)
        self.assertEqual(payload[0], 1)
        self.assertNotIn("元大".encode(), payload)
        self.assertEqual(decode(payload, key), snapshot)


if __name__ == "__main__":
    unittest.main()
