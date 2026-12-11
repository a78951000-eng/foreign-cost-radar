import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from five_year_buy_average import ArchivePending, aggregate, build_report, eligible_for_rank, start_of_window
from inventory import db_at
from inventory_batch import GROUPS, OTC_OFFSET, progress_table


class FiveYearBuyingAverageTests(unittest.TestCase):
    def test_foreign_ownership_filter_includes_both_boundary_values(self):
        for value, expected in ((None, False), (4.99, False), (5, True), (50, True), (50.01, False)):
            self.assertEqual(eligible_for_rank({"gap": -12, "holdingPct": value}), expected)
        self.assertFalse(eligible_for_rank({"gap": None, "holdingPct": 10}))

    def test_window_respects_original_backfill_and_rolls_forward(self):
        self.assertEqual(start_of_window("2026-12-01"), "2021-12-02")
        self.assertEqual(start_of_window("2026-12-04"), "2021-12-05")

    def test_combined_report_uses_common_end_and_market_membership(self):
        class SampleArchive:
            def open(self, group, path):
                if group == OTC_OFFSET + 7889 % GROUPS:
                    return
                code = "8069" if group >= OTC_OFFSET else "2330"
                self.group_codes[group] = code
                if code == "8069" and not self.otc_ready:
                    return
                db = db_at(path)
                try:
                    progress_table(db)
                    through = "2026-12-02" if code == "2330" else "2026-12-01"
                    with db:
                        db.execute("INSERT INTO backfill_progress(ticker,name,listed,through_day) VALUES (?,?,?,?)",
                                   (code, code, "2026-12-01", through))
                        db.execute("INSERT INTO price VALUES (?,?,?,?,?)", (code, "2026-12-01", "9", 100, 1000))
                        db.execute("INSERT INTO flow VALUES (?,?,?,?)", (code, "2026-12-01", 50, 12))
                        db.execute("INSERT INTO holding VALUES (?,?,?,?)", (code, "2026-12-01", 1000, "5"))
                finally:
                    db.close()

        archive = SampleArchive()
        archive.group_codes = {}
        archive.otc_ready = False
        listed = {"2330": ("Listed", "2026-12-01")}
        otc = {"8069": ("OTC", "2026-12-01"), "7889": ("Pending", "2026-12-01")}
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ArchivePending):
                build_report(archive, listed, tmp, otc)
            archive.otc_ready = True
            report = build_report(archive, listed, tmp, otc)
        self.assertEqual(report["asof"], "2026-12-01")
        self.assertEqual(set(archive.group_codes), {2330 % GROUPS, OTC_OFFSET + 8069 % GROUPS})
        self.assertEqual([row["market"] for row in report["stocks"]], ["上市", "上櫃"])
        self.assertEqual(report["pendingBackfill"], [{"code": "7889", "name": "Pending"}])
        self.assertEqual(report["archived"], 3)
        self.assertTrue(all(eligible_for_rank(row, complete=True) for row in report["stocks"]))
        self.assertFalse(eligible_for_rank({**report["stocks"][0], "expectedDays": 2}, complete=True))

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
