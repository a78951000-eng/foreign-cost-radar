"""Publish private aggregates of foreign buying weighted by daily market VWAP."""

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, timedelta
from fractions import Fraction
import gzip
import json
import math
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time

from inventory_batch import Archive, BOOTSTRAP_END, GROUPS, OTC_OFFSET, START, issuer_directory
from listed_daily import PrivateStore, SYNC
from update import RAW, TPEX_SOURCE


RESULT = SYNC + "?dataset=five-year-buy-average"
COMBINED_RESULT = SYNC + "?dataset=five-year-combined"
HOLDING_FILTER = [5, 50]
OTC_PENDING_CORE_REPORT = {"7889"}
EVENTS_FILE = Path(__file__).with_name("five_year_verified_events.json")


def verified_events():
    with EVENTS_FILE.open(encoding="utf-8") as stream:
        return json.load(stream)

class ArchivePending(ValueError):
    pass

def eligible_for_rank(row, *, complete=False):
    pct = row["holdingPct"]
    return (row["gap"] is not None and pct is not None and HOLDING_FILTER[0] <= pct <= HOLDING_FILTER[1]
            and (not complete or row["pairedDays"] == row["expectedDays"]))


def start_of_window(end):
    final = date.fromisoformat(end)
    try:
        anniversary = final.replace(year=final.year - 5)
    except ValueError:
        anniversary = final.replace(year=final.year - 5, day=28)
    return max(START, (anniversary + timedelta(days=1)).isoformat())


def read_db(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def aggregate(path, start, end, events=None):
    if events is None:
        events = verified_events()
    with read_db(path) as db:
        db.execute("CREATE TEMP TABLE verified_halt(ticker, first, last, PRIMARY KEY(ticker, first, last))")
        db.executemany("INSERT OR IGNORE INTO verified_halt VALUES (?,?,?)", (
            (code, *event["halt"]) for code, records in events.items()
            for event in records if "halt" in event and event["halt"][0] <= end and event["halt"][1] >= start
        ))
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
              AND NOT EXISTS (SELECT 1 FROM verified_halt v WHERE v.ticker=p.ticker
                              AND p.day BETWEEN v.first AND v.last)
            GROUP BY p.ticker
        """, (start, end, end, end, start, end)).fetchall()
        for index, row in enumerate(rows):
            code, _, _, buys, net, *_ = row
            splits = sorted((event for event in events.get(code, ()) if "ratio" in event
                             and start < event["effective"] <= end), key=lambda event: event["effective"], reverse=True)
            if not splits:
                continue
            factor = Fraction(1)
            for current, earlier in zip(splits, [*splits[1:], {"effective": start}]):
                factor *= Fraction(current["ratio"])
                old_buys, old_net = db.execute("""
                    SELECT COALESCE(SUM(f.buy), 0), COALESCE(SUM(f.buy - f.sell), 0)
                    FROM price p JOIN flow f ON f.ticker=p.ticker AND f.day=p.day
                    WHERE p.ticker=? AND p.day>=? AND p.day<? AND p.volume>0 AND p.amount>0
                      AND NOT EXISTS (SELECT 1 FROM verified_halt v WHERE v.ticker=p.ticker
                                      AND p.day BETWEEN v.first AND v.last)
                """, (code, earlier["effective"], current["effective"])).fetchone()
                # Split-adjusted shares and VWAP change inversely, preserving the TWD numerator.
                buys += old_buys * (factor - 1)
                net += old_net * (factor - 1)
            rows[index] = (*row[:3], float(buys), float(net), *row[5:])
        prior = dict((code, (day, float(close))) for code, day, close in db.execute("""
            SELECT ticker, MAX(day), close FROM price WHERE day < ? GROUP BY ticker
        """, (end,)))
    return days, rows, prior


def extend_with_daily_snapshots(paths, targets, otc, listed, end, raw):
    """Extend temporary archive copies through the last jointly available session."""
    listed_by_day = {}
    for code, stock in listed.items():
        if code not in targets or code in otc:
            continue
        for row in stock["rows"]:
            if row["date"] > end:
                listed_by_day.setdefault(row["date"], {})[code] = row
    otc_files = {p.name[:10]: p for p in raw.glob("????-??-??.json.gz") if p.name[:10] > end}
    additions = {}
    holdings = {}
    for day in sorted(listed_by_day.keys() | otc_files.keys()):
        if day not in listed_by_day or day not in otc_files:
            break
        with gzip.open(otc_files[day], "rt", encoding="utf-8") as stream:
            otc_daily = json.load(stream)
        if (otc_daily.get("date") != day or otc_daily.get("source") != TPEX_SOURCE or
                set(otc_daily.get("coverage", {})) != {"TPEX"}):
            raise ValueError(f"{day} 上櫃快照來源或日期不符")
        day_groups = {}
        day_holdings = {}
        market_counts = []
        for is_otc, rows in ((False, listed_by_day[day]), (True, otc_daily["stocks"])):
            count = 0
            for code, row in rows.items():
                if code not in targets or (code in otc) != is_otc or row.get("date") != day:
                    continue
                close, volume, amount, buy, sell = (row.get(key) for key in
                                                      ("close", "volume", "amount", "foreignBuy", "foreignSell"))
                if not all(isinstance(x, (int, float)) and math.isfinite(x) for x in (close, volume, amount, buy, sell)):
                    continue
                if min(close, volume, amount) <= 0 or min(buy, sell) < 0 or max(buy, sell) > volume:
                    continue
                group = int(code) % GROUPS + (OTC_OFFSET if is_otc else 0)
                day_groups.setdefault(group, []).append((code, day, str(close), volume, amount, buy, sell))
                pct = row.get("holdingPct")
                if isinstance(pct, (int, float)) and 0 <= pct <= 100:
                    day_holdings[code] = pct
                count += 1
            market_counts.append(count)
        if not all(market_counts):
            break
        for group, rows in day_groups.items():
            additions.setdefault(group, []).extend(rows)
        end, holdings = day, day_holdings
    for group, rows in additions.items():
        with closing(sqlite3.connect(paths[group])) as db, db:
            db.executemany("INSERT OR IGNORE INTO price VALUES (?,?,?,?,?)", (row[:5] for row in rows))
            db.executemany("INSERT OR IGNORE INTO flow VALUES (?,?,?,?)", ((row[0], row[1], *row[5:]) for row in rows))
    return end, holdings


def build_report(archive, directory, tmp, otc=None, *, listed_daily=None, raw=RAW):
    combined = otc is not None
    if combined and directory.keys() & otc.keys():
        raise ValueError("上市和上櫃名單有重複代號，請重新取得市場名單")
    directory = {**directory, **(otc or {})}
    targets = {code: issuer for code, issuer in directory.items() if issuer[1] <= BOOTSTRAP_END}
    groups = {int(code) % GROUPS + (OTC_OFFSET if combined and code in otc else 0) for code in targets}
    paths = {group: Path(tmp) / f"group-{group:02}.sqlite" for group in sorted(groups)}
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda pair: archive.open(*pair), ((group, path) for group, path in paths.items() if not path.exists())))
    saved = {}
    for group, path in paths.items():
        if not path.exists():
            continue
        with read_db(path) as db:
            saved.update((code, day) for code, day in db.execute(
                "SELECT ticker,through_day FROM backfill_progress WHERE through_day IS NOT NULL"
            ) if group == int(code) % GROUPS + (OTC_OFFSET if combined and code in otc else 0))
    pending = {code for code in targets if saved.get(code, "") < BOOTSTRAP_END}
    allowed_pending = OTC_PENDING_CORE_REPORT.intersection(otc) if combined else set()
    if not targets or pending - allowed_pending:
        ready = sum(saved.get(code, "") >= BOOTSTRAP_END for code in targets if not combined or code in otc)
        total = sum(not combined or code in otc for code in targets)
        raise ArchivePending(f"五年回補尚未完成（{ready}/{total} 檔）")
    ready_targets = targets.keys() - pending
    if not ready_targets:
        raise ArchivePending("沒有已回補的股票")
    paths = {group: path for group, path in paths.items() if path.exists()}
    end = min(saved[code] for code in ready_targets)
    daily_holdings = {}
    if combined and listed_daily:
        end, daily_holdings = extend_with_daily_snapshots(paths, ready_targets, otc, listed_daily, end, raw)
    start = start_of_window(end)
    events = verified_events()
    with ThreadPoolExecutor(max_workers=4) as pool:
        aggregates = list(pool.map(lambda path: aggregate(path, start, end, events), paths.values()))
    calendar = sorted({day for days, _, _ in aggregates for day in days})
    if combined:
        listed_days = {day for group, (days, _, _) in zip(paths, aggregates) if group < OTC_OFFSET for day in days}
        otc_days = {day for group, (days, _, _) in zip(paths, aggregates) if group >= OTC_OFFSET for day in days}
        if not calendar or listed_days != otc_days or end != calendar[-1]:
            raise ArchivePending("上市及上櫃交易日尚未對齊")
    previous_day = next((day for day in reversed(calendar) if day < end), None)
    stocks = []
    for group, (_, rows, prior) in zip(paths, aggregates):
        for code, first, matched, shares, net, weighted, close, holding, action in rows:
            if code not in ready_targets or (combined and (code in otc) != (group >= OTC_OFFSET)):
                continue
            name, listed = targets[code]
            first_expected = max(listed, start)
            expected = len(calendar) - bisect_left(calendar, first_expected)
            records = events.get(code, ())
            halted = sorted({day for event in records if "halt" in event
                             for day in calendar[bisect_left(calendar, max(first_expected, event["halt"][0])):]
                             if day <= event["halt"][1]})
            splits = [{"date": event["effective"], "ratio": event["ratio"]} for event in records
                      if "ratio" in event and first_expected < event["effective"] <= end]
            expected -= len(halted)
            average = round(weighted / shares, 8) if shares > 0 and weighted > 0 else None
            close = float(close) if close is not None and float(close) > 0 else None
            prior_day, prior_close = prior.get(code, (None, None))
            stocks.append(dict(code=code, name=name, listed=listed, first=first, pairedDays=matched,
                               expectedDays=expected, buyingShares=shares, netShares=net, average=average, close=close,
                               previousClose=prior_close if prior_day == previous_day else None,
                               holdingPct=float(holding) if holding is not None else daily_holdings.get(code), capitalEvent=bool(action or splits),
                               gap=round((average / close - 1) * 100, 8) if close and average else None))
            if combined:
                stocks[-1]["market"] = "上櫃" if code in otc else "上市"
            if halted:
                stocks[-1]["suspendedDays"] = halted
            if splits:
                stocks[-1]["splitAdjusted"] = True
                stocks[-1]["splits"] = splits
    report = dict(start=start, asof=end, previousDay=previous_day, sessions=len(calendar), archived=len(targets),
                  stocks=sorted(stocks, key=lambda item: item["code"]))
    if pending:
        report["pendingBackfill"] = [{"code": code, "name": targets[code][0]} for code in sorted(pending)]
    return report


def publish(store, endpoint, report, *, combined=False):
    previous, revision = store.read(endpoint, missing=True)
    ranked = [row for row in report["stocks"] if eligible_for_rank(row, complete=combined)]
    top = sorted((row for row in ranked if row["gap"] > 0),
                 key=lambda row: (-row["gap"], row["code"]))[:10]
    report["holdingFilter"] = HOLDING_FILTER
    if combined:
        report["completeOnly"] = True
    history = {**previous.get("rankDays", {})} if previous and previous.get("holdingFilter") == HOLDING_FILTER else {}
    history[report["asof"]] = {"previous": report["previousDay"], "codes": [row["code"] for row in top]}
    report["rankDays"] = history
    if previous == report:
        print(f'Five-year rankings already current through {report["asof"]}.')
        return
    if previous and report["asof"] < previous["asof"]:
        raise ValueError("The archive checkout returned an older common snapshot")
    saved = store.write(endpoint, report, revision)
    for _ in range(8):
        actual, actual_revision = store.read(endpoint, missing=True)
        if actual_revision == saved and actual == report:
            print(f'Verified private five-year buying average: {report["start"]} to {report["asof"]}; '
                  f'{len(ranked)}/{report["archived"]} eligible after the foreign-ownership filter.')
            return
        time.sleep(8)
    raise RuntimeError("The encrypted results could not be verified")


def main():
    archive = Archive(os.environ["INVENTORY_ARCHIVE_TOKEN"].strip())
    store = PrivateStore(os.environ["PRIVATE_LISTED_SYNC_CODE"].strip())
    directory = issuer_directory()
    with TemporaryDirectory() as tmp:
        publish(store, RESULT, build_report(archive, directory, tmp))
        try:
            listed_daily, _ = store.read(SYNC)
            combined = build_report(archive, directory, tmp, issuer_directory(otc=True), listed_daily=listed_daily)
        except ArchivePending as pending:
            print(f'上市＋上櫃：{pending}')
            return
        if not any(row["market"] == "上櫃" and eligible_for_rank(row, complete=True) for row in combined["stocks"]):
            raise ValueError("上櫃沒有通過五年配對與持股檢查的股票")
        publish(store, COMBINED_RESULT, combined, combined=True)


if __name__ == "__main__":
    main()
