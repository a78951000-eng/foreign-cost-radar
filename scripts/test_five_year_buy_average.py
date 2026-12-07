import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from five_year_buy_average import aggregate, start_of_window
from inventory import db_at


class FiveYearBuyingAverageTests(unittest.TestCase):
    def test_window_respects_original_backfill_and_rolls_forward(self):
        self.assertEqual(start_of_window("2026-12-01"), "2021-12-02")
        self.assertEqual(start_of_window("2026-12-04"), "2021-12-05")

    def test_weights_daily_market_average_by_buy_shares_and_skips_missing_flow(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "stock.sqlite"
            db = db_at(path)
            try:
                with db:
                    db.executemany("INSERT INTO price VALUES (?,?,?,?,?)", [
                        ("2330", "2026-01-01", "9", 100, 1000),
                        ("2330", "2026-01-02", "22", 100, 2000),
                        ("2330", "2026-01-03", "33", 100, 3000),
                    ])
                    db.executemany("INSERT INTO flow VALUES (?,?,?,?)", [
                        ("2330", "2026-01-01", 10, 80), ("2330", "2026-01-02", 30, 0),
                    ])
            finally:
                db.close()
            days, rows, prior = aggregate(path, "2026-01-01", "2026-01-03")
        self.assertEqual(len(days), 3)
        self.assertEqual(rows, [("2330", "2026-01-01", 2, 40, -40, 700.0, "33", None, 0)])
        self.assertEqual(prior, {"2330": ("2026-01-02", 22.0)})


if __name__ == "__main__":
    unittest.main()
