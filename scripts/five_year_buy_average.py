"""Publish private aggregates of foreign buying weighted by daily market VWAP."""

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time

from inventory_batch import Archive, BOOTSTRAP_END, GROUPS, START, issuer_directory
from listed_daily import PrivateStore, SYNC


RESULT = SYNC + "?dataset=five-year-buy-average"
HOLDING_FILTER = [5, 50]


def eligible_for_rank(row):
    pct = row["holdingPct"]
    return row["gap"] is not None and pct is not None and HOLDING_FILTER[0] <= pct <= HOLDING_FILTER[1]


def start_of_window(end):
    final = date.fromisoformat(end)
    try:
        anniversary = final.replace(year=final.year - 5)
    except ValueError:
        anniversary = final.replace(year=final.year - 5, day=28)
    return max(START, (anniversary + timedelta(days=1)).isoformat())


def read_db(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def aggregate(path, start, end):
    with read_db(path) as db:
        days = [day for day, in db.execute(
            "SELECT DISTINCT day FROM price WHERE day BETWEEN ? AND ?", (start, end))]
        rows = db.execute("""
            SELECT p.ticker, MIN(p.day), COUNT(*), SUM(f.buy), SUM(f.buy-f.sell),
                   SUM((1.0 * p.amount / p.volume) * f.buy),
                   q.close, h.pct,
                   EXISTS (SELECT 1 FROM action a WHERE a.ticker=p.ticker AND a.day BETWEEN ? AND ?
                      AND a.kind != 'cash_dividend')
            FROM price p
            JOIN flow f ON f.ticker=p.ticker AND f.day=p.day
            LEFT JOIN price q ON q.ticker=p.ticker AND q.day=?
            LEFT JOIN holding h ON h.ticker=p.ticker AND h.day=?
            WHERE p.day BETWEEN ? AND ? AND p.volume > 0 AND p.amount > 0
            GROUP BY p.ticker
        """, (start, end, end, end, start, end)).fetchall()
        prior = dict((code, (day, float(close))) for code, day, close in db.execute("""
            SELECT ticker, MAX(day), close FROM price WHERE day < ? GROUP BY ticker
        """, (end,)))
    return days, rows, prior


def build_report(archive, directory, tmp):
    targets = {code: issuer for code, issuer in directory.items() if issuer[1] <= BOOTSTRAP_END}
    paths = [Path(tmp) / f"group-{group:02}.sqlite" for group in range(GROUPS)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda pair: archive.open(*pair), enumerate(paths)))
    saved = {}
    for path in paths:
        with read_db(path) as db:
            saved.update(db.execute("SELECT ticker,through_day FROM backfill_progress WHERE through_day IS NOT NULL"))
    if not targets or any(saved.get(code, "") < BOOTSTRAP_END for code in targets):
        raise ValueError("The initial five-year archive is not yet ready")
    end = min(saved[code] for code in targets)
    start = start_of_window(end)
    with ThreadPoolExecutor(max_workers=4) as pool:
        aggregates = list(pool.map(lambda path: aggregate(path, start, end), paths))
    calendar = sorted({day for days, _, _ in aggregates for day in days})
    previous_day = next((day for day in reversed(calendar) if day < end), None)
    stocks = []
    for _, rows, prior in aggregates:
        for code, first, matched, shares, net, weighted, close, holding, action in rows:
            if code not in targets:
                continue
            name, listed = targets[code]
            expected = len(calendar) - bisect_left(calendar, max(listed, start))
            average = round(weighted / shares, 8) if shares > 0 and weighted > 0 else None
            close = float(close) if close is not None and float(close) > 0 else None
            prior_day, prior_close = prior.get(code, (None, None))
            stocks.append(dict(code=code, name=name, listed=listed, first=first, pairedDays=matched,
                               expectedDays=expected, buyingShares=shares, netShares=net, average=average, close=close,
                               previousClose=prior_close if prior_day == previous_day else None,
                               holdingPct=float(holding) if holding is not None else None, capitalEvent=bool(action),
                               gap=round((average / close - 1) * 100, 8) if close and average else None))
    return dict(start=start, asof=end, previousDay=previous_day, sessions=len(calendar), archived=len(targets),
                stocks=sorted(stocks, key=lambda item: item["code"]))


def main():
    archive = Archive(os.environ["INVENTORY_ARCHIVE_TOKEN"].strip())
    store = PrivateStore(os.environ["PRIVATE_LISTED_SYNC_CODE"].strip())
    previous, revision = store.read(RESULT, missing=True)
    with TemporaryDirectory() as tmp:
        report = build_report(archive, issuer_directory(), tmp)
    ranked = [row for row in report["stocks"] if eligible_for_rank(row)]
    top = sorted((row for row in ranked if row["gap"] > 0),
                 key=lambda row: (-row["gap"], row["code"]))[:10]
    report["holdingFilter"] = HOLDING_FILTER
    history = {**previous.get("rankDays", {})} if previous and previous.get("holdingFilter") == HOLDING_FILTER else {}
    history[report["asof"]] = {"previous": report["previousDay"], "codes": [row["code"] for row in top]}
    report["rankDays"] = history
    if previous == report:
        print(f'Five-year rankings already current through {report["asof"]}.')
        return
    if previous and report["asof"] < previous["asof"]:
        raise ValueError("The archive checkout returned an older common snapshot")
    saved = store.write(RESULT, report, revision)
    for _ in range(8):
        actual, actual_revision = store.read(RESULT, missing=True)
        if actual_revision == saved and actual == report:
            print(f'Verified private five-year buying average: {report["start"]} to {report["asof"]}; '
                  f'{len(ranked)}/{report["archived"]} eligible after the foreign-ownership filter.')
            return
        time.sleep(8)
    raise RuntimeError("The encrypted results could not be verified")


if __name__ == "__main__":
    main()
