from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from inventory import db_at, estimate, import_verified_actions


def day(n, *, close="100", volume=1000, amount=100000, buy=0, sell=0, actual=100):
    return (f"2026-11-{n:02}",close,volume,amount,buy,sell,actual,"10")


class CostTests(unittest.TestCase):
    def test_weighted_remaining_inventory(self):
        first, second = estimate([day(1), day(2,amount=200000,buy=100,sell=50,actual=150)], {})
        self.assertEqual(first["estimatedCost"],100)
        self.assertEqual(first["assumedSharePct"],100)
        self.assertEqual(second["estimatedCost"],150)
        self.assertEqual(second["totalCost"],22500)
        self.assertEqual(second["assumedSharePct"],50)

    def test_official_holding_adjustment(self):
        rows = [day(1,actual=0),day(2,amount=80000,buy=10,actual=20),day(3,actual=5)]
        initial, add, remove = estimate(rows,{})
        self.assertIsNone(initial["estimatedCost"])
        self.assertEqual(add["totalCost"],1600)
        self.assertEqual(add["assumedSharePct"],50)
        self.assertEqual(remove["estimatedCost"],80)
        self.assertEqual(remove["shares"],5)

    def test_split_and_cash_capital_reduction(self):
        events = {"2026-11-02":[("split","2",None)],"2026-11-03":[("capital_reduction",".5","5")]}
        _, split, reduced = estimate([day(1),day(2,actual=200),day(3,actual=100)],events)
        self.assertEqual(split["estimatedCost"],50)
        self.assertEqual(split["totalCost"],10000)
        self.assertEqual(reduced["totalCost"],9000)
        self.assertEqual(reduced["estimatedCost"],90)

    def test_missing_day_breaks_inventory_series(self):
        _, gap, resumed = estimate([day(1),day(2,buy=None),day(3,close="70")],defaultdict(list))
        self.assertFalse(gap["complete"])
        self.assertIsNone(gap["totalCost"])
        self.assertEqual(resumed["estimatedCost"],70)
        self.assertEqual(resumed["assumedSharePct"],100)

    def test_unknown_action_and_cash_dividend(self):
        events = {
            "2026-11-02":[("reduction_or_split_pending",None,None)],
            "2026-11-03":[("cash_dividend",None,None)],
        }
        _, unknown, dividend = estimate([day(1),day(2,close="50",actual=200),day(3,close="45",actual=200)],events)
        self.assertEqual(unknown["estimatedCost"],50)
        self.assertEqual(unknown["assumedSharePct"],Decimal(100))
        self.assertEqual(dividend["estimatedCost"],50)
        self.assertEqual(dividend["marketValue"],9000)

    def test_verified_events_allow_repeat_import(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/"event.csv"
            p.write_text("ticker,date,kind,ratio,cash\n2330,2026-11-02,split,2,\n",encoding="utf-8")
            with db_at(":memory:") as db:
                import_verified_actions(db,p)
                import_verified_actions(db,p)
                self.assertEqual(db.execute("SELECT count(*) FROM action").fetchone()[0],1)


if __name__=="__main__":
    unittest.main()
